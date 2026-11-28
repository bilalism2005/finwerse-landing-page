"""Developer probe for Stage C of the batch-performance work: bounded
concurrency (spec/capabilities/batch-performance.md rules 15-24).

Run directly: `python verify_batch_concurrency.py` from apps/api.

Fakes only -- no live DB / Angel One / IndianAPI / Groq. BatchProcessor.run()
is driven end to end over a fake main-thread session, a fake per-worker session
factory and a fake `_process_stock_impl`; the shared-state pieces
(_indianapi_call, circuit breakers, Angel login, limiters) are exercised
directly from many real threads. process_stock() itself (real DB work) is NOT
run here -- there is no end-to-end DB test in this probe.
"""
import logging
import os
import threading
import time
from datetime import timedelta
from types import SimpleNamespace

import httpx

import models
import services.batch_processor as bpmod
from services.batch_processor import (
    AngelOneLimiter, BatchProcessor, CIRCUIT_BREAKER_THRESHOLD, IndianAPILimiter, Plan,
    batch_workers,
)

failures = []


def check(label, condition):
    print(f"[{'PASS' if condition else 'FAIL'}] {label}")
    if not condition:
        failures.append(label)


# ------------------------------------------------------------------ log capture
class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.messages = []
        self._lock = threading.Lock()

    def emit(self, record):
        with self._lock:
            self.messages.append(record.getMessage())

    def grep(self, needle):
        return [m for m in self.messages if needle in m]


cap = Capture()
lg = logging.getLogger("services.batch_processor")
lg.setLevel(logging.INFO)
lg.addHandler(cap)
lg.propagate = False  # keep probe output readable


# ------------------------------------------------------------------ fakes
class FakeMainDB:
    """The main thread's session: only the upfront planning queries may touch it."""

    def __init__(self, mappings, computed_at=None):
        self.mappings = mappings
        self.computed_at = computed_at or {}
        self.threads = set()
        self.rollbacks = 0
        self.closed = False
        self.queried = []

    def query(self, *entities):
        self.threads.add(threading.current_thread().name)
        self.queried.append(entities[0])
        owner = self

        class Q:
            def all(self_inner):
                if entities[0] is models.SymbolMapping:
                    return list(owner.mappings)
                return list(owner.computed_at.items())
        return Q()

    def commit(self):
        pass

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self):
        self.created_in = threading.get_ident()
        self.used_by = set()
        self.rollbacks = 0
        self.closed = False

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


class SessionFactory:
    def __init__(self):
        self.sessions = []
        self._lock = threading.Lock()

    def __call__(self):
        s = FakeSession()
        with self._lock:
            self.sessions.append(s)
        return s


def make_mappings(n):
    return [SimpleNamespace(stock_symbol=f"S{i:03d}", angel_token=str(i), news_tier=3, last_news_check=None)
            for i in range(n)]


class Harness:
    """BatchProcessor with a fake main DB, fake sessions and a fake impl."""

    def __init__(self, n=40, workers=4, work=0.0, raise_on=(), statuses=None, computed_at=None):
        os.environ["BATCH_WORKERS"] = str(workers)
        self.mappings = make_mappings(n)
        self.main = FakeMainDB(self.mappings, computed_at)
        self.factory = SessionFactory()
        self.bp = BatchProcessor(self.main, session_factory=self.factory)
        self.bp.build_run_plan = lambda ms: Plan()
        self.work = work
        self.raise_on = set(raise_on)
        self.statuses = statuses or {}
        self.started = []       # (symbol, monotonic) in start order
        self.finished = []
        self.ran_on = {}        # symbol -> (thread ident, session)
        self.cur = 0
        self.max_cur = 0
        self.gate = None        # optional Event the impl blocks on
        self.lock = threading.Lock()
        self.bp._process_stock_impl = self._impl

    def _impl(self, mapping, action, timer):
        sym = mapping.stock_symbol
        sess = self.bp.db
        with self.lock:
            self.started.append((sym, time.monotonic()))
            self.ran_on[sym] = (threading.get_ident(), sess)
            self.cur += 1
            self.max_cur = max(self.max_cur, self.cur)
        sess.used_by.add(threading.get_ident()) if isinstance(sess, FakeSession) else None
        try:
            if self.gate is not None:
                self.gate.wait(10)
            if self.work:
                time.sleep(self.work)
            if sym in self.raise_on:
                raise RuntimeError(f"forced failure for {sym}")
            return self.statuses.get(sym, "SUCCESS")
        finally:
            with self.lock:
                self.cur -= 1
                self.finished.append(sym)

    def run(self):
        before = len(cap.messages)
        self.bp.run()
        self.log = cap.messages[before:]
        self.summary = next((m for m in self.log if m.startswith("BATCH_SUMMARY")), "")
        return self

    def field(self, key):
        for tok in self.summary.split():
            if tok.startswith(key + "="):
                return tok.split("=", 1)[1]
        return None


