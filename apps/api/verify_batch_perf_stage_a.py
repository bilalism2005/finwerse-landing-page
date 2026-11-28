"""Developer probe for Stage A of spec/capabilities/batch-performance.md:
(1) per-stage timing logs + BATCH_SUMMARY, (2) the shared Angel One rate
limiter replacing ANGEL_ONE_DELAY / the end-of-stock sleep.

Run directly: `python verify_batch_perf_stage_a.py` from apps/api.
Fully offline -- NO database connection, NO Angel One / IndianAPI / Groq calls.
Fakes only (fake clock, fake Angel client). It does not run process_stock()
or run() end to end.
"""
import ast
import os
import threading

# database.py insists on DATABASE_URL at import time; create_engine() does not
# connect, so a dummy URL is enough for this offline probe.
os.environ.setdefault("DATABASE_URL", "postgresql://probe:probe@localhost:5432/probe")

from services import batch_processor as bpm
from services.batch_processor import (
    AngelOneLimiter, BatchProcessor, IndianAPILimiter, RateLimitException, StockTimer,
    format_batch_summary, format_stock_timing, angel_one_max_rps, record_limiter_wait,
    TIMING_STAGES,
)

failures = []


def check(label, condition):
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {label}")
    if not condition:
        failures.append(label)


class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self._lock = threading.Lock()
        self.sleeps = []

    def now(self):
        with self._lock:
            return self.t

    def sleep(self, secs):
        with self._lock:
            self.sleeps.append(secs)
            self.t += secs

    def advance(self, secs):
        with self._lock:
            self.t += secs


# ------------------------------------------------------------ env knob
saved_env = os.environ.pop("ANGEL_ONE_MAX_RPS", None)
check("ANGEL_ONE_MAX_RPS unset -> default 3", angel_one_max_rps() == 3.0)
for bad in ("0", "-2", "abc", "nan", ""):
    os.environ["ANGEL_ONE_MAX_RPS"] = bad
    check(f"ANGEL_ONE_MAX_RPS={bad!r} -> falls back to 3", angel_one_max_rps() == 3.0)
os.environ["ANGEL_ONE_MAX_RPS"] = "5"
check("ANGEL_ONE_MAX_RPS=5 honoured", angel_one_max_rps() == 5.0 and abs(AngelOneLimiter().min_interval - 0.2) < 1e-12)
os.environ.pop("ANGEL_ONE_MAX_RPS")
check("default limiter min_interval = 1/3 s", abs(AngelOneLimiter().min_interval - 1 / 3) < 1e-12)
if saved_env is not None:
    os.environ["ANGEL_ONE_MAX_RPS"] = saved_env

# ------------------------------------------------------------ limiter: sequential
RPS = 3.0
MIN = 1 / RPS
clk = FakeClock()
lim = AngelOneLimiter(RPS, clock=clk.now, sleep=clk.sleep)
stamps = []
for _ in range(8):
    lim.wait()
    stamps.append(clk.now())
gaps = [b - a for a, b in zip(stamps, stamps[1:])]
check(f"limiter sequential: 8 requests, min gap {min(gaps):.4f}s >= {MIN:.4f}s", min(gaps) >= MIN - 1e-9)
check("limiter sequential: first request not delayed", stamps[0] == 1000.0)
# A caller that was idle longer than the interval is not delayed at all.
clk2 = FakeClock()
lim_idle = AngelOneLimiter(RPS, clock=clk2.now, sleep=clk2.sleep)
lim_idle.wait()
clk2.advance(5.0)
w = lim_idle.wait()
check("limiter: no sleep when idle longer than the interval", w == 0.0 and clk2.sleeps == [])

# ------------------------------------------------------------ limiter: multithreaded
clk3 = FakeClock()
lim3 = AngelOneLimiter(RPS, clock=clk3.now, sleep=clk3.sleep)
stamps3, slock = [], threading.Lock()


def worker():
    for _ in range(10):
        lim3.wait()
        with slock:
            stamps3.append(clk3.now())


threads = [threading.Thread(target=worker) for _ in range(6)]
[t.start() for t in threads]
[t.join() for t in threads]
stamps3.sort()
gaps3 = [b - a for a, b in zip(stamps3, stamps3[1:])]
check(f"limiter threaded: 60 requests from 6 threads, min gap {min(gaps3):.4f}s >= {MIN:.4f}s",
      len(stamps3) == 60 and min(gaps3) >= MIN - 1e-9)
