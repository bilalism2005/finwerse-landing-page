"""Checks for GET /stocks/top-ranked (probability-scores.md rule 73b-c, e, f, h; spec/api.md):

  which 10 (limited history and illiquid left out, best score_rank, rank tie by symbol A-Z, at most 10), their order (rise level
  highest first, tie by better rank, null rise last), the fields (base_close, up_pct, up_price from the shared level function,
  name, mv_conf; top-level mv_conf shared-or-null, rank_total as stored), the empty shapes, timeframe validation (422), the
  10-minute / 1-minute memory copy, ONE SQL statement that only reads, the ETag middleware, and that /{symbol} routes do not
  shadow the path.

No network, no database: a fake session compiles the statement against the PostgreSQL dialect (never runs it) and returns fake rows
shaped like the statement's result. Run from apps/api:  venv/Scripts/python.exe verify_top_ranked.py
(exit code 1 on failure; prints ALL CHECKS PASSED)
"""
from __future__ import annotations

import os
import sys
import time
import types
from datetime import date
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["DATABASE_URL"] = "postgresql://probe:probe@127.0.0.1:5432/probe"      # never a real database
os.environ.setdefault("SUPABASE_URL", "https://probe.example.supabase.co")
for _name, _attr in (("finvader", "finvader"), ("trafilatura", "extract")):      # compiled libs blocked on some machines
    try:
        __import__(_name)
    except Exception:   # noqa: BLE001
        _m = types.ModuleType(_name)
        setattr(_m, _attr, lambda *a, **k: None)
        sys.modules[_name] = _m

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.dialects import postgresql  # noqa: E402
from starlette.routing import Match  # noqa: E402

from database import get_db  # noqa: E402
from routers import stocks  # noqa: E402
from services import probability_levels as PL  # noqa: E402
from services.etag import ETagMiddleware  # noqa: E402
from agent import config as agent_config  # noqa: E402

failures = []


def check(name, cond):
    print(("[PASS] " if cond else "[FAIL] ") + name)
    if not cond:
        failures.append(name)


DAY = date(2027, 1, 1)


class FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return list(self.rows)


class FakeSession:
    """Records every statement (compiled for PostgreSQL) and every write attempt; returns the given rows."""

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.sql, self.writes = [], []

    def execute(self, stmt, *a, **k):
        self.sql.append(str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})))
        return FakeResult(self.rows)

    def query(self, *a, **k):
        self.sql.append("ORM query")
        raise AssertionError("top-ranked must not use a second (ORM) query")

    def _w(self, name):
        def f(*a, **k):
            self.writes.append(name)
        return f

    def __getattr__(self, name):
        if name in ("add", "add_all", "commit", "flush", "merge", "delete", "bulk_save_objects"):
            return self._w(name)
        raise AttributeError(name)

    def close(self):
        pass


def row(sym, rank, up, conf=60, base=100.0, liquid=True, lh=False, name=None, rank_total=1857, horizon=30, day=DAY):
    return SimpleNamespace(score_date=day, horizon_days=horizon, rank_total=rank_total, stock_symbol=sym, score_rank=rank,
                           mv_up_pct=up, mv_conf=conf, limited_history=lh, base_close=base,
                           company_name=name if name is not None else f"{sym} Limited", liquid=liquid)


def header_only(day=None, horizon=None, rank_total=None):
    """The statement's one row when no candidate is left: the header columns, nulls for the rest."""
    return SimpleNamespace(score_date=day, horizon_days=horizon, rank_total=rank_total, stock_symbol=None, score_rank=None,
                           mv_up_pct=None, mv_conf=None, limited_history=None, base_close=None, company_name=None, liquid=False)


current = {"db": FakeSession()}
app = FastAPI()
app.add_middleware(ETagMiddleware)
app.include_router(stocks.router)
app.dependency_overrides[get_db] = lambda: current["db"]


def get(c, tf="medium", rows=None, **kw):
    stocks._top_ranked_cache.clear()
    if rows is not None:
        current["db"] = FakeSession(rows)
    return c.get(f"/stocks/top-ranked?timeframe={tf}", **kw)


