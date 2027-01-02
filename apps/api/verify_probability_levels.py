"""Checks for probability-scores.md rule 72 (owner 2027-01-02) on apps/api:

  1. the one shared level function (services/probability_levels.py): tick to the nearest Rs 0.05, half up, decimal arithmetic;
  2. GET /stocks/{symbol}/probability: base_close, base_date, mv_up_price, mv_dn_price (and all four null without a candle), read in the
     same query as the rows (SQL compiled against the PostgreSQL dialect), kept in the 10-minute memory copy;
  3. GET /stocks/{symbol}/live-price: login, switch, per-user limit, 404, the reused Angel One client (fake HTTP), 503 codes, the 4 s cap,
     Cache-Control private, no-store and no ETag, and no table written.

No network, no database, no real Angel One: a fake session (SQL compiled, never run) and a fake Angel One HTTP API.
Run from apps/api:  venv/Scripts/python.exe verify_probability_levels.py   (exit code 1 on failure; prints ALL CHECKS PASSED)
"""
from __future__ import annotations

import asyncio
import os
import sys
import types
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["DATABASE_URL"] = "postgresql://probe:probe@127.0.0.1:5432/probe"      # never a real database
os.environ.setdefault("SUPABASE_URL", "https://probe.example.supabase.co")
for _v in ("REDIS_URL", "KEY_VALUE_URL", "STOCK_LIVE_PRICE_ENABLED"):
    os.environ.pop(_v, None)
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
from sqlalchemy.orm import Query  # noqa: E402

import auth  # noqa: E402
import models  # noqa: E402
from database import get_db  # noqa: E402
from routers import stocks  # noqa: E402
from services import probability_levels as PL  # noqa: E402
from services.etag import ETagMiddleware  # noqa: E402
from agent.limiter import InProcessLimiter  # noqa: E402
from agent.live import LiveQuote, ProviderUnavailable  # noqa: E402
from agent.live_quote import AngelCredentials, AngelQuoteClient, SharedLive, LOGIN_PATH  # noqa: E402
from agent.live_support import CircuitBreaker, InProcessValueCache  # noqa: E402

# database.py loads .env: make sure no real Angel One credential is visible to this run (names only; values are never read out)
for _v in ("ANGEL_ONE_CLIENT_ID", "ANGEL_ONE_PIN", "ANGEL_ONE_PASSWORD", "ANGEL_ONE_API_KEY", "ANGEL_ONE_TOTP_SECRET", "ANGEL_ONE_TOTP_KEY"):
    os.environ.pop(_v, None)

failures = []


def check(name, cond):
    print(("[PASS] " if cond else "[FAIL] ") + name)
    if not cond:
        failures.append(name)


# ====================================================================================== 1. the level function
print("--- 1. the shared level function (rule 72c)")
check("tick: 103.475 -> 103.50 (half up), 103.474 -> 103.45, 103.525 -> 103.55, 2 decimals",
      PL.tick("103.475") == Decimal("103.50") and PL.tick("103.474") == Decimal("103.45") and PL.tick("103.525") == Decimal("103.55")
      and str(PL.tick(103.475)) == "103.50")
check("100.00 with 3.5 / 3.5 -> 103.50 / 96.50", PL.levels(100.00, 3.5, 3.5) == (103.5, 96.5))
check("1,234.55 with 4.2 / 3.7 -> 1,286.40 (1,286.401 ticked) / 1,188.85 (1,188.87165 ticked)", PL.levels(1234.55, 4.2, 3.7) == (1286.4, 1188.85))
_grid = [(b, u, d) for b in (1.0, 9.95, 100.0, 1234.55, 2999.9, 45678.15) for u in (0.0, 0.1, 3.5, 4.2, 17.9) for d in (0.0, 0.1, 3.7, 12.3, 60.0)]
check("every level is a multiple of 0.05 (150 combinations, checked in decimal)",
      all((Decimal(str(x)) % Decimal("0.05")) == 0 for b, u, d in _grid for x in PL.levels(b, u, d)))