check(f"limiter threaded: achieved rate ~{RPS:g} req/s (span {stamps3[-1] - stamps3[0]:.2f}s for 59 gaps)",
      abs((stamps3[-1] - stamps3[0]) - 59 * MIN) < 1e-6)

# ------------------------------------------------------------ limiter: penalty
clk4 = FakeClock()
lim4 = AngelOneLimiter(RPS, clock=clk4.now, sleep=clk4.sleep)
lim4.wait()
p1 = lim4.penalize()
t0 = clk4.now()
lim4.wait()
check(f"penalty: first 429 pauses all callers {p1:g}s (waited {clk4.now() - t0:.2f}s)",
      p1 == 5.0 and clk4.now() - t0 >= 5.0 - 1e-9)
ps = [lim4.penalize() for _ in range(5)]
check(f"penalty: doubles on consecutive 429s, capped at 30s ({ps})", ps == [10.0, 20.0, 30.0, 30.0, 30.0])
lim4.note_success()
check("penalty: reset on next success", lim4.penalize() == 5.0)

# penalty seen by a thread that is already sleeping inside wait(): re-checked after wake
clk5 = FakeClock()
lim5 = AngelOneLimiter(RPS, clock=clk5.now, sleep=clk5.sleep)
lim5.wait()
calls = {"n": 0}
orig_sleep = clk5.sleep


def sleep_then_penalize(secs):
    orig_sleep(secs)
    calls["n"] += 1
    if calls["n"] == 1:
        lim5.penalize()


lim5._sleep = sleep_then_penalize
t0 = clk5.now()
lim5.wait()
check("penalty arriving while a caller sleeps is honoured on wake",
      clk5.now() - t0 >= 5.0 - 1e-9 and calls["n"] >= 2)

# ------------------------------------------------------------ no unconditional sleeps on the Angel path
src_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "services", "batch_processor.py")
src = open(src_path, encoding="utf-8").read()
tree = ast.parse(src)
check("ANGEL_ONE_DELAY is gone from batch_processor.py", "ANGEL_ONE_DELAY" not in src)


def sleep_calls_in(func_name, cls_name=None):
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call):
                    f = sub.func
                    if (isinstance(f, ast.Attribute) and f.attr == "sleep") or (isinstance(f, ast.Name) and f.id == "sleep"):
                        out.append(sub.lineno)
    return out


for fn in ("process_stock", "_process_stock_impl", "fetch_angel_candles", "_angel_login",
           "_angel_candle_request", "run", "_indianapi_call"):
    check(f"no sleep() call inside {fn}", sleep_calls_in(fn) == [])
# the only sleeps in the module are the limiters' injectable `self._sleep(...)`
module_sleeps = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and n.func.attr == "sleep"]
check(f"module has no time.sleep(...) calls at all (found at lines {module_sleeps})", module_sleeps == [])
const_sleeps = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Constant) and n.value in (2.0, 3.0)
                and isinstance(n.value, float)]
# 3.0 only legitimately appears as the ANGEL_ONE_MAX_RPS default
check(f"no stray 2.0/3.0 literals other than the RPS default (lines {const_sleeps})",
      all("ANGEL_ONE_MAX_RPS_DEFAULT" in src.splitlines()[ln - 1] or "ANGEL_ONE_PENALTY" in src.splitlines()[ln - 1]
          for ln in const_sleeps))

# ------------------------------------------------------------ fake Angel client + retry behaviour
class FakeAngel:
    def __init__(self, script):
        self.script = list(script)
        self.jwt_token = "tok"
        self.requests = 0
        self.logins = 0

    def get_historical_candles(self, **kw):
        self.requests += 1
        return self.script.pop(0)

    def login(self):
        self.logins += 1


RATE_LIMIT = {"status": False, "message": "HTTP 429", "data": None}
OK = {"status": True, "data": [["2026-11-27T00:00:00+05:30", 1, 2, 0.5, 1.5, 100]]}

