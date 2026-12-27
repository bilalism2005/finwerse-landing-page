"""Developer probe for the Impulse Analyzer clarity fixes (2026-12-27; spec/capabilities/impulse-analyzer.md I1-I4,
spec/api.md analyzer additions).

Run from apps/api:  venv/Scripts/python.exe verify_impulse_clarity.py   (exit code 1 on failure)
Fake data only: fake candles behind a recording session whose SQL is compiled against the PostgreSQL dialect, fake
historical scores, no network, no database. The golden comparison runs the HEAD version of evaluate_single_trade (read
with `git show HEAD:apps/api/routers/analyzer.py`) on the same fake data and requires every score and rupee value to
be unchanged.
"""
import os
import re
import subprocess
import sys
import types
import warnings
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["DATABASE_URL"] = "postgresql://probe:probe@127.0.0.1:5432/probe"
os.environ.setdefault("SUPABASE_URL", "https://probe.example.supabase.co")

from fastapi import HTTPException  # noqa: E402
from sqlalchemy.dialects import postgresql  # noqa: E402
from sqlalchemy.orm import Query, Session  # noqa: E402

import routers.analyzer as an  # noqa: E402

PG = postgresql.dialect()
IST = timezone(timedelta(hours=5, minutes=30))
failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


# ====================================================================================== fake candles, recording session
CANDLES = {}   # symbol -> sorted list of IST dates with a stored daily candle


def _lit(sql, op):
    m = re.search(r"stock_candles\.date " + re.escape(op) + r" '([^']+)'", sql)
    return datetime.fromisoformat(m.group(1)).astimezone(IST).date() if m else None


def candle_responder(kind, sql):
    if "stock_candles" not in sql:
        return None
    sym = re.search(r"stock_candles\.stock_symbol = '([^']*)'", sql).group(1)
    days = CANDLES.get(sym, [])
    ge, lt = _lit(sql, ">="), _lit(sql, "<")
    sel = [d for d in days if (ge is None or d >= ge) and (lt is None or d < lt)]
    to_ts = lambda d: datetime(d.year, d.month, d.day, tzinfo=IST)   # noqa: E731
    if kind == "scalar" and "max(stock_candles.date)" in sql:
        return to_ts(max(sel)) if sel else None
    if kind == "scalar" and "min(stock_candles.date)" in sql:
        return to_ts(min(sel)) if sel else None
    if kind == "first":
        return SimpleNamespace(date=to_ts(sel[0])) if sel else None
    return None


class RQuery(Query):
    def _ask(self, kind):
        sql = str(self.statement.compile(dialect=PG, compile_kwargs={"literal_binds": True}))
        self.session.log.append((kind, sql))
        return candle_responder(kind, sql)

    def first(self):
        return self._ask("first")

    def scalar(self):
        return self._ask("scalar")

    def all(self):
        return self._ask("all") or []


class RSession(Session):
    def __init__(self):
        super().__init__(query_cls=RQuery)
        self.log = []


# ====================================================================================== I1: trading days only
print("--- I1: custom trade dates must be stored trading days")
an.resolve_symbol = lambda db, s: {"ZOMATO": "ETERNAL"}.get(s.strip().upper(), s.strip().upper())
CANDLES["ETERNAL"] = [date(2025, 1, 10), date(2025, 1, 13), date(2025, 1, 14), date(2025, 2, 25), date(2025, 2, 27), date(2026, 12, 24)]


def T(sym="zomato", buy=date(2025, 1, 13), sell=date(2025, 1, 14), bp=100.0, sp=90.0, q=10):
    return an.CustomTradeItem(stock_symbol=sym, buy_price=bp, buy_date=buy, sell_price=sp, sell_date=sell, quantity=q)


def detail(trades):
    return an.validate_custom_trades(RSession(), trades)


d = detail([T(buy=date(2025, 1, 12))])
check("a Sunday: 422 not_trading_day naming the nearest stored trading days before and after",
      d == {"code": "not_trading_day", "trade": 1, "field": "buy_date", "date": "2025-01-12", "previous_trading_day": "2025-01-10",
            "next_trading_day": "2025-01-13", "message": "12 Jan 2025 was a Sunday, so the market was closed. Try 10 Jan 2025 or 13 Jan 2025."})
d = detail([T(), T(buy=date(2025, 2, 25), sell=date(2025, 2, 26))])
check("a weekday with no stored candle for the resolved symbol (second trade, sale date)",
      d["code"] == "not_trading_day" and d["trade"] == 2 and d["field"] == "sell_date" and d["previous_trading_day"] == "2025-02-25"
      and d["next_trading_day"] == "2025-02-27"
      and d["message"] == "We have no NSE price for ETERNAL on 26 Feb 2025. The market may have been closed. Try 25 Feb 2025 or 27 Feb 2025.")
d = detail([T(buy=date(2026, 12, 24), sell=date(2026, 12, 30))])
check("a date after the newest stored candle",
      d["code"] == "not_trading_day" and d["field"] == "sell_date" and d["previous_trading_day"] == "2026-12-24" and d["next_trading_day"] is None
      and d["message"] == "We have no price for 30 Dec 2026 yet. The latest day we have is 24 Dec 2026.")