check("a zero size gives the base itself; the rise level is never below the base, the fall level never above it",
      PL.levels(100.0, 0.0, 0.0) == (100.0, 100.0) and all(PL.levels(b, u, d)[0] >= b - 0.025 and PL.levels(b, u, d)[1] <= b + 0.025 for b, u, d in _grid))
check("no base close -> both levels None; a missing size -> that level None",
      PL.levels(None, 3.5, 3.5) == (None, None) and PL.levels(100.0, None, 3.5) == (None, 96.5) and PL.levels(100.0, 3.5, None) == (103.5, None))
check("base_fields: no candle -> base_close and base_date both None",
      PL.base_fields(None, date(2027, 1, 1)) == {"base_close": None, "base_date": None}
      and PL.base_fields(1234.55, date(2027, 1, 1)) == {"base_close": 1234.55, "base_date": "2027-01-01"})
import agent.tools as _tools  # noqa: E402
check("the chat's probability tool uses the same function (agent/tools.py imports services.probability_levels)",
      "services.probability_levels import row_levels" in open(_tools.__file__, encoding="utf-8").read()
      and "probability_levels.row_levels" in open(stocks.__file__, encoding="utf-8").read())


# ====================================================================================== fakes
class FakeQuery:
    """A real SQLAlchemy Query (compiled against PostgreSQL, never run) whose results come from the fake session."""

    def __init__(self, sess, ents):
        self.sess, self.q = sess, Query(list(ents))

    def filter(self, *c):
        self.q = self.q.filter(*c)
        return self

    def scalar_subquery(self):
        return self.q.scalar_subquery()

    def _sql(self):
        s = str(self.q.statement.compile(dialect=postgresql.dialect()))
        self.sess.sql.append(s)
        return s

    def all(self):
        self._sql()
        return list(self.sess.prob_rows)

    def first(self):
        sql = self._sql()
        if "symbol_mapping" in sql:
            return ("X",) if self.sess.known else None
        return None


class FakeSession:
    def __init__(self, prob_rows=(), known=True):
        self.prob_rows, self.known = list(prob_rows), known
        self.sql, self.writes = [], []

    def query(self, *ents):
        return FakeQuery(self, ents)

    def _w(self, name):
        def f(*a, **k):
            self.writes.append(name)
        return f

    def __getattr__(self, name):
        if name in ("add", "add_all", "commit", "flush", "merge", "delete", "execute", "bulk_save_objects"):
            return self._w(name)
        raise AttributeError(name)

    def close(self):
        pass


def prob_row(tf, up, dn, day=date(2027, 1, 1)):
    r = SimpleNamespace(**{f: None for f in stocks.PROB_FIELDS})
    r.timeframe, r.score_date, r.mv_up_pct, r.mv_dn_pct, r.mv_conf, r.mv_up_came_true, r.mv_dn_came_true = tf, day, up, dn, 60, 58, 57
    return r


current = {"db": FakeSession()}
app = FastAPI()
app.add_middleware(ETagMiddleware)
app.include_router(stocks.router)
app.dependency_overrides[get_db] = lambda: current["db"]
app.dependency_overrides[auth.get_current_user] = lambda: current.get("user", "user-one")
bare = FastAPI()
bare.include_router(stocks.router)
bare.dependency_overrides[get_db] = lambda: current["db"]