retry_obj = BatchProcessor.fetch_angel_candles.retry
orig_retry_sleep = retry_obj.sleep
tenacity_sleeps = []
retry_obj.sleep = lambda s: tenacity_sleeps.append(s)  # tenacity's own backoff: don't really sleep
try:
    # 429, 429, then success: retried, limiter penalized twice then reset
    bp = BatchProcessor(db=None)
    ck = FakeClock()
    bp._angel_limiter = AngelOneLimiter(RPS, clock=ck.now, sleep=ck.sleep)
    bp.angel_client = FakeAngel([RATE_LIMIT, RATE_LIMIT, OK])
    t0 = ck.now()
    data = bp.fetch_angel_candles("1", "ONE_DAY", "a", "b")
    check("retry: 429,429,success -> data returned after 3 attempts", data == OK["data"] and bp.angel_client.requests == 3)
    check(f"retry: tenacity backoff still used ({len(tenacity_sleeps)} backoffs)", len(tenacity_sleeps) == 2)
    check(f"retry: limiter paused callers 5s then 10s (virtual time advanced {ck.now() - t0:.2f}s >= 15s)",
          ck.now() - t0 >= 15.0 - 1e-9)
    check("retry: penalty reset after the success", bp._angel_limiter.penalize() == 5.0)

    # persistent 429: 5 attempts then RateLimitException (-> RATE_LIMITED in process_stock)
    bp2 = BatchProcessor(db=None)
    ck2 = FakeClock()
    bp2._angel_limiter = AngelOneLimiter(RPS, clock=ck2.now, sleep=ck2.sleep)
    bp2.angel_client = FakeAngel([RATE_LIMIT] * 10)
    raised = None
    try:
        bp2.fetch_angel_candles("1", "ONE_DAY", "a", "b")
    except Exception as e:  # tenacity wraps in RetryError
        raised = e
    inner = None
    if raised is not None and hasattr(raised, "last_attempt"):
        inner = raised.last_attempt.exception()
    check("retry: persistent 429 -> 5 attempts then RateLimitException surfaced",
          bp2.angel_client.requests == 5 and isinstance(inner, RateLimitException))

    # non-rate-limit error: returned as None, not retried, no penalty
    bp3 = BatchProcessor(db=None)
    ck3 = FakeClock()
    bp3._angel_limiter = AngelOneLimiter(RPS, clock=ck3.now, sleep=ck3.sleep)
    bp3.angel_client = FakeAngel([{"status": False, "message": "boom", "data": None}])
    r = bp3.fetch_angel_candles("1", "ONE_DAY", "a", "b")
    check("non-429 error -> None, single attempt, no penalty",
          r is None and bp3.angel_client.requests == 1 and bp3._angel_limiter._penalty == 0.0)

    # expired token: re-login (through the limiter) then one more request
    bp4 = BatchProcessor(db=None)
    ck4 = FakeClock()
    bp4._angel_limiter = AngelOneLimiter(RPS, clock=ck4.now, sleep=ck4.sleep)
    bp4.angel_client = FakeAngel([{"status": False, "errorCode": "AG8001", "message": "Invalid Token"}, OK])
    t0 = ck4.now()
    r = bp4.fetch_angel_candles("1", "ONE_DAY", "a", "b")
    check("AG8001: re-login + retry once, all three HTTP calls paced",
          r == OK["data"] and bp4.angel_client.logins == 1 and bp4.angel_client.requests == 2
          and ck4.now() - t0 >= 2 * MIN - 1e-9)

    # login is gated by the limiter too
    bp5 = BatchProcessor(db=None)
    ck5 = FakeClock()
    bp5._angel_limiter = AngelOneLimiter(RPS, clock=ck5.now, sleep=ck5.sleep)
    bp5.angel_client = FakeAngel([])
    bp5._angel_login()
    bp5._angel_login()
    check("login/TOTP goes through the limiter (2 logins >= 1/3 s apart)",
          bp5.angel_client.logins == 2 and ck5.now() - 1000.0 >= MIN - 1e-9)
finally:
    retry_obj.sleep = orig_retry_sleep

# ------------------------------------------------------------ IndianAPI limiter unchanged
ckI = FakeClock()
li = IndianAPILimiter(1.0, clock=ckI.now, sleep=ckI.sleep)
li.wait()
w = li.wait()
check("IndianAPILimiter still enforces 1.0 s and now reports the wait", abs(w - 1.0) < 1e-9)

# ------------------------------------------------------------ stage timer
ct = FakeClock()
tm = StockTimer(clock=ct.now)
import services.batch_processor as _bp
_bp._timing_ctx.timer = tm
tm.enter("angel_fetch")
ct.advance(1.0)
record_limiter_wait(0.4)  # 0.4 of the 1.0 s was spent blocked in a limiter
tm.enter("candle_load")
ct.advance(0.5)
tm.enter("compute")
ct.advance(2.0)
tm.enter("db_write")
ct.advance(0.25)
tm.enter("external")
ct.advance(3.0)
record_limiter_wait(1.0)
tm.candles_loaded = 2700
tm.hist_rows_saved = 4
tm.finish()
_bp._timing_ctx.timer = None
record_limiter_wait(9.9)  # outside a timed stock: no-op, must not raise
st = tm.stages
check("timer: limiter wait excluded from its stage, reported separately",
      abs(st["angel_fetch"] - 0.6) < 1e-9 and abs(st["limiter_wait"] - 1.4) < 1e-9 and abs(st["external"] - 2.0) < 1e-9)