class FakeClock:
    """Thread-safe fake clock; limiter sleeps are serialized by its queue lock."""

    def __init__(self, t0=1000.0):
        self.t = t0
        self._lock = threading.Lock()

    def now(self):
        with self._lock:
            return self.t

    def sleep(self, d):
        with self._lock:
            self.t += d


# ------------------------------------------------------------------ 0. env knob
for raw, exp in ((None, 4), ("1", 1), ("7", 7), ("8", 7), ("99", 7), ("abc", 4), ("0", 4), ("-2", 4), ("", 4)):
    if raw is None:
        os.environ.pop("BATCH_WORKERS", None)
    else:
        os.environ["BATCH_WORKERS"] = raw
    check(f"BATCH_WORKERS={raw!r} -> {exp}", batch_workers() == exp)

# ------------------------------------------------------------------ 1. workers=1 == sequential
names = [m.stock_symbol for m in make_mappings(25)]
h1 = Harness(n=25, workers=1, raise_on={"S007"}, statuses={"S003": "RATE_LIMITED", "S011": "FAILED"}).run()
check("workers=1: stocks start in exactly the input order", [s for s, _ in h1.started] == names)
check("workers=1: never more than one stock at a time", h1.max_cur == 1)
check("workers=1: all stocks ran on a single worker thread",
      len({t for t, _ in h1.ran_on.values()}) == 1 and threading.get_ident() not in {t for t, _ in h1.ran_on.values()})
check("workers=1 summary reports workers=1", h1.field("workers") == "1")

h4 = Harness(n=25, workers=4, work=0.01, raise_on={"S007"}, statuses={"S003": "RATE_LIMITED", "S011": "FAILED"}).run()
sig = lambda h: (h.field("stocks_processed"), h.field("failed"), h.field("rate_limited"), h.field("skipped"),
                 dict(zip([s for s, _ in sorted(h.started)], [None] * 25)).keys())
check("workers=1 and workers=4 give identical results/counts (processed, failed, rate_limited, skipped, stock set)",
      sig(h1) == sig(h4))
by_sym = lambda h: {t.total is not None for t in h.bp.stock_timers}
check("both runs recorded one timer + one status per stock",
      len(h1.bp.stock_timers) == len(h1.bp.stock_statuses) == 25 == len(h4.bp.stock_timers) == len(h4.bp.stock_statuses))
check("same multiset of statuses for workers=1 and workers=4",
      sorted(h1.bp.stock_statuses) == sorted(h4.bp.stock_statuses))

# ------------------------------------------------------------------ 2. N workers, each stock exactly once
h = Harness(n=60, workers=4, work=0.02).run()
syms = [s for s, _ in h.started]
check("workers=4: every stock processed exactly once", sorted(syms) == sorted(m.stock_symbol for m in h.mappings)
      and len(set(syms)) == 60)
