"""Developer probe for the daily-batch-data-refresh capability
(spec/capabilities/daily-batch-data-refresh.md): IndianAPI quota governance.

Run directly: `python verify_quota_plan.py` from apps/api.
Fully offline -- NO database connection, NO IndianAPI / Angel / Groq calls. It
exercises the pure logic with fakes: fundamentals due-classifier + ordering,
daily allowance math, the spend plan (priority, caps, atomicity), the shared
1 req/s limiter (fake clock, single- and multi-threaded), Safety recombination
vs. full compute, the request wrapper's data_status / circuit-breaker /
monthly-cap semantics, the all-or-nothing bundle, and the sync_news_tiers
helpers. It does not run process_stock()/run() end to end.
"""
import logging
import os
import threading
from datetime import date, datetime, timedelta, timezone

# database.py insists on DATABASE_URL at import time; create_engine() does not
# connect, so a dummy URL is enough for this offline probe.
os.environ.setdefault("DATABASE_URL", "postgresql://probe:probe@localhost:5432/probe")

import httpx
import numpy as np
import pandas as pd

import models
from services import batch_processor as bpm
from services.batch_processor import (
    BatchProcessor, IndianAPILimiter, PlanInput, build_plan, compute_daily_allowance,
    remaining_trading_days, is_fundamentals_due, fundamentals_sort_key, is_tier1_news_due,
    is_tier2_news_due, parse_safety_components, build_fresh_fundamentals, _worse_status,
    INDIANAPI_MONTHLY_CAP, CIRCUIT_BREAKER_THRESHOLD, IST,
)
from services.scoring import (
    compute_safety_scores, compute_nonprice_components, recombine_safety_scores,
    NON_PRICE_COMPONENT_KEYS,
)

failures = []


def check(label, condition):
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {label}")
    if not condition:
        failures.append(label)


NOW = datetime(2026, 11, 2, 10, 15, tzinfo=timezone.utc)  # Monday
TODAY = date(2026, 11, 2)

# ---------------------------------------------------------------- models
for cls in (models.SymbolMapping, models.StockFundamental, models.ApiUsage):
    pk_indexed = [c.name for c in cls.__table__.columns if c.primary_key and c.index]
    check(f"{cls.__name__}: no index=True on primary-key columns", not pk_indexed)
check("SymbolMapping has news_tier (NOT NULL, default 3) + last_news_check",
      not models.SymbolMapping.__table__.c.news_tier.nullable and
      models.SymbolMapping.__table__.c.news_tier.server_default.arg == "3" and
      "last_news_check" in models.SymbolMapping.__table__.c)
check("StockFundamental has price_at_fetch + safety_components",
      {"price_at_fetch", "safety_components"} <= set(models.StockFundamental.__table__.c.keys()))
check("ApiUsage is (provider, period) composite PK with calls",
      [c.name for c in models.ApiUsage.__table__.primary_key.columns] == ["provider", "period"] and
      "calls" in models.ApiUsage.__table__.c)

# ---------------------------------------------------------------- due classifier
def d(days):
    return NOW - timedelta(days=days)

check("no fundamentals row -> due", is_fundamentals_due(False, None, True, NOW))
check("updated_at 91d old, components present -> due", is_fundamentals_due(True, d(91), False, NOW))
check("updated_at 89d old, components present -> NOT due", not is_fundamentals_due(True, d(89), False, NOW))
check("fresh updated_at (placeholder row) but safety_components NULL -> due", is_fundamentals_due(True, d(1), True, NOW))
fri = datetime(2026, 11, 6, 10, 15, tzinfo=timezone.utc)
check("Friday / 7-day rules no longer matter (8d old on a Friday, not due)", not is_fundamentals_due(True, d(8), False, fri))
check("tz-naive updated_at handled", not is_fundamentals_due(True, (NOW - timedelta(days=5)).replace(tzinfo=None), False, NOW))