check("timer: other stages measured", abs(st["candle_load"] - 0.5) < 1e-9 and abs(st["compute"] - 2.0) < 1e-9
      and abs(st["db_write"] - 0.25) < 1e-9)
check("timer: stages + limiter_wait sum to total", abs(sum(st.values()) - tm.total) < 1e-9 and abs(tm.total - 6.75) < 1e-9)

line = format_stock_timing("INFY", "SUCCESS", tm)
print("   ", line)
expected = ("STOCK_TIMING symbol=INFY status=SUCCESS total=6.75s angel_fetch=0.60s limiter_wait=1.40s "
            "candle_load=0.50s compute=2.00s db_write=0.25s external=2.00s candles_loaded=2700 hist_rows_saved=4 tail=off")
check("STOCK_TIMING line matches the spec's key=value format exactly", line == expected)
kv = dict(p.split("=", 1) for p in line.split()[1:])
check("STOCK_TIMING parses as key=value with all 6 stage fields + counts",
      all(s in kv for s in TIMING_STAGES) and "candles_loaded" in kv and "hist_rows_saved" in kv)

# ------------------------------------------------------------ summary line
timers = []
for i in range(1, 11):
    t = StockTimer(clock=ct.now)
    for s in TIMING_STAGES:
        t.stages[s] = float(i)
    timers.append(t)
summary = format_batch_summary("daily_batch", 123.456, 10, 3, 1, 2, True, 1, "off", timers, commit="abc123")
print("   ", summary[:300] + " ...")
skv = dict(p.split("=", 1) for p in summary.split()[1:])
check("BATCH_SUMMARY header fields present (job wall stocks_processed skipped failed rate_limited "
      "time_budget_stopped workers tail_mode)",
      summary.startswith("BATCH_SUMMARY ") and skv["job"] == "daily_batch" and skv["wall"] == "123.5s"
      and skv["stocks_processed"] == "10" and skv["skipped"] == "3" and skv["failed"] == "1"
      and skv["rate_limited"] == "2" and skv["time_budget_stopped"] == "true"
      and skv["workers"] == "1" and skv["tail_mode"] == "off")
check("BATCH_SUMMARY per-stage sum/p50/p95/max correct (stage values 1..10: sum 55, p50 5, p95 10, max 10)",
      all(skv[f"{s}_sum"] == "55.0s" and skv[f"{s}_p50"] == "5.00s" and skv[f"{s}_p95"] == "10.00s"
          and skv[f"{s}_max"] == "10.00s" for s in TIMING_STAGES))
check("BATCH_SUMMARY includes the commit SHA", skv["commit"] == "abc123")
empty = format_batch_summary("daily_batch", 0.0, 0, 0, 0, 0, False, 1, "off", [])
check("BATCH_SUMMARY with zero stocks (early stop) still renders", empty.startswith("BATCH_SUMMARY ")
      and "time_budget_stopped=false" in empty and "compute_p95=0.00s" in empty)

# ------------------------------------------------------------ process_stock wrapper: timing emitted even on a raise
bp6 = BatchProcessor(db=None)


class M:
    stock_symbol = "BOOM"


def boom(self, mapping, action, timer):
    timer.enter("compute")
    raise RuntimeError("synthetic")


orig_impl = BatchProcessor._process_stock_impl
BatchProcessor._process_stock_impl = boom
records = []
import logging


class H(logging.Handler):
    def emit(self, rec):
        records.append(rec.getMessage())


h = H()
bpm.logger.addHandler(h)
bpm.logger.setLevel(logging.INFO)
try:
    try:
        bp6.process_stock(M())
        raised_ok = False
    except RuntimeError:
        raised_ok = True
finally:
    BatchProcessor._process_stock_impl = orig_impl
    bpm.logger.removeHandler(h)
check("process_stock re-raises, logs STOCK_TIMING status=FAILED, records timer + status",
      raised_ok and any(r.startswith("STOCK_TIMING symbol=BOOM status=FAILED") for r in records)
      and bp6.stock_statuses == ["FAILED"] and len(bp6.stock_timers) == 1
      and bpm._timing_ctx.timer is None)

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print(f"  - {f}")
    raise SystemExit(1)
print("ALL CHECKS PASSED")