check(f"workers=4: real concurrency observed and bounded (max in flight {h.max_cur}, 2..4)", 2 <= h.max_cur <= 4)
check("workers=4: summary workers=4, processed=60", h.field("workers") == "4" and h.field("stocks_processed") == "60")
check("workers=4: stocks were fed in input order (start order is a prefix-ordered feed)",
      syms[:4] == [m.stock_symbol for m in h.mappings][:4])

# ------------------------------------------------------------------ 3. sessions
h = Harness(n=30, workers=4, work=0.005).run()
sessions = [s for _, s in h.ran_on.values()]
check("every stock got its own FakeSession (30 distinct, none is the main session)",
      len({id(s) for s in sessions}) == 30 and all(isinstance(s, FakeSession) for s in sessions))
check("each session was created and used by one and the same thread, never shared across threads",
      all(s.used_by == {s.created_in} for s in sessions))
check("all worker sessions closed", all(s.closed for s in h.factory.sessions) and len(h.factory.sessions) == 30)
check("main session only queried from the main thread, only planning queries, never closed/rolled back by workers",
      h.main.threads == {threading.current_thread().name}
      and set(h.main.queried) <= {models.SymbolMapping, models.StockScore.stock_symbol}
      and h.main.rollbacks == 0 and not h.main.closed)

# ------------------------------------------------------------------ 4. failure isolation
h = Harness(n=30, workers=4, work=0.005, raise_on={"S005", "S006", "S020"}).run()
check("raising stocks do not stop the others: 27 processed, all 30 attempted",
      h.field("stocks_processed") == "27" and len(h.started) == 30)
failed_sessions = [h.ran_on[s][1] for s in ("S005", "S006", "S020")]
ok_sessions = [h.ran_on[s][1] for s in h.ran_on if s not in ("S005", "S006", "S020")]
check("only the failing workers' sessions were rolled back; all closed",
      all(s.rollbacks == 1 for s in failed_sessions) and all(s.rollbacks == 0 for s in ok_sessions)
      and all(s.closed for s in h.factory.sessions))
check("summary failed=3 (process_stock records FAILED for a raise), workers=4",
      h.field("failed") == "3" and h.field("workers") == "4")
check("failing symbols are logged by name", all(any(s in m for m in h.log if "Critical error" in m) for s in ("S005", "S006", "S020")))

# a session factory that itself blows up fails only that stock
class FlakyFactory(SessionFactory):
    def __call__(self):
        s = super().__call__()
        if len(self.sessions) == 3:
            raise RuntimeError("pool exhausted")
        return s


hf = Harness(n=10, workers=2)
hf.factory = FlakyFactory()
hf.bp._session_factory = hf.factory
hf.run()
check("a session-creation error fails only that stock (9/10 processed)", hf.field("stocks_processed") == "9" and len(hf.started) == 9)

# ------------------------------------------------------------------ 5. lazy / bounded feeding
hl = Harness(n=40, workers=4)
hl.gate = threading.Event()
t = threading.Thread(target=hl.run)
t.start()
deadline = time.monotonic() + 5
while len(hl.started) < 4 and time.monotonic() < deadline:
    time.sleep(0.01)
time.sleep(0.3)
check("pool feeds lazily: with 4 blocked workers exactly 4 stocks have started, 36 not submitted", len(hl.started) == 4)
hl.gate.set()
t.join(15)
check("...and after release all 40 complete", (not t.is_alive()) and len(hl.finished) == 40)

# ------------------------------------------------------------------ 6. time budget drains cleanly
orig_budget = bpmod.RUN_TIME_BUDGET
bpmod.RUN_TIME_BUDGET = timedelta(seconds=0.4)
try:
    t0 = time.monotonic()
    hb = Harness(n=200, workers=4, work=0.1)
    hb.run()
    elapsed = time.monotonic() - t0
finally:
    bpmod.RUN_TIME_BUDGET = orig_budget
check("time budget: run stopped early (not all 200 started), time_budget_stopped=true in summary",
      len(hb.started) < 200 and hb.field("time_budget_stopped") == "true")