CANDLES["NEWCO"] = [date(2025, 1, 13), date(2025, 1, 14)]
d = detail([T(sym="NEWCO", buy=date(2025, 1, 11))])
check("when one side has no trading day, that part of the sentence is left out",
      d["previous_trading_day"] is None and d["message"] == "11 Jan 2025 was a Saturday, so the market was closed. Try 13 Jan 2025.")
d = detail([T(buy=date(2025, 1, 14), sell=date(2025, 1, 13))])
check("a sale before the purchase: 422 sell_before_buy", d == {"code": "sell_before_buy", "trade": 1, "message": "The sale date is before the purchase date."})
check("stored trading days pass", detail([T(), T(buy=date(2025, 1, 10), sell=date(2025, 2, 27))]) is None)
s = RSession()
an.validate_custom_trades(s, [T(buy=date(2025, 1, 12))])
check("the candle checks are read-only SQL on stock_candles (daily candles of the resolved symbol, IST day bounds)",
      all("FROM stock_candles" in q and "stock_candles.timeframe = 'D'" in q and "stock_candles.stock_symbol = 'ETERNAL'" in q for _, q in s.log)
      and any("2025-01-12 00:00:00+05:30" in q for _, q in s.log))

calls = []
orig_eval = an.evaluate_single_trade
an.evaluate_single_trade = lambda *a, **k: calls.append(a) or None
an._custom_calls.clear()
try:
    an.analyze_custom_impulse(an.CustomImpulseRequest(trades=[T(), T(buy=date(2025, 1, 12))]), "user-a", RSession())
    err = None
except HTTPException as e:
    err = e
check("the endpoint answers 422 with that detail before any trade is evaluated",
      err is not None and err.status_code == 422 and err.detail["code"] == "not_trading_day" and err.detail["trade"] == 2 and not calls)
an._custom_calls.clear()
for _ in range(an.CUSTOM_CALLS_PER_WINDOW):
    an.custom_rate_ok("user-b")
try:
    an.analyze_custom_impulse(an.CustomImpulseRequest(trades=[T()]), "user-b", RSession())
    err = None
except HTTPException as e:
    err = e
check("the login + rate limit stay: the 21st call in 10 minutes is a 429 (checked before the dates)", err is not None and err.status_code == 429)
import inspect  # noqa: E402
sig = inspect.signature(an.analyze_custom_impulse)
check("/custom-impulse still needs a signed-in user", sig.parameters["current_user_id"].default.dependency is an.auth.get_current_user)
an.evaluate_single_trade = orig_eval
an._custom_calls.clear()

# ====================================================================================== I2, I4: result shape, golden
print("--- I2 / I4: why the cost is 0, input_symbol, bucket, one shape; golden values")
HIST = {}      # (symbol, date) -> {short, medium, long}
RIGHT = {}     # (symbol, tf, is_buy) -> date or None
PRICE = {}     # (symbol, date) -> close


def f_hist(db, symbol, date_val, timeframe):
    return HIST.get((symbol, date_val), {}).get(timeframe)


def f_right(db, symbol, actual_date, timeframe, is_buy):
    return RIGHT.get((symbol, timeframe, is_buy))


def f_price(db, symbol, target_date):
    return PRICE.get((symbol, target_date))


def install(mod):
    mod.get_historical_score, mod.get_nearest_right_date, mod.get_price_on_date = f_hist, f_right, f_price
    mod.resolve_symbol = an.resolve_symbol


install(an)
head_src = subprocess.run(["git", "-C", os.path.join(HERE, "..", ".."), "show", "HEAD:apps/api/routers/analyzer.py"],
                          capture_output=True, text=True, encoding="utf-8").stdout
old = types.ModuleType("analyzer_head")
old.__file__ = "analyzer_head.py"
exec(compile(head_src, "analyzer_head.py", "exec"), old.__dict__)
install(old)

D = date
# matched rule: both right
HIST[("ETERNAL", D(2025, 1, 13))] = {"short": 85, "medium": 85, "long": 85}
HIST[("ETERNAL", D(2025, 1, 14))] = {"short": -90, "medium": -90, "long": -90}
# no rule date: neither right, no matching day anywhere
HIST[("NODATE", D(2025, 3, 3))] = {"short": 10}
HIST[("NODATE", D(2025, 3, 10))] = {"short": 10}
# rule dates not better: rule days exist but the outcome is worse
HIST[("WORSE", D(2025, 3, 3))] = {"short": 10}
HIST[("WORSE", D(2025, 3, 10))] = {"short": 10}
RIGHT[("WORSE", "short", True)] = D(2025, 2, 1)
RIGHT[("WORSE", "short", False)] = D(2025, 2, 20)
PRICE[("WORSE", D(2025, 2, 1))] = 200.0
PRICE[("WORSE", D(2025, 2, 20))] = 100.0
# cost above 0, medium bucket
HIST[("GOOD", D(2025, 1, 1))] = {"medium": 0}
HIST[("GOOD", D(2025, 3, 1))] = {"medium": 0}
RIGHT[("GOOD", "medium", True)] = D(2025, 1, 5)
RIGHT[("GOOD", "medium", False)] = D(2025, 2, 25)
PRICE[("GOOD", D(2025, 1, 5))] = 90.0
PRICE[("GOOD", D(2025, 2, 25))] = 120.0
# one side right, other side no rule date, long bucket
HIST[("HALF", D(2024, 1, 1))] = {"long": 90}
HIST[("HALF", D(2024, 9, 1))] = {"long": 0}