# ====================================================================================== 2. GET /stocks/{symbol}/probability
print("--- 2. GET /stocks/{symbol}/probability: base_close, base_date and the two levels (rule 72b-c)")
with TestClient(app) as c:
    stocks._prob_cache.clear()
    current["db"] = FakeSession([(prob_row("long", 17.9, 12.3), 1234.55), (prob_row("short", 4.2, 3.7), 1234.55), (prob_row("medium", None, None), 1234.55)])
    r = c.get("/stocks/abc/probability")
    b = r.json()
    tf = {t["timeframe"]: t for t in b["timeframes"]}
    check("200 with base_close 1234.55 and base_date = score_date at the top level; Short 4.2 / 3.7 -> 1286.4 / 1188.85",
          r.status_code == 200 and b["base_close"] == 1234.55 and b["base_date"] == "2027-01-01" == b["score_date"]
          and tf["short"]["mv_up_price"] == 1286.4 and tf["short"]["mv_dn_price"] == 1188.85)
    check("rows keep the Short, Medium, Long order and every stored field; a row with no move sizes has null levels",
          [t["timeframe"] for t in b["timeframes"]] == ["short", "medium", "long"] and set(stocks.PROB_FIELDS) <= set(tf["short"])
          and tf["medium"]["mv_up_price"] is None and tf["medium"]["mv_dn_price"] is None
          and (tf["long"]["mv_up_price"], tf["long"]["mv_dn_price"]) == PL.levels(1234.55, 17.9, 12.3))
    sql = current["db"].sql
    check("ONE query reads the rows and the close: the latest date as a sub-query and the stored daily close (stock_candles, 'D') on the row's own "
          "score_date, IST midnight to the next IST midnight",
          len(sql) == 1 and "stock_probability_daily" in sql[0] and "stock_candles" in sql[0] and "max(stock_probability_daily.score_date)" in sql[0]
          and "stock_candles.stock_symbol = stock_probability_daily.stock_symbol" in sql[0] and "timezone(" in sql[0]
          and "stock_candles.timeframe = " in sql[0] and "ORDER BY stock_candles.date DESC" in sql[0])
    current["db"] = FakeSession([])
    r2 = c.get("/stocks/ABC/probability")
    check("the 10-minute memory copy carries the new fields (a second read makes no query and gives the same body)",
          r2.status_code == 200 and r2.json() == b and current["db"].sql == [])
    stocks._prob_cache.clear()
    current["db"] = FakeSession([(prob_row("short", 3.5, 3.5), None), (prob_row("long", 3.5, 3.5), None)])
    b3 = c.get("/stocks/NOCANDLE/probability").json()
    check("no daily candle on score_date: base_close, base_date, mv_up_price and mv_dn_price are all null; the sizes stay",
          b3["base_close"] is None and b3["base_date"] is None
          and all(t["mv_up_price"] is None and t["mv_dn_price"] is None and t["mv_up_pct"] == 3.5 for t in b3["timeframes"]))
    current["db"] = FakeSession([(prob_row("short", 3.5, 3.5), 100.0)])
    b4 = c.get("/stocks/HUNDRED/probability").json()
    check("100.00 with 3.5 / 3.5 -> 103.5 / 96.5 through the endpoint", b4["timeframes"][0]["mv_up_price"] == 103.5 and b4["timeframes"][0]["mv_dn_price"] == 96.5)
    current["db"] = FakeSession([])
    check("a stock with no rows is still a 404", c.get("/stocks/NONE/probability").status_code == 404)
    check("the probability read writes nothing", all(not s.writes for s in [current["db"]]))

# ====================================================================================== 3. GET /stocks/{symbol}/live-price
print("--- 3. GET /stocks/{symbol}/live-price (rule 72e)")
UTC = timezone.utc
TOKENS = {"TCS": "11536"}
CREDS = AngelCredentials("CLIENT1", "PIN-SECRET-123", "KEY-SECRET-456", "JBSWY3DPEHPK3PXP")