check("time budget: every started stock finished (in-flight drained)",
      sorted(hb.finished) == sorted(s for s, _ in hb.started) and hb.field("stocks_processed") == str(len(hb.finished)))
check("time budget: no stock started after the deadline",
      all(ts - t0 <= 0.4 + 0.15 for _, ts in hb.started))
check("time budget: early-exit warning logged once", len(hb.log and [m for m in hb.log if "Time budget" in m]) == 1)
check("time budget: all sessions closed, no worker threads left alive",
      all(s.closed for s in hb.factory.sessions)
      and not [th for th in threading.enumerate() if th.name.startswith("batch-worker")])
check(f"time budget: run returned promptly after drain ({elapsed:.2f}s)", elapsed < 3.0)

# ------------------------------------------------------------------ 7. summary counts (skipped, failed, rate_limited)
recent = bpmod.datetime.now(bpmod.timezone.utc)
hs = Harness(n=20, workers=3, raise_on={"S002"}, statuses={"S004": "RATE_LIMITED", "S005": "RATE_LIMITED", "S006": "FAILED"},
             computed_at={"S000": recent, "S001": recent}).run()
check("summary: skipped=2 (already computed), processed=17, failed=2 (1 raise + 1 FAILED), rate_limited=2, workers=3",
      hs.field("skipped") == "2" and hs.field("stocks_processed") == "17" and hs.field("failed") == "2"
      and hs.field("rate_limited") == "2" and hs.field("workers") == "3")
check("skipped stocks were never handed to a worker", "S000" not in hs.ran_on and "S001" not in hs.ran_on)

# ------------------------------------------------------------------ 8. circuit breaker under concurrent failures
class Client500:
    def __init__(self, exc_factory, delay=0.005):
        self.calls = 0
        self._lock = threading.Lock()
        self.exc_factory = exc_factory
        self.delay = delay

    def get_stock_details(self, symbol):
        with self._lock:
            self.calls += 1
        time.sleep(self.delay)
        raise self.exc_factory()


def http500():
    req = httpx.Request("GET", "http://probe")
    return httpx.HTTPStatusError("probe", request=req, response=httpx.Response(500, request=req))


def make_bp(client):
    bp = BatchProcessor(db=None)
    bp.indianapi_client = client
    bp._indianapi_limiter = IndianAPILimiter(0.0, clock=time.monotonic, sleep=lambda s: None)
    bp._usage_period = bp._current_period()
    bp._usage_calls = 0
    bp._persist_lock = threading.Lock()
    bp._db_count = 0

    def persist(period, bp=bp):
        with bp._persist_lock:
            cur = bp._db_count + 1
            time.sleep(0.001)
            bp._db_count = cur
        return cur
    bp._persist_usage_increment = persist
    return bp


def hammer(fn, threads=8, start_barrier=True):
    barrier = threading.Barrier(threads)
    out = [None] * threads

    def run(i):
        if start_barrier:
            barrier.wait()
        out[i] = fn(i)
    ts = [threading.Thread(target=run, args=(i,)) for i in range(threads)]
    [x.start() for x in ts]
    [x.join(30) for x in ts]
    return out


client = Client500(http500)
bp = make_bp(client)
before = len(cap.messages)
res = hammer(lambda i: [bp._indianapi_call(f"T{i}", "get_stock_details")[1] for _ in range(10)])
opened_logs = [m for m in cap.messages[before:] if "disabling fundamentals+news" in m]
check("IndianAPI breaker opened under 8 concurrent failing workers", bp._indianapi_circuit_open is True)
check("IndianAPI breaker open message logged exactly once", len(opened_logs) == 1)
check(f"requests issued bounded by threshold + in-flight ({client.calls} between {CIRCUIT_BREAKER_THRESHOLD} and {CIRCUIT_BREAKER_THRESHOLD + 7})",
      CIRCUIT_BREAKER_THRESHOLD <= client.calls <= CIRCUIT_BREAKER_THRESHOLD + 7)
