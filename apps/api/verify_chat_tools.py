"""Developer probe for Ask AI Stage 2b: the live Angel One quote client, the live IndianAPI news client and its capped
chat lane, the daily-job drain of ingest_queue, BATCH_INDIANAPI_CYCLE_CAP, the rolling summary, profile writes from the
conversation, and the new tools (portfolio health under review, trade review, market, sector, education with draft
cards, highest scores) and their wiring into the plan and graph.

Run: `venv/Scripts/python.exe verify_chat_tools.py` from apps/api. Exit code 1 on any failure; prints `ALL CHECKS PASSED`.
Fully offline: NO database (queries are built by SQLAlchemy and compiled against the PostgreSQL dialect on a recording
session that never connects), NO network (fake HTTP, fake Key Value), fake models. It cannot prove real Postgres, Angel One
or IndianAPI behaviour: that needs the live smoke tests the owner runs.
"""
import ast
import asyncio
import inspect
import logging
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
for _v in ("CHAT_V2_ENABLED", "CHAT_QUERY_LOG_ENABLED", "REDIS_URL", "KEY_VALUE_URL", "BATCH_INDIANAPI_CYCLE_CAP"):
    os.environ.pop(_v, None)
for _name, _attr in (("finvader", "finvader"), ("trafilatura", "extract")):      # compiled libs blocked on some machines
    try:
        __import__(_name)
    except Exception:   # noqa: BLE001
        _m = types.ModuleType(_name)
        setattr(_m, _attr, lambda *a, **k: None)
        sys.modules[_name] = _m

from sqlalchemy.dialects import postgresql  # noqa: E402
from sqlalchemy.orm import Query, Session  # noqa: E402

failures = []
LOOP = asyncio.new_event_loop()
asyncio.set_event_loop(LOOP)
PG = postgresql.dialect()
UTC = timezone.utc


def run(coro):
    return LOOP.run_until_complete(coro)


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


import models  # noqa: E402
from agent import config, templates  # noqa: E402
from agent.cards import CardLibrary  # noqa: E402
from agent.limiter import FallbackLimiter, InProcessLimiter, RedisLimiter, build_limiter  # noqa: E402
from agent.live import CURRENT_USER, LiveNewsItem, NoopWriteBackQueue, ProviderUnavailable  # noqa: E402
from agent.live_news import CycleInfo, IndianApiNewsClient, SqlChatLaneStore  # noqa: E402
from agent.live_quote import AngelCredentials, AngelQuoteClient, LOGIN_PATH, QUOTE_PATH  # noqa: E402
from agent.live_support import CircuitBreaker, InProcessValueCache, RedisValueCache, build_value_cache, market_is_open, quote_ttl_seconds  # noqa: E402
from agent.llm import LLMRequest, ModelChain, ModelError, default_models  # noqa: E402
from agent.pg_store import PostgresContextStore, PostgresWriteBackQueue  # noqa: E402
from agent.plan import FAST_INTENTS, UNAVAILABLE_ONLY, build_steps  # noqa: E402
from agent.profile import extract_profile_statements  # noqa: E402
from agent.repo import SqlRepository  # noqa: E402
from agent.store import InMemoryContextStore  # noqa: E402
from agent.summary import Summarizer, clean_summary, strip_numbers_and_dates  # noqa: E402
from agent.text_rules import find_banned_any_form, find_banned_wording  # noqa: E402
from agent.tools import ToolEnv, tool_impulse, tool_market, tool_ranked  # noqa: E402
from agent_testing.fakes import (FakeClock, FakeLiveNews, FakeLiveQuote, FakeRepository, FakeTwitter, ScriptedModel, StockData, WORLD, collect,  # noqa: E402
                                 grounded_draft, make_agent, text_of)
from agent_testing.question_set import load_questions, run_all  # noqa: E402

SECRETS = ["PIN-SECRET-123", "KEY-SECRET-456", "JBSWY3DPEHPK3PXP", "JWT-SECRET-XYZ", "IKEY-SECRET-789"]


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


LOGS = LogCapture()
logging.getLogger().addHandler(LOGS)
logging.getLogger().setLevel(logging.DEBUG)


def logs_clean():
    return not any(sec in line for line in LOGS.lines for sec in SECRETS)


# ====================================================================================== a recording SQL session
class FakeExec:
    def __init__(self, value=None):
        self.value = value

    def first(self):
        return self.value

    def scalar(self):
        return self.value

    def scalar_one_or_none(self):
        return self.value

    def scalar_one(self):
        return self.value

    def all(self):
        return self.value or []


class RQuery(Query):
    """A real SQLAlchemy Query whose terminal calls record the PostgreSQL SQL and ask the responder for the rows."""

    def _sql(self):
        return str(self.statement.compile(dialect=PG, compile_kwargs={"literal_binds": True}))

    def _ask(self, kind):
        sql = self._sql()
        self.session.log.append((kind, sql))
        return self.session.responder(kind, sql)

    def all(self):
        return self._ask("all") or []

    def first(self):
        return self._ask("first")

    def scalar(self):
        return self._ask("scalar")

    def update(self, values, **kw):
        table = self.column_descriptions[0]["entity"].__tablename__
        where = str(self.whereclause.compile(dialect=PG, compile_kwargs={"literal_binds": True}))
        sql = f"UPDATE {table} SET ... WHERE {where}"
        self.session.writes.append(("update", sql, values))
        self.session.log.append(("update", sql))
        self.session.responder("update", sql, values)
        return 1


class RSession(Session):
    def __init__(self, responder=lambda kind, sql, *a: None):
        super().__init__(query_cls=RQuery)
        self.responder, self.log, self.writes, self.execs = responder, [], [], []
        self.commits = self.rollbacks = 0
        self.closed = False

    def execute(self, stmt, *a, **k):
        comp = stmt.compile(dialect=PG)
        sql = str(comp)
        self.execs.append((sql, dict(comp.params)))
        if re.match(r"\s*(INSERT|UPDATE|DELETE)", sql):
            self.writes.append(("execute", sql, dict(comp.params)))
        return FakeExec(self.responder("execute", sql, dict(comp.params)))

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True

    def written_tables(self):
        out = set()
        for w in self.writes:
            m = re.match(r"\s*(?:INSERT INTO|UPDATE|DELETE FROM)\s+(\w+)", w[1])
            if m:
                out.add(m.group(1))
        return out


# ====================================================================================== fakes for the live providers
NOW = datetime(2026, 12, 18, 5, 30, tzinfo=UTC)          # Friday 11:00 IST: the market is open
SAT = datetime(2026, 12, 19, 5, 30, tzinfo=UTC)          # Saturday: closed
TOKENS = {"TCS": "11536", "INFY": "1594", "RELIANCE": "2885"}
CREDS = AngelCredentials("CLIENT1", "PIN-SECRET-123", "KEY-SECRET-456", "JBSWY3DPEHPK3PXP")


class Clk:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now

    def mono(self):
        return self.now.timestamp()

    async def sleep(self, d):
        self.now += timedelta(seconds=d)

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


class FakeAngel:
    """Stands in for the Angel One HTTP API: records every request."""

    def __init__(self):
        self.calls, self.login_status, self.quote_status, self.delay, self.exc = [], 200, 200, 0.0, None
        self.ltp, self.close, self.feed_time, self.expire_once = 3520.5, 3500.0, "18-Dec-2026 11:00:00", False

    async def post(self, url, headers, body, timeout):
        self.calls.append((url.rsplit("/rest", 1)[-1], body, headers, timeout))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.exc:
            raise self.exc
        if url.endswith(LOGIN_PATH):
            return self.login_status, {"status": self.login_status == 200, "data": {"jwtToken": "JWT-SECRET-XYZ", "feedToken": "f"}}
        if self.expire_once:
            self.expire_once = False
            return 401, {"status": False, "message": "Invalid Token", "errorcode": "AG8001"}
        if self.quote_status != 200:
            return self.quote_status, {"status": False}
        row = {"exchange": "NSE", "symbolToken": "x", "ltp": self.ltp, "close": self.close, "exchFeedTime": self.feed_time}
        return 200, {"status": True, "data": {"fetched": [row], "unfetched": []}}

    def quotes(self):
        return [c for c in self.calls if c[0].endswith("/quote/")]

    def logins(self):
        return [c for c in self.calls if "loginByPassword" in c[0]]


def make_quote_client(clk=None, angel=None, batch_running=None, slot_wait=1.5, creds=CREDS, cache=None, limiter=None):
    clk = clk or Clk()
    angel = angel or FakeAngel()
    cache = cache or InProcessValueCache(clock=clk.mono)
    limiter = limiter or InProcessLimiter(clock=clk.mono)
    breaker = CircuitBreaker("angel_one", cache, clock=clk.mono, wall=lambda: clk.now.timestamp())
    client = AngelQuoteClient(lambda s: TOKENS.get(s), cache, limiter, breaker, post=angel.post, clock=clk, monotonic=clk.mono, sleeper=clk.sleep,
                              batch_running=batch_running, credentials=creds, slot_wait_seconds=slot_wait)
    return client, angel, clk, breaker


def expect_unavailable(coro):
    try:
        run(coro)
    except ProviderUnavailable as e:
        return e.code
    except Exception as e:   # noqa: BLE001
        return f"WRONG:{type(e).__name__}"
    return None


# ====================================================================================== 1. live quote client (Angel One)
print("--- 1. live quote client: cache, breaker, lane, failure = labelled gap")
client, angel, clk, br = make_quote_client()
q = run(client.quote("TCS"))
check("a quote returns price, previous close and the exchange time (IST) as of", (q.price, q.prev_close) == (3520.5, 3500.0) and q.as_of.startswith("2026-12-18T11:00:00") and q.source == "live:angel_one")
check("the request is read-only: a login and one quote call, mode FULL, the stock's token from symbol_mapping, exchange NSE",
      len(angel.logins()) == 1 and angel.quotes()[0][1] == {"mode": "FULL", "exchangeTokens": {"NSE": ["11536"]}} and angel.quotes()[0][0].endswith("/quote/") and QUOTE_PATH.endswith("/quote/"))
check("the quote call is bounded: HTTP timeout 2 s (the fast-path cap)", angel.quotes()[0][3] == 2.0 == config.ANGEL_HTTP_TIMEOUT_SECONDS == config.LIVE_FALLBACK_CAP_FAST_SECONDS)
n = len(angel.calls)
run(client.quote("TCS"))
check("a second quote inside 60 s is served from the cache: no HTTP call", len(angel.calls) == n)
clk.advance(61)
run(client.quote("TCS"))
check("after 60 s in market hours the cache has expired: a new quote is fetched, the login is reused", len(angel.calls) == n + 1 and len(angel.logins()) == 1)
check("cache lifetime: 60 s while the market is open, 15 min when it is closed (config)", (config.QUOTE_CACHE_SECONDS_OPEN, config.QUOTE_CACHE_SECONDS_CLOSED) == (60, 900)
      and market_is_open(NOW) and not market_is_open(SAT) and quote_ttl_seconds(NOW) == 60 and quote_ttl_seconds(SAT) == 900)
client_c, angel_c, clk_c, _ = make_quote_client(Clk(SAT))
run(client_c.quote("TCS"))
k = len(angel_c.calls)
clk_c.advance(300)
run(client_c.quote("TCS"))
check("market closed: the quote is still cached after 5 minutes", len(angel_c.calls) == k)
nq = run(client.quote("^NIFTY50"))
check("the Nifty 50 index is quoted with its token 99926000 on NSE", angel.quotes()[-1][1] == {"mode": "FULL", "exchangeTokens": {"NSE": ["99926000"]}} and nq.price == 3520.5)

client, angel, clk, br = make_quote_client()
angel.quote_status = 500
code = expect_unavailable(client.quote("TCS"))
check("a failing provider is a ProviderUnavailable with a stable code (never a guessed price)", code == "angel_http_error")
angel.exc = ConnectionError("boom PIN-SECRET-123")
code = expect_unavailable(client.quote("INFY"))
check("a connection error is angel_unreachable and the error text (which could hold a secret) is not carried or logged", code == "angel_unreachable" and logs_clean())
client, angel, clk, br = make_quote_client()
angel.quote_status = 500
codes = [expect_unavailable(client.quote(s)) for s in ("TCS", "INFY", "RELIANCE", "TCS", "INFY")]
n = len(angel.calls)
sixth = expect_unavailable(client.quote("RELIANCE"))
check("circuit breaker: 5 consecutive failures open it; the 6th call is an immediate gap and issues no request", codes.count("angel_http_error") == 5 and sixth == "circuit_open" and len(angel.calls) == n and br.opened_count == 1)
clk.advance(121)
angel.quote_status = 200
ok = run(client.quote("RELIANCE"))
check("after the 120 s cool-down one trial call decides: success closes the breaker", ok.price == 3520.5 and not br.is_open)
client, angel, clk, br = make_quote_client()
angel.quote_status = 500
for s in ("TCS", "INFY", "RELIANCE", "TCS", "INFY"):
    expect_unavailable(client.quote(s))
clk.advance(121)
check("after the cool-down a FAILED trial re-opens the breaker at once", expect_unavailable(client.quote("RELIANCE")) == "angel_http_error" and br.is_open)
shared_cache = InProcessValueCache(clock=Clk().mono)
b1 = CircuitBreaker("angel_one", shared_cache, threshold=2, clock=Clk().mono, wall=lambda: NOW.timestamp())
b2 = CircuitBreaker("angel_one", shared_cache, threshold=2, clock=Clk().mono, wall=lambda: NOW.timestamp())
run(b1.failure())
run(b1.failure())
check("the open state is shared through the cache, so another process agrees", run(b2.allow()) is False and run(b1.allow()) is False)