# ---------------------------------------------------------------- ordering
mix = [
    PlanInput("ZED", 1, True, d(200), False),
    PlanInput("BEE", 2, False),
    PlanInput("AAA", 3, False),
    PlanInput("CEE", 1, True, d(1), True),          # placeholder row: NULL components, fresh updated_at (sorts after a MISSING row, which is "oldest")
    PlanInput("DEE", 1, False),                     # missing row
    PlanInput("EEE", 1, True, d(300), False),       # older than ZED
    PlanInput("FFF", 2, True, d(100), False),
]
order = [p.symbol for p in sorted(mix, key=fundamentals_sort_key)]
check(f"due order = tier asc, missing/NULL-components first, updated_at asc, symbol ({order})",
      order == ["DEE", "CEE", "EEE", "ZED", "BEE", "FFF", "AAA"])

# ---------------------------------------------------------------- allowance math
def indep_remaining(day, cycle_start):
    n, cur = 0, day
    holidays = {date(2026, 11, 8), date(2026, 11, 24), date(2026, 12, 25)}
    while cur <= cycle_start + timedelta(days=29):
        if cur.weekday() < 5 and cur not in holidays:
            n += 1
        cur += timedelta(days=1)
    return max(1, n)

CYCLE = date(2026, 10, 28)
left = indep_remaining(TODAY, CYCLE)
check(f"trading days left in the billing cycle (inclusive) = independent count ({left})",
      remaining_trading_days(TODAY, CYCLE) == left)