check("failure counter equals issued requests (no lost concurrent updates)",
      bp._indianapi_consecutive_failures == client.calls)
calls_at_open = client.calls
_, st = bp._indianapi_call("AFTER", "get_stock_details")
check("after open, further calls issue no request and return FAILED", client.calls == calls_at_open and st == "FAILED")
check("every issued request was counted durably exactly once", bp._db_count == client.calls and bp._usage_inflight == 0)

# concurrent 429 -> opened_by_429, skipped stocks RATE_LIMITED
def http429():
    req = httpx.Request("GET", "http://probe")
    return httpx.HTTPStatusError("probe", request=req, response=httpx.Response(429, request=req))


bp = make_bp(Client500(http429))
hammer(lambda i: [bp._indianapi_call(f"T{i}", "get_stock_details")[1] for _ in range(5)])
_, st = bp._indianapi_call("AFTER", "get_stock_details")
check("breaker opened by concurrent 429s -> later stocks get RATE_LIMITED", bp._indianapi_circuit_open and st == "RATE_LIMITED")

# a success resets the consecutive count even under concurrency
class FlipClient(Client500):
    def get_stock_details(self, symbol):
        if symbol.startswith("OK"):
            return {"ok": 1}
        return super().get_stock_details(symbol)


bp = make_bp(FlipClient(http500))
for i in range(CIRCUIT_BREAKER_THRESHOLD - 1):
    bp._indianapi_call("BAD", "get_stock_details")
bp._indianapi_call("OK1", "get_stock_details")
check("success resets consecutive failures; breaker stays closed", bp._indianapi_consecutive_failures == 0 and not bp._indianapi_circuit_open)

# Groq breaker
bp = BatchProcessor(db=None)
before = len(cap.messages)
hammer(lambda i: [bp._note_groq_sentiment_failure(f"G{i}") for _ in range(10)])
check("Groq breaker opens under concurrent failures", bp._groq_sentiment_circuit_open is True)
check("Groq breaker message exactly once", len([m for m in cap.messages[before:] if "Groq sentiment scoring failed" in m]) == 1)
check("Groq failure counter has no lost updates (80)", bp._groq_sentiment_consecutive_failures == 80)

# ------------------------------------------------------------------ 9. quota counter never exceeds the cap
class OKClient:
    def __init__(self):
        self.calls = 0
        self._lock = threading.Lock()

    def get_stock_details(self, symbol):
        with self._lock:
            self.calls += 1
        time.sleep(0.0005)
        return {"ok": True}


orig_cap = bpmod.INDIANAPI_MONTHLY_CAP
bpmod.INDIANAPI_MONTHLY_CAP = 50
try:
    okc = OKClient()
    bp = make_bp(okc)
    bp._usage_calls = 10  # as if loaded from api_usage at run start
    bp._db_count = 10
    results = hammer(lambda i: [bp._indianapi_call(f"Q{i}", "get_stock_details")[1] for _ in range(25)], threads=8)
finally:
    bpmod.INDIANAPI_MONTHLY_CAP = orig_cap
flat = [x for r in results for x in r]
check(f"cap=50, start=10, 200 attempts from 8 threads: exactly 40 requests issued ({okc.calls})", okc.calls == 40)
check("api_usage persisted count == requests issued, and == cap (never exceeded)", bp._db_count == 50 and bp._usage_calls == 50)
check("the other 160 attempts were blocked RATE_LIMITED, none lost", flat.count("RATE_LIMITED") == 160 and flat.count(None) == 40)
check("no reservation leaked", bp._usage_inflight == 0)
check("cap warned flag set", bp._cap_warned is True)

# ------------------------------------------------------------------ 10. limiter spacing across all workers
def grant_times(make_limiter, n_threads=8, per_thread=6):
    """Fake clock; the grant instant of a call is the last clock read inside
    wait() (taken under the queue lock), captured per thread."""
    ck = FakeClock()
    tl = threading.local()

    def clock():
        v = ck.now()
        tl.last = v
        return v
    lim = make_limiter(clock, ck.sleep)
    grants = []
    glock = threading.Lock()

    def worker(i):
        for _ in range(per_thread):
            lim.wait()
            with glock:
                grants.append(tl.last)
    hammer(worker, threads=n_threads)
    return sorted(grants), lim, ck