class FakeAngel:
    """Stands in for the Angel One HTTP API: records every request."""

    def __init__(self):
        self.calls, self.quote_status = [], 200

    async def post(self, url, headers, body, timeout):
        self.calls.append(url)
        if url.endswith(LOGIN_PATH):
            return 200, {"status": True, "data": {"jwtToken": "JWT-SECRET-XYZ"}}
        if self.quote_status != 200:
            return self.quote_status, {"status": False}
        return 200, {"status": True, "data": {"fetched": [{"ltp": 3520.5, "close": 3500.0, "exchFeedTime": "02-Jan-2027 14:00:00"}]}}

    def quotes(self):
        return [u for u in self.calls if u.endswith("/quote/")]


def real_client(angel, creds=CREDS, cache=None, limiter=None, breaker=None):
    cache = cache or InProcessValueCache()
    limiter = limiter or InProcessLimiter()
    client = AngelQuoteClient(lambda s: TOKENS.get(s), cache, limiter, breaker or CircuitBreaker("angel_one", cache), post=angel.post, credentials=creds)
    return SharedLive(limiter, cache, client)


class FakeQuoteClient:
    def __init__(self, delay=0.0, fail=None):
        self.delay, self.fail, self.calls, self.http_calls = delay, fail, 0, 0

    def configured(self):
        return True

    async def quote(self, symbol):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise ProviderUnavailable(self.fail)
        self.http_calls += 1
        return LiveQuote(symbol, 101.25, 100.0, "2027-01-02T14:00:00+05:30")


shared = {"live": None}
stocks._live_shared = lambda: shared["live"]
ERR = "Live price is not available right now."