CASES = [("zomato", 100.0, D(2025, 1, 13), 90.0, D(2025, 1, 14), 10),
         ("NODATE", 50.0, D(2025, 3, 3), 40.0, D(2025, 3, 10), 5),
         ("WORSE", 120.0, D(2025, 3, 3), 110.0, D(2025, 3, 10), 3),
         ("GOOD", 100.0, D(2025, 1, 1), 80.0, D(2025, 3, 1), 7),
         ("HALF", 300.0, D(2024, 1, 1), 250.0, D(2024, 9, 1), 2),
         ("GOOD", 100.0, D(2025, 1, 1), 120.0, D(2025, 3, 1), 7)]   # a winning trade: not analysed (None)
new = [an.evaluate_single_trade(None, f"t{i}", s_, bp, bd, sp, sd, q, "short") for i, (s_, bp, bd, sp, sd, q) in enumerate(CASES)]
old_out = [old.evaluate_single_trade(None, f"t{i}", s_, bp, bd, sp, sd, q, "short") for i, (s_, bp, bd, sp, sd, q) in enumerate(CASES)]

check("matched rule: rupee_cost 0, zero_cost_reason matched_rule, and actual + counterfactual (equal to actual) present",
      new[0]["zero_cost_reason"] == "matched_rule" and new[0]["rupee_cost"] == 0.0 and new[0]["counterfactual"] == new[0]["actual"]
      and "actual" not in old_out[0])
check("no matching date anywhere: no_rule_date", new[1]["rupee_cost"] == 0.0 and new[1]["zero_cost_reason"] == "no_rule_date")
check("matching dates found but no better outcome: rule_dates_not_better", new[2]["rupee_cost"] == 0.0 and new[2]["zero_cost_reason"] == "rule_dates_not_better")
check("a cost above 0 has zero_cost_reason null", new[3]["rupee_cost"] > 0 and new[3]["zero_cost_reason"] is None)
check("one side matched, the other side with no rule date: no_rule_date", new[4]["rupee_cost"] == 0.0 and new[4]["zero_cost_reason"] == "no_rule_date")
check("I4: input_symbol 'zomato' returns stock_symbol 'ETERNAL'", new[0]["input_symbol"] == "zomato" and new[0]["stock_symbol"] == "ETERNAL")
check("bucket is the one the rule used (from days held: under 30 short, under 180 medium, else long)",
      [n["bucket"] for n in new[:5]] == ["short", "short", "short", "medium", "long"])
SHAPE = {"id", "stock_symbol", "input_symbol", "bucket", "quantity", "is_impulse", "actual", "counterfactual", "rupee_cost", "zero_cost_reason"}
check("every evaluated trade has one shape", all(set(n) == SHAPE for n in new[:5]))
same = all(
    (n is None and o is None) or (
        n["rupee_cost"] == o["rupee_cost"] and n["is_impulse"] == o["is_impulse"] and n["stock_symbol"] == o["stock_symbol"]
        and n["quantity"] == o["quantity"] and n["id"] == o["id"]
        and ("actual" not in o or (n["actual"] == o["actual"] and n["counterfactual"] == o["counterfactual"])))
    for n, o in zip(new, old_out))
check("golden: every score and rupee value is unchanged from HEAD for the same input (6 trades, incl. a winner)", len(head_src) > 1000 and same and new[5] is None)

an._custom_calls.clear()
CANDLES["NODATE"] = [D(2025, 3, 3), D(2025, 3, 10)]
CANDLES["GOOD"] = [D(2025, 1, 1), D(2025, 3, 3)]   # 1 Mar 2025 is a Saturday -> rejected
res = an.analyze_custom_impulse(an.CustomImpulseRequest(trades=[T(), T(sym="NODATE", buy=D(2025, 3, 3), sell=D(2025, 3, 10), bp=50.0, sp=40.0, q=5)]), "user-c", RSession())
check("the endpoint keeps its response envelope and returns non-losing-timing trades with their reason",
      set(res) == {"total_cost", "monthly_costs", "trades"} and {t["zero_cost_reason"] for t in res["trades"]} == {"matched_rule", "no_rule_date"})
src = open(os.path.join(HERE, "routers", "analyzer.py"), encoding="utf-8").read().lower()
check("no 'avoidable' or 'impulse loss' wording in the analyzer's text", "avoidable" not in src and "impulse loss" not in src)

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f_ in failures:
        print("  - " + f_)
    sys.exit(1)
print("ALL CHECKS PASSED")