g, lim, ck = grant_times(lambda c, s: AngelOneLimiter(3.0, clock=c, sleep=s))
gaps = [b - a for a, b in zip(g, g[1:])]
check(f"Angel limiter 3 req/s: 48 requests from 8 threads all >= 1/3 s apart (min gap {min(gaps):.4f}s)",
      len(g) == 48 and min(gaps) >= 1 / 3 - 1e-9)
check("...and the whole batch took >= 47/3 s of (fake) time", g[-1] - g[0] >= 47 / 3 - 1e-6)

g, lim, ck = grant_times(lambda c, s: IndianAPILimiter(1.0, clock=c, sleep=s))
gaps = [b - a for a, b in zip(g, g[1:])]
check(f"IndianAPI limiter 1 req/s: 48 requests from 8 threads all >= 1.0 s apart (min gap {min(gaps):.4f}s)",
      len(g) == 48 and min(gaps) >= 1.0 - 1e-9)

# penalty is process-wide: a penalize() delays every thread
ck = FakeClock()
lim = AngelOneLimiter(3.0, clock=ck.now, sleep=ck.sleep)
lim.wait()
lim.penalize()
t_before = ck.now()
hammer(lambda i: lim.wait(), threads=4)
check("a 429 penalty pauses all workers (>= 5 s before any caller is released)", ck.now() - t_before >= 5.0 - 1e-9)

# ------------------------------------------------------------------ 11. Angel login/re-login serialized
class FakeAngel:
    def __init__(self, token="old"):
        self.jwt_token = token
        self.logins = 0
        self.active = 0
        self.max_active = 0
        self.requests = 0
        self._lock = threading.Lock()

    def login(self):
        with self._lock:
            self.logins += 1
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(0.1)  # a slow login: concurrent callers would pile up here
        with self._lock:
            self.jwt_token = f"new{self.logins}"
            self.active -= 1

    def get_historical_candles(self, **kw):
        with self._lock:
            self.requests += 1
            tok = self.jwt_token
        time.sleep(0.01)
        if tok == "old":
            return {"status": False, "errorCode": "AG8001", "message": "Invalid Token"}
        return {"status": True, "data": [["2026-01-01T00:00:00+05:30", 1, 2, 0.5, 1.5, 100]]}


bp = BatchProcessor(db=None)
bp._angel_limiter = AngelOneLimiter(1000.0)
bp.angel_client = FakeAngel("old")
out = hammer(lambda i: bp.fetch_angel_candles("1", "ONE_DAY", "a", "b"), threads=8)
check("8 workers hit an expired token at once: exactly ONE re-login", bp.angel_client.logins == 1)
check("logins never overlapped (serialized)", bp.angel_client.max_active == 1)
check("all 8 workers got data after reusing the refreshed token", all(r == [["2026-01-01T00:00:00+05:30", 1, 2, 0.5, 1.5, 100]] for r in out))

bp = BatchProcessor(db=None)
bp._angel_limiter = AngelOneLimiter(1000.0)
bp.angel_client = FakeAngel(None)
hammer(lambda i: bp._angel_login(stale_token=None), threads=8)
check("8 workers start with no token: exactly one initial login", bp.angel_client.logins == 1 and bp.angel_client.jwt_token == "new1")

bp = BatchProcessor(db=None)
bp._angel_limiter = AngelOneLimiter(1000.0)
bp.angel_client = FakeAngel("old")
bp._angel_login()
bp._angel_login()
check("explicit no-arg _angel_login() still forces a login each time (Stage A behaviour)", bp.angel_client.logins == 2)

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print("  -", f)
    raise SystemExit(1)
print("ALL CHECKS PASSED")