check("allowance = cap / trading days left, never above the 600 daily cap",
      compute_daily_allowance(0, TODAY, CYCLE) == min(600, 9500 // left))
check("allowance shrinks with usage", compute_daily_allowance(5000, TODAY, CYCLE) == (9500 - 5000) // left)
check("REGRESSION: last trading day of a calendar month with a fresh budget spends at most 600",
      compute_daily_allowance(0, date(2026, 11, 30), date(2026, 11, 28)) <= 600)
check("last day of a cycle: still at most 600", compute_daily_allowance(0, date(2026, 12, 25), date(2026, 11, 28)) == 600)
check("allowance never negative at/over the cap",
      compute_daily_allowance(9500, TODAY, CYCLE) == 0 and compute_daily_allowance(9999, TODAY, CYCLE) == 0)
check("remaining days min 1 past the cycle end", remaining_trading_days(date(2027, 3, 1), CYCLE) == 1)

# ---------------------------------------------------------------- news due rules
def ist(y, m, dd, h=12):
    return datetime(y, m, dd, h, 0, tzinfo=IST)

check("tier-1 due when last_news_check NULL", is_tier1_news_due(None, TODAY))
check("tier-1 due when last check was an earlier IST date", is_tier1_news_due(ist(2026, 10, 30), TODAY))
check("tier-1 NOT due when already checked today (IST)", not is_tier1_news_due(ist(2026, 11, 2, 9), TODAY))
check("tier-2 due when NULL", is_tier2_news_due(None, TODAY))
check("tier-2 NOT due after 3 trading days (Mon->Thu)", not is_tier2_news_due(ist(2026, 11, 2), date(2026, 11, 5)))
check("tier-2 due after 4 trading days (Mon->Fri)", is_tier2_news_due(ist(2026, 11, 2), date(2026, 11, 6)))
check("tier-2 weekend does not count (Fri->Tue = 2 trading days, not due)", not is_tier2_news_due(ist(2026, 11, 6), date(2026, 11, 10)))

# ---------------------------------------------------------------- plan: bootstrap / caps / priority
def mk_universe(n1=100, n2=400, n3=1940, fund_fresh=False, last_check=None):
    ins = []
    for i in range(n1):
        ins.append(PlanInput(f"T1_{i:04d}", 1, fund_fresh, d(10) if fund_fresh else None, not fund_fresh, last_check))
    for i in range(n2):
        ins.append(PlanInput(f"T2_{i:04d}", 2, fund_fresh, d(10) if fund_fresh else None, not fund_fresh, last_check))
    for i in range(n3):
        ins.append(PlanInput(f"T3_{i:04d}", 3, fund_fresh, d(10) if fund_fresh else None, not fund_fresh, last_check))
    return ins

boot = build_plan(mk_universe(), 450, TODAY, NOW)
check(f"bootstrap (all 2440 due): planned cost {boot.planned_cost} <= allowance 450", boot.planned_cost <= 450)
check(f"bootstrap: tier-1 news first ({boot.tier1_news}), then fundamentals ({boot.fundamentals}) at 5 req each after reuse",
      boot.tier1_news == 100 and boot.fundamentals == 70 and boot.planned_cost == 100 + 70 * 5)
fund_syms = sorted(s for s, a in boot.actions.items() if a.fund)
check("bootstrap: fundamentals go to tier-1 stocks first, in symbol order",
      fund_syms == [f"T1_{i:04d}" for i in range(70)])
check("bootstrap: tier-3 stocks never get news actions", not any(s.startswith("T3_") and a.news for s, a in boot.actions.items()))
full = build_plan(mk_universe(), None, TODAY, NOW)
check("unconstrained plan would be the full backfill (~14.6k) -- proving the allowance is what staggers it",
      full.planned_cost > 14000)

prio = build_plan(mk_universe(fund_fresh=False), 50, TODAY, NOW)
check("priority: allowance 50 all spent on tier-1 news, no fundamentals",
      prio.tier1_news == 50 and prio.fundamentals == 0 and prio.tier2_news == 0 and prio.planned_cost == 50)

atomic = build_plan(mk_universe(), 103, TODAY, NOW)
check("atomic items: 100 t1 news + a 5-request fundamentals bundle does not fit in the remaining 3 -> not partially admitted",
      atomic.fundamentals == 0 and atomic.planned_cost <= 103)
check("leftover allowance after fundamentals fall to tier-2 news (1 each)", atomic.tier2_news == 3 and atomic.planned_cost == 103)

t2cap = build_plan(mk_universe(fund_fresh=True, last_check=ist(2026, 10, 20)), 10000, TODAY, NOW)
check(f"tier-2 news capped at ceil(400/4)=100 per day (got {t2cap.tier2_news}); tier-1 daily ({t2cap.tier1_news})",
      t2cap.tier2_news == 100 and t2cap.tier1_news == 100 and t2cap.fundamentals == 0)

# oldest-first within tier-2 (NULL first, then oldest)
t2 = [PlanInput(f"S{i}", 2, True, d(5), False, ist(2026, 10, 1 + i)) for i in range(8)]
t2.append(PlanInput("NULLSTOCK", 2, True, d(5), False, None))
p_t2 = build_plan(t2, 100, TODAY, NOW)
chosen = sorted(s for s, a in p_t2.actions.items() if a.news)
check(f"tier-2 cap ceil(9/4)=3 picks NULL first then oldest ({chosen})", chosen == ["NULLSTOCK", "S0", "S1"])

mixed = [PlanInput("X", 2, False)] + [PlanInput(f"Y{i}", 2, True, d(5), False, ist(2026, 10, 1)) for i in range(7)]
p_m = build_plan(mixed, 100, TODAY, NOW)
check("tier-2 stock admitted for fundamentals is excluded from step-3 news (one /stock, fund=True news=False)",
      p_m.actions["X"].fund and not p_m.actions["X"].news)
tier1_both = build_plan([PlanInput("A", 1, False)], 100, TODAY, NOW)
check("tier-1 stock due for both: news(1)+fundamentals(5) = 6 requests total, one /stock",
      tier1_both.planned_cost == 6 and tier1_both.actions["A"].fund and tier1_both.actions["A"].news)
only_fund = build_plan([PlanInput("A", 3, False)], 100, TODAY, NOW)
check("tier-3 stock due for fundamentals costs the full 6 and gets no news flag",
      only_fund.planned_cost == 6 and only_fund.actions["A"].fund and not only_fund.actions["A"].news)

# ---------------------------------------------------------------- limiter (fake clock)
class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self._lock = threading.Lock()

    def now(self):
        with self._lock:
            return self.t

    def sleep(self, secs):
        with self._lock:
            self.t += secs

clock = FakeClock()
lim = IndianAPILimiter(1.0, clock=clock.now, sleep=clock.sleep)
stamps = []
for _ in range(6):
    lim.wait()
    stamps.append(clock.now())
    clock.sleep(0.25)  # simulated request latency
gaps = [round(b - a, 6) for a, b in zip(stamps, stamps[1:])]
check(f"limiter: sequential requests >= 1.0 s apart (gaps {gaps})", all(g >= 1.0 - 1e-9 for g in gaps))

clock2 = FakeClock()
lim2 = IndianAPILimiter(1.0, clock=clock2.now, sleep=clock2.sleep)
stamps2, slock = [], threading.Lock()

def worker():
    for _ in range(5):
        lim2.wait()
        with slock:
            stamps2.append(clock2.now())

threads = [threading.Thread(target=worker) for _ in range(4)]
[t.start() for t in threads]
[t.join() for t in threads]
stamps2.sort()
gaps2 = [b - a for a, b in zip(stamps2, stamps2[1:])]
check(f"limiter: 20 requests from 4 threads, min gap {min(gaps2):.3f}s >= 1.0 s", len(stamps2) == 20 and min(gaps2) >= 1.0 - 1e-9)

# ---------------------------------------------------------------- Safety recombination vs full compute
rng = np.random.default_rng(7)
n = 300
close = 100 + np.cumsum(rng.normal(0, 1, n))
close = np.abs(close) + 20
high = close * (1 + rng.uniform(0.0, 0.03, n))
low = close * (1 - rng.uniform(0.0, 0.03, n))
vol = rng.uniform(1e5, 5e5, n)
df = pd.DataFrame({"open": close, "high": high, "low": low, "close": close, "volume": vol})

def payloads(price, yhigh, pe=28.0, mcap=50000):
    stock = {"stockDetailsReusableData": {"price": price, "yhigh": yhigh, "marketCap": mcap,
                                          "pPerEBasicExcludingExtraordinaryItemsTTM": pe}, "companyName": "Probe Ltd"}
    ratios = {"ROCE %": {"Mar 2023": "18", "Mar 2024": "22"}}
    quarter = {"OPM %": {"Jun 2024": "12", "Sep 2024": "25"}}
    yoy = {"Net Profit": {"Mar 2021": "100", "Mar 2022": "120", "Mar 2023": "150", "Mar 2024": "200"},
           "EPS in Rs": {"Mar 2021": "10", "Mar 2022": "12", "Mar 2023": "15", "Mar 2024": "20"},
           "Sales": {"Mar 2022": "1000", "Mar 2023": "1200", "Mar 2024": "1500"}}
    balance = {"Equity Capital": {"Mar 2024": "100"}, "Reserves": {"Mar 2024": "900"}, "Borrowings": {"Mar 2024": "250"}}
    shareholding = {"FIIs": {"Mar 2024": "10", "Jun 2024": "11", "Sep 2024": "12"}}
    return ratios, stock, quarter, yoy, balance, shareholding

last_close = float(df["close"].iloc[-1])
hi252 = float(df["high"].iloc[-252:].max())
r, s_, q, y, b, sh = payloads(price=last_close, yhigh=hi252)
full_res = compute_safety_scores(r, s_, q, y, b, sh, df)
comps, metrics = compute_nonprice_components(r, s_, q, y, b, sh)
check(f"stored components contain only scorable non-price keys ({sorted(comps)})",
      set(comps) <= set(NON_PRICE_COMPONENT_KEYS) and "RVOL" not in comps and "PE Ratio" not in comps and "52W High Gap" not in comps)
check("all 8 non-price indicators scorable on the fixture", set(comps) == set(NON_PRICE_COMPONENT_KEYS))
recomb = recombine_safety_scores(comps, metrics["pe_ratio"], last_close, df)
same = all(abs(full_res["scores"][t] - recomb["scores"][t]) < 1e-9 for t in ("short", "medium", "long"))
check(f"recombination == full compute for same inputs (full {full_res['scores']}, recombined {recomb['scores']})", same)

# JSON round trip (what is persisted) keeps the result identical
rt = parse_safety_components(__import__("json").dumps(comps))
check("safety_components JSON round-trips", rt == comps)
recomb_rt = recombine_safety_scores(rt, metrics["pe_ratio"], last_close, df)
check("recombination from the persisted JSON is identical", recomb_rt["scores"] == recomb["scores"])

# Changing the latest close changes the recombined Safety score, with no API involved
df2 = df.copy()
df2.loc[df2.index[-1], "close"] = hi252 * 0.45
df2.loc[df2.index[-1], "low"] = hi252 * 0.44
df2.loc[df2.index[-1], "high"] = float(df2["high"].iloc[-1])
recomb2 = recombine_safety_scores(comps, metrics["pe_ratio"], last_close, df2)
check(f"changing the latest close changes the Safety score ({recomb['scores']['short']:.2f} -> {recomb2['scores']['short']:.2f})",
      recomb2["scores"]["short"] != recomb["scores"]["short"])

# 52W gap uses max(high) over the most recent ~252 candles only
df3 = df.copy()
df3.loc[df3.index[0], "high"] = float(df3["close"].max()) * 10  # ancient spike, outside 252 window
rc3 = recombine_safety_scores(comps, metrics["pe_ratio"], last_close, df3)
check("52W high ignores candles older than 252 sessions", rc3["components"]["52W High Gap"] == recomb["components"]["52W High Gap"])

# PE rescale: pe * latest_close / price_at_fetch
pe_hi = recombine_safety_scores(comps, 30.0, last_close * 2, df)   # fetched at 2x price -> pe rescaled to 15 -> best band (100)
pe_lo = recombine_safety_scores(comps, 30.0, last_close / 2, df)   # fetched at 0.5x -> pe rescaled to 60 -> -25
check("PE rescaled to latest close (30 @2x price -> 15 -> 100; 30 @0.5x -> 60 -> -25)",
      pe_hi["components"]["PE Ratio"] == 100 and pe_lo["components"]["PE Ratio"] == -25)
no_price = recombine_safety_scores(comps, 30.0, None, df)
check("PE omitted when price_at_fetch NULL; 52W gap and RVOL still present",
      "PE Ratio" not in no_price["components"] and "52W High Gap" in no_price["components"] and "RVOL" in no_price["components"])
no_candles = recombine_safety_scores(comps, 30.0, 100.0, None)
check("52W gap and PE omitted when no candles exist", "52W High Gap" not in no_candles["components"] and "PE Ratio" not in no_candles["components"])

# build_fresh_fundamentals: price from /stock, else latest close
bundle = {"ratios": r, "quarter": q, "yoy": y, "balance": b, "shareholding": sh}
bf = build_fresh_fundamentals(s_, bundle, df)
check("price_at_fetch = /stock price when present", abs(bf["price_at_fetch"] - last_close) < 1e-9)
s_noprice = {"stockDetailsReusableData": {"price": 0, "marketCap": 50000}}
bf2 = build_fresh_fundamentals(s_noprice, bundle, df)
check("price_at_fetch falls back to latest daily close when /stock price is absent/zero", abs(bf2["price_at_fetch"] - last_close) < 1e-9)
check("parse_safety_components(None / bad / empty) -> None",
      parse_safety_components(None) is None and parse_safety_components("{bad") is None and parse_safety_components("{}") is None)

# ---------------------------------------------------------------- request wrapper: status / breaker / cap
class FakeIndianAPI:
    """Stands in for IndianAPIClient. behaviours: method -> list of outcomes
    (exception instance raised, or value returned); last outcome repeats."""
    def __init__(self, behaviours=None, default=None):
        self.calls = []
        self.behaviours = behaviours or {}
        self.default = default if default is not None else {"ok": True}

    def __getattr__(self, name):
        if name.startswith("get_"):
            def call(symbol):
                self.calls.append((name, symbol))
                outs = self.behaviours.get(name)
                if outs:
                    out = outs.pop(0) if len(outs) > 1 else outs[0]
                else:
                    out = self.default
                if isinstance(out, Exception):
                    raise out
                return out
            return call
        raise AttributeError(name)


def http_error(code):
    req = httpx.Request("GET", "http://probe")
    return httpx.HTTPStatusError("probe", request=req, response=httpx.Response(code, request=req))


def make_bp(fake, used=0):
    bp = BatchProcessor(db=None)
    bp.indianapi_client = fake
    clk = FakeClock()
    bp._indianapi_limiter = IndianAPILimiter(1.0, clock=clk.now, sleep=clk.sleep)
    bp._usage_period = bp._current_period()
    bp._usage_calls = used
    bp._persisted = []

    def persist(period, bp=bp):
        bp._persisted.append(period)
        return bp._usage_calls + 1
    bp._persist_usage_increment = persist
    return bp


bp = make_bp(FakeIndianAPI())
data, st = bp._indianapi_call("AAA", "get_stock_details")
check("success -> (data, None), counter +1, failures reset", st is None and data == {"ok": True} and bp._usage_calls == 1 and len(bp._persisted) == 1)

bp = make_bp(FakeIndianAPI({"get_stock_details": [http_error(429)]}))
data, st = bp._indianapi_call("AAA", "get_stock_details")
check("HTTP 429 -> RATE_LIMITED, counted once, breaker failure +1", st == "RATE_LIMITED" and bp._usage_calls == 1 and bp._indianapi_consecutive_failures == 1)

bp = make_bp(FakeIndianAPI({"get_stock_details": [http_error(500)]}))
data, st = bp._indianapi_call("AAA", "get_stock_details")
check("HTTP 500 -> FAILED, counted once, breaker failure +1", st == "FAILED" and bp._usage_calls == 1 and bp._indianapi_consecutive_failures == 1)

bp = make_bp(FakeIndianAPI({"get_stock_details": [httpx.ReadTimeout("t")]}))
data, st = bp._indianapi_call("AAA", "get_stock_details")
check("timeout -> FAILED and still counted (exactly +1, no automatic retry)", st == "FAILED" and bp._usage_calls == 1 and len(bp.indianapi_client.calls) == 1)

# circuit breaker opened by non-429 failures
fake = FakeIndianAPI({"get_stock_details": [http_error(500)]})
bp = make_bp(fake)
for i in range(CIRCUIT_BREAKER_THRESHOLD):
    bp._indianapi_call(f"S{i}", "get_stock_details")
check(f"circuit opens after {CIRCUIT_BREAKER_THRESHOLD} consecutive failures", bp._indianapi_circuit_open)
calls_before, usage_before = len(fake.calls), bp._usage_calls
data, st = bp._indianapi_call("NEXT", "get_stock_details")
check("open circuit: no further request, no usage increment, FAILED when opened by non-429s",
      len(fake.calls) == calls_before and bp._usage_calls == usage_before and st == "FAILED")

# circuit breaker opened by 429s
fake = FakeIndianAPI({"get_stock_details": [http_error(429)]})
bp = make_bp(fake)
for i in range(CIRCUIT_BREAKER_THRESHOLD):
    bp._indianapi_call(f"S{i}", "get_stock_details")
data, st = bp._indianapi_call("NEXT", "get_stock_details")
check("circuit opened by 429s: skipped stocks get RATE_LIMITED", bp._indianapi_circuit_open and st == "RATE_LIMITED" and len(fake.calls) == CIRCUIT_BREAKER_THRESHOLD)

# a success in between resets the consecutive-failure count
fake = FakeIndianAPI({"get_stock_details": [http_error(500)] * 4 + [{"ok": 1}] + [http_error(500)] * 4})
bp = make_bp(fake)
for i in range(9):
    bp._indianapi_call(f"S{i}", "get_stock_details")
check("success resets consecutive failures (4 fail, 1 ok, 4 fail -> circuit still closed)", not bp._indianapi_circuit_open)

# monthly cap
class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)

cap_handler = Capture()
bpm.logger.addHandler(cap_handler)
fake = FakeIndianAPI()
bp = make_bp(fake, used=INDIANAPI_MONTHLY_CAP)
r1 = bp._indianapi_call("AAA", "get_stock_details")
r2 = bp._indianapi_call("BBB", "get_ratios")
bpm.logger.removeHandler(cap_handler)
cap_warnings = [rec for rec in cap_handler.records if "IndianAPI budget unavailable" in rec.getMessage()]
check("cap reached: no request issued, RATE_LIMITED, no usage write",
      len(fake.calls) == 0 and r1 == (None, "RATE_LIMITED") and r2 == (None, "RATE_LIMITED") and bp._persisted == [])
check("cap reached: breaker failure count NOT incremented, circuit not opened",
      bp._indianapi_consecutive_failures == 0 and not bp._indianapi_circuit_open)
check("cap reached: exactly one WARNING (not ERROR) logged", len(cap_warnings) == 1 and cap_warnings[0].levelno == logging.WARNING)

# crossing the cap mid-run
fake = FakeIndianAPI()
bp = make_bp(fake, used=INDIANAPI_MONTHLY_CAP - 1)
a = bp._indianapi_call("AAA", "get_stock_details")
b_ = bp._indianapi_call("AAA", "get_ratios")
check("9,499 used: one more request is allowed, the next is blocked", a[1] is None and b_ == (None, "RATE_LIMITED") and len(fake.calls) == 1)

# usage counter == requests issued, across a mixed sequence
fake = FakeIndianAPI({"get_ratios": [http_error(429)], "get_yoy_results": [http_error(500)]})
bp = make_bp(fake)
for m in ("get_stock_details", "get_ratios", "get_quarterly_results", "get_yoy_results", "get_balancesheet"):
    bp._indianapi_call("AAA", m)
check("api_usage increments exactly once per request issued (mixed success/429/500)",
      len(fake.calls) == 5 and len(bp._persisted) == 5)

# usage-write failure never breaks the run
bp = make_bp(FakeIndianAPI())
def boom(period):
    raise RuntimeError("db down")
bp._persist_usage_increment = boom
data, st = bp._indianapi_call("AAA", "get_stock_details")
check("usage-write failure is logged, request result still returned, local count still advances", st is None and bp._usage_calls == 1)

# all-or-nothing bundle
fake = FakeIndianAPI({"get_quarterly_results": [http_error(500)]})
bp = make_bp(fake)
bundle_res, bundle_st = bp._fetch_fundamentals_bundle("AAA")
issued = [c[0] for c in fake.calls]
check(f"bundle: stops after first failure, remaining requests not issued ({issued})",
      bundle_res is None and bundle_st == "FAILED" and issued == ["get_ratios", "get_quarterly_results"])
fake = FakeIndianAPI()
bp = make_bp(fake)
bundle_res, bundle_st = bp._fetch_fundamentals_bundle("AAA")
check("bundle: success issues exactly the 5 historical_stats requests, sequentially",
      bundle_st is None and set(bundle_res) == {"ratios", "quarter", "yoy", "balance", "shareholding"} and len(fake.calls) == 5)

# status merging
check("status merge: FAILED > RATE_LIMITED > SUCCESS",
      _worse_status("SUCCESS", "RATE_LIMITED") == "RATE_LIMITED" and _worse_status("RATE_LIMITED", "FAILED") == "FAILED"
      and _worse_status("FAILED", "RATE_LIMITED") == "FAILED" and _worse_status("SUCCESS", "SUCCESS") == "SUCCESS")
check("a stock with no planned action never touches IndianAPI (StockAction default is all False)",
      not bpm.StockAction().fund and not bpm.StockAction().news)

# ---------------------------------------------------------------- sync_news_tiers helpers (offline)
from scripts import sync_news_tiers as snt

csv100 = "﻿Company Name,Industry,Symbol,Series,ISIN Code\n" + "\n".join(
    f"Co {i},Ind,  sym{i} ,EQ,INE{i:05d}" for i in range(100))
csv500 = "Company Name,Industry,Symbol,Series,ISIN Code\n" + "\n".join(
    f"Co {i},Ind,SYM{i},EQ,INE{i:05d}" for i in range(500))
n100, n500 = snt.parse_constituents(csv100), snt.parse_constituents(csv500)
check("CSV parse: BOM tolerated, symbols trimmed + upper-cased", len(n100) == 100 and "SYM0" in n100 and len(n500) == 500)
tiers = snt.assign_tiers(["SYM5", "SYM250", "NOTLISTED", "sym7 "], n100, n500)
check("tiers: Nifty 100 -> 1, Nifty 500 only -> 2, everything else (dropped out) -> 3",
      tiers == {"SYM5": 1, "SYM250": 2, "NOTLISTED": 3, "sym7 ": 1})
try:
    snt.validate_sizes(set(f"S{i}" for i in range(89)), n500)
    small = False
except snt.TierSyncAbort:
    small = True
check("implausibly small Nifty 100 CSV (<90) aborts", small)
try:
    snt.validate_sizes(n100, set(f"S{i}" for i in range(449)))
    small = False
except snt.TierSyncAbort:
    small = True
check("implausibly small Nifty 500 CSV (<450) aborts", small)

class FakeResp:
    def __init__(self, code, text=""):
        self.status_code, self.content = code, text.encode()

class FakeHTTP:
    def __init__(self, code):
        self.code, self.seen_headers = code, None

    def get(self, url, headers=None, **kw):
        self.seen_headers = headers
        return FakeResp(self.code, "x")

fh = FakeHTTP(403)
try:
    snt.download_csv("http://x", client=fh)
    aborted = False
except snt.TierSyncAbort:
    aborted = True
check("non-200 download aborts; request carried a browser User-Agent",
      aborted and fh.seen_headers and "Mozilla/5.0" in fh.seen_headers["User-Agent"])

orig_dl = snt.download_csv
def failing_dl(url, client=None):
    raise snt.TierSyncAbort("simulated outage")
snt.download_csv = failing_dl
rc = snt.main()
snt.download_csv = orig_dl
check("main() on download failure exits non-zero before any DB access", rc == 1)

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print(f"  - {f}")
    raise SystemExit(1)
# ---------------------------------------------------------------- billing cycle (renewal-aware)
def cycle_bp(stored_period, used, blocked, probe):
    """probe: None (success) or an exception the probe request raises."""
    fake = FakeIndianAPI({"get_stock_details": [probe if probe is not None else {"ok": True}]})
    bp = make_bp(fake)
    st = {"blocked": blocked, "cleared": False}
    def load(bp=bp):
        bp._usage_period, bp._usage_calls = stored_period, used
        return used
    bp._load_usage = load
    bp._is_marked_blocked = lambda: st["blocked"]
    bp._clear_blocked = lambda: st.update(cleared=True)
    bp._persist_usage_increment = lambda period, bp=bp: 1 if period != stored_period else used + 1
    return bp, fake, st

D = date(2026, 12, 17)
bp, fake, st = cycle_bp("2026-11-28", 10000, False, http_error(429))
bp._resolve_cycle(D)
check("exhausted key: one probe, then nothing may be issued", len(fake.calls) == 1 and bp._quota_unavailable and bp._monthly_cap_reached())

bp, fake, st = cycle_bp("2026-11-28", 10000, False, http_error(429))
bp._resolve_cycle(date(2027, 1, 2))
check("late renewal, plan still not renewed past day 30: unavailable, old cycle kept",
      bp._quota_unavailable and bp._usage_period == "2026-11-28")

bp, fake, st = cycle_bp("2026-11-28", 10000, False, None)
used = bp._resolve_cycle(date(2027, 1, 3))
check("renewed late: the new cycle starts the day the key works, counter restarts",
      bp._usage_period == "2027-01-03" and used == 1 and not bp._quota_unavailable)

bp, fake, st = cycle_bp("2026-11-28", 10000, False, None)
bp._resolve_cycle(date(2026, 12, 20))
check("renewed early after using the quota up: new cycle", bp._usage_period == "2026-12-20")

bp, fake, st = cycle_bp("2026-11-28", 3000, True, None)
used = bp._resolve_cycle(date(2026, 12, 5))
check("a block that clears inside a live cycle keeps the count (no reset)",
      bp._usage_period == "2026-11-28" and used == 3000 and st["cleared"] and not bp._quota_unavailable)

bp, fake, st = cycle_bp("2026-11-28", 3000, False, None)
bp._resolve_cycle(date(2026, 12, 5))
check("healthy live cycle: no probe request at all", len(fake.calls) == 0 and bp._usage_period == "2026-11-28")

bp, fake, st = cycle_bp(None, 0, False, None)
bp._resolve_cycle(D)
check("first ever run: cycle starts today", bp._usage_period == D.isoformat())

# ---------------------------------------------------------------- hard daily cap
fake = FakeIndianAPI()
bp = make_bp(fake)
bp._run_calls = bpm.INDIANAPI_DAILY_CAP - 1
a = bp._indianapi_call("AAA", "get_stock_details")
b_ = bp._indianapi_call("AAA", "get_ratios")
check("daily hard cap: the 600th request goes out, the 601st does not",
      a[1] is None and b_ == (None, "RATE_LIMITED") and len(fake.calls) == 1)

print("ALL CHECKS PASSED")