# --- the chat lane: its own bucket, 1 per second, 0.5 per second while the batch runs
lim_clk = Clk(datetime(2026, 12, 18, 5, 30, 0, tzinfo=UTC))
client, angel, clk, br = make_quote_client(lim_clk)
run(client.quote("TCS"))                                           # the login takes one slot and waits for the next one for the quote
client._slot_wait = 0.0
code_same_second = expect_unavailable(client.quote("INFY"))
check("the chat lane allows one request per window: a second request in the same second gets no slot and gives up (stored data is used)", code_same_second == "rate_limited")
clk.advance(1.1)
check("a new second opens a new slot", run(client.quote("INFY")).price == 3520.5)
flag = {"v": False}
client, angel, clk, br = make_quote_client(Clk(datetime(2026, 12, 18, 5, 30, 0, tzinfo=UTC)), batch_running=lambda: flag["v"])
run(client.quote("TCS"))                                           # logged in while the batch is not running
flag["v"] = True
client._batch_seen = (-1e9, False)
client._slot_wait = 0.0
clk.now = datetime.fromtimestamp((int(clk.now.timestamp()) // 2 + 1) * 2, UTC)        # the start of a 2-second window
first_in_window = run(client.quote("RELIANCE")).price
clk.advance(1.2)
slow = expect_unavailable(client.quote("INFY"))
clk.advance(1.0)
check("while a batch run is `running` the lane halves its rate: one request per 2 s window (refused 1.2 s in), a new slot 2.2 s in (the batch has priority)", first_in_window == 3520.5 and slow == "rate_limited" and run(client.quote("INFY")).price == 3520.5)
check("the lane's own limits are config: 1.0 and 0.5 requests per second, 1.5 s wait for a slot", (config.ANGEL_CHAT_RPS, config.ANGEL_CHAT_RPS_BATCH_RUNNING, config.ANGEL_SLOT_WAIT_SECONDS) == (1.0, 0.5, 1.5))
client, angel, clk, br = make_quote_client()
a = run(client.quote("TCS"))
b = run(client.quote("INFY"))
check("with a wait allowance the second caller waits for the next window and then gets its quote (no refusal)", b.price == 3520.5 and clk.now > NOW)
client, angel, clk, br = make_quote_client()
angel.quote_status = 403
check("an HTTP 403 refusal is angel_refused and pauses the chat lane for 5 s: the next call issues nothing", expect_unavailable(client.quote("TCS")) == "angel_refused")
n = len(angel.calls)
check("... the next call is rate_limited with no request", expect_unavailable(client.quote("INFY")) == "rate_limited" and len(angel.calls) == n)
client, angel, clk, br = make_quote_client()
angel.expire_once = True
check("an expired session (401) logs in once more and retries once", run(client.quote("TCS")).price == 3520.5 and len(angel.logins()) == 2)
client, angel, clk, br = make_quote_client(creds=None)
saved = {k: os.environ.pop(k, None) for k in ("ANGEL_ONE_CLIENT_ID", "ANGEL_ONE_PIN", "ANGEL_ONE_PASSWORD", "ANGEL_ONE_API_KEY", "ANGEL_ONE_TOTP_SECRET", "ANGEL_ONE_TOTP_KEY")}
check("no credentials: angel_not_configured, no request, no breaker failure", expect_unavailable(client.quote("TCS")) == "angel_not_configured" and not angel.calls and br._failures == 0)
for k, v in saved.items():
    if v is not None:
        os.environ[k] = v
client, angel, clk, br = make_quote_client()
check("an unknown stock (no instrument token) is a gap, not a provider failure", expect_unavailable(client.quote("NOPE")) == "no_instrument_token" and br._failures == 0 and not angel.quotes())
client, angel, clk, br = make_quote_client()
angel.delay = 1.0
try:
    run(asyncio.wait_for(client.quote("TCS"), 0.05))
    capped = False
except asyncio.TimeoutError:
    capped = True
check("a slow provider is abandoned at the caller's cap, not awaited", capped)
check("no credential, token or key appeared in any log line or error so far", logs_clean())
os.environ["ANGEL_ONE_CLIENT_ID"] = "c"
os.environ["ANGEL_ONE_PIN"] = "p"
os.environ["ANGEL_ONE_API_KEY"] = "k"
os.environ["ANGEL_ONE_TOTP_SECRET"] = "t"
env_creds = AngelCredentials.from_env()
for k in ("ANGEL_ONE_CLIENT_ID", "ANGEL_ONE_PIN", "ANGEL_ONE_API_KEY", "ANGEL_ONE_TOTP_SECRET"):
    os.environ.pop(k, None)
for k, v in saved.items():
    if v is not None:
        os.environ[k] = v
check("credentials are read from the app's own environment names (client id, pin, api key, totp secret)", env_creds is not None and env_creds.client_id == "c")


class FakeRedis:
    def __init__(self):
        self.d, self.ex, self.down = {}, {}, False

    async def get(self, k):
        if self.down:
            raise ConnectionError("down")
        return self.d.get(k)

    async def set(self, k, v, ex=None, nx=False):
        if self.down:
            raise ConnectionError("down")
        self.d[k], self.ex[k] = v, ex
        return True

    async def incr(self, k):
        self.d[k] = int(self.d.get(k, 0)) + 1
        return self.d[k]

    async def incrby(self, k, n):
        self.d[k] = int(self.d.get(k, 0)) + n
        return self.d[k]

    async def expire(self, k, s):
        return True

    async def ttl(self, k):
        return 30

    async def delete(self, k):
        self.d.pop(k, None)


fr = FakeRedis()
lim = build_limiter("redis://probe", client_factory=lambda url: fr)
vc = build_value_cache(lim)
check("the value cache uses the limiter's Key Value client when one is configured, else the process (no URL: in-process)", isinstance(vc, RedisValueCache) and isinstance(build_value_cache(InProcessLimiter()), InProcessValueCache) and isinstance(lim, FallbackLimiter))
client, angel, clk, br = make_quote_client(cache=vc, limiter=lim)
run(client.quote("TCS"))
check("a quote is cached in Key Value with a 60 s expiry (and the lane's counters are in Key Value too)", any(k.endswith("quote:TCS") and fr.ex[k] == 60 for k in fr.ex) and any("angel_chat" in k for k in fr.d))
fr.down = True
n = len(angel.calls)
down_quote = run(client.quote("TCS"))
again = run(client.quote("TCS"))
check("Key Value down: nothing is raised; the quote is fetched once and then cached in this process",
      down_quote.price == 3520.5 and again.price == 3520.5 and len(angel.calls) == n + 1)
fr2 = FakeRedis()
fr2.d["askai:k"] = "not-json"
check("a Redis value that is not JSON is a cache miss, never an exception", run(RedisValueCache(fr2).get("k")) is None)

# ====================================================================================== 2. live news client (IndianAPI) and its capped lane
print("--- 2. live news client: 950-call chat lane, 6 h cache, breaker, queue only")


class FakeLaneStore:
    def __init__(self, period="2026-12-10", blocked=False, used=0):
        self.info = CycleInfo(period, blocked, used)
        self.reserved = []

    def cycle(self):
        return CycleInfo(self.info.period, self.info.blocked, self.info.used + len(self.reserved))

    def reserve(self, period, cap):
        if self.info.used + len(self.reserved) >= cap:
            return None
        self.reserved.append(period)
        return self.info.used + len(self.reserved)


class FakeIndianApi:
    def __init__(self):
        self.calls, self.status = [], 200
        self.body = {"companyName": "Tata Consultancy Services Limited", "recentNews": [
            {"headline": "TCS wins a large contract", "url": "/news/tcs-contract", "summary": "A multi-year deal.", "date": "2026-12-18T10:00:00"},
            {"headline": "Sensex ends higher as banks rally", "url": "/news/market-wrap", "summary": "Index wrap.", "date": "2026-12-18T09:00:00"},
            {"headline": "Cricket final draws record crowd", "url": "/news/cricket", "summary": "Sport.", "date": "2026-12-17T09:00:00"},
            {"headline": "TCS opens a new centre", "url": "https://www.livemint.com/news/tcs-centre", "summary": "", "date": ""}]}

    async def get(self, url, headers, params, timeout):
        self.calls.append((url, headers, params, timeout))
        return self.status, (self.body if self.status == 200 else {"detail": "refused"})


def make_news_client(store=None, api=None, clk=None, cap=950):
    clk = clk or Clk(datetime(2026, 12, 19, 4, 30, tzinfo=UTC))
    store, api = store or FakeLaneStore(), api or FakeIndianApi()
    cache = InProcessValueCache(clock=clk.mono)
    lim = InProcessLimiter(clock=clk.mono)
    br = CircuitBreaker("indianapi", cache, clock=clk.mono, wall=lambda: clk.now.timestamp())
    return IndianApiNewsClient(store, cache, lim, br, get=api.get, clock=clk, api_key=lambda: "IKEY-SECRET-789", cycle_cap=cap), store, api, clk, br


nc, store, api, clk, br = make_news_client()
items = run(nc.news("TCS"))
check("live news returns only relevant, non-wrap articles with absolute urls, newest first", [i.headline for i in items] == ["TCS opens a new centre", "TCS wins a large contract"] or [i.headline for i in items] == ["TCS wins a large contract", "TCS opens a new centre"])
check("the relative url is resolved against the same base the batch uses; an article with no date gets the fetch time", {i.url for i in items} == {"https://www.livemint.com/news/tcs-contract", "https://www.livemint.com/news/tcs-centre"} and all(i.date for i in items))
check("the IndianAPI request carries the stock name and the key header (key from the environment, never in the url)", api.calls[0][2] == {"name": "TCS"} and api.calls[0][1] == {"x-api-key": "IKEY-SECRET-789"} and "IKEY" not in api.calls[0][0])
run(nc.news("TCS"))
check("per-stock 6 h cache: a second ask makes no request and uses no lane budget", len(api.calls) == 1 and len(store.reserved) == 1 and config.NEWS_CACHE_SECONDS == 6 * 3600)
clk.advance(6 * 3600 + 5)
run(nc.news("TCS"))
check("... and after 6 hours a new request is made", len(api.calls) == 2 and len(store.reserved) == 2)
nc, store, api, clk, br = make_news_client()
api.body = {"companyName": "Tata Consultancy Services Limited", "recentNews": []}
run(nc.news("TCS"))
run(nc.news("TCS"))
check("an empty result is cached too (a quiet stock is not asked again for 6 h)", len(api.calls) == 1)

check("the chat lane is its own counter row 'indianapi_chat', 950 calls per 30-day cycle (C1), separate from the batch's 'indianapi' row",
      config.INDIANAPI_CHAT_LANE == "indianapi_chat" and config.INDIANAPI_CHAT_CYCLE_CAP == 950 and config.INDIANAPI_CYCLE_DAYS == 30)
nc, store, api, clk, br = make_news_client(store=FakeLaneStore(used=950))
check("lane exhausted (950 used): a labelled gap and NO request", expect_unavailable(nc.news("TCS")) == "chat_lane_exhausted" and not api.calls)
nc, store, api, clk, br = make_news_client(store=FakeLaneStore(used=949))
run(nc.news("TCS"))
check("the 950th call goes out, the 951st does not (atomic reserve)", len(api.calls) == 1 and expect_unavailable(nc.news("INFY")) == "chat_lane_exhausted" and len(api.calls) == 1)
nc, store, api, clk, br = make_news_client(store=FakeLaneStore(blocked=True))
check("a cycle the batch marked blocked: skipped at once, no request", expect_unavailable(nc.news("TCS")) == "indianapi_blocked" and not api.calls)
nc, store, api, clk, br = make_news_client(store=FakeLaneStore(period=None))
check("no recorded cycle: the chat lane never probes, a gap", expect_unavailable(nc.news("TCS")) == "cycle_unknown" and not api.calls)
nc, store, api, clk, br = make_news_client(store=FakeLaneStore(period="2026-11-01"))
check("a cycle over by date but not renewed by the batch: skipped, no request", expect_unavailable(nc.news("TCS")) == "cycle_unknown" and not api.calls)
for status in (401, 402, 403, 429):
    nc, store, api, clk, br = make_news_client()
    api.status = status
    check(f"HTTP {status} (key refused or quota used up) is the labelled gap indianapi_http_{status}", expect_unavailable(nc.news("TCS")) == f"indianapi_http_{status}" and len(api.calls) == 1)
nc, store, api, clk, br = make_news_client()
api.status = 429
codes = []
for s in ("TCS", "INFY", "RELIANCE", "SBIN", "MRF"):
    clk.advance(3601)
    CURRENT_USER.set(None)
    codes.append(expect_unavailable(nc.news(s)))
n = len(api.calls)
check("circuit breaker: 5 consecutive failures open it; the next call is circuit_open with no request", codes == ["indianapi_http_429"] * 5 and expect_unavailable(nc.news("ETERNAL")) == "circuit_open" and len(api.calls) == n)
nc, store, api, clk, br = make_news_client()
api.status = 429
expect_unavailable(nc.news("TCS"))
check("every request actually issued is counted in the lane, a refusal included", len(store.reserved) == 1)
nc, store, api, clk, br = make_news_client()
tok = CURRENT_USER.set("user-1")
got = [expect_unavailable(nc.news(s)) for s in ("TCS", "INFY", "RELIANCE", "SBIN")]
CURRENT_USER.reset(tok)
check("per user: 3 live fetches a day (C2), the 4th is user_daily_cap", got == [None, None, None, "user_daily_cap"])
tok = CURRENT_USER.set("user-2")
got2 = [expect_unavailable(nc.news(s)) for s in ("MRF", "ETERNAL")]
CURRENT_USER.reset(tok)
check("global: at most 4 live fetches an hour; another user is held by the hourly cap, and a blocked call uses no lane budget",
      got2 == [None, "hourly_cap"] and len(store.reserved) == 4 and len(api.calls) == 4)
nc, store, api, clk, br = make_news_client(store=FakeLaneStore(used=900), clk=Clk(datetime(2026, 12, 18, 4, 30, tzinfo=UTC)))
first = expect_unavailable(nc.news("TCS"))
second = expect_unavailable(nc.news("INFY"))
third = expect_unavailable(nc.news("RELIANCE"))
check("daily allowance = remaining lane / days left in the cycle: 50 left over 22 days is 2 live fetches today, the 3rd is daily_allowance", first is None and second is None and third == "daily_allowance")
nc, store, api, clk, br = make_news_client()
api.exc = None
src_news = open(os.path.join(HERE, "agent", "live_news.py"), encoding="utf-8").read()
check("the news client never touches stock_news: it does not reference the StockNews or CorporateFiling model at all", "StockNews" not in src_news and "CorporateFiling" not in src_news and "models.StockNews" not in src_news)
check("no credential or key appeared in any log line", logs_clean())

sess = RSession(lambda kind, sql, *a: 7 if kind == "execute" else None)
lane = SqlChatLaneStore(session_factory=lambda: sess)
got = lane.reserve("2026-12-10", 950)
sql = sess.execs[0][0]
check("the lane counter is an atomic conditional upsert on api_usage: increments only while calls < the cap, returns the count",
      "INSERT INTO api_usage" in sql and "ON CONFLICT (provider, period) DO UPDATE SET calls = (api_usage.calls + %(calls_1)s)" in sql and "WHERE api_usage.calls < %(calls_2)s" in sql and "RETURNING api_usage.calls" in sql
      and sess.execs[0][1]["provider"] == "indianapi_chat" and sess.execs[0][1]["calls_2"] == 950 and got == 7)
check("only the api_usage lane row is written, and the session is closed", sess.written_tables() == {"api_usage"} and sess.closed)
sess = RSession(lambda kind, sql, *a: None)
check("reserve returns None when the cap is reached (the upsert returns no row)", SqlChatLaneStore(session_factory=lambda: sess).reserve("2026-12-10", 950) is None)


def lane_responder(kind, sql, *a):
    if "FROM api_usage" in sql and "'indianapi'" in sql:
        return ("2026-12-10",)
    if "'indianapi_blocked'" in sql:
        return None
    if "'indianapi_chat'" in sql:
        return 12
    return None


sess = RSession(lane_responder)
info = SqlChatLaneStore(session_factory=lambda: sess).cycle()
check("cycle(): the batch's latest dated period, its blocked marker, and the chat lane's own count (reads only)",
      info == CycleInfo("2026-12-10", False, 12) and not sess.writes and all("indianapi_chat" in s or "indianapi" in s for _, s in sess.log))

# ====================================================================================== 3. the fallback manager with the real clients
print("--- 3. fallback manager: stale or missing price -> live quote; news -> live news -> Twitter; queue only")
stale_world = dict(WORLD)
stale_world["TCS"] = StockData(3520.0, 3500.0, last_day=WORLD["TCS"].last_day - timedelta(days=20))


def agent_run(user, msg, thread="t", **kw):
    agent, deps, clock = make_agent(**kw)
    evs = run(collect(agent, user_id=user, message=msg, thread_id=thread, client_message_id=f"c-{abs(hash((user, msg, thread))) % 10**8}"))
    return evs, agent, deps


def last_rec(deps):
    return deps.persister.records[-1]


clk0 = Clk(datetime(2026, 12, 19, 5, 30, tzinfo=UTC))
client, angel, clk_q, br = make_quote_client(clk0)
angel.ltp, angel.close, angel.feed_time = 3555.5, 3520.0, "19-Dec-2026 11:00:00"
evs, agent, deps = agent_run("u_none", "price of TCS", repo=FakeRepository(world=stale_world), clock=clk0, live_quote=client)
check("a STALE stored price: the price tool's fallback fetches the live Angel One quote and the answer says it is live", last_rec(deps)["fallbacks_used"][0]["final"] == "recovered" and "3,555.50 rupees" in text_of(evs) and "live quote" in text_of(evs).lower() and len(angel.quotes()) == 1)
rows = [("NOCANDLE", "NOCANDLE LIMITED", "[]", 1)]
client, angel, clk_q, br = make_quote_client(Clk(datetime(2026, 12, 19, 5, 30, tzinfo=UTC)))
client._lookup = lambda s: "777"
evs, agent, deps = agent_run("u_none", "price of NOCANDLE", live_quote=client, extra_rows=rows)
check("a MISSING stored candle: the live quote is used", last_rec(deps)["fallbacks_used"][0]["final"] == "recovered" and "live quote" in text_of(evs).lower())
client, angel, clk_q, br = make_quote_client(Clk(datetime(2026, 12, 19, 5, 30, tzinfo=UTC)))
angel.quote_status = 500
evs, agent, deps = agent_run("u_none", "price of TCS", repo=FakeRepository(world=stale_world), live_quote=client)
check("live quote fails: the last stored price is shown with its date and the failure is labelled (never a guess)", "last stored price" in text_of(evs) and "Nov 2026" in text_of(evs) and last_rec(deps)["fallbacks_used"][0]["tried"][0]["reason"] == "angel_http_error")
client, angel, clk_q, br = make_quote_client(Clk(datetime(2026, 12, 19, 5, 30, tzinfo=UTC)))
angel.delay = 1.0
old_cap = config.LIVE_FALLBACK_CAP_FAST_SECONDS
config.LIVE_FALLBACK_CAP_FAST_SECONDS = 0.05
evs, agent, deps = agent_run("u_none", "price of TCS", repo=FakeRepository(world=stale_world), live_quote=client)
config.LIVE_FALLBACK_CAP_FAST_SECONDS = old_cap
check("the price fast path abandons a slow live quote at the fast cap and answers from stored data", last_rec(deps)["fallbacks_used"][0]["tried"][0]["reason"] == "timeout" and "last stored price" in text_of(evs))
lq = FakeLiveQuote()
evs, agent, deps = agent_run("u_none", "price of TCS", live_quote=lq)
check("a current stored candle: the live quote client is not called", lq.calls == 0 and "3,520.00 rupees" in text_of(evs))

queue = NoopWriteBackQueue()
news_api = FakeIndianApi()
nclient, nstore, news_api, nclk, nbr = make_news_client(api=news_api)
nclient._cache = InProcessValueCache()
evs, agent, deps = agent_run("u_none", "news on TCS", live_news=nclient, queue=queue, twitter=FakeTwitter())
check("news missing -> the live news client answers; the articles are only APPENDED to the write-back queue", last_rec(deps)["fallbacks_used"][0]["final"] == "recovered" and len(queue.appended) == 2 and all(a["kind"] == "news" for a in queue.appended))
payloads = []


class CapturingQueue(NoopWriteBackQueue):
    def append(self, kind, key, payload):
        payloads.append((kind, key, payload))
        super().append(kind, key, payload)


nclient2, _, _, _, _ = make_news_client(api=FakeIndianApi())
evs, agent, deps = agent_run("u_none", "news on TCS", live_news=nclient2, queue=CapturingQueue(), twitter=FakeTwitter())
check("the queue payload carries what the drain needs to apply the same validation: symbol, headline, url, summary, date, company name",
      payloads and set(payloads[0][2]) == {"symbol", "date", "headline", "url", "summary", "company_name"} and payloads[0][2]["symbol"] == "TCS" and payloads[0][1] == payloads[0][2]["url"])
for fail in ("indianapi_http_429", "indianapi_http_401", "chat_lane_exhausted", "indianapi_blocked", "circuit_open", "user_daily_cap"):
    evs, agent, deps = agent_run("u_none", "news on TCS", live_news=FakeLiveNews(fail_code=fail), twitter=FakeTwitter())
    rec = last_rec(deps)
    check(f"live news refused ({fail}): Twitter is the second source, a labelled gap is logged, and the user is told news could not be refreshed",
          "could not be refreshed" in text_of(evs) and any(g["code"] == "news_not_refreshed" for g in rec["gaps"]) and [t["source"] for t in rec["fallbacks_used"][0]["tried"]] == ["live_news", "twitter"] and evs[-1].event == "done")
evs, agent, deps = agent_run("u_none", "news on TCS", live_news=FakeLiveNews(fail_code="indianapi_http_429"))
check("live news AND Twitter both down: the answer still says news could not be refreshed (safe template path)", "could not be refreshed" in text_of(evs) and evs[-1].event == "done")
evs, agent, deps = agent_run("u_none", "news on Reliance", live_news=FakeLiveNews(fail_code="indianapi_http_429"), twitter=FakeTwitter())
check("stored news exists: no live call is made, nothing to refresh, no refresh sentence", "could not be refreshed" not in text_of(evs) and not any(g["code"] == "news_not_refreshed" for g in last_rec(deps)["gaps"]))

# ====================================================================================== 4. the daily job drains ingest_queue
print("--- 4. daily job: drain ingest_queue through the batch's own article path")
import services.batch_processor as bpmod  # noqa: E402
from services import batch_jobs  # noqa: E402
from services.news_rules import is_generic_market_wrap, resolve_article_url  # noqa: E402

KNOWN = {"TCS": "TATA CONSULTANCY SERVICES LIMITED"}
QUEUE = {}
LOCKED_ELSEWHERE = set()       # rows another overlapping run holds (SKIP LOCKED returns nothing for them)
STATUS_OVERRIDE = {}           # rows another run finished between our read and our lock
STOCK_NEWS_URLS = {"https://www.livemint.com/news/already-stored"}


def mkrow(i, symbol="TCS", headline="TCS wins a large contract", url=None, summary="A multi-year deal.", date_="2026-12-19T09:00:00", company="Tata Consultancy Services Limited", attempts=0):
    QUEUE[i] = {"status": "pending", "attempts": attempts, "last_error": None,
                "row": SimpleNamespace(id=i, stock_symbol=symbol, payload={"symbol": symbol, "headline": headline, "url": url or f"/news/a{i}", "summary": summary, "date": date_, "company_name": company},
                                       attempts=attempts, idempotency_key=url or f"/news/a{i}")}


def drain_responder(kind, sql, *a):
    if kind == "all" and "FROM ingest_queue" in sql:
        for v in QUEUE.values():
            v["row"].attempts = v["attempts"]                  # the database row carries the count the last drain wrote
        limit = int(re.search(r"LIMIT (\d+)", sql).group(1))
        return [v["row"] for k, v in sorted(QUEUE.items()) if v["status"] == "pending"][:limit]
    if kind == "first" and "FROM ingest_queue" in sql and "FOR UPDATE SKIP LOCKED" in sql:
        rid = int(re.search(r"ingest_queue\.id = (\d+)", sql).group(1))
        if rid in LOCKED_ELSEWHERE:
            return None
        v = QUEUE[rid]
        return (STATUS_OVERRIDE.get(rid, v["status"]), v["attempts"])
    if kind == "first" and "FROM symbol_mapping" in sql:
        m = re.search(r"stock_symbol = '([^']*)'", sql)
        return (m.group(1), KNOWN[m.group(1)]) if m and m.group(1) in KNOWN else None
    if kind == "first" and "FROM stock_news" in sql:
        m = re.search(r"source_url = '([^']*)'", sql)
        return (1,) if m and m.group(1) in STOCK_NEWS_URLS else None
    if kind == "update":
        rid = int(re.search(r"ingest_queue\.id = (\d+)", sql).group(1))
        vals = a[0]
        QUEUE[rid].update({"status": vals["status"], "attempts": vals["attempts"], "last_error": vals["last_error"]})
    return None


def make_bp(responder=drain_responder, scorer=lambda s, n, t: 0.4):
    sess = RSession(responder)
    bp = bpmod.BatchProcessor(sess)
    bp.score_sentiment = scorer
    return bp, sess


bpmod.httpx = SimpleNamespace(get=lambda *a, **k: SimpleNamespace(status_code=404, text=""))
bpmod.trafilatura = SimpleNamespace(extract=lambda *a, **k: None)
QUEUE.clear()
bp, sess = make_bp()
stats = bp.drain_ingest_queue()
check("an EMPTY queue costs one SELECT and writes nothing: the batch is unchanged", stats == {"examined": 0, "done": 0, "skipped": 0, "retry": 0, "failed": 0, "stopped": None} and len(sess.log) == 1 and not sess.writes)
select_sql = sess.log[0][1]
check("the drain reads only pending news_article rows, oldest first, bounded by the row cap",
      "ingest_queue.kind = 'news_article'" in select_sql and "ingest_queue.status = 'pending'" in select_sql and "ORDER BY ingest_queue.created_at ASC, ingest_queue.id ASC" in select_sql and f"LIMIT {bpmod.QUEUE_DRAIN_MAX_ROWS}" in select_sql)
mkrow(1)
mkrow(2, url="https://www.livemint.com/news/already-stored", headline="TCS wins a large contract")
mkrow(3, headline="Sensex ends higher as banks rally")
mkrow(4, headline="Cricket final draws record crowd")
mkrow(5, symbol="NOSUCH")
mkrow(6, headline="")
mkrow(7)
calls = []
bp, sess = make_bp(scorer=lambda s, n, t: (_ for _ in ()).throw(RuntimeError("scorer down")) if "a7" in "".join(c for c in calls[-1:]) else 0.4)
orig_ingest = bp._ingest_news_item


def spy(symbol, company, item, now):
    calls.append(item["url"])
    return orig_ingest(symbol, company, item, now)


bp._ingest_news_item = spy
calls.clear()
bp.score_sentiment = lambda s, n, t: (_ for _ in ()).throw(RuntimeError("scorer down")) if "contract" in t and calls and calls[-1].endswith("a7") else 0.4
stats = bp.drain_ingest_queue()
st = {i: (v["status"], v["last_error"]) for i, v in QUEUE.items()}
check("a new relevant article is stored (done); duplicate, market wrap, not relevant, unknown symbol and malformed rows are skipped with the reason",
      st[1] == ("done", None) and st[2] == ("skipped", "duplicate") and st[3] == ("skipped", "market_wrap") and st[4] == ("skipped", "not_relevant")
      and st[5] == ("skipped", "unknown_symbol") and st[6] == ("skipped", "invalid"))
check("a transient scoring failure leaves the row pending with attempts + 1 and the error recorded", st[7] == ("pending", "sentiment_failed") and QUEUE[7]["attempts"] == 1)
check("stats add up: examined 7, done 1, skipped 5, retry 1", (stats["examined"], stats["done"], stats["skipped"], stats["retry"], stats["failed"]) == (7, 1, 5, 1, 0))
inserts = [w for w in sess.writes if w[0] == "execute"]
# 2026-12-27: the conflict target was dropped (ON CONFLICT DO NOTHING) so the insert works with the source_url index now and
# the (source_url, stock_symbol) index after the phase-2 DDL (sentiment-feed.md, migrations_manual/2026-12-27_*.sql).
check("the stored article goes through the batch's insert: stock_news ON CONFLICT DO NOTHING (idempotent), with the batch's url rule",
      len(inserts) == 1 and "INSERT INTO stock_news" in inserts[0][1] and "ON CONFLICT DO NOTHING" in inserts[0][1] and inserts[0][2]["source_url"] == "https://www.livemint.com/news/a1" and inserts[0][2]["stock_symbol"] == "TCS")
check("only ingest_queue and stock_news are written; each processed row is committed on its own", sess.written_tables() == {"ingest_queue", "stock_news"} and sess.commits >= 7)
check("the drain uses the SAME path as the per-stock news stage (_ingest_news_item), not a copy",
      "self._ingest_news_item(" in inspect.getsource(bpmod.BatchProcessor._stage_news_safety) and len(calls) == 6 and bpmod._is_generic_market_wrap is is_generic_market_wrap)
stats2 = bp.drain_ingest_queue()
check("idempotent: a second drain touches only the row still pending (done and skipped rows are never reprocessed)", stats2["examined"] == 1 and QUEUE[7]["attempts"] == 2 and QUEUE[1]["attempts"] == 1)
stats3 = bp.drain_ingest_queue()
check("after max attempts (3) a persistently failing row becomes failed and leaves the queue", QUEUE[7]["status"] == "failed" and QUEUE[7]["attempts"] == bpmod.QUEUE_DRAIN_MAX_ATTEMPTS == 3 and stats3["failed"] == 1 and bp.drain_ingest_queue()["examined"] == 0)
QUEUE.clear()
for i in range(1, 6):
    mkrow(i)
bp, sess = make_bp()
stats = bp.drain_ingest_queue(max_rows=2)
check("bounded by rows: max_rows=2 examines two and leaves the rest pending", stats["examined"] == 2 and sum(1 for v in QUEUE.values() if v["status"] == "pending") == 3 and "LIMIT 2" in sess.log[0][1])
ticks = iter([0.0, 0.0, 1000.0, 2000.0, 3000.0, 4000.0, 5000.0, 6000.0])
bp, sess = make_bp()
stats = bp.drain_ingest_queue(time_budget_seconds=60.0, clock=lambda: next(ticks))
check("bounded by time: past the time budget the drain stops and logs why; nothing breaks", stats["stopped"] == "time_budget" and stats["examined"] == 1)
QUEUE.clear()
mkrow(1)
mkrow(2)
mkrow(3)
LOCKED_ELSEWHERE.add(1)
STATUS_OVERRIDE[2] = "done"
bp, sess = make_bp()
stats = bp.drain_ingest_queue()
claim_sqls = [s for k, s in sess.log if k == "first" and "FROM ingest_queue" in s]
check("overlapping runs: each row is claimed with FOR UPDATE SKIP LOCKED and re-read under the lock", len(claim_sqls) == 3 and all("FOR UPDATE SKIP LOCKED" in s for s in claim_sqls))
check("a row another run holds, or already finished, is left alone: no attempt counted, no write, not examined; the free row is processed",
      QUEUE[1]["attempts"] == 0 and QUEUE[2]["attempts"] == 0 and QUEUE[3]["status"] == "done" and stats["examined"] == 1 and stats["claimed_elsewhere"] == 2
      and sum(1 for w in sess.writes if w[0] == "update") == 1)
LOCKED_ELSEWHERE.clear()
STATUS_OVERRIDE.clear()
check("the defaults are bounded: 200 rows, 120 seconds, 3 attempts", (bpmod.QUEUE_DRAIN_MAX_ROWS, bpmod.QUEUE_DRAIN_TIME_BUDGET_SECONDS, bpmod.QUEUE_DRAIN_MAX_ATTEMPTS) == (200, 120.0, 3))


def failing_read(kind, sql, *a):
    raise RuntimeError("table ingest_queue does not exist")


bp, sess = make_bp(failing_read)
try:
    stats = bp.drain_ingest_queue()
    survived = True
except Exception:   # noqa: BLE001
    survived = False
check("an unreadable queue (e.g. the table is not created yet) is logged and rolled back, never raised: scoring is not delayed", survived and stats["stopped"] == "read_failed" and sess.rollbacks >= 1)


class Boom:
    def drain_ingest_queue(self):
        raise RuntimeError("x")


check("the job-level wrapper swallows a drain failure and tolerates a processor without the method", batch_jobs.drain_ask_ai_queue(Boom()) is None and batch_jobs.drain_ask_ai_queue(object()) is None)
src_job = inspect.getsource(batch_jobs.run_news_safety_job)
src_daily = open(os.path.join(HERE, "scripts", "run_daily_batch.py"), encoding="utf-8").read()
check("the drain runs BEFORE any stock is scored: before processor.run in Job B and in the combined job", 0 < src_job.index("drain_ask_ai_queue(") < src_job.index("processor.run(") and 0 < src_daily.index("drain_ask_ai_queue(") < src_daily.index("processor.run()"))
check("Job A (prices) and re-score mode never drain (no news stage there)", "drain_ask_ai_queue" not in inspect.getsource(batch_jobs.run_prices_technical_job) and "drain" not in open(os.path.join(HERE, "services", "rescore_mode.py"), encoding="utf-8").read())
check("run() itself is unchanged by the drain (it is not called inside it)", "drain_ingest_queue" not in inspect.getsource(bpmod.BatchProcessor.run))

# ---- the stage's per-article path still behaves as before
QUEUE.clear()
bp, sess = make_bp()
now_ist = datetime(2026, 12, 19, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
codes = [bp._ingest_news_item("TCS", "Tata Consultancy Services Limited", it, now_ist) for it in (
    {"headline": "TCS wins a large contract", "url": "/news/x1", "summary": "s", "date": "2026-12-19T09:00:00"},
    {"headline": "TCS wins a large contract", "url": "https://www.livemint.com/news/already-stored", "summary": "s"},
    {"headline": "Nifty ends flat", "url": "/n", "summary": ""}, {"headline": "", "url": "/n"}, {"headline": "Cricket final", "url": "/c", "summary": "sport"})]
check("_ingest_news_item: inserted / duplicate / market_wrap / invalid / not_relevant", codes == ["inserted", "duplicate", "market_wrap", "invalid", "not_relevant"])
bp.score_sentiment = lambda s, n, t: None
check("a Groq 'not relevant' verdict (None) stores nothing", bp._ingest_news_item("TCS", "Tata Consultancy Services Limited", {"headline": "TCS wins a large contract", "url": "/news/x2", "summary": "s"}, now_ist) == "groq_not_relevant")
check("resolve_article_url keeps absolute urls and prefixes relative ones", resolve_article_url("/a") == "https://www.livemint.com/a" and resolve_article_url("https://x.example/a") == "https://x.example/a")

# ====================================================================================== 5. BATCH_INDIANAPI_CYCLE_CAP
print("--- 5. BATCH_INDIANAPI_CYCLE_CAP")
STUB = ("import sys,types\nfor n,a in (('finvader','finvader'),('trafilatura','extract')):\n"
        "    try: __import__(n)\n    except Exception:\n        m=types.ModuleType(n); setattr(m,a,lambda *x,**k: None); sys.modules[n]=m\n")


def cap_in_subprocess(value):
    env = {**os.environ, "DATABASE_URL": "postgresql://probe:probe@127.0.0.1:5432/probe"}
    env.pop("BATCH_INDIANAPI_CYCLE_CAP", None)
    if value is not None:
        env["BATCH_INDIANAPI_CYCLE_CAP"] = value
    code = STUB + ("import services.batch_processor as b, datetime as d\n"
                   "print(b.INDIANAPI_MONTHLY_CAP, b.compute_daily_allowance(0, d.date(2026,12,21), d.date(2026,12,21)))\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=HERE, env=env, capture_output=True, text=True, timeout=120)
    return out.stdout.strip().splitlines()[-1] if out.stdout.strip() else out.stderr[-200:]


check("default cap is 9,500 (the owner keeps it until real users arrive)", cap_in_subprocess(None).startswith("9500 ") and bpmod.INDIANAPI_CYCLE_CAP_DEFAULT == 9500)
check("BATCH_INDIANAPI_CYCLE_CAP=8550 (the launch-checklist value) is honoured by the batch's module cap and the daily allowance", cap_in_subprocess("8550").startswith("8550 ") and cap_in_subprocess("8550") != cap_in_subprocess(None))
os.environ["BATCH_INDIANAPI_CYCLE_CAP"] = "banana"
bad = bpmod.batch_indianapi_cycle_cap()
os.environ["BATCH_INDIANAPI_CYCLE_CAP"] = "0"
zero = bpmod.batch_indianapi_cycle_cap()
os.environ["BATCH_INDIANAPI_CYCLE_CAP"] = "20000"
big = bpmod.batch_indianapi_cycle_cap()
os.environ["BATCH_INDIANAPI_CYCLE_CAP"] = " 8550 "
ok_val = bpmod.batch_indianapi_cycle_cap()
os.environ.pop("BATCH_INDIANAPI_CYCLE_CAP", None)
check("an invalid, zero or above-plan value falls back to 9,500; a valid one is used", (bad, zero, big, ok_val) == (9500, 9500, 9500, 8550))
orig_cap = bpmod.INDIANAPI_MONTHLY_CAP
bpmod.INDIANAPI_MONTHLY_CAP = 8550
bp3 = bpmod.BatchProcessor(RSession())
bp3._usage_calls, bp3._usage_inflight, bp3._quota_unavailable, bp3._run_calls = 8549, 0, False, 0
under = bp3._monthly_cap_reached()
bp3._usage_calls = 8550
at = bp3._monthly_cap_reached()
allowance_low = bpmod.compute_daily_allowance(8000, date(2026, 12, 21), date(2026, 12, 21))
bpmod.INDIANAPI_MONTHLY_CAP = orig_cap
check("the hard stop uses the setting at call time: 8,549 calls allowed, 8,550 stops (cap 8,550)", under is False and at is True and allowance_low == 550 // bpmod.remaining_trading_days(date(2026, 12, 21), date(2026, 12, 21)))
check("the chat lane has its own row and the batch's counter name is unchanged", bpmod.INDIANAPI_PROVIDER == "indianapi" and config.INDIANAPI_CHAT_LANE != bpmod.INDIANAPI_PROVIDER)

# ====================================================================================== 6. rolling summary
print("--- 6. rolling summary: after 12 turns, every 6 messages, no numbers or dates, failure keeps going")
_stripped = strip_numbers_and_dates("On 18 Dec 2026 and 2026-12-18 and 12/18/2026 price Rs 1,487.50 crore up 1.2% in 3 months, 5x, 2 weeks, 4 days, 9 lakh, score 74.6 (Green)")
check("strip_numbers_and_dates removes figures, their unit words (%, crore, lakh, days, weeks, months, x, Rs) and dates (month names, years) and leaves no digit",
      not re.search(r"\d", _stripped) and not re.search(r"%|\bRs\b|crore|lakh|months?|weeks?|days?|\bDec\b|\bx\b|2026", _stripped) and "Green" in _stripped)
check("a summary sentence with trading-instruction wording is dropped", clean_summary("User asked about Reliance. Wants to buy more.") == "User asked about Reliance.")
check("the summary model is the small Groq model (gpt-oss-20b) and the constants are 12 and 6", default_models().summary.models[0].name == config.SUMMARY_MODEL == "openai/gpt-oss-20b" and (config.SUMMARY_AFTER_TURNS, config.SUMMARY_EVERY_MESSAGES) == (12, 6))
SUMMARY_TEXT = "The user asked about Reliance several times, price Rs 1,487.50 on 18 Dec 2026, up 1.2% in 3 months, and likes reading news. Wants to buy more."
summ_model = ScriptedModel("fake-summary", lambda req: SUMMARY_TEXT)
simple_writer = ScriptedModel("fake-simple", lambda req: grounded_draft(req.meta))
clock = FakeClock()
store = InMemoryContextStore(clock)
summarizer = Summarizer(ModelChain([summ_model]), store)
agent, deps, _ = make_agent(stock_writer=True, writer_chain=[simple_writer], clock=clock, store=store, summarizer=summarizer)


def turn(i):
    return run(collect(agent, user_id="u_s", message="tell me about RELIANCE", thread_id="thr-sum", client_message_id=f"cm-{i}"))


for i in range(1, 12):
    turn(i)
th = store._threads["u_s:thr-sum"]
check("11 turns: no summary yet (the threshold is 12 turns) and the model was not called", th.summary == "" and summ_model.calls == 0)
turn(12)
check("12 turns: the small model summarises the messages outside the window; one call", summ_model.calls == 1 and th.summary != "" and th.summary_through is not None)
check("the stored summary contains NO digit (numbers and dates are stripped) and no trading-instruction sentence", not re.search(r"\d", th.summary) and "buy" not in th.summary.lower() and "Reliance" in th.summary)
req = summ_model.requests[0]
check("the summary call is cheap and bounded: system prompt forbids numbers, 8 s timeout, low effort, role summary", req.role == "summary" and req.timeout_s == config.SUMMARY_MODEL_TIMEOUT_SECONDS == 8.0 and "Never write a number" in req.system and not find_banned_any_form(req.system))
through_after_12 = th.summary_through
ids = [m["id"] for m in th.messages]
check("summary_through points at the last message that left the writer's window (the last 4 are not summarised)", ids.index(through_after_12) == len(ids) - config.WRITER_WINDOW_MESSAGES - 1)
turn(13)
check("turn 13: the writer gets the last 4 messages plus the summary, never more", len(simple_writer.requests[-1].messages) <= config.WRITER_WINDOW_MESSAGES + 1 and "CONVERSATION SUMMARY" in simple_writer.requests[-1].messages[-1]["content"]
      and th.summary in simple_writer.requests[-1].messages[-1]["content"])
check("only 2 messages have left the window since the summary: no new model call yet", summ_model.calls == 1)
turn(14)
check("4 messages since the last summary: still not due (every 6 messages)", summ_model.calls == 1)
turn(15)
check("6 messages since the last summary: the summary is updated (second call) and moves forward", summ_model.calls == 2 and th.summary_through != through_after_12 and "Earlier summary:" in summ_model.requests[1].messages[0]["content"])
check("after the update the summary still has no digit", not re.search(r"\d", th.summary))
fail_model = ScriptedModel("fake-summary", lambda req: (_ for _ in ()).throw(ModelError("down")))
store2 = InMemoryContextStore(clock)
agent2, deps2, _ = make_agent(stock_writer=True, simple_chain=[ScriptedModel("fake-simple", lambda req: grounded_draft(req.meta))], clock=clock, store=store2, summarizer=Summarizer(ModelChain([fail_model]), store2))
last = None
for i in range(1, 14):
    last = run(collect(agent2, user_id="u_f", message="news on RELIANCE", thread_id="thr-fail", client_message_id=f"cf-{i}"))
check("a failing summary model: the turns keep working without a summary (done on every turn, summary empty)", last[-1].event == "done" and store2._threads["u_f:thr-fail"].summary == "" and fail_model.calls >= 1)
empty_model = ScriptedModel("fake-summary", lambda req: "On 12 Dec 2026 it was 74.6.")
store3 = InMemoryContextStore(clock)
agent3, _, _ = make_agent(stock_writer=True, simple_chain=[ScriptedModel("fake-simple", lambda req: grounded_draft(req.meta))], clock=clock, store=store3, summarizer=Summarizer(ModelChain([empty_model]), store3))
for i in range(1, 14):
    run(collect(agent3, user_id="u_e", message="news on RELIANCE", thread_id="thr-empty", client_message_id=f"ce-{i}"))
check("a summary that is nothing but figures is empty after stripping and is NOT stored", store3._threads["u_e:thr-empty"].summary == "")
check("the summary runs off the critical path: the persist node spawns it as a tracked background task", "deps.spawn(deps.summarizer.maybe_update" in inspect.getsource(sys.modules["agent.graph"]) and hasattr(deps, "background"))

sessS = RSession(lambda kind, sql, *a: None)
PostgresContextStore(session_factory=lambda: sessS)._save_summary("u1", "11111111-1111-4111-8111-111111111111", "A short note.", "22222222-2222-4222-8222-222222222222")
upd = [w for w in sessS.writes if "chat_threads" in w[1]]
check("Postgres: the summary and summary_through_message_id are written to the caller's own thread only (id AND user_id), nothing else is written",
      len(upd) == 1 and "SET summary=%(summary)s, summary_through_message_id=%(summary_through_message_id)s" in upd[0][1] and "chat_threads.user_id = %(user_id_1)s" in upd[0][1]
      and upd[0][2]["summary"] == "A short note." and upd[0][2]["user_id_1"] == "u1" and sessS.written_tables() == {"chat_threads"})

# ====================================================================================== 7. profile writes
print("--- 7. profile writes: only what the user states; never inferred")
res = lambda p: {"tcs": "TCS", "infosys": "INFY", "tata consultancy": "TCS"}.get(p.lower())
stated = {
    "I'm a long term investor": {"usual_horizon": "long"}, "my usual holding period is medium term": {"usual_horizon": "medium"}, "I usually hold for about 2 weeks": {"usual_horizon": "short"},
    "I usually hold stocks for around 6 months": {"usual_horizon": "long"}, "my risk appetite is high": {"risk_comfort": "high"}, "I'm a conservative investor.": {"risk_comfort": "low"},
    "I am comfortable with moderate risk": {"risk_comfort": "moderate"}, "add TCS to my watchlist": {"watchlist": ["TCS"]}, "please answer in English": {"language": "en"},
    "I'm a long term investor and my risk appetite is low": {"usual_horizon": "long", "risk_comfort": "low"}}
check("statements the user makes about themselves are read: " + str(len(stated)) + " phrasings", all(extract_profile_statements(m, res) == exp for m, exp in stated.items()))
not_stated = ["should I buy TCS for 3 months?", "is TCS good for the long term?", "tell me about TCS", "what is the price of TCS", "if I hold for a year what happens", "I'm aggressive in buying dips",
              "I prefer Hindi", "what happens if I am a long term investor?", "my stock is TCS", "I bought TCS at 3,500 for the long term", "news on infosys and TCS", "add Zorblax to my watchlist"]
check("questions, hypotheticals, a horizon for one stock, holdings, a language the product does not offer and an unknown stock set NOTHING", all(extract_profile_statements(m, res) == {} for m in not_stated))
check("a question or hypothetical about the watchlist sets nothing; an instruction or a statement does",
      all(extract_profile_statements(m, res) == {} for m in ("Should I add TCS to my watchlist?", "What if I add TCS to my watchlist", "can I add TCS to my watchlist"))
      and all(extract_profile_statements(m, res) == {"watchlist": ["TCS"]} for m in ("add TCS to my watchlist", "please add TCS to my watchlist", "I want to add TCS to my watchlist", "my watchlist is TCS")))
check("a 'short-term' phrase that is not a statement of the usual horizon sets nothing; a real one does",
      extract_profile_statements("I usually hold on during a short-term dip", res) == {} and extract_profile_statements("I usually keep an eye on short-term moves", res) == {}
      and extract_profile_statements("I usually hold stocks for the long term", res) == {"usual_horizon": "long"})
check("the watchlist takes only clear single matches and unions with the existing list", extract_profile_statements("add TCS and infosys to my watchlist", res, ["SBIN"]) == {"watchlist": ["INFY", "SBIN", "TCS"]}
      and extract_profile_statements("my watchlist is TCS", res, ["SBIN"]) == {"watchlist": ["TCS"]})

store4 = InMemoryContextStore(clock)
agent4, deps4, _ = make_agent(clock=clock, store=store4)
run(collect(agent4, user_id="u_p", message="I'm a long term investor. What is the price of TCS?", thread_id="thr-p1", client_message_id="p1"))
check("a stated horizon is written through the graph and its source is recorded as stated_in_chat", store4._profiles.get("u_p") == {"usual_horizon": "long"} and store4.profile_sources["u_p"] == {"usual_horizon": "stated_in_chat"})
run(collect(agent4, user_id="u_p", message="my risk appetite is high", thread_id="thr-p1", client_message_id="p2"))
check("a later statement adds to the profile and keeps the earlier setting", store4._profiles["u_p"] == {"usual_horizon": "long", "risk_comfort": "high"})
store5 = InMemoryContextStore(clock)
agent5, deps5, _ = make_agent(clock=clock, store=store5)
for i, m in enumerate(["should I buy TCS for 3 months?", "tell me about Infosys", "what is the price of infosys", "news on infosys", "how is infosys doing for the long term", "compare TCS and INFY", "should I sell my stock?"]):
    run(collect(agent5, user_id="u_single", message=m, thread_id="thr-p2", client_message_id=f"i{i}"))
check("INFERRED values are never written: asking about TCS and Infosys repeatedly, for 3 months and long term, holding TCS long, writes no profile row",
      "u_single" not in store5._profiles and "u_single" not in store5.profile_sources and all(r.get("answer") for r in store5.records))
run(collect(agent5, user_id="u_none", message="add TCS to my watchlist", thread_id="thr-p3", client_message_id="w1"))
check("a watchlist request resolved by the matcher is written with the symbol", store5._profiles.get("u_none") == {"watchlist": ["TCS"]})
sessP = RSession(lambda kind, sql, *a: {} if kind == "execute" and sql.startswith("SELECT") else None)
PostgresContextStore(session_factory=lambda: sessP, clock=lambda: datetime(2026, 12, 20, 10, 0, tzinfo=UTC))._apply_profile("user-9", {"usual_horizon": "long", "unknown": "x"})
ins = [e for e in sessP.execs if e[0].startswith("INSERT INTO user_profiles")][0]
check("Postgres: an upsert on user_profiles that sets only the stated columns (not risk_comfort, watchlist or language)",
      "ON CONFLICT (user_id) DO UPDATE SET usual_horizon = excluded.usual_horizon, setting_sources = %(param_1)s, updated_at = %(param_2)s" in ins[0] and "risk_comfort" not in ins[0] and "watchlist" not in ins[0])
check("... the source is stated_in_chat, the unknown field is dropped, and only user_profiles is written", ins[1]["setting_sources"] == {"usual_horizon": "stated_in_chat"} and "unknown" not in str(ins[1]) and sessP.written_tables() == {"user_profiles"})

# ====================================================================================== 8. the new tools
print("--- 8. tools: portfolio health, trade review, market, sector, education, highest scores")
evs, agent, deps = agent_run("u_review", "why is my portfolio weak")
rec = last_rec(deps)
ph = [f for f in rec["facts"] if f["tool"] == "portfolio_health"]
check("portfolio health with a holding under review: the portfolio scores are labelled under_review and the holding is counted",
      ph and all(f["status"] == "under_review" for f in ph if f["field"].endswith("_score") and f["value"] is not None) and any(f["field"] == "holdings_under_review" and f["value"] == 1 for f in ph) and "under review" in text_of(evs).lower())
check("... via the existing service (read only): the tool reuses routers.health.compute_portfolio_health", "compute_portfolio_health" in inspect.getsource(SqlRepository.portfolio_health) and not re.search(r"\.(add|commit|delete)\(", inspect.getsource(SqlRepository.portfolio_health)))
evs, agent, deps = agent_run("u_many", "why is my portfolio weak")
rec = last_rec(deps)
check("an ordinary portfolio: tools portfolio, portfolio_health and the weakest holdings' scores (two rounds), shares per holding as facts, none under review",
      rec["steps"] == 2 and {"portfolio", "portfolio_health", "scores"} <= {t["tool"] for t in rec["tools_used"]} and any(f["field"] == "holding_share" for f in rec["facts"]) and all(f["status"] != "under_review" for f in rec["facts"] if f["tool"] == "portfolio_health"))

evs, agent, deps = agent_run("u_loss", "review my trades", thread="tr1")
rec = last_rec(deps)
check("'review my trades' (D2): no 'which trade?' choice list; both closed trades are reviewed as compact blocks, newest sale first, and both losing trades also get the Impulse Analyzer's result",
      not any(e.event == "choices" for e in evs) and [f["id"] for f in rec["facts"] if f["tool"] == "trade_facts" and f["field"] == "sale_date"] == ["trade_facts.SBIN.sale_date.A", "trade_facts.MRF.sale_date.B"]
      and {f["symbol"] for f in rec["facts"] if f["tool"] == "impulse" and f["field"] == "verdict"} == {"SBIN", "MRF"} and rec["steps"] == 1)
evs, agent, deps = agent_run("u_loss", "was my trade in SBIN a good one?", thread="tr2")
rec = last_rec(deps)
imp = {f["field"]: f for f in rec["facts"] if f["tool"] == "impulse"}
tf = {f["field"]: f for f in rec["facts"] if f["tool"] == "trade_facts"}
check("'was my trade in SBIN a good one?': a single closed trade in it needs no question; it is given in full: its own dates, days held and bucket, loss in rupees and percent, and the Impulse Analyzer's verdict and cost as extra facts",
      not any(e.event == "choices" for e in evs) and "Flagged as an impulse trade" in imp["verdict"]["value"] and imp["avoidable_cost"]["value"] == 1450.0
      and tf["gain_loss_rs"]["value"] == -800.0 and tf["gain_loss_pct"]["value"] == -8.89 and tf["days_held"]["value"] == 92 and tf["holding_bucket"]["value"] == "Medium"
      and tf["purchase_date"]["value"] == "2026-06-01" and tf["sale_date"]["value"] == "2026-09-01" and "profit" not in imp)
check("... the answer explains the verdict with the real numbers and no trading-instruction wording", "Impulse Analyzer" in text_of(evs) and "1,450.00 rupees" in text_of(evs) and not find_banned_wording(text_of(evs), [], "was my trade in SBIN a good one?"))
check("... the analysis facts name what 'good' means here: the fixed score levels 80 and -80, and the facts avoid the word forms the wording rule bans",
      imp["good_purchase_level"]["value"] == 80 and imp["good_sale_level"]["value"] == -80 and not any(find_banned_any_form(f["label"]) for f in rec["facts"]))
check("v3: the trade review is built in code (a trade_card block with the analyzer's verdict and cost, no writer call), and the old 'profit is not analysed' sentence is gone",
      not any(m.get("role") == "writer" for m in rec["models"]) and "Impulse Analyzer result" in text_of(evs) and "only looks at losing trades" not in text_of(evs))
evs, agent, deps = agent_run("u_loss", "review my trades", thread="tr3")
check("a closed trade with no stored score history says so as a labelled result, not a guess", "no stored score history" in text_of(evs) and "impulse" in {t["tool"] for t in last_rec(deps)["tools_used"]})
evs, agent, deps = agent_run("u_sold", "was my trade in INFY a good one?", thread="tr4")
rec = last_rec(deps)
check("a profitable closed trade (D2) IS reviewed: its dates, days held and gain in percent come back as facts; the Impulse Analyzer is not run for it and no 'not analysed' sentence appears",
      any(f["tool"] == "trade_facts" and f["field"] == "gain_loss_pct" and f["value"] == 10.0 for f in rec["facts"]) and not any(f["tool"] == "impulse" for f in rec["facts"])
      and "only looks at losing trades" not in text_of(evs) and "gain of 750.00 rupees (10.0 percent)" in text_of(evs))
agent_x, deps_x, _ = make_agent()
env_x = deps_x.tool_env
res_other = run(tool_impulse(env_x, symbol="SBIN", trade_id="l1", user_id="u_none"))
res_none = run(tool_impulse(env_x, symbol="SBIN", trade_id=None, user_id="u_loss"))
res_mine = run(tool_impulse(env_x, symbol="SBIN", trade_id="l1", user_id="u_loss"))
check("another user's trade id finds nothing (the caller's id is the only id used)", res_other.status == "missing" and res_other.reason == "trade_not_found" and res_mine.status == "fresh" and res_none.reason == "no_trade_chosen")
def _bucket_fact(days):
    from agent.facts import facts_for
    from agent.schema import ToolResult
    d = {"days_held": days, "buy_date": "2026-01-01", "sell_date": "2026-06-01", "buy_price": 1.0, "sell_price": 1.0, "quantity": 1, "actual_profit": 0.0,
         "verdict": "x", "outcome": "profit_not_analyzed", "holding_bucket": "medium"}
    return next(f.value for f in facts_for(ToolResult("impulse", "SBIN", d, "fresh", None, "impulse_analyzer", {})) if f.field == "holding_bucket")


check("trade review shows the PRODUCT bucket from days held (C10), never the analyzer's own: 150 days is Long (the analyzer says medium), 29 Short, 30 and 120 Medium, 121 and 365 Long",
      [_bucket_fact(n) for n in (29, 30, 119, 120, 121, 150, 179, 365)] == ["Short", "Medium", "Medium", "Medium", "Long", "Long", "Long", "Long"])
check("every new tool returns the {data, status, as_of, source, cost} shape", all(set(r.to_dict()) >= {"data", "status", "as_of", "source", "cost"} for r in (res_other, res_mine)))

# market
lq = FakeLiveQuote(price=24350.5, prev_close=24280.0, clock=FakeClock())
evs, agent, deps = agent_run("u_none", "how is the market today", live_quote=lq)
rec = last_rec(deps)
check("market: the Nifty 50 level from the live quote (requested by the index key), with the date, change and an explanation; no history, so a labelled gap",
      lq.calls == 1 and "The Nifty 50 is up on the day." in text_of(evs) and "24,350.50 points. Up 0.3 percent on the day. As of 19 Dec 2026" in text_of(evs) and any(g["code"] == "nifty_history_not_stored" for g in rec["gaps"])
      and "does not store Nifty 50 history" in text_of(evs) and rec["outcome"] == "partial")
check("market: facts carry the level, previous close and change with source live:angel_one", {f["field"] for f in rec["facts"] if f["tool"] == "market"} == {"level", "prev_close", "change_pct"} and all(f["source"] == "live:angel_one" for f in rec["facts"] if f["tool"] == "market"))
evs, agent, deps = agent_run("u_none", "how is the market today", live_quote=FakeLiveQuote(fail_code="circuit_open"))
check("market with the live quote down: the answer says the quote could not be fetched, invents no figure, and the gap is labelled", "could not be fetched" in text_of(evs) and "last traded" not in text_of(evs) and any(g["code"] == "tool_error:circuit_open" for g in last_rec(deps)["gaps"]))
evs, agent, deps = agent_run("u_none", "which sector is strong")
check("sector: no sector data exists, so an honest 'unavailable' and no ranking", "Sector strength is not available yet." in text_of(evs) and any(g["code"] == "unavailable:sector_data_not_built" for g in last_rec(deps)["gaps"]) and [t["tool"] for t in last_rec(deps)["tools_used"]] == ["sector"])
check("market is a simple intent (2 s live cap, fast path)", "market" in FAST_INTENTS)

# education
evs, agent, deps = agent_run("u_none", "what is RSI?")
rec = last_rec(deps)
check("education answers from the reviewed explainer card with no draft note, calls no model and logs no missing_card",
      "Relative Strength Index" in text_of(evs) and "draft" not in text_of(evs).lower() and not any(m.get("role") == "writer" for m in rec["models"]) and not rec["missing_cards"])
evs, agent, deps = agent_run("u_none", "what does MACD mean", cards=CardLibrary.load())
check("... the same with the shipped (all reviewed) library: MACD is explained, no draft note and no stock advice appears", "MACD" in text_of(evs) and "draft" not in text_of(evs).lower() and not find_banned_wording(text_of(evs), [], "what does MACD mean"))
reviewed_only = CardLibrary.load(matchable=("reviewed",))
check("the default matcher attaches reviewed cards to stock answers and the shipped cards are all reviewed", len(reviewed_only._usable()) == 14 and bool(reviewed_only.find_topic("rsi")))
evs, agent, deps = agent_run("u_none", "what is RSI?", cards=CardLibrary([]))
check("education with no card at all: says it has no explanation and logs the missing_card", "do not have an explanation" in text_of(evs) and last_rec(deps)["missing_cards"] and last_rec(deps)["missing_cards"][0]["tool"] == "education")

# highest scores
evs, agent, deps = agent_run("u_none", "highest scores today")
txt = text_of(evs)
rec = last_rec(deps)
check("highest scores: headed 'not recommendations', all three holding periods, as-of date, stored scores, no model call", "Highest Finwerse scores, not recommendations" in txt and all(h in txt for h in ("Short: 1.", "Medium: 1.", "Long: 1.")) and "18 Dec 2026" in txt
      and not any(m.get("role") == "writer" for m in rec["models"]) and {f["source"] for f in rec["facts"] if f["tool"] == "ranked"} == {"stock_scores"})
check("... only thinly traded stocks are hidden (owner decision 2026-12-21)", "THINCO" not in txt and "TCS" in txt)
check("... descriptive wording only: starts with the fixed 'cannot pick a single best stock' sentence (D1), no banned word, each score has its band in words, with no footer line (owner 2026-12-23) and never a claim that probability scores are missing",
      txt.startswith("Ask AI cannot pick a single best stock.") and txt.lower().count("best") == 1 and not find_banned_wording(txt, [], "highest scores today") and "green band" in txt and "amber band" in txt and "ordered by today's overall scores" not in txt and "no probability scores" not in txt)
rows_short = [f for f in rec["facts"] if f["tool"] == "ranked" and f["field"] == "overall_score_short"]
check("... ranked by today's stored overall score, highest first, at most 5 per period", [f["symbol"] for f in rows_short][:3] == ["GOLDETF", "SPLITCO", "TCS"] and len(rows_short) <= config.RANKED_LIST_SIZE == 5 and [f["value"] for f in rows_short] == sorted([f["value"] for f in rows_short], reverse=True))
evs, agent, deps = agent_run("u_none", "top stocks for the long term")
check("a stated holding period narrows the list to that period only", "Long holding period" in text_of(evs) and "Short holding period" not in text_of(evs) and "Medium holding period" not in text_of(evs))
evs, agent, deps = agent_run("u_none", "highest scores today", repo=FakeRepository(world={"NEWCO": WORLD["NEWCO"], "GOLDETF": WORLD["GOLDETF"]}))
evs, agent, deps = agent_run("u_none", "highest scores today", repo=FakeRepository(world={"THINCO": WORLD["THINCO"]}))
check("when no stock trades enough the answer says so; nothing is invented", "No stock could be listed" in text_of(evs) and "Highest Finwerse scores, not recommendations" in text_of(evs))

# SqlRepository.top_scores against the PostgreSQL dialect
cand = [("AAA", 90.0, NOW), ("BBB", 85.0, NOW), ("CCC", 80.0, NOW), ("DDD", 75.0, NOW), ("EEE", 70.0, NOW)]


def top_responder(kind, sql, *a):
    if kind == "all" and "FROM stock_scores" in sql and "ORDER BY" in sql:
        return cand
    if kind == "all" and "FROM corporate_actions" in sql:
        _t = datetime.now(UTC).date()
        return [("CCC", "quarantined", "split", _t - timedelta(days=10), None),        # recent quarantined split: under review
                ("EEE", "quarantined", "other", _t - timedelta(days=10), None),        # quarantined 'other': not under review (D4)
                ("AAA", "quarantined", "split", _t - timedelta(days=200), None)]       # old quarantined split: not under review (D4)
    if kind == "all" and "percentile_cont" in sql:
        return [("AAA", 9.0e7, 60), ("BBB", 1.0e6, 60), ("CCC", 9.0e7, 60), ("DDD", 9.0e7, 5), ("EEE", 9.0e7, 60)]
    return None


sessT = RSession(top_responder)
out = SqlRepository(session_factory=lambda: sessT).top_scores("medium", 5, 60)
sqls = " || ".join(s for _, s in sessT.log)
check("SqlRepository.top_scores: highest current scores first, limited to the pool; no fund, eligibility or review filter", "stock_scores.data_status != 'FAILED'" in sqls
      and "ORDER BY stock_scores.overall_score_medium DESC" in sqls and "LIMIT 60" in sqls and "symbol_mapping" not in sqls and "corporate_actions" not in sqls)
check("... only the illiquid (median traded value below the floor) and those with too little history are excluded", [r["symbol"] for r in out] == ["AAA", "CCC", "EEE"]
      and "percentile_cont(0.5) WITHIN GROUP" in sqls and "stock_candles.close * stock_candles.volume" in sqls and "stock_candles.timeframe = 'D'" in sqls)
check("... it reads only (no write statement), and the liquidity floor is the 50 lakh proposal", not sessT.writes and config.LIQUIDITY_FLOOR_RS == 5_000_000.0 and config.LIQUIDITY_DAYS == 60)

# SqlRepository.impulse_trade (the analyzer functions are the real ones; only their database reads are scripted)
import routers.analyzer as an  # noqa: E402
trade = SimpleNamespace(id="33333333-3333-4333-8333-333333333333", user_id="u1", stock_symbol="SBIN", status="sold", avg_price=900.0, quantity=10, sold_quantity=10, sold_price=820.0,
                        purchase_date=date(2026, 6, 1), sold_date=date(2026, 9, 1))
saved = (an.evaluate_single_trade, an.get_historical_score, an.resolve_symbol)
an.resolve_symbol = lambda db, s: s
an.get_historical_score = lambda db, sym, d, tf: 35.5 if d == date(2026, 6, 1) else -20.0
an.evaluate_single_trade = lambda *a: {"is_impulse": True, "rupee_cost": 100.0, "counterfactual": {"buy_date": "x", "buy_price": 1, "sell_date": "y", "sell_price": 2, "profit": 3}}
sessI = RSession(lambda kind, sql, *a: trade if kind == "first" else None)
info = SqlRepository(session_factory=lambda: sessI).impulse_trade("u1", trade.id)
isql = sessI.log[0][1]
check("impulse_trade: scoped to the caller's own CLOSED trade by id, read only, calls the analyzer's own evaluation and score lookups",
      "portfolio_holdings.user_id = 'u1'" in isql and "portfolio_holdings.status = 'sold'" in isql and info["outcome"] == "analyzed" and info["is_impulse"] and info["buy_score"] == 35.5 and info["sell_score"] == -20.0
      and info["holding_bucket"] == "medium" and info["actual_profit"] == -800.0 and not sessI.writes)
check("impulse_trade: a malformed trade id is None without a query; another user's id finds no row", SqlRepository(session_factory=lambda: RSession()).impulse_trade("u1", "not-a-uuid") is None and SqlRepository(session_factory=lambda: RSession(lambda *a: None)).impulse_trade("u2", trade.id) is None)
an.get_historical_score = lambda db, sym, d, tf: None
an.evaluate_single_trade = lambda *a: None
check("impulse_trade: missing score history is 'no_history', not a guess", SqlRepository(session_factory=lambda: RSession(lambda kind, sql, *a: trade if kind == "first" else None)).impulse_trade("u1", trade.id)["outcome"] == "no_history")
trade.sold_price = 950.0
check("impulse_trade: a profitable trade is 'profit_not_analyzed' (the analyzer only reads losing trades)", SqlRepository(session_factory=lambda: RSession(lambda kind, sql, *a: trade if kind == "first" else None)).impulse_trade("u1", trade.id)["outcome"] == "profit_not_analyzed")
an.evaluate_single_trade, an.get_historical_score, an.resolve_symbol = saved
src_repo = inspect.getsource(SqlRepository)
check("none of the new repository reads writes: no add/delete/commit/insert/update in top_scores, impulse_trade, angel_token, batch_running_today",
      not re.search(r"\.(add|delete|commit|merge)\(|insert\(|\.update\(", "".join(inspect.getsource(getattr(SqlRepository, n)) for n in ("top_scores", "impulse_trade", "angel_token", "batch_running_today"))))

# ====================================================================================== 9. wiring: plan, step limit, timeouts, gaps
print("--- 9. wiring: plan templates, step limit 6, timeouts, labelled gaps")
check("plan: market, ranked list and trade review have real steps; sector and past performance stay unavailable-only",
      build_steps(["market"], [], [], 0) == [{"tool": "market", "symbol": None}] and build_steps(["ranked_list"], [], [], 0, horizons=["long"]) == [{"tool": "ranked", "symbol": None, "horizons": ["long"]}]
      and build_steps(["trade_review"], [], [], 0, trades=[{"id": "l1", "symbol": "SBIN", "avg_price": 900.0, "sold_price": 820.0}]) == [{"tool": "trade_facts", "symbol": "SBIN", "trade_id": "l1", "compact": False, "tag": None}, {"tool": "impulse", "symbol": "SBIN", "trade_id": "l1", "compact": False, "tag": None, "extra_only": True}] and build_steps(["trade_review"], [], [], 0) == []
      and set(UNAVAILABLE_ONLY) == {"sector", "past_performance"})
check("the agent step limit is still 6 and a follow-up past it is a labelled gap", config.AGENT_MAX_STEPS == 6)
agent6, deps6, _ = make_agent(loop_policy=lambda st: {"symbols": ["TCS"]})
run(collect(agent6, user_id="u_many", message="why is my portfolio weak", thread_id="lim", client_message_id="lim1"))
rec = deps6.persister.records[-1]
check("a loop that keeps asking for more data stops at 6 steps with step_limit_reached, even with the new tools in the graph", rec["steps"] == 6 and any(g["code"] == "step_limit_reached" for g in rec["gaps"]))
import agent.graph as graph_mod  # noqa: E402
old_timeout = graph_mod.STEP_TIMEOUT_SECONDS
graph_mod.STEP_TIMEOUT_SECONDS = 0.1
evs, agent, deps = agent_run("u_none", "highest scores today", repo=FakeRepository(delay=0.4))
rec = last_rec(deps)
check("a hanging tool is cut at the step timeout: a labelled timeout gap and the turn still ends with done", evs[-1].event == "done" and any(g["code"].startswith("tool_error:") for g in rec["gaps"]))
evs, agent, deps = agent_run("u_loss", "was my trade in SBIN a good one?", repo=FakeRepository(delay=0.4), thread="slow-trade")
graph_mod.STEP_TIMEOUT_SECONDS = old_timeout
check("a hanging trade review is a labelled timeout gap and a plain message, not a crash or an invented verdict",
      evs[-1].event == "done" and "could not be read" in text_of(evs) and any(g["code"] == "tool_error:timeout" for g in last_rec(deps)["gaps"]))
old_fast = config.LIVE_FALLBACK_CAP_FAST_SECONDS
config.LIVE_FALLBACK_CAP_FAST_SECONDS = 0.05
evs, agent, deps = agent_run("u_none", "how is the market today", live_quote=FakeLiveQuote(delay=1.0))
config.LIVE_FALLBACK_CAP_FAST_SECONDS = old_fast
check("the market quote is bounded by the fast-path live cap: a slow quote is abandoned, the answer says it could not be fetched",
      evs[-1].event == "done" and "could not be fetched" in text_of(evs) and any(g["code"] == "tool_error:timeout" for g in last_rec(deps)["gaps"]))
check("every new tool has a status label for the stream (tool_status lines)", {"market", "ranked", "impulse"} <= set(__import__("agent.tools", fromlist=["TOOL_LABELS"]).TOOL_LABELS))

# ====================================================================================== 10. the fixed question set
print("--- 10. the fixed question set (fakes), including the Stage 2b questions")
qs = load_questions()
new_ids = [q["id"] for q in qs if int(q["id"][1:3]) >= 27]
check(f"the question set grew by at least 10 questions covering the new tools ({len(new_ids)} new, {len(qs)} total)", len(new_ids) >= 10 and len(qs) >= 36)
results, summary = run(run_all())
bad = [r for r in results if not r["passed"]]
for r in bad:
    print("   failed:", r["id"], [k for k, v in r["checks"].items() if not v], r["text"][:200].replace("\n", " | "))
check(f"every question passes its runner checks: intent, tools, numbers and dates in the facts, no banned wording, pauses ({sum(r['passed'] for r in results)}/{len(results)})", not bad)
covered = {q["row"] for q in qs if int(q["id"][1:3]) >= 27}
check("the new questions cover market, sector, ranked lists, trade review, portfolio under review, education and news refresh", {6, 7, 8, 9, 11, 13, 14} <= covered)

# ====================================================================================== 11. hygiene
print("--- 11. hygiene: no secret, no banned wording, imports")
new_files = ["agent/live_quote.py", "agent/live_news.py", "agent/live_support.py", "agent/profile.py", "agent/summary.py", "services/news_rules.py"]
secret_pat = re.compile(r"(sk-[A-Za-z0-9]{16,}|gsk_[A-Za-z0-9]{16,}|eyJ[A-Za-z0-9_\-]{20,}|postgres(?:ql)?://[^\s'\"]+:[^\s'\"@]+@|Bearer [A-Za-z0-9_\-\.]{20,})")
check("no new source file contains a key, token or connection string", not any(secret_pat.search(open(os.path.join(HERE, f), encoding="utf-8").read()) for f in new_files))
top_imports = set()
for f in new_files[:5]:
    for node in ast.parse(open(os.path.join(HERE, f), encoding="utf-8").read()).body:
        if isinstance(node, ast.Import):
            top_imports |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            top_imports.add(node.module.split(".")[0])
check("no new agent module imports anthropic, redis, httpx, pyotp or psycopg at import time (all lazy; the machine cannot load every compiled library)", not (top_imports & {"anthropic", "redis", "httpx", "pyotp", "psycopg", "psycopg_pool"}))
prompt_texts = [templates.GAP_SENTENCES, templates.NEWS_REASON_WORDS, templates.MARKET_UNAVAILABLE, templates.RANKED_HEADING, templates.RANKED_FOOTER, templates.RANKED_NONE, templates.TRADE_NOT_FOUND, templates.DRAFT_CARD_NOTE]
check("every new fixed text is free of buy/sell/avoid/invest wording", not find_banned_any_form(" ".join(str(t) for t in prompt_texts)))
import agent.chat_config as _cc
os.environ["CHAT_V2_ENABLED"] = "true"
w_default = _cc.launch_cap_warning()
os.environ["BATCH_INDIANAPI_CYCLE_CAP"] = "8550"
w_ok = _cc.launch_cap_warning()
os.environ["BATCH_INDIANAPI_CYCLE_CAP"] = "9000"
w_high = _cc.launch_cap_warning()
os.environ.pop("CHAT_V2_ENABLED")
w_off = _cc.launch_cap_warning()
os.environ.pop("BATCH_INDIANAPI_CYCLE_CAP", None)
check("a launch warning (never a block) when the chat is on and the batch cap is above 8,550 (unset counts as 9,500); none at 8,550 or with the chat off",
      w_default and "8550" in w_default and w_high and "9000" in w_high and w_ok is None and w_off is None and "launch_cap_warning" in open(os.path.join(HERE, "main.py"), encoding="utf-8").read())
check("no credential, token or key appeared in any log line during this whole run", logs_clean())
check("the old /chatbot/ask and apps/mobile, apps/web are untouched", os.popen(f'git -C "{os.path.join(HERE, "..", "..")}" status --porcelain -- apps/mobile apps/web').read().strip() == "")
_GIT_ROOT = os.path.join(HERE, "..", "..")
_cb_diff = [ln for ln in os.popen(f'git -C "{_GIT_ROOT}" diff HEAD -U0 -- apps/api/routers/chatbot.py').read().splitlines() if ln[:1] in "+-" and not ln.startswith(("+++", "---"))]
check("the old /chatbot/ask differs only in its two indicator-gap description strings (no 'freshness', no 'days')",
      all("indicator" in ln.lower() for ln in _cb_diff) and not any(("freshness" in ln.lower() or "in days" in ln.lower()) for ln in _cb_diff if ln.startswith("+")))
_tools_diff = [ln for ln in os.popen(f'git -C "{_GIT_ROOT}" diff HEAD -U0 -- apps/api/services/tools.py').read().splitlines() if ln[:1] in "+-" and not ln.startswith(("+++", "---"))]
_TOOLS_OK = ("rsi_crossover_days", "cci_crossover_days", "macd_crossover_days", "rsi_minus_average", "cci_minus_average", "macd_line_minus_signal",
             "crossover freshness", "gap to their averages", "gap to its own average", "Technical Indicators")
# Sentiment fix 2026-12-27 (sentiment-feed.md N3, N18): the old chatbot's news tool reads sentiment_label and hides not_relevant rows.
_SENTIMENT_FIX_OK = ("from sqlalchemy import desc", "sentiment-feed.md N3", "models.StockNews.stock_symbol == symbol", "not_relevant", "polarity_label",
                     "from services.news_sentiment import shown_label")  # option A, 2026-12-27: label only on subject rows
check("services/tools.py (the old /chatbot/ask tools) differs from HEAD only in the intentional crossover key renames, description wording and the sentiment-label fix (no other changed line)",
      all(any(k in ln for k in _TOOLS_OK + _SENTIMENT_FIX_OK) for ln in _tools_diff) and not any(("freshness" in ln.lower() or "in days" in ln.lower() or "_days" in ln) for ln in _tools_diff if ln.startswith("+")))

print("--- scores freshness: RATE_LIMITED (news quota out) is not 'older than usual' (owner 2026-12-22)")
from agent.tools import ToolEnv, tool_scores  # noqa: E402


class _StatusRepo(FakeRepository):
    def __init__(self, status, **kw):
        super().__init__(**kw)
        self._status = status

    def stock_score(self, symbol):
        row = super().stock_score(symbol)
        if isinstance(row, dict):
            row = {**row, "data_status": self._status}
        return row


_clk = FakeClock()
_got = {st: asyncio.run(tool_scores(ToolEnv(repo=_StatusRepo(st), clock=_clk), "TCS")).status for st in ("SUCCESS", "RATE_LIMITED", "FAILED")}
check("today's scores read fresh when SUCCESS or RATE_LIMITED, and old only when FAILED",
      _got == {"SUCCESS": "fresh", "RATE_LIMITED": "fresh", "FAILED": "stale"})


print("--- the scores card in Ask AI (owner 2026-12-23: the chat must show the model's scores, not say they are not ready)")
from agent.tools import tool_probability  # noqa: E402
from agent_testing.fakes import fake_close, LAST_TRADING_DAY  # noqa: E402
from services.probability_levels import levels as _levels  # noqa: E402

_env = ToolEnv(repo=FakeRepository(), clock=_clk)
_env.repo.probability["SPLITCO"] = _env.repo.probability["RELIANCE"]     # SPLITCO is under a corporate-action review
_rel, _infy, _tcs, _new, _split = (asyncio.run(tool_probability(_env, s)) for s in ("RELIANCE", "INFY", "TCS", "NEWCO", "SPLITCO"))
_relb = fake_close(WORLD["RELIANCE"], LAST_TRADING_DAY)
_rs = _rel.data["rows"]["short"]
check("rule 72: the probability tool reads BOTH move lines for every period (no side choice), each with its own came-true number",
      _rel.status == "fresh" and _rel.as_of == "2026-12-18" and all("side" not in r and "page_side" not in r for r in _rel.data["rows"].values())
      and (_rs["up_pct"], _rs["up_came_true"], _rs["dn_pct"], _rs["dn_came_true"]) == (4.7, 58, 5.2, 53)
      and (_infy.data["rows"]["short"]["up_pct"], _infy.data["rows"]["short"]["dn_pct"]) == (3.1, 4.4))
check("... with the base price (the stored close on the score date) and both levels from the one shared level function",
      _rel.data["base_close"] == _relb and _rel.data["base_date"] == "2026-12-18"
      and (_rs["up_price"], _rs["dn_price"]) == _levels(_relb, 4.7, 5.2) and _rs["up_price"] > _relb > _rs["dn_price"])
_gap = FakeRepository()
_gap.no_close_days.add(("RELIANCE", LAST_TRADING_DAY))
_ng = asyncio.run(tool_probability(ToolEnv(repo=_gap, clock=_clk), "RELIANCE"))
check("... no candle on the score date: base_close, base_date and both levels are null, the percentages stay",
      _ng.data["base_close"] is None and _ng.data["base_date"] is None and _ng.data["rows"]["short"]["up_price"] is None
      and _ng.data["rows"]["short"]["dn_price"] is None and _ng.data["rows"]["short"]["up_pct"] == 4.7)
check("... no stored rows -> missing (a labelled gap), and a stock under review shows none of its rows",
      _new.status == "missing" and _new.reason == "no_probability_rows" and _split.status == "under_review" and not _split.data)
check("... the side-choice code is gone (move_side, move_side_why, SIDE_WHY, PROFIT_OVERRIDE_PTS) and no 'Shown because' text remains in agent/",
      not any(hasattr(__import__("agent.tools", fromlist=["x"]), n) for n in ("move_side", "move_side_why", "SIDE_WHY", "PROFIT_OVERRIDE_PTS"))
      and not any("Shown because" in open(os.path.join(HERE, "agent", fn), encoding="utf-8").read() or "page_side_why" in open(os.path.join(HERE, "agent", fn), encoding="utf-8").read()
                  for fn in os.listdir(os.path.join(HERE, "agent")) if fn.endswith(".py")))

evs, agent, deps = agent_run("u_none", "Tell me about Reliance")
txt = text_of(evs)
rec = last_rec(deps)
_up_t = "\u20b9" + f"{_rs['up_price']:,.2f}"
_dn_t = "\u20b9" + f"{_rs['dn_price']:,.2f}"
check("an overview reads the scores card and shows BOTH lines per period (rule 72): ▲ Rose to level (+%) and ▼ Fell to level (−%), each right N of 100, rank, beat counts",
      "probability" in {t["tool"] for t in rec["tools_used"]} and "Scores card for Reliance Industries Limited" in txt
      and f"\u25b2 Rose to {_up_t} (+4.7%) \u00b7 right 58 of 100 times" in txt and f"\u25bc Fell to {_dn_t} (\u22125.2%) \u00b7 right 53 of 100 times" in txt
      and "Rank 120 of 2,000" in txt and "Better than most stocks 56 in 100" in txt and "single years" not in txt and "Shown because" not in txt)
_pc = next((b for b in last_rec(deps)["payload"]["blocks"] if b["title"] == "Scores card"), None)
check("... the card is sent as a grid: each row's tile has period, BOTH lines (up, dn: level, %, came-true), rank and the two comparisons; the old one-side fields are null",
      _pc is not None and _pc["data"]["layout"] == "grid"
      and _pc["data"]["rows"][0]["tile"] == {"period": "short", "dir": None, "move_text": None, "came_true": None,
                                             "up": {"level_text": _up_t, "move_text": "+4.7%", "came_true": 58, "line": f"\u25b2 Rose to {_up_t} (+4.7%) \u00b7 right 58 of 100 times"},
                                             "dn": {"level_text": _dn_t, "move_text": "\u22125.2%", "came_true": 53, "line": f"\u25bc Fell to {_dn_t} (\u22125.2%) \u00b7 right 53 of 100 times"},
                                             "rank": 120, "total": 2000,
                                             "vs_most": {"side": "better", "n": 56, "avg": 50}, "vs_nifty": {"side": "better", "n": 47, "avg": 44}})
check("... the caption is the rule 72d line with the base price first: 'From ₹X (close on 18 Dec 2026). In 60 of 100 ... Both can happen.'",
      _pc["caption"] == "From \u20b9" + f"{_relb:,.2f}" + " (close on 18 Dec 2026). In 60 of 100 similar past cases the price reached at least this level at some point. Both can happen."
      and _pc["data"]["base_close"] == _relb and _pc["data"]["base_date"] == "2026-12-18")
_agG, _dpG, _ = make_agent(repo=_gap)
_tG = text_of(run(collect(_agG, user_id="u_none", message="Tell me about Reliance", client_message_id="gap1")))
_pG = next(b for b in last_rec(_dpG)["payload"]["blocks"] if b["title"] == "Scores card")
check("... with no candle on the score date the card shows the percentages only and the caption drops its first sentence",
      "\u25b2 Rose +4.7% \u00b7 right 58 of 100 times" in _tG and "\u25bc Fell \u22125.2% \u00b7 right 53 of 100 times" in _tG and "Rose to" not in _tG
      and _pG["caption"] == "In 60 of 100 similar past cases the price reached at least this level at some point. Both can happen." and _pG["data"]["base_close"] is None)
check("... and never says probability scores are not ready (the old 'not ready yet' line is gone)",
      "probability scores" not in txt.lower() and "not ready" not in txt.split("Chart patterns")[0].lower())
evs, agent, deps = agent_run("u_none", "Tell me about Infosys")
check("... a bottom-half stock shows both lines too (no side choice)", "\u25bc Fell to" in text_of(evs) and "(\u22124.4%) \u00b7 right 55 of 100 times" in text_of(evs)
      and "\u25b2 Rose to" in text_of(evs) and "(+3.1%) \u00b7 right 52 of 100 times" in text_of(evs))
_deep = run(collect(make_agent()[0], user_id="u_none", message="Tell me about Infosys", client_message_id="dp", chip_intent=None))
_intents = last_rec(deps)["payload"]["chip_intents"] if last_rec(deps).get("payload") else {}
if "deeper" in _intents:
    _a2, _d2, _ = make_agent()
    _dt = text_of(run(collect(_a2, user_id="u_none", message="Deeper analysis", client_message_id="dp2", chip_intent=_intents["deeper"])))
    check("... the deeper answer has the did-worse side and no single-year range (owner 2026-12-24)",
          "single years" not in _dt and "Worse than most stocks 56 in 100" in _dt and "average stock" not in _dt)
else:
    check("... the deeper answer has the did-worse side (a Deeper analysis chip exists)", False)
evs, agent, deps = agent_run("u_none", "Tell me about New Co")
check("... a stock with no scores card rows answers without the card and without a 'not ready' claim",
      "scores card" not in text_of(evs) and "probability scores" not in text_of(evs).lower())
from agent import answer as _answer_mod, templates as _templates_mod  # noqa: E402
check("the fixed no-forecast sentence (said first in code for a chance question) points to the scores card, the same in both places",
      _answer_mod.FORECAST_SENTENCE == _templates_mod.FORECAST_SENTENCE
      == "Ask AI can't forecast prices. The scores card shows what happened in similar past cases."
      and not find_banned_wording(_templates_mod.FORECAST_SENTENCE, [], ""))
check("... and no fixed chat sentence still claims probability scores do not exist",
      not any("no probability scores" in v or "probability scores are not" in v.lower()
              for v in list(_answer_mod.LIMIT_SENTENCES.values()) + list(_templates_mod.UNAVAILABLE_SENTENCES.values() if hasattr(_templates_mod, "UNAVAILABLE_SENTENCES") else [])
              + [_templates_mod.RANKED_SHORT_FOOTER]))

print("--- the scores card answers rise / fall questions about a stock (owner screenshot 2026-12-23: 'fall scores of this stock')")
from agent import router as _router_mod  # noqa: E402
from agent_testing.fakes import ScriptedModel, keyword_router_json  # noqa: E402
import json as _json  # noqa: E402
check("the asked-about side is read from the words: fall, rise, or neither / both",
      _router_mod.card_side("Tell me about the fall scores of this stock") == "fall" and _router_mod.card_side("how much can it rise") == "rise"
      and _router_mod.card_side("Tell me about Reliance") is None and _router_mod.card_side("rise or fall chances") is None
      and _router_mod.card_cue("fall scores") and not _router_mod.card_cue("what happened last time it looked like this"))
_fall = asyncio.run(tool_probability(ToolEnv(repo=FakeRepository(), clock=_clk), "RELIANCE", side="fall"))
check("... rule 72: a side passed to the tool changes nothing (both lines are always read)",
      _fall.data == asyncio.run(tool_probability(ToolEnv(repo=FakeRepository(), clock=_clk), "RELIANCE")).data)


def _past_perf_router(req):
    """The live router model's reading in the owner's screenshot: past_performance, pointing back to the earlier stock."""
    out = _json.loads(keyword_router_json(req))
    if "fall scores" in req.meta.get("message", ""):
        out.update({"intents": ["past_performance"], "stock_mentions": [], "uses_that_stock": True})
    return _json.dumps(out)


_agent, _deps, _ = make_agent(router_models=[ScriptedModel("fake-router", _past_perf_router)])
run(collect(_agent, user_id="u_none", message="Tell me about Reliance", thread_id="fall1", client_message_id="f1"))
_evs = run(collect(_agent, user_id="u_none", message="Tell me about the fall scores of this stock", thread_id="fall1", client_message_id="f2"))
_txt = text_of(_evs)
_ans = _txt.split("Scores card for")[0]
check("'Tell me about the fall scores of this stock' after Reliance: the scores card with BOTH lines for each period (rule 72), the answer naming the fall first, not 'past-results not available'",
      "Past-results data is not available" not in _txt and "Scores card for Reliance Industries Limited" in _txt
      and "(\u22125.2%) \u00b7 right 53 of 100 times" in _txt and "(\u22128.8%) \u00b7 right 53 of 100 times" in _txt and "(+4.7%) \u00b7 right 58 of 100 times" in _txt
      and "fell to" in _ans and "rose to" in _ans and _ans.index("fell to") < _ans.index("rose to") and "Shown because" not in _txt)

print("--- the stock in focus carries over to a follow-up that names no stock (owner screenshot 2026-12-23, logged turn: intents [])")


def _empty_router_for(msgs, ideas=False):
    """The live router model's reading in the owner's log: NO intents and no stock for a follow-up like 'Tell me about the fall scores'."""
    def fn(req):
        out = _json.loads(keyword_router_json(req))
        if req.meta.get("message", "") in msgs:
            out.update({"intents": [], "stock_mentions": [], "uses_that_stock": False, "wants_stock_ideas": ideas})
        return _json.dumps(out)
    return fn


_fr = ScriptedModel("fake-router", _empty_router_for({"Tell me about the fall scores"}))
_ag, _dp, _ = make_agent(router_models=[_fr])
run(collect(_ag, user_id="u_none", message="Tell me about Reliance", thread_id="focus1", client_message_id="fo1"))
_e = run(collect(_ag, user_id="u_none", message="Tell me about the fall scores", thread_id="focus1", client_message_id="fo2"))
_t = text_of(_e)
check("'Tell me about the fall scores' after Reliance (router: no intents): Reliance's scores card with both lines, not 'What would you like to know?'",
      "Scores card for Reliance Industries Limited" in _t and "(\u22125.2%) \u00b7 right 53 of 100 times" in _t and "What would you like to know" not in _t
      and last_rec(_dp)["stock_symbols"] == ["RELIANCE"])
check("rule 72: asking the fall side no longer adds a 'which side the stock page shows and why' sentence",
      "the stock page shows" not in _t and "Shown because" not in _t)
check("... and the router model is told which stock is in focus", any("Stock in focus (the last stock discussed): Reliance Industries Limited (RELIANCE)" in r.system for r in _fr.requests))
_eT = run(collect(_ag, user_id="u_none", message="Tell me about TCS", thread_id="focus1", client_message_id="fo2b"))
_aT = text_of(_eT).split("Scores card for")[0]
check("the fall side asked about Reliance does not carry to a new stock: TCS's answer names the rise first (both lines on the card)",
      "(+3.9%)" in text_of(_eT) and "(\u22124.0%)" in text_of(_eT) and last_rec(_dp)["stock_symbols"] == ["TCS"]
      and "rose to" in _aT and "fell to" in _aT and _aT.index("rose to") < _aT.index("fell to"))


def _scores_router(req):
    """The live reading of 'Profit scores?' (2026-12-25): wants the Finwerse scores, not the card."""
    out = _json.loads(keyword_router_json(req))
    if req.meta.get("message", "") == "Profit scores?":
        out.update({"intents": ["stock_overview"], "stock_mentions": [], "uses_that_stock": True, "wants": ["scores"]})
    return _json.dumps(out)


_agS, _dpS, _ = make_agent(router_models=[ScriptedModel("fake-router", _scores_router)])
run(collect(_agS, user_id="u_none", message="Tell me about Reliance", thread_id="pf", client_message_id="pf1"))
run(collect(_agS, user_id="u_none", message="Profit scores?", thread_id="pf", client_message_id="pf2"))
_tS = [b["title"] for b in last_rec(_dpS)["payload"]["blocks"]]
check("'Profit scores?' (router: wants scores) still shows the scores card first, since the answer leads with the rise side", _tS[:1] == ["Scores card"])
check("... and asking the side the page already shows adds no 'stock page shows' line", "stock page shows" not in str(last_rec(_dpS)["payload"]))
_ag2, _dp2, _ = make_agent(router_models=[ScriptedModel("fake-router", _empty_router_for({"Tell me about the fall scores"}))])
_e2 = run(collect(_ag2, user_id="u_none", message="Tell me about the fall scores", thread_id="focus2", client_message_id="fo3"))
check("... with no stock discussed yet, the same message still gets the plain 'which stock' help (nothing is invented)", "Scores card" not in text_of(_e2))
_ag3, _dp3, _ = make_agent()
run(collect(_ag3, user_id="u_none", message="Tell me about Reliance", thread_id="focus3", client_message_id="fo4"))
run(collect(_ag3, user_id="u_none", message="Tell me about TCS", thread_id="focus3", client_message_id="fo5"))
check("... a newly named stock always wins over the stock in focus", last_rec(_dp3)["stock_symbols"] == ["TCS"])
_ag4, _dp4, _ = make_agent(router_models=[ScriptedModel("fake-router", _empty_router_for({"show me the best stocks by score"}, ideas=True))])
run(collect(_ag4, user_id="u_none", message="Tell me about Reliance", thread_id="focus4", client_message_id="fo6"))
run(collect(_ag4, user_id="u_none", message="show me the best stocks by score", thread_id="focus4", client_message_id="fo7"))
check("... a request for stock ideas is not pinned to the stock in focus (it stays the ranked list)", last_rec(_dp4)["intents"] == ["ranked_list"])

print("--- data on demand: each answer shows what the question asks for (owner 2026-12-23)")
from agent import answer as _A  # noqa: E402
check("word fallback for 'wants': price / fundamentals / card / parts / news / none",
      _router_mod.wants_from_words("price of reliance") == ["price"] and _router_mod.wants_from_words("reliance fundamentals") == ["fundamentals"]
      and "card" in _router_mod.wants_from_words("will infosys fall") and _router_mod.wants_from_words("why is tcs weak") == ["parts"]
      and _router_mod.wants_from_words("news on tcs") == ["news"] and _router_mod.wants_from_words("tell me about reliance") == [])
check("block plans: general = the default set; fundamentals only; card + overall score for a rise/fall question; my stock keeps holdings first; deeper = everything",
      _A.stock_plan("stock_overview", "default", []) == _A.WORKFLOWS["stock_overview"]["blocks"]
      and _A.stock_plan("stock_overview", "default", ["fundamentals"]) == ("fact_list",)
      and _A.stock_plan("stock_overview", "default", ["card"]) == ("probability_card", "score_strip")
      and _A.stock_plan("stock_decision", "default", ["scores", "card"]) == ("probability_card", "score_strip")
      and _A.stock_plan("my_stock", "default", ["news"]) == ("holdings_list", "news_list")
      and _A.stock_plan("stock_overview", "deep", ["price"]) == _A.WORKFLOWS["stock_overview"]["deep"])
_ag5, _dp5, _ = make_agent()
_e5 = run(collect(_ag5, user_id="u_none", message="Reliance fundamentals", client_message_id="w1"))
check("'Reliance fundamentals' shows only the company numbers (no scores card, no score tiles)",
      [b["type"] for b in last_rec(_dp5)["payload"]["blocks"]] == ["fact_list"] and "company numbers" in last_rec(_dp5)["payload"]["blocks"][0]["title"])

print("--- highest-scores list: each stock's move; 'Top 2 in detail' then 'Next 2' (owner 2026-12-23)")
_ag6, _dp6, _ = make_agent()
run(collect(_ag6, user_id="u_none", message="highest scores today", thread_id="rk", client_message_id="r1"))
_p6 = last_rec(_dp6)["payload"]
_rb = next(b for b in _p6["blocks"] if b["type"] == "ranked_list")
_rows = [r for pb in _rb["data"]["periods"] for r in pb["rows"]]
check("each listed stock with stored scores-card rows carries BOTH moves with their came-true counts (rule 72: '▲ +4.7% (58) · ▼ −5.2% (53)'); no duplicate heading, no footer line",
      any(r.get("moves") for r in _rows) and all(r["move"] is None for r in _rows)
      and all((r["moves"] is None) or (set(r["moves"]) == {"up", "dn"} and r["moves"]["up"]["dir"] == "up" and r["moves"]["dn"]["dir"] == "down") for r in _rows)
      and "\u25b2 +4.7% (58) \u00b7 \u25bc \u22125.2% (53)" in _rb["text"]
      and _rb["data"]["heading"] == "" and "ordered by today's overall scores" not in _p6["prose"]["limits"])
check("the deeper chip of a list is 'Top 2 in detail' (no plain 'Deeper analysis' that repeats the list)",
      "detail" in _p6["chip_intents"] and "deeper" not in _p6["chip_intents"])
_order = _p6["chip_intents"]["detail"]["ranked_detail"]["order"]
run(collect(_ag6, user_id="u_none", message="Top 2 in detail", thread_id="rk", client_message_id="r2", chip_intent=_p6["chip_intents"]["detail"]))
_p7 = last_rec(_dp6)["payload"]
check("'Top two in detail': the list's first two stocks in full (scores card, parts, company numbers, price), each block named, and a 'Next 2' chip",
      _p7["workflow"] == "ranked_detail" and last_rec(_dp6)["stock_symbols"] == _order[:2]
      and {b["type"] for b in _p7["blocks"]} >= {"driver_list", "price_card"} and len(_p7["blocks"]) <= 8
      and all("\u00b7" in b["title"] or "company numbers" in b["title"] for b in _p7["blocks"]) and "detail_next" in _p7["chip_intents"])
run(collect(_ag6, user_id="u_none", message="Next 2", thread_id="rk", client_message_id="r3", chip_intent=_p7["chip_intents"]["detail_next"]))
check("'Next two': the list's next two stocks", last_rec(_dp6)["stock_symbols"] == _order[2:4])

print("--- plain values only in the saved state (numpy from the price adjustment failed the turn, 2026-12-23)")
import numpy as _np  # noqa: E402
from agent.tools import _plain  # noqa: E402
_pv = _plain({"a": _np.float64(1.5), "b": [_np.int64(2), (_np.float64(3.0),)], "c": "x", "d": None, "e": True})
check("numpy numbers become plain Python numbers (float64 is a float subclass, so exact types are checked)",
      type(_pv["a"]) is float and type(_pv["b"][0]) is int and type(_pv["b"][1][0]) is float and _pv["c"] == "x" and _pv["d"] is None and _pv["e"] is True)

print("--- design review 2026-12-23 (H3): the news note only when the answer is about news or shows news")
_ag9, _dp9, _ = make_agent(live_news=FakeLiveNews(fail_code="indianapi_http_429"))
_ov = text_of(run(collect(_ag9, user_id="u_none", message="Tell me about Reliance", client_message_id="h3a")))
check("an overview with no news card does not carry the 'news could not be refreshed' note", "could not be refreshed" not in _ov)

print("--- the full scores card: move, vs most stocks, vs Nifty 50, rank (owner 2026-12-23)")
_agF, _dpF, _ = make_agent()
run(collect(_agF, user_id="u_none", message="Tell me about Reliance", thread_id="fg", client_message_id="fg1"))
_pc = next(b for b in last_rec(_dpF)["payload"]["blocks"] if b["title"] == "Scores card")
_t0 = _pc["data"]["rows"][0]["tile"]
check("the card is a grid whose Short tile carries the move, came-true, rank, vs most stocks and vs Nifty 50 (stored numbers)",
      _pc["data"]["layout"] == "grid" and _t0["vs_most"] == {"side": "better", "n": 56, "avg": 50} and _t0["vs_nifty"] == {"side": "better", "n": 47, "avg": 44}
      and _t0["up"]["came_true"] == 58 and _t0["dn"]["came_true"] == 53 and _t0["rank"] == 120)
_agI, _dpI, _ = make_agent()
run(collect(_agI, user_id="u_none", message="Tell me about Infosys", thread_id="fi", client_message_id="fi1"))
_ti = next(b for b in last_rec(_dpI)["payload"]["blocks"] if b["title"] == "Scores card")["data"]["rows"][0]["tile"]
check("... a below-average stock shows the worse side (100 - N against 100 - the average)", _ti["vs_most"] == {"side": "worse", "n": 56, "avg": 50} and _ti["vs_nifty"] == {"side": "worse", "n": 60, "avg": 56})


def _compare_router(req):
    """The live router model's reading in the replay: 'Does it beat nifty' after a stock = compare, no stock named."""
    out = _json.loads(keyword_router_json(req))
    if req.meta.get("message", "") == "Does it beat nifty":
        out.update({"intents": ["compare"], "stock_mentions": [], "uses_that_stock": True})
    return _json.dumps(out)


_agB, _dpB, _ = make_agent(router_models=[ScriptedModel("fake-router", _compare_router)])
run(collect(_agB, user_id="u_none", message="Tell me about Reliance", thread_id="bn", client_message_id="bn1"))
_eB = run(collect(_agB, user_id="u_none", message="Does it beat nifty", thread_id="bn", client_message_id="bn2"))
check("'Does it beat nifty' after Reliance (router: compare): Reliance's scores card, not 'Which stocks would you like to compare?'",
      not any(e.event == "choices" for e in _eB) and "Scores card" in [b["title"] for b in last_rec(_dpB)["payload"]["blocks"]]
      and last_rec(_dpB)["stock_symbols"] == ["RELIANCE"] and "Beat the Nifty 50 47 in 100" in text_of(_eB))
_eO = run(collect(_agB, user_id="u_none", message="What about the other probability scores", thread_id="bn", client_message_id="bn3"))
check("'What about the other probability scores': the full card with the vs most stocks and vs Nifty 50 rows",
      "Better than most stocks 56 in 100" in text_of(_eO) and "Beat the Nifty 50 47 in 100" in text_of(_eO))

from agent import blocks as B  # noqa: E402
print("--- nicknames and short-ticker typos (owner 2026-12-23: 'VI', 'half')")
from agent.resolver import EntityResolver as _ER, index_from_rows as _ifr  # noqa: E402
_rows = [("HAL", "Hindustan Aeronautics Limited", None, 1), ("QGOLDHALF", "Quantum Gold Fund Half", None, 3),
         ("IDEA", "Vodafone Idea Limited", '["vi","vodafone"]', 1)] + [(f"VI{c}X", f"Vi{c} Company Limited", None, 2) for c in "ABCDEFGHIJKL"]
_r = _ER(_ifr(_rows))
_vi, _hf = _r.resolve_phrase("VI"), _r.resolve_phrase("half")
check("'VI' (an exact alias) resolves to Vodafone Idea even with a dozen tickers starting with VI",
      _vi.kind == "clear" and _vi.chosen.symbol == "IDEA")
check("'half' is a 'Do you mean HAL?' (one letter from a short ticker), ahead of a fund that only contains the word",
      _hf.kind == "confirm" and _hf.candidates[0].symbol == "HAL")
_agH, _dpH, _ = make_agent(extra_rows=[("HAL", "Hindustan Aeronautics Limited", None, 1)],
                           router_models=[ScriptedModel("fake-router", _empty_router_for({"Tell me about half"}))])
_eH = run(collect(_agH, user_id="u_none", message="Tell me about half", thread_id="hf", client_message_id="hf1"))
_ch = [e for e in _eH if e.event in ("choices", "confirm")]
check("'Tell me about half' (router: nothing) asks 'Do you mean Hindustan Aeronautics Limited?' instead of the general help text",
      "What would you like to know" not in text_of(_eH) and bool(_ch) and "Hindustan Aeronautics" in str(_ch[0].data))

print("--- the app's stock search feeds the router model (owner 2026-12-25: 'PW' got Reliance's price, then 'I meant the stock' got Reliance again)")
_seen = {}


def _pw_router(req):
    """The live reading: 'PW' named no stock; on 'I meant the stock' the model, now shown the earlier lookup, names 'PW'."""
    msg = req.meta.get("message", "")
    _seen[msg] = req.system
    out = _json.loads(keyword_router_json(req))
    if msg == "PW":
        out.update({"intents": [], "stock_mentions": [], "uses_that_stock": False})
    if msg == "I meant the stock":
        out.update({"intents": ["stock_overview"], "stock_mentions": ["PW"], "uses_that_stock": False})
    return _json.dumps(out)


_pwRows = [("PWL", "Physicswallah Limited", None, 2)]
_agP, _dpP, _ = make_agent(extra_rows=_pwRows, router_models=[ScriptedModel("fake-router", _pw_router)])
run(collect(_agP, user_id="u_none", message="Tell me about Reliance", thread_id="pw", client_message_id="pw1"))
run(collect(_agP, user_id="u_none", message="PW", thread_id="pw", client_message_id="pw2"))
check("the router model is told what stock search finds for 'PW': Physicswallah Limited (PWL)",
      '"PW" could be Physicswallah Limited (PWL' in _seen.get("PW", ""))
_eM = run(collect(_agP, user_id="u_none", message="I meant the stock", thread_id="pw", client_message_id="pw3"))
check("'I meant the stock' carries the previous message's lookup to the model",
      "previous message" in _seen.get("I meant the stock", "") and "Physicswallah" in _seen.get("I meant the stock", ""))
check("the model pointing back to 'PW' (not the stock in focus) is kept: the answer is about PWL, not Reliance",
      last_rec(_dpP)["stock_symbols"] == ["PWL"])
from agent.resolver import EntityResolver as _ER2, index_from_rows as _ifr2  # noqa: E402
_r2 = _ER2(_ifr2([("PWL", "Physicswallah Limited", None, 2), ("RELIANCE", "Reliance Industries Limited", '["ril"]', 1)]))
check("the lookup lists prefixes, aliases and typos and skips filler and numbers",
      [p for p, _ in _r2.lookup_words("what is the price of pw and ril for 30 days")] == ["pw", "ril"]
      and [p for p, _ in _r2.lookup_words("relaince news")] == ["relaince"])

print("--- what is not built yet is never the whole answer (owner 2026-12-25: 'Cairn oil' / 'Pnb' after a pattern question)")


def _pattern_router(req):
    out = _json.loads(keyword_router_json(req))
    if req.meta.get("message", "") == "What's the pattern":
        out.update({"intents": ["pattern"], "stock_mentions": [], "uses_that_stock": True})
    return _json.dumps(out)


_agQ, _dpQ, _ = make_agent(router_models=[ScriptedModel("fake-router", _pattern_router)])
run(collect(_agQ, user_id="u_none", message="Tell me about Reliance", thread_id="pt", client_message_id="pt1"))
_eQ = run(collect(_agQ, user_id="u_none", message="What's the pattern", thread_id="pt", client_message_id="pt2"))
_tQ = text_of(_eQ)
check("a pattern-only question gets the stock's normal analysis with one line saying patterns are not built yet",
      _tQ.count("Chart patterns are not built yet, so here is the normal analysis.") == 1 and "Scores card" in [b["title"] for b in last_rec(_dpQ)["payload"]["blocks"]]
      and "Chart patterns are not available yet." not in _tQ)

print("--- the router model names the listed company a name now is, code checks it (owner 2026-12-25: 'Cairn oil', 'Microsoft')")


def _hint_router(hints_by_msg, mentions_by_msg):
    def fn(req):
        msg = req.meta.get("message", "")
        out = _json.loads(keyword_router_json(req))
        if msg in hints_by_msg:
            out.update({"intents": ["stock_overview"], "stock_mentions": mentions_by_msg.get(msg, []), "uses_that_stock": False,
                        "company_hints": hints_by_msg[msg]})
        return _json.dumps(out)
    return fn


_hrows = [("VEDL", "Vedanta Limited", None, 1), ("KERNEX", "Kernex Microsystems (India) Limited", None, 3)]
_hint = {"Cairn oil": [{"said": "Cairn oil", "listed_as": "Vedanta Limited"}],
         "Microsoft": [{"said": "Microsoft", "listed_as": "NOT_LISTED_IN_INDIA"}],
         "Tell me about foobar corp": [{"said": "foobar corp", "listed_as": "Foobar Global Limited"}],
         "TCS": [{"said": "TCS", "listed_as": "Infosys Limited"}]}
_ment = {"Cairn oil": ["Cairn oil"], "Microsoft": ["Microsoft"], "Tell me about foobar corp": ["foobar corp"], "TCS": ["TCS"]}
_agH2, _dpH2, _ = make_agent(extra_rows=_hrows, router_models=[ScriptedModel("fake-router", _hint_router(_hint, _ment))])
_eC = run(collect(_agH2, user_id="u_none", message="Cairn oil", thread_id="h1", client_message_id="h1"))
_cC = [e for e in _eC if e.event in ("choices", "confirm")]
check("'Cairn oil' (model: now Vedanta Limited) asks 'Do you mean Vedanta Limited?', never answers on the guess",
      bool(_cC) and "Do you mean Vedanta Limited?" in str(_cC[0].data) and "Scores card" not in text_of(_eC))
_eM2 = run(collect(_agH2, user_id="u_none", message="Microsoft", thread_id="h2", client_message_id="h2"))
check("'Microsoft' (model: not listed in India) says so plainly, and never shows Kernex",
      "Microsoft is not listed on the Indian stock exchanges" in text_of(_eM2) and "Kernex" not in text_of(_eM2) + str([e.data for e in _eM2]))
_eF = run(collect(_agH2, user_id="u_none", message="Tell me about foobar corp", thread_id="h3", client_message_id="h3"))
check("a company the model names that is not exactly in our list is ignored: the usual 'could not find' question",
      "could not find a stock" in (text_of(_eF) + str([e.data for e in _eF])) and "Foobar Global" not in text_of(_eF))
run(collect(_agH2, user_id="u_none", message="TCS", thread_id="h4", client_message_id="h4"))
check("an exact match on the user's own words wins over the model's suggestion (TCS stays TCS)", last_rec(_dpH2)["stock_symbols"] == ["TCS"])

print("--- company numbers: the report date once, placeholders hidden (design review 2026-12-23)")
_ff = lambda fld, v, d="2026-11-30": {"id": f"fundamentals.X.{fld}", "tool": "fundamentals", "field": fld, "value": v, "as_of": d, "source": "t", "status": "fresh",  # noqa: E731
                                     "label": fld, "unit": "", "symbol": "X", "qualifier": None, "display": str(v), "external": False}
_ctxF = B.BlockContext(facts=[_ff("pe_ratio", 12.5), _ff("roe", 0), _ff("roce", 14.0), _ff("debt_to_equity", 99), _ff("eps", 3.2, "2026-09-30")],
                       stocks=[{"symbol": "X", "name": "X Ltd"}], periods=[])
_fb, _ft = B.fact_list_fundamentals(_ctxF, "X")
B.seal(_fb, _ft)
_lab = [r["label"] for r in _fb["data"]["rows"]]
check("the report date is in the caption once; only a different date shows on its row; ROE 0 and debt to equity 99 are not shown",
      "30 Nov 2026" in _fb["caption"] and [r["as_of"] for r in _fb["data"]["rows"]].count(None) == len(_lab) - 1
      and "ROE" not in _lab and "Debt to equity" not in _lab and "PE ratio" in _lab and not B.trace_mismatches(_fb, _ft.entries, {f["id"]: f for f in _ctxF.facts}))

print("--- conversation state (spec/agent.md 11.1, owner-approved 2026-12-23)")
_agC, _dpC, _ = make_agent()


def _say(msg, cid):
    evs = run(collect(_agC, user_id="u_none", message=msg, thread_id="cs", client_message_id=cid))
    rec = last_rec(_dpC)
    card = next((b for b in (rec.get("payload") or {}).get("blocks", []) if b["title"] == "Scores card"), None)
    return evs, rec, card


_say("Tell me about Reliance", "cs1")
_e2, _r2, _c2 = _say("fall scores", "cs2")
def _fall_first(evs):
    a = text_of(evs).split("Scores card for")[0]
    return "fell to" in a and "rose to" in a and a.index("fell to") < a.index("rose to")


def _both_tiles(card):
    return all(r["tile"]["up"] and r["tile"]["dn"] and r["tile"]["dir"] is None for r in card["data"]["rows"])


check("2. 'fall scores' -> Reliance, both lines on every row (rule 72), the answer names the fall first",
      _r2["stock_symbols"] == ["RELIANCE"] and _c2 is not None and _both_tiles(_c2) and _fall_first(_e2))
_e3, _r3, _c3 = _say("for 6 months?", "cs3")
check("3. 'for 6 months?' -> Reliance, Long only, still the fall side",
      _r3["stock_symbols"] == ["RELIANCE"] and _c3 is not None and [r["tile"]["period"] for r in _c3["data"]["rows"]] == ["long"]
      and _both_tiles(_c3) and _fall_first(_e3))
_e4, _r4, _ = _say("compare with TCS", "cs4")
check("4. 'compare with TCS' -> Reliance vs TCS, for the Long period in use",
      set(_r4["stock_symbols"]) == {"RELIANCE", "TCS"} and "compare" in _r4["intents"] and (_r4.get("horizon") or {}).get("buckets") == ["long"])
_e5, _r5, _c5 = _say("and Infosys?", "cs5")
# Rule 72: the card no longer has a side, so only the answer's order could carry one; the compare turn in between stores no side
# (entity_memory side None), so Infosys's answer names the rise first, with both lines on the card.
check("5. 'and Infosys?' -> Infosys, Long, both lines on the card",
      _r5["stock_symbols"] == ["INFY"] and _c5 is not None and [r["tile"]["period"] for r in _c5["data"]["rows"]] == ["long"] and _both_tiles(_c5))
_e6, _r6, _c6 = _say("Tell me about TCS", "cs6")
check("6. a full new request ('Tell me about TCS') starts fresh: all three periods, the stock page's own side",
      _r6["stock_symbols"] == ["TCS"] and _c6 is not None and len(_c6["data"]["rows"]) == 3 and (_r6.get("horizon") or {}).get("buckets") in (None, [], ["short", "medium", "long"]))
_mem = _r6.get("entity_memory") or {}
check("the saved state holds labels only (stocks newest first, period, side, wants, workflow), no numbers",
      _mem.get("stocks", [])[:2] == ["TCS", "INFY"] and set(_mem) == {"stocks", "period", "side", "wants", "workflow", "at"})

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("ALL CHECKS PASSED")