with TestClient(app) as c:
    print("--- which 10 (rule 73b)")
    twelve = [row("LIMITED", 1, 9.9, lh=True), row("THIN", 2, 9.8, liquid=False)] + \
             [row(f"S{n:02d}", n, float(n)) for n in range(3, 13)]
    r = get(c, rows=twelve)
    b = r.json()
    check("12 fake rows, rank 1 limited-history and rank 2 illiquid: 200 with exactly the 10 best ranks left (3..12)",
          r.status_code == 200 and sorted(i["score_rank"] for i in b["items"]) == list(range(3, 13))
          and not {"LIMITED", "THIN"} & {i["symbol"] for i in b["items"]})
    fifteen = [row(f"C{n:02d}", n, 1.0) for n in range(1, 16)]
    b = get(c, rows=list(reversed(fifteen))).json()
    check("at most 10 items: 15 candidates give the 10 best ranks (1..10), whatever order the rows arrive in",
          len(b["items"]) == 10 and sorted(i["score_rank"] for i in b["items"]) == list(range(1, 11)))
    tie = [row(f"T{n}", n, 1.0) for n in range(1, 10)] + [row("ZED", 10, 5.0), row("ABC", 10, 5.0)]
    b = get(c, rows=tie).json()
    syms = {i["symbol"] for i in b["items"]}
    check("a tie on score_rank at the 10th place is broken by symbol A-Z (ABC in, ZED out)", "ABC" in syms and "ZED" not in syms and len(syms) == 10)

    print("--- the order (rule 73c)")
    rows = [row("R1", 1, 2.0), row("R2", 2, 7.5), row("R3", 3, None), row("R4", 4, 7.5), row("R5", 5, 9.1), row("R6", 6, None), row("R7", 7, 0.0)]
    b = get(c, rows=rows).json()
    check("ordered by up_pct highest first; equal up_pct by better rank; null up_pct last (by rank)",
          [i["symbol"] for i in b["items"]] == ["R5", "R2", "R4", "R1", "R7", "R3", "R6"])

    print("--- the fields (rule 73d-e, h; rule 72c)")
    rows = [row("ABC", 4, 4.2, base=1234.55, name="Abc Limited"), row("NOBASE", 5, 3.0, base=None), row("NOUP", 6, None, base=250.0),
            row("NONAME", 7, 1.0, base=99.99, name=None)]
    rows[3].company_name = None
    r = get(c, rows=rows)
    b = r.json()
    it = {i["symbol"]: i for i in b["items"]}
    check("the top level is {timeframe, horizon_days, score_date, mv_conf, rank_total, items}, with the request's timeframe echoed",
          set(b) == {"timeframe", "horizon_days", "score_date", "mv_conf", "rank_total", "items"} and b["timeframe"] == "medium"
          and b["horizon_days"] == 30 and b["score_date"] == "2027-01-01")
    check("each item is exactly {symbol, name, score_rank, base_close, up_pct, up_price, mv_conf} (no fall level, came-true or score)",
          all(set(i) == {"symbol", "name", "score_rank", "base_close", "up_pct", "up_price", "mv_conf"} for i in b["items"]))
    check("1,234.55 with 4.2 -> up_price 1286.4 (the shared tick), base_close 1234.55, up_pct 4.2 as stored, name from symbol_mapping",
          it["ABC"]["up_price"] == 1286.4 == PL.levels(1234.55, 4.2, None)[0] and it["ABC"]["base_close"] == 1234.55
          and it["ABC"]["up_pct"] == 4.2 and it["ABC"]["name"] == "Abc Limited")
    check("up_price equals probability_levels.levels(base_close, up_pct, ...)[0] for every item",
          all(i["up_price"] == PL.levels(i["base_close"], i["up_pct"], None)[0] for i in b["items"]))
    check("no base close: base_close and up_price null, up_pct kept", it["NOBASE"]["base_close"] is None and it["NOBASE"]["up_price"] is None
          and it["NOBASE"]["up_pct"] == 3.0)
    check("null up_pct: up_price null, base_close kept", it["NOUP"]["up_price"] is None and it["NOUP"]["base_close"] == 250.0)
    check("a stock without a company name gives name null", it["NONAME"]["name"] is None)
    check("every item shares mv_conf 60 -> top-level mv_conf 60; rank_total 1857 passed through as stored",
          b["mv_conf"] == 60 and b["rank_total"] == 1857 and all(i["mv_conf"] == 60 for i in b["items"]))
    b = get(c, rows=[row("A", 1, 2.0, conf=60), row("B", 2, 1.0, conf=55)]).json()
    check("items with different mv_conf -> top-level mv_conf null (each item keeps its own)",
          b["mv_conf"] is None and [i["mv_conf"] for i in b["items"]] == [60, 55])
    b = get(c, rows=[row("A", 1, 2.0, conf=None), row("B", 2, 1.0, conf=None)]).json()
    check("items whose mv_conf is all null -> top-level mv_conf null", b["mv_conf"] is None)
    b = get(c, rows=[row("A", 1, 2.0, rank_total=None), row("B", 2, 1.0, rank_total=None)]).json()
    check("every row's rank_total null -> top-level rank_total null", b["rank_total"] is None and len(b["items"]) == 2)
    b = get(c, "short", rows=[row("A", 1, 2.0, rank_total=1900, horizon=10)]).json()
    check("short: timeframe 'short', horizon_days 10, rank_total 1900 (not reduced by the filters)",
          b["timeframe"] == "short" and b["horizon_days"] == 10 and b["rank_total"] == 1900)

    print("--- empty shapes (spec/api.md Empty)")
    r = get(c, "long", rows=[header_only()])
    check("no rows at all: 200, items [], score_date / horizon_days / mv_conf / rank_total all null (never 404)",
          r.status_code == 200 and r.json() == {"timeframe": "long", "horizon_days": None, "score_date": None, "mv_conf": None,
                                                "rank_total": None, "items": []})
    r = get(c, "long", rows=[])
    check("... also when the driver returns no row at all", r.status_code == 200 and r.json()["items"] == [] and r.json()["score_date"] is None)
    r = get(c, "long", rows=[row("L", 1, 3.0, lh=True, horizon=126), row("I", 2, 3.0, liquid=False, horizon=126)])
    check("rows but none pass the filters: items [], score_date / horizon_days / rank_total filled, mv_conf null",
          r.status_code == 200 and r.json() == {"timeframe": "long", "horizon_days": 126, "score_date": "2027-01-01", "mv_conf": None,
                                                "rank_total": 1857, "items": []})
    r = get(c, "long", rows=[header_only(DAY, 126, 1857)])
    check("... the same from the header-only row the statement returns when no candidate is left",
          r.json() == {"timeframe": "long", "horizon_days": 126, "score_date": "2027-01-01", "mv_conf": None, "rank_total": 1857, "items": []})

    print("--- timeframe validation")
    stocks._top_ranked_cache.clear()
    current["db"] = FakeSession([row("A", 1, 1.0)])
    check("timeframe missing -> 422; weekly -> 422; SHORT -> 422; no SQL for a rejected request",
          c.get("/stocks/top-ranked").status_code == 422 and c.get("/stocks/top-ranked?timeframe=weekly").status_code == 422
          and c.get("/stocks/top-ranked?timeframe=SHORT").status_code == 422 and current["db"].sql == [])

    print("--- ONE statement, reads only (rule 73f)")
    db = FakeSession(twelve)
    current["db"] = db
    stocks._top_ranked_cache.clear()
    c.get("/stocks/top-ranked?timeframe=medium")
    sql = db.sql[0] if db.sql else ""
    check("exactly one SQL statement per uncached request, and nothing written", len(db.sql) == 1 and db.writes == [])
    check("it is a SELECT (a WITH ... SELECT) with no INSERT / UPDATE / DELETE",
          sql.lstrip().upper().startswith(("WITH", "SELECT")) and not any(w in sql.upper() for w in ("INSERT ", "UPDATE ", "DELETE ")))
    check("latest score_date of the timeframe as a sub-query; MAX(rank_total) and horizon_days on that date in the same statement",
          "max(stock_probability_daily.score_date)" in sql and "max(stock_probability_daily.rank_total)" in sql
          and "max(stock_probability_daily.horizon_days)" in sql and "stock_probability_daily.timeframe = 'medium'" in sql)
    check("candidates: limited_history = false, best score_rank first (tie by symbol), the 50 best",
          "stock_probability_daily.limited_history = false" in sql and "ORDER BY stock_probability_daily.score_rank ASC NULLS LAST, stock_probability_daily.stock_symbol" in sql
          and "LIMIT 50" in sql)
    check("liquidity rule of services/liquidity.py over the candidates: last LIQUIDITY_DAYS daily close x volume, median at the floor, >= 20 candles",
          "JOIN LATERAL" in sql and "stock_candles.close * stock_candles.volume" in sql and "stock_candles.timeframe = 'D'" in sql
          and f"LIMIT {agent_config.LIQUIDITY_DAYS}" in sql and "percentile_cont(0.5) WITHIN GROUP" in sql
          and f">= {agent_config.LIQUIDITY_FLOOR_RS}" in sql and "liq.n >= 20" in sql)
    check("base close via probability_levels.base_close_column (IST day of score_date) and the company name joined in",
          "timezone('Asia/Kolkata'" in sql and "stock_candles.close IS NOT NULL" in sql and "symbol_mapping.company_name" in sql
          and "LEFT OUTER JOIN symbol_mapping" in sql)

    print("--- memory copy (10 minutes, empty 1 minute)")
    stocks._top_ranked_cache.clear()
    db = FakeSession([row("A", 1, 1.0)])
    current["db"] = db
    t0 = time.monotonic()
    first = c.get("/stocks/top-ranked?timeframe=medium").json()
    db2 = FakeSession([row("B", 1, 9.0)])
    current["db"] = db2
    second = c.get("/stocks/top-ranked?timeframe=medium").json()
    check("a second call within the window makes no SQL and gives the same body", second == first and db2.sql == [])
    exp = stocks._top_ranked_cache["medium"][0]
    check("a non-empty answer is kept 10 minutes", 595 <= exp - t0 <= 605)
    third = c.get("/stocks/top-ranked?timeframe=short").json()
    check("the copy is per timeframe (short is read on its own)", len(db2.sql) == 1 and third["items"][0]["symbol"] == "B")
    stocks._top_ranked_cache["medium"] = (time.monotonic() - 1, first)
    fourth = c.get("/stocks/top-ranked?timeframe=medium").json()
    check("after the copy expires the statement runs again and the new rows are served", len(db2.sql) == 2 and fourth["items"][0]["symbol"] == "B")
    stocks._top_ranked_cache.clear()
    current["db"] = FakeSession([header_only()])
    t0 = time.monotonic()
    c.get("/stocks/top-ranked?timeframe=long")
    exp = stocks._top_ranked_cache["long"][0]
    check("an empty answer is kept 1 minute", 55 <= exp - t0 <= 65)

    print("--- ETag and route order")
    stocks._top_ranked_cache.clear()
    current["db"] = FakeSession([row("A", 1, 1.0)])
    r1 = c.get("/stocks/top-ranked?timeframe=medium")
    tag = r1.headers.get("etag")
    r2 = c.get("/stocks/top-ranked?timeframe=medium", headers={"If-None-Match": tag})
    check("weak ETag and Cache-Control private, no-cache from the shared middleware; a matching If-None-Match gets an empty 304",
          bool(tag) and tag.startswith("W/") and r1.headers.get("cache-control") == "private, no-cache"
          and r2.status_code == 304 and r2.content == b"")
    scope = {"type": "http", "path": "/stocks/top-ranked", "method": "GET", "root_path": ""}
    first_full = next((rt for rt in app.routes if rt.matches(scope)[0] == Match.FULL), None)
    check("the first route that fully matches /stocks/top-ranked is get_top_ranked (no /{symbol} route shadows it)",
          first_full is not None and first_full.endpoint is stocks.get_top_ranked)
    check("no one-segment /stocks/{symbol} route exists that could ever take the path",
          not any(getattr(rt, "path", "") == "/stocks/{symbol}" for rt in app.routes))
    check("GET /stocks/top is still there and unchanged in signature (score_type, timeframe, limit, liquid)",
          any(getattr(rt, "path", "") == "/stocks/top" for rt in app.routes)
          and list(stocks.get_top_stocks.__code__.co_varnames[:5]) == ["score_type", "timeframe", "limit", "liquid", "db"])

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print(" -", f)
    sys.exit(1)
print("ALL CHECKS PASSED")