with TestClient(app) as c, TestClient(bare) as nb:
    current["db"] = FakeSession(known=True)
    r = nb.get("/stocks/TCS/live-price")
    check("401 without a token (the real get_current_user)", r.status_code == 401)

    angel = FakeAngel()
    shared["live"] = real_client(angel)
    r = c.get("/stocks/TCS/live-price")
    check("switch STOCK_LIVE_PRICE_ENABLED off (default): 503 not_configured, the message names no setting, no provider call",
          r.status_code == 503 and r.json() == {"code": "not_configured", "message": ERR} and not angel.calls)

    os.environ["STOCK_LIVE_PRICE_ENABLED"] = "1"
    shared["live"] = real_client(angel, creds=None)
    r = c.get("/stocks/TCS/live-price")
    check("switch on but no Angel One credentials: 503 not_configured, no provider call",
          r.status_code == 503 and r.json() == {"code": "not_configured", "message": ERR} and not angel.calls)

    angel = FakeAngel()
    live = real_client(angel)
    shared["live"] = live
    db = FakeSession(known=True)
    current["db"] = db
    r = c.get("/stocks/tcs/live-price")
    body = r.json()
    check("200 from the reused Angel One client: {symbol, price, as_of +05:30, market_open bool, source live:angel_one}",
          r.status_code == 200 and set(body) == {"symbol", "price", "as_of", "market_open", "source"} and body["symbol"] == "TCS"
          and body["price"] == 3520.5 and body["as_of"] == "2027-01-02T14:00:00+05:30" and isinstance(body["market_open"], bool)
          and body["source"] == "live:angel_one" and len(angel.quotes()) == 1)
    check("Cache-Control: private, no-store, and no ETag (the ETag middleware leaves this path alone)",
          r.headers.get("cache-control") == "private, no-store" and "etag" not in {k.lower() for k in r.headers})
    r2 = c.get("/stocks/TCS/live-price")
    q_chat = asyncio.run(live.quote.quote("TCS"))
    check("a second tap and a chat price question share the one quote cache entry (key quote:TCS): no new provider call",
          r2.status_code == 200 and r2.json()["price"] == 3520.5 and q_chat.price == 3520.5 and len(angel.quotes()) == 1)
    check("no table is written by the request (write count 0); the only SQL is the symbol_mapping read",
          db.writes == [] and db.sql and all(s.lstrip().upper().startswith("SELECT") and "symbol_mapping" in s for s in db.sql))

    current["db"] = FakeSession(known=False)
    r = c.get("/stocks/NOSUCH/live-price")
    check("404 not_found for a symbol not in symbol_mapping", r.status_code == 404 and r.json() == {"code": "not_found", "message": "Stock not found."})

    current["db"] = FakeSession(known=True)
    angel = FakeAngel()
    angel.quote_status = 500
    shared["live"] = real_client(angel)
    r = c.get("/stocks/TCS/live-price")
    check("provider error: 503 live_price_unavailable", r.status_code == 503 and r.json() == {"code": "live_price_unavailable", "message": ERR})

    cache = InProcessValueCache()
    br = CircuitBreaker("angel_one", cache)
    for _ in range(5):
        asyncio.run(br.failure())
    angel = FakeAngel()
    shared["live"] = real_client(angel, cache=cache, breaker=br)
    r = c.get("/stocks/TCS/live-price")
    check("circuit open (the chat's breaker, 5 failures): 503 live_price_unavailable with no provider call",
          r.status_code == 503 and r.json()["code"] == "live_price_unavailable" and not angel.calls)

    angel = FakeAngel()
    shared["live"] = real_client(angel)
    TOKENS.pop("TCS")
    r = c.get("/stocks/TCS/live-price")
    TOKENS["TCS"] = "11536"
    check("no instrument for the stock: 503 live_price_unavailable", r.status_code == 503 and r.json()["code"] == "live_price_unavailable")

    from agent import chat_config as _cc
    old_t = _cc.STOCK_LIVE_PRICE_TIMEOUT_SECONDS
    check("the time cap is 4 s", old_t == 4.0)
    _cc.STOCK_LIVE_PRICE_TIMEOUT_SECONDS = 0.05
    slow = FakeQuoteClient(delay=0.5)
    shared["live"] = SharedLive(InProcessLimiter(), InProcessValueCache(), slow)
    r = c.get("/stocks/TCS/live-price")
    _cc.STOCK_LIVE_PRICE_TIMEOUT_SECONDS = old_t
    check("the time cap passed: 503 live_price_unavailable", r.status_code == 503 and r.json()["code"] == "live_price_unavailable")

    fq = FakeQuoteClient()
    shared["live"] = SharedLive(InProcessLimiter(), InProcessValueCache(), fq)
    codes = [c.get("/stocks/TCS/live-price").status_code for _ in range(31)]
    r = c.get("/stocks/TCS/live-price")
    check("per-user limit: 30 per minute, then 429 rate_limited with Retry-After and the spec's message",
          codes[:30] == [200] * 30 and codes[30] == 429 and r.status_code == 429 and "retry-after" in {k.lower() for k in r.headers}
          and r.json() == {"code": "rate_limited", "message": "Too many checks. Please try again in a minute."} and fq.calls == 30)
    current["user"] = "user-two"
    check("... the limit is per user (another user is not blocked)", c.get("/stocks/TCS/live-price").status_code == 200)
    current["user"] = "user-one"
    half = InProcessLimiter(factor=0.5)
    shared["live"] = SharedLive(half, InProcessValueCache(), FakeQuoteClient())
    codes = [c.get("/stocks/TCS/live-price").status_code for _ in range(16)]
    check("... at half the cap (15) when Key Value is unreachable (the limiter's cap factor)", codes[:15] == [200] * 15 and codes[15] == 429)
    os.environ.pop("STOCK_LIVE_PRICE_ENABLED", None)

src = open(stocks.__file__, encoding="utf-8").read()
check("the endpoint builds no second Angel One client (it uses agent.live_quote.shared_live; the chat runtime uses the same)",
      "AngelQuoteClient(" not in src and "shared_live" in src
      and "shared_live()" in open(os.path.join(HERE, "agent", "chat_runtime.py"), encoding="utf-8").read()
      and "AngelQuoteClient(" not in open(os.path.join(HERE, "agent", "chat_runtime.py"), encoding="utf-8").read())

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print(" -", f)
    sys.exit(1)
print("ALL CHECKS PASSED")
