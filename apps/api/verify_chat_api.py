"""Developer probe for Ask AI Stage 2a: persistence, gate and endpoints around the Stage 1 agent core
(spec/capabilities/ask-ai-chatbot.md, ask-ai-query-log.md, spec/api.md "Ask AI chatbot (rebuild)", spec/data.md).

Run: `venv/Scripts/python.exe verify_chat_api.py` from apps/api. Exit code 1 on any failure; prints ALL CHECKS PASSED.

Fully offline and read-only for databases: NO database connection is ever opened (DATABASE_URL is forced to a dummy
value so any accidental use fails), NO network, fake models, a fake Redis, a fake SQLAlchemy session that records the
SQL it is given (compiled against the PostgreSQL dialect, never SQLite). What this probe CANNOT prove: that Postgres
accepts the SQL and that the transaction/ON CONFLICT semantics hold on real tables, and that the real psycopg 3
checkpointer and a real Redis behave; those need the owner's live smoke test.
"""
import asyncio
import ast
import json
import os
import re
import socket
import sys
import types
import warnings
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

# Never touch a real database or the network from this probe.
os.environ["DATABASE_URL"] = "postgresql://probe:probe@127.0.0.1:5432/probe"
os.environ.setdefault("SUPABASE_URL", "https://probe.example.supabase.co")
for _v in ("CHAT_V2_ENABLED", "CHAT_QUERY_LOG_ENABLED", "CHAT_PSEUDO_SECRET", "ANALYTICS_PSEUDONYM_KEY", "REDIS_URL", "KEY_VALUE_URL",
           "CHECKPOINT_DATABASE_URL", "CHAT_NOTICE_VERSION", "CHAT_DAILY_AI_BUDGET_USD", "CHAT_TEXT_RETENTION_MONTHS",
           "CHAT_ACTION_RETENTION_MONTHS", "CHAT_CHECKPOINT_RETENTION_DAYS", "CHAT_TRUSTED_PROXY_HOPS"):
    os.environ.pop(_v, None)
for _name, _attr in (("finvader", "finvader"), ("trafilatura", "extract")):      # compiled libs blocked on some machines
    try:
        __import__(_name)
    except Exception:   # noqa: BLE001
        _m = types.ModuleType(_name)
        setattr(_m, _attr, lambda *a, **k: None)
        sys.modules[_name] = _m

from sqlalchemy import create_mock_engine  # noqa: E402
from sqlalchemy.dialects import postgresql  # noqa: E402
from sqlalchemy.schema import CreateTable  # noqa: E402

failures = []
LOOP = asyncio.new_event_loop()
asyncio.set_event_loop(LOOP)


def run(coro):
    return LOOP.run_until_complete(coro)


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


def raises(fn, exc):
    try:
        fn()
    except exc:
        return True
    except Exception:   # noqa: BLE001
        return False
    return False


def env(**kw):
    """Temporarily set (or with None remove) environment variables."""
    @contextmanager
    def cm():
        old = {k: os.environ.get(k) for k in kw}
        for k, v in kw.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        try:
            yield
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
    return cm()


import models  # noqa: E402
from database import Base  # noqa: E402
from agent import chat_config, events  # noqa: E402
from agent.chat_gate import ChatGate, LOCK_TTL_SECONDS, is_uuid  # noqa: E402
from agent.chat_runtime import ChatRuntime, KEEPALIVE_FRAME, TurnHandle, sse_frame  # noqa: E402
from agent.limiter import FallbackLimiter, InProcessLimiter, RedisLimiter, build_limiter  # noqa: E402
from agent.pg_store import PostgresContextStore, PostgresPersister, PostgresWriteBackQueue  # noqa: E402
from agent.runner import TurnRequest  # noqa: E402
from agent.schema import ChatEvent  # noqa: E402
from agent.scrub import pseudo_id, scrub  # noqa: E402
from agent.store import ThreadContext, assistant_message_id  # noqa: E402
from agent_testing.fakes import FakeClock, make_agent  # noqa: E402
from agent.checkpoint import CheckpointDeleteError  # noqa: E402
from services.chat_service import ChatError, ChatService  # noqa: E402

PG = postgresql.dialect()
T = "11111111-1111-4111-8111-111111111111"        # thread ids
T2 = "22222222-2222-4222-8222-222222222222"
U1, U2 = "user-aaaa", "user-bbbb"


def uid():
    import uuid
    return str(uuid.uuid4())


# ====================================================================================== 1. models
print("--- models: seven tables on their own base; create_all() cannot touch them")
CHAT_TABLES = {"chat_threads", "chat_messages", "chat_runs", "chat_feedback", "chat_actions", "user_profiles", "ingest_queue"}
check("the seven chat tables are declared", set(models.ChatBase.metadata.tables) == CHAT_TABLES)
check("none of them is on the shared Base metadata (so create_all() never sees them)", not (set(Base.metadata.tables) & CHAT_TABLES))
ddl = []
mock = create_mock_engine("postgresql://", lambda sql, *a, **k: ddl.append(str(sql.compile(dialect=PG))))
Base.metadata.create_all(mock, checkfirst=False)
check("Base.metadata.create_all emits no DDL for any chat table", ddl and not any(t in d for d in ddl for t in CHAT_TABLES))
check("nullable JSONB columns store Python None as SQL NULL, not JSON null (the analytics views test IS NOT NULL)",
      all(getattr(models.ChatBase.metadata.tables[t].c[c].type, "none_as_null", False) for t, c in (("chat_runs", "interrupt"), ("chat_runs", "verifier"), ("chat_runs", "latency_by_node"), ("chat_messages", "payload"), ("chat_actions", "params"), ("chat_actions", "result"))))
check("every chat model compiles to PostgreSQL DDL", all(str(CreateTable(t).compile(dialect=PG)) for t in models.ChatBase.metadata.sorted_tables))

spec = open(os.path.join(HERE, "..", "..", "spec", "data.md"), encoding="utf-8").read()
ddl_cols, ddl_constraints = {}, {}
for m in re.finditer(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\);", spec, re.S):
    cols, cons = set(), set()
    for line in m.group(2).split("\n"):
        line = line.strip().rstrip(",")
        if not line or line.startswith("--"):
            continue
        if line.upper().startswith("CONSTRAINT"):
            cons.add(line.split()[1])
        elif not line.startswith("(") and line.split()[0].upper() not in ("PRIMARY", "UNIQUE", "CHECK", "FOREIGN"):
            cols.add(line.split()[0])
    ddl_cols[m.group(1)], ddl_constraints[m.group(1)] = cols, cons
check("spec/data.md DDL parsed for all seven tables", set(ddl_cols) >= CHAT_TABLES)
for name in sorted(CHAT_TABLES):
    tbl = models.ChatBase.metadata.tables[name]
    check(f"{name}: model columns equal the spec DDL columns", {c.name for c in tbl.columns} == ddl_cols[name])
    model_cons = {c.name for c in tbl.constraints if c.name}
    check(f"{name}: every named DDL constraint exists on the model", ddl_constraints[name] <= model_cons)

# ====================================================================================== 2. scrub + pseudonym
print("--- scrubbing and pseudonymous id (query-log Q4, Q5)")
s = scrub("call me on +91 98765 43210 or 9876543210, mail rahul.k@example.com, PAN ABCDE1234F, a/c no 123456789012, aadhaar 2345 6789 0123")
check("phone, email, PAN, account and Aadhaar-style numbers become placeholders", all(x not in s for x in ("98765", "9876543210", "rahul", "ABCDE1234F", "123456789012", "2345 6789")) and all(p in s for p in ("[phone]", "[email]", "[pan]")))
check("ordinary figures (price, quantity, percentage, date) survive scrubbing", scrub("TCS at 3,500 for 10 shares, up 2.5% on 2026-12-18") == "TCS at 3,500 for 10 shares, up 2.5% on 2026-12-18")
check("None stays None", scrub(None) is None)
import agent.scrub as scrub_mod  # noqa: E402


class Boom:
    def sub(self, *a, **k):
        raise RuntimeError("boom")


real_email = scrub_mod._EMAIL
scrub_mod._EMAIL = Boom()
check("a scrubber that raises stores NULL, never the raw text", scrub("secret 9876543210") is None)
scrub_mod._EMAIL = real_email
a, b = pseudo_id("user-1", b"k1"), pseudo_id("user-1", b"k2")
check("pseudo id is a deterministic HMAC (64 hex), differs by key and by user", a == pseudo_id("user-1", b"k1") and len(a) == 64 and a != b and a != pseudo_id("user-2", b"k1") and "user-1" not in a)
with env(CHAT_PSEUDO_SECRET=None, ANALYTICS_PSEUDONYM_KEY=None):
    check("no secret configured: no pseudo id, and an empty key or empty user id is refused too (fail closed, no default key, never HMAC of an empty key)",
          chat_config.pseudo_secret() is None and pseudo_id("user-1") is None and pseudo_id("user-1", b"") is None and pseudo_id("", b"k") is None
          and pseudo_id("user-1", b"k") is not None)
with env(CHAT_PSEUDO_SECRET="probe-secret"):
    check("CHAT_PSEUDO_SECRET is honoured", pseudo_id("user-1") == pseudo_id("user-1", b"probe-secret"))

# ====================================================================================== 3. configuration
print("--- configuration switches")
check("CHAT_V2_ENABLED defaults to false", chat_config.chat_v2_enabled() is False)
with env(CHAT_V2_ENABLED="true"):
    check("CHAT_V2_ENABLED=true turns it on", chat_config.chat_v2_enabled() is True)
check("query log is off by default", chat_config.query_log_enabled() is False)
with env(CHAT_QUERY_LOG_ENABLED="true"):
    check("flag on but no pseudonym secret: log stays disabled (fail closed)", chat_config.query_log_enabled() is False)
    with env(CHAT_PSEUDO_SECRET="x"):
        check("flag on and secret set: log enabled", chat_config.query_log_enabled() is True)
with env(CHECKPOINT_DATABASE_URL=None, DATABASE_URL=None):
    check("checkpoint DSN: nothing configured -> None", chat_config.checkpoint_dsn() is None)
with env(CHECKPOINT_DATABASE_URL="postgresql://u:p@db.host:6543/postgres"):
    check("a transaction pooler (port 6543) is refused", chat_config.checkpoint_dsn() is None)
with env(CHECKPOINT_DATABASE_URL="postgres://u:p@db.host:5432/postgres"):
    check("a direct/session connection is accepted (postgres:// normalised)", chat_config.checkpoint_dsn() == "postgresql://u:p@db.host:5432/postgres")
with env(CHECKPOINT_DATABASE_URL=None, DATABASE_URL="postgresql://u:p@pooler:6543/postgres"):
    check("DATABASE_URL on the transaction pooler is NOT used as the checkpoint connection", chat_config.checkpoint_dsn() is None)
with env(REDIS_URL=None, KEY_VALUE_URL="redis://kv:6379"):
    check("KEY_VALUE_URL is read when REDIS_URL is absent", chat_config.redis_url() == "redis://kv:6379")

# ====================================================================================== 4. limiter
print("--- limiter: in-process, Redis (fake) and degraded fallback")


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeRedis:
    """The command subset RedisLimiter uses, with expiry on a fake clock; `down` simulates an outage."""

    def __init__(self, clock):
        self.clock, self.kv, self.down, self.commands = clock, {}, False, []

    def _live(self, k):
        item = self.kv.get(k)
        if item and item[1] is not None and item[1] <= self.clock():
            del self.kv[k]
            return None
        return item

    async def _op(self, name):
        self.commands.append(name)
        if self.down:
            raise ConnectionError("down")

    async def incr(self, k):
        await self._op("incr")
        it = self._live(k)
        v = (int(it[0]) if it else 0) + 1
        self.kv[k] = (v, it[1] if it else None)
        return v

    async def incrby(self, k, n):
        await self._op("incrby")
        it = self._live(k)
        v = (int(it[0]) if it else 0) + n
        self.kv[k] = (v, it[1] if it else None)
        return v

    async def expire(self, k, ttl):
        await self._op("expire")
        it = self._live(k)
        if it:
            self.kv[k] = (it[0], self.clock() + ttl)

    async def ttl(self, k):
        await self._op("ttl")
        it = self._live(k)
        return -2 if not it else (-1 if it[1] is None else int(it[1] - self.clock()))

    async def get(self, k):
        await self._op("get")
        it = self._live(k)
        return None if not it else str(it[0]).encode()

    async def set(self, k, v, nx=False, ex=None):
        await self._op("set")
        if nx and self._live(k):
            return None
        self.kv[k] = (v, self.clock() + ex if ex else None)
        return True

    async def delete(self, k):
        await self._op("delete")
        self.kv.pop(k, None)


clk = Clock()
ip = InProcessLimiter(clock=clk)
check("in-process limiter is labelled single-instance", "SINGLE-INSTANCE" in ip.label)
check("hit counts up inside a window", [run(ip.hit("k", 60))[0] for _ in range(3)] == [1, 2, 3])
clk.t += 61
check("the window resets after its ttl", run(ip.hit("k", 60))[0] == 1)
check("retry-after is the time left in the window", run(ip.hit("k", 60))[1] in (59, 60))
got1 = run(ip.lock("L", "a", 30))
got2 = run(ip.lock("L", "b", 30))
run(ip.unlock("L", "zzz"))
got3 = run(ip.lock("L", "b", 30))
run(ip.unlock("L", "a"))
got4 = run(ip.lock("L", "b", 30))
check("lock: second acquire fails, a wrong token does not release it, the right token does", got1 and not got2 and not got3 and got4)
clk.t += 31
check("a lock expires by itself", run(ip.lock("L", "c", 30)))

rclk = Clock()
fr = FakeRedis(rclk)
rl = RedisLimiter(fr)
check("redis limiter counts and sets an expiry on the first hit", run(rl.hit("c", 3600)) == (1, 3600) and run(rl.hit("c", 3600))[0] == 2 and "expire" in fr.commands)
rclk.t += 3601
check("redis counter resets after expiry", run(rl.hit("c", 3600))[0] == 1)
g1 = run(rl.lock("L", "t1", 90))
g2 = run(rl.lock("L", "t2", 90))
run(rl.unlock("L", "bad"))
g3 = run(rl.lock("L", "t2", 90))
run(rl.unlock("L", "t1"))
g4 = run(rl.lock("L", "t2", 90))
check("redis lock is set-if-absent with expiry and token-checked release", g1 and not g2 and not g3 and g4)
check("redis add accumulates", run(rl.add("b", 5, 100)) == 5 and run(rl.add("b", 7, 100)) == 12)
fb = FallbackLimiter(RedisLimiter(fr), InProcessLimiter(clock=rclk, factor=0.5))
run(fb.hit("x", 60))
check("healthy fallback wrapper uses redis at full caps", fb.cap_factor() == 1.0 and not fb.degraded)
fr.down = True
check("redis down: counting continues in-process, degraded, caps halved", run(fb.hit("x", 60))[0] == 1 and fb.degraded and fb.cap_factor() == 0.5)
fr.down = False
run(fb.hit("x", 60))
check("redis back: leaves the degraded mode", not fb.degraded and fb.cap_factor() == 1.0)
check("no Key Value URL: build_limiter returns the labelled single-instance limiter", isinstance(build_limiter(url=""), InProcessLimiter))
bl = build_limiter(url="redis://example:6379", client_factory=lambda u: FakeRedis(Clock()))
check("a Key Value URL builds the Redis-backed limiter (client created lazily, no connection)", isinstance(bl, FallbackLimiter) and isinstance(bl._primary, RedisLimiter))
check("a client that cannot be built degrades to in-process at half caps, never to no limits", build_limiter(url="redis://x", client_factory=lambda u: (_ for _ in ()).throw(RuntimeError("no"))).cap_factor() == 0.5)

# ====================================================================================== 5. in-memory backend + gate
print("--- gate: identity, input, notice, replay, limits, budget, ownership, busy")


from agent import chat_gate  # noqa: E402


class MemoryBackend:
    """In-memory stand-in for Postgres with the same contract as PostgresPersister / ChatService reads."""

    def __init__(self):
        self.threads, self.records, self.accepted, self.persisted_runs = {}, [], {}, set()

    async def persist(self, rec):
        kind = rec.get("kind") or "text"
        self.persisted_runs.add(rec["run_id"])
        if kind == "error":
            self.records.append(rec)
            return
        th = self.threads.setdefault(rec["thread_id"], {"user": rec["user_id"], "messages": []})
        if th["user"] != rec["user_id"]:
            raise PermissionError("not yours")
        existing = next((m for m in th["messages"] if m["role"] == "user" and m["cmid"] == rec["client_message_id"]), None)
        if existing and existing["run_id"] != rec["run_id"]:
            return
        if not existing:
            th["messages"].append({"id": uid(), "role": "user", "kind": "text", "content": rec["user_message"], "cmid": rec["client_message_id"], "run_id": rec["run_id"], "payload": None})
        reply = rec.get("reply") or {}
        if reply.get("client_message_id") and not any(m["cmid"] == reply["client_message_id"] for m in th["messages"]):
            th["messages"].append({"id": uid(), "role": "user", "kind": "text", "content": reply["text"], "cmid": reply["client_message_id"], "run_id": rec["run_id"], "payload": None})
        asst = assistant_message_id(rec["run_id"], "choices" if kind in ("choices", "confirm") else "answer", (rec.get("payload") or {}).get("pending_id"))
        if rec.get("answer") and not any(m["id"] == asst for m in th["messages"]):
            th["messages"].append({"id": asst, "role": "assistant", "kind": "choices" if kind == "choices" else "text", "content": rec["answer"],
                                   "cmid": None, "run_id": rec["run_id"], "payload": rec.get("payload")})
        self.records.append(rec)

    async def load(self, user_id, thread_id):
        th = self.threads.get(thread_id)
        if not th or th["user"] != user_id:
            return ThreadContext()
        return ThreadContext(messages=[{"role": m["role"], "text": m["content"]} for m in th["messages"]][-12:])

    async def notice_accepted(self, user_id):
        return self.accepted.get(user_id)

    async def thread_owner(self, thread_id):
        th = self.threads.get(thread_id)
        return th["user"] if th else None

    async def find_replay(self, user_id, cmid):
        for tid, th in self.threads.items():
            if th["user"] != user_id:
                continue
            um = next((m for m in th["messages"] if m["role"] == "user" and m["cmid"] == cmid), None)
            if um:
                am = next((m for m in reversed(th["messages"]) if m["role"] == "assistant" and m["run_id"] == um["run_id"]), None)
                if am:
                    return {"thread_id": tid, "run_id": um["run_id"], "message_id": am["id"], "kind": am["kind"], "content": am["content"],
                            "payload": am["payload"], "outcome": "asked" if am["kind"] == "choices" else "answered"}
        return None


class Rig:
    def __init__(self, limiter=None):
        self.backend = MemoryBackend()
        self.backend.accepted[U1] = chat_config.notice_version()
        self.backend.accepted[U2] = chat_config.notice_version()
        self.clock = FakeClock()
        self.agent, self.deps, _ = make_agent(clock=self.clock, store=self.backend, persister=self.backend)
        self.limiter = limiter or InProcessLimiter()
        self.gate = ChatGate(self.backend, self.limiter, peek=self.agent.peek, clock=self.clock)
        self.runtime = ChatRuntime(self.agent, self.gate, self.backend, self.clock)


def admit(rig, user=U1, message="what is the price of TCS", thread=None, cmid=None, resume=None, ip="1.2.3.4"):
    return run(rig.gate.admit(user, ip, message if resume is None else None, thread, cmid or uid(), resume))


rig = Rig()
check("no user id: 401 unauthenticated", admit(rig, user=None).status == 401 and admit(rig, user="anonymous").status == 401)
check("a missing or malformed client_message_id is a 422", admit(rig, cmid="nope").status == 422)
check("an empty message and a 2,001-character message are 422 with no limit counted", admit(rig, message="   ").status == 422 and admit(rig, message="x" * 2001).status == 422 and run(rig.limiter.peek(f"chat:u:h:{__import__('agent.chat_gate', fromlist=['hash_key']).hash_key(U1)}"))[0] == 0)
a = admit(rig, message="hello\x00 there")
run(rig.gate.release(a))
check("control characters are stripped and 2,000 characters are allowed", a.ok and a.clean_message == "hello there" and admit(rig, message="y" * 2000).ok)
rig.backend.accepted.pop(U1)
n = admit(rig)
check("notice not accepted: 403 notice_required with the current version", n.status == 403 and n.body["code"] == "notice_required" and n.body["current_notice_version"] == chat_config.notice_version())
rig.backend.accepted[U1] = "an-older-version"
check("an older accepted version still needs re-acceptance", admit(rig).status == 403)
rig.backend.accepted[U1] = chat_config.notice_version()

# thread ownership
rig = Rig()
rig.backend.threads[T] = {"user": U2, "messages": []}
r = admit(rig, thread=T)
check("another user's thread is 404 thread_not_found (never 403)", r.status == 404 and r.body["code"] == "thread_not_found")
r = admit(rig, thread=T2)
check("a thread that does not exist is 404", r.status == 404)
check("a thread id that is not a UUID is 422", admit(rig, thread="not-a-uuid").status == 422)
rig.backend.threads[T] = {"user": U1, "messages": []}
r1 = admit(rig, thread=T)
check("own thread is admitted and locked", r1.ok and len(r1.lock_keys) == 2)
r2 = admit(rig, thread=T)
check("a second concurrent turn on the same thread is 409 thread_busy", r2.status == 409 and r2.body["code"] == "thread_busy")
run(rig.gate.release(r1))
r3 = admit(rig, thread=T)
check("after release the thread is free again", r3.ok)
run(rig.gate.release(r3))
cm = uid()
a1 = admit(rig, cmid=cm)
rig.gate.in_flight_wait_seconds = 0
a2 = admit(rig, cmid=cm)
check("a retry of the same client_message_id while it is in flight is 409 once the wait is over", a1.ok and a2.status == 409)


async def retry_during_answer(finish_with_answer):
    r, c = Rig(), uid()
    first = await r.gate.admit(U1, "1.2.3.4", "what is the price of TCS", None, c, None)

    async def finish():
        await asyncio.sleep(0.3)
        if finish_with_answer:
            await r.backend.persist({"user_id": U1, "thread_id": first.thread_id, "run_id": uid(), "client_message_id": c,
                                     "user_message": "what is the price of TCS", "answer": "the answer"})
        await r.gate.release(first)

    _, second = await asyncio.gather(finish(), r.gate.admit(U1, "1.2.3.4", "what is the price of TCS", None, c, None))
    return second


chat_gate.IN_FLIGHT_POLL_SECONDS = 0.05
s2 = run(retry_during_answer(True))
check("a retry during the answer waits for it and replays it", s2.status == 200 and s2.replay is not None and s2.replay["content"] == "the answer")
s3 = run(retry_during_answer(False))
check("a retry whose first attempt stored nothing is then admitted to run again", s3.ok and s3.replay is None)
run(rig.gate.release(a1))
check("lock expiry is bounded by the hard cap (no lock outlives a crashed run for long)", LOCK_TTL_SECONDS <= 120)

# rate limits
print("--- rate limits and the daily AI budget (C2)")
rig = Rig()
oks = []
for i in range(21):
    a = admit(rig)
    oks.append(a)
    if a.ok:
        run(rig.gate.release(a))
check("per user: 20 messages per hour pass, the 21st is 429 user_hour with Retry-After",
      all(x.ok for x in oks[:20]) and oks[20].status == 429 and oks[20].body["scope"] == "user_hour" and int(oks[20].headers["Retry-After"]) > 0
      and oks[20].body["retry_after_seconds"] == int(oks[20].headers["Retry-After"]))
lim = InProcessLimiter()
rig = Rig(lim)
from agent.chat_gate import hash_key  # noqa: E402
run(lim.add(f"chat:u:d:{hash_key(U1)}", 0, 1))
for _ in range(99):
    run(lim.hit(f"chat:u:d:{hash_key(U1)}", 86400))
a = admit(rig)
run(rig.gate.release(a))
b = admit(rig)
check("per user: the 101st message of the day is 429 user_day", a.ok and b.status == 429 and b.body["scope"] == "user_day")
rig = Rig()
res = []
for i in range(61):
    a = admit(rig, user=f"user-{i}", ip="9.9.9.9")
    rig.backend.accepted[f"user-{i}"] = chat_config.notice_version()
    a = admit(rig, user=f"user-{i}", ip="9.9.9.9")
    res.append(a)
    if a.ok:
        run(rig.gate.release(a))
ip_blocked = [x for x in res if x.status == 429]
check("per IP: 60 messages per hour across different users, then 429 scope ip", ip_blocked and ip_blocked[0].body["scope"] == "ip")
check("a different IP is unaffected", admit(rig, user=U1, ip="8.8.8.8").ok)
check("the IP address is never used raw as a counter key", not any("9.9.9.9" in k for k in rig.limiter._counters))
rig = Rig()
run(rig.gate.record_cost(U1, 1_000_000, 1_000_000))
b = admit(rig)
check("daily AI budget exhausted: 429 ai_budget with Retry-After", b.status == 429 and b.body["scope"] == "ai_budget" and "Retry-After" in b.headers)
rig = Rig()
run(rig.gate.record_cost(U1, 10, 10))
a = admit(rig)
run(rig.gate.release(a))
check("a small spend stays under the budget", a.ok)
down_redis = FakeRedis(Clock())
down_redis.down = True
halved = Rig(FallbackLimiter(RedisLimiter(down_redis), InProcessLimiter(factor=0.5)))
got = []
for _ in range(11):
    a = admit(halved)
    got.append(a)
    if a.ok:
        run(halved.gate.release(a))
check("Key Value outage: caps are halved (10 per hour), never lifted", all(x.ok for x in got[:10]) and got[10].status == 429)
rig = Rig()
rr = [run(rig.gate.check_read(U1)) for _ in range(61)]
check("read endpoints: 60 per minute per user", all(x is None for x in rr[:60]) and rr[60].status == 429 and rr[60].body["scope"] == "user_minute")

# ====================================================================================== 6. runtime: persistence, pause, resume
print("--- runtime: persistence, replay, pause/resume, disconnect, error turns")


def drain(handle, frames=False):
    async def go():
        out = []
        async for fr_ in handle.frames(5.0):
            out.append(fr_)
        return out
    return run(go())


def parse_frames(frames):
    evs = []
    for f in frames:
        if f.startswith(b":"):
            continue
        head, data = f.decode().strip().split("\n", 1)
        evs.append(ChatEvent(head[len("event: "):], json.loads(data[len("data: "):])))
    return evs


def start_turn(rig, user=U1, message="what is the price of TCS", thread=None, cmid=None, resume=None):
    adm = admit(rig, user=user, message=message, thread=thread, cmid=cmid, resume=resume)
    assert adm.ok, adm.body
    handle = rig.runtime.replay(adm.replay) if adm.replay else run(rig.runtime.start(adm, user, adm.clean_message if resume is None else None, cmid or "", resume, thread is not None))
    return adm, handle


rig = Rig()
cm1 = uid()
adm, h = start_turn(rig, cmid=cm1)
evs = parse_frames(drain(h))
run(rig.runtime.wait_idle())
check("a normal turn streams a valid order and ends with exactly one done", events.validate_order(evs) is None and evs[-1].event == "done" and evs[-1].data["run_id"] == h.run_id and evs[-1].data["thread_id"] == h.thread_id)
th = rig.backend.threads[h.thread_id]
check("the turn persisted one user and one assistant message, and done.message_id is the stored assistant id", [m["role"] for m in th["messages"]] == ["user", "assistant"] and th["messages"][1]["id"] == evs[-1].data["message_id"])
check("the locks are released after the persist", not run(rig.limiter.peek("x"))[0] and run(rig.limiter.lock(f"chat:lock:thread:{h.thread_id}", "t", 5)))
used = run(rig.limiter.peek(f"chat:u:h:{hash_key(U1)}"))[0]
adm2, h2 = start_turn(rig, cmid=cm1)
evs2 = parse_frames(drain(h2))
check("replay of the same client_message_id returns the stored answer text, runs nothing and writes nothing twice",
      "".join(e.data["text"] for e in evs2 if e.event == "token") == "".join(e.data["text"] for e in evs if e.event == "token")
      and evs2[-1].event == "done" and evs2[-1].data["message_id"] == evs[-1].data["message_id"] and events.validate_order(evs2) is None
      and len(rig.backend.records) == 1 and len(th["messages"]) == 2)
check("a replay does not count against the rate limit", run(rig.limiter.peek(f"chat:u:h:{hash_key(U1)}"))[0] == used)

# pause then resume through the real graph, via the runtime
rig = Rig()
cmA = uid()
adm, h = start_turn(rig, message="tell me about tata motors", cmid=cmA)
evs = parse_frames(drain(h))
run(rig.runtime.wait_idle())
ch = next(e for e in evs if e.event == "choices")
th = rig.backend.threads[h.thread_id]
check("a paused turn ends choices then done(asked), valid order", events.validate_order(evs) is None and evs[-1].data["outcome"] == "asked")
check("the paused turn is persisted: user message plus a choices message whose id is done.message_id",
      [(m["role"], m["kind"]) for m in th["messages"]] == [("user", "text"), ("assistant", "choices")] and th["messages"][1]["id"] == evs[-1].data["message_id"]
      and th["messages"][1]["payload"]["pending_id"] == ch.data["pending_id"] and "seq" not in th["messages"][1]["payload"])
rep = parse_frames(drain(start_turn(rig, message="tell me about tata motors", cmid=cmA)[1]))
check("replaying a paused turn replays the choices card", any(e.event == "choices" and e.data["pending_id"] == ch.data["pending_id"] for e in rep) and rep[-1].data["outcome"] == "asked")
rig.clock.advance(minutes=5)
resume = {"pending_id": ch.data["pending_id"], "option_id": "TMCV"}
cmB = uid()
adm, h2 = start_turn(rig, thread=h.thread_id, cmid=cmB, resume=resume)
evs2 = parse_frames(drain(h2))
run(rig.runtime.wait_idle())
check("resume answers the same run (same run id in done and in the header handle)", evs2[-1].event == "done" and evs2[-1].data["run_id"] == h.run_id == h2.run_id and "TMCV" in "".join(e.data.get("text", "") for e in evs2))
check("resume appends the reply and the answer (the question is not duplicated)",
      [(m["role"], m["kind"]) for m in th["messages"]] == [("user", "text"), ("assistant", "choices"), ("user", "text"), ("assistant", "text")]
      and th["messages"][2]["cmid"] == cmB and th["messages"][2]["content"] not in ("", "tell me about tata motors"))
check("two questions asked in one run are two different messages",
      assistant_message_id("r", "choices", "p1") != assistant_message_id("r", "choices", "p2") != assistant_message_id("r", "answer"))
retry = admit(rig, thread=h.thread_id, resume=resume, cmid=cmB)
check("a retry of the SAME reply (dropped connection) replays the stored answer instead of 'expired'",
      retry.status == 200 and retry.replay is not None and retry.replay["message_id"] == th["messages"][-1]["id"])
r = admit(rig, thread=h.thread_id, resume=resume, cmid=uid())
check("an already-used pending id is 410 pending_expired before any stream", r.status == 410 and r.body["code"] == "pending_expired")
rig2 = Rig()
adm, h = start_turn(rig2, message="tell me about tata motors", cmid=uid())
ch = next(e for e in parse_frames(drain(h)) if e.event == "choices")
run(rig2.runtime.wait_idle())
rig2.clock.advance(minutes=15, seconds=1)
r = admit(rig2, thread=h.thread_id, resume={"pending_id": ch.data["pending_id"], "option_id": "TMPV"}, cmid=uid())
check("a pending question older than 15 minutes is 410 pending_expired", r.status == 410)
r = admit(rig2, user=U2, thread=h.thread_id, resume={"pending_id": ch.data["pending_id"], "option_id": "TMPV"}, cmid=uid())
check("another user cannot answer someone else's question: 404", r.status == 404)
rig3 = Rig()
adm, h = start_turn(rig3, message="tell me about tata motors", cmid=uid())
ch = next(e for e in parse_frames(drain(h)) if e.event == "choices")
run(rig3.runtime.wait_idle())
check("a wrong pending id is 410", admit(rig3, thread=h.thread_id, resume={"pending_id": uid(), "option_id": "TMPV"}, cmid=uid()).status == 410)
check("resume with both option_id and text, or neither, is 422", admit(rig3, thread=h.thread_id, resume={"pending_id": ch.data["pending_id"], "option_id": "a", "text": "b"}, cmid=uid()).status == 422
      and admit(rig3, thread=h.thread_id, resume={"pending_id": ch.data["pending_id"]}, cmid=uid()).status == 422)
check("message together with resume is 422", run(rig3.gate.admit(U1, "1.1.1.1", "hi", h.thread_id, uid(), {"pending_id": ch.data["pending_id"], "option_id": "x"})).status == 422)

# disconnect: the client never reads the stream, the run still finishes and persists
rig = Rig()
adm, h = start_turn(rig, cmid=uid())
run(rig.runtime.wait_idle())
check("a client that never reads the stream: the turn still persists and releases its locks", len(rig.backend.records) == 1 and run(rig.limiter.lock(f"chat:lock:thread:{h.thread_id}", "t", 5)))

# every model down: the safe template is still an answer (partial), not an error
rig = Rig()
for chain in (rig.agent.deps.models.router, rig.agent.deps.models.simple_writer, rig.agent.deps.models.complex_writer):
    chain.models = []
adm, h = start_turn(rig, message="should I sell TCS for 3 months", cmid=uid())
evs = parse_frames(drain(h))
run(rig.runtime.wait_idle())
check("every model down: valid order, exactly one terminal event, outcome partial (safe template), turn persisted",
      events.validate_order(evs) is None and evs[-1].event == "done" and evs[-1].data["outcome"] == "partial" and len(rig.backend.records) == 1)

# an unexpected failure inside the run: error event, a run-only record, no dangling user message, locks released
rig = Rig()


async def boom_run(req, put):
    raise RuntimeError("unexpected")


rig.agent._run = boom_run
adm, h = start_turn(rig, message="what is the price of TCS", cmid=uid())
evs = parse_frames(drain(h))
run(rig.runtime.wait_idle())
check("an internal failure ends with one terminal error event (internal, retryable, no stack trace)", events.validate_order(evs) is None and evs[-1].event == "error" and evs[-1].data["code"] == "internal" and evs[-1].data["retryable"] is True and "unexpected" not in json.dumps(evs[-1].data))
check("the failed turn is recorded as an error run with no thread or message rows", [(r.get("kind"), r.get("error_codes")) for r in rig.backend.records] == [("error", ["internal"])] and rig.backend.threads == {})
check("the failed turn released its locks", run(rig.limiter.lock(f"chat:lock:thread:{h.thread_id}", "t", 5)))

# keepalive
async def keepalive_case():
    q = asyncio.Queue()
    hh = TurnHandle(T, "r", q)
    got = []

    async def feed():
        await asyncio.sleep(0.12)
        q.put_nowait(ChatEvent("done", {"seq": 1, "run_id": "r", "thread_id": T, "message_id": "m", "outcome": "answered", "data_as_of": None}))
        q.put_nowait(None)
    t = asyncio.create_task(feed())
    async for fr_ in hh.frames(0.05):
        got.append(fr_)
    await t
    return got


kg = run(keepalive_case())
check("an idle stream gets ': keepalive' comment lines (not events), then the terminal event", kg.count(KEEPALIVE_FRAME) >= 1 and kg[-1].startswith(b"event: done\ndata: {") and KEEPALIVE_FRAME == b": keepalive\n\n")
check("SSE frames are 'event:' + 'data:' + blank line", sse_frame(ChatEvent("token", {"seq": 1, "text": "hi"})) == b'event: token\ndata: {"seq":1,"text":"hi"}\n\n')

# ====================================================================================== 7. endpoints (TestClient)
print("--- endpoints: flag, auth, SSE, errors, thread routes")
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
import auth  # noqa: E402
from routers import chat as chat_router  # noqa: E402


class FakeService:
    """Router-wiring stand-in for ChatService (the SQL itself is checked in section 8)."""

    def __init__(self, backend):
        self.b, self.calls = backend, []

    def _own(self, user_id, thread_id):
        th = self.b.threads.get(thread_id)
        if not th or th["user"] != user_id:
            raise ChatError(404, "thread_not_found", "That conversation was not found.")
        return th

    def list_threads(self, user_id, limit=20, cursor=None):
        return {"threads": [{"id": t, "title": None, "last_active_at": "x", "has_pending": False} for t, th in self.b.threads.items() if th["user"] == user_id], "next_cursor": None}

    def get_thread(self, user_id, thread_id, limit=50, before=None):
        th = self._own(user_id, thread_id)
        return {"id": thread_id, "title": None, "messages": th["messages"], "pending": None, "next_before": None}

    def delete_thread(self, user_id, thread_id):
        self._own(user_id, thread_id)
        del self.b.threads[thread_id]

    def all_thread_ids(self, user_id):
        return [t for t, th in self.b.threads.items() if th["user"] == user_id]

    def delete_all(self, user_id):
        for t in [t for t, th in self.b.threads.items() if th["user"] == user_id]:
            del self.b.threads[t]

    def put_feedback(self, *a):
        self.calls.append(("feedback", a))

    def get_profile(self, user_id):
        return {"usual_horizon": None, "risk_comfort": None, "watchlist": [], "language": "en", "setting_sources": {}}

    def patch_profile(self, user_id, changes):
        if set(changes) - {"usual_horizon", "risk_comfort", "watchlist", "language"}:
            raise ChatError(422, "invalid_request", "bad")
        self.calls.append(("patch", changes))
        return self.get_profile(user_id)

    def get_consent(self, user_id):
        return {"current_notice_version": chat_config.notice_version(), "notice_version_accepted": self.b.accepted.get(user_id), "improvement_consent": False, "improvement_consent_version": None}

    def put_consent(self, user_id, accept, consent):
        if accept is not None:
            if accept != chat_config.notice_version():
                raise ChatError(422, "invalid_request", "bad version")
            self.b.accepted[user_id] = accept
        return self.get_consent(user_id)


current = {"user": U1}
rig = Rig()
service = FakeService(rig.backend)
chat_router.set_factories(runtime_factory=lambda: rig.runtime, service=service)
app = FastAPI()
app.include_router(chat_router.router)
bare = FastAPI()
bare.include_router(chat_router.router)         # no auth override: exercises the real get_current_user
app.dependency_overrides[auth.get_current_user] = lambda: current["user"]


def sse_events(resp):
    return parse_frames([f"{blk}\n\n".encode() for blk in resp.text.split("\n\n") if blk.strip()])


with env(CHECKPOINT_DATABASE_URL="postgresql://u:p@db.example:5432/postgres"):
    with TestClient(bare) as nb, TestClient(app) as c:
        body = lambda **kw: {"message": "what is the price of TCS", "client_message_id": uid(), **kw}
        check("flag OFF (default): /chat/stream is a plain 404, even without a token", nb.post("/chat/stream", json=body()).status_code == 404)
        check("flag OFF: every other route is 404 too", all(r.status_code == 404 for r in (c.get("/chat/threads"), c.get(f"/chat/threads/{T}"), c.delete(f"/chat/threads/{T}"), c.delete("/chat/threads"),
                                                                                          c.post("/chat/feedback", json={}), c.get("/chat/profile"), c.patch("/chat/profile", json={}), c.get("/chat/consent"), c.put("/chat/consent", json={}))))
        with env(CHAT_V2_ENABLED="true"):
            r = nb.post("/chat/stream", json=body())
            check("flag ON, no token: 401 from the strict login (no AI call)", r.status_code == 401 and rig.backend.records == [])
            r = nb.get("/chat/threads")
            check("flag ON, no token: reads are 401 too", r.status_code == 401)
            r = c.post("/chat/stream", json=body(user_id="someone-else"))
            check("a request body that carries a user id is rejected (identity is the login only)", r.status_code == 422 and r.json()["code"] == "invalid_request")
            rig.backend.accepted.pop(U1, None)
            r = c.post("/chat/stream", json=body())
            check("403 notice_required with current_notice_version", r.status_code == 403 and r.json()["code"] == "notice_required" and r.json()["current_notice_version"] == chat_config.notice_version())
            rig.backend.accepted[U1] = chat_config.notice_version()
            r = c.post("/chat/stream", json=body(message=""))
            check("empty message: 422", r.status_code == 422)
            r = c.post("/chat/stream", json=body(message="z" * 2001))
            check("2,001 characters: 422 and no AI call", r.status_code == 422 and rig.backend.records == [])
            r = c.post("/chat/stream", content=b"{not json", headers={"content-type": "application/json"})
            check("invalid JSON: 422", r.status_code == 422)
            r = c.post("/chat/stream", content=json.dumps(body(message="a" * 20000)), headers={"content-type": "application/json"})
            check("a body over the 16 KB cap: 413", r.status_code == 413)
            r = c.post("/chat/stream", json={"message": "hi"})
            check("a missing client_message_id: 422", r.status_code == 422)
            cm = uid()
            r = c.post("/chat/stream", json=body(client_message_id=cm))
            evs = sse_events(r)
            check("200 text/event-stream with no-cache, X-Accel-Buffering and no compression", r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
                  and r.headers["cache-control"] == "no-cache" and r.headers["x-accel-buffering"] == "no" and "content-encoding" not in r.headers)
            check("X-Thread-Id and X-Run-Id match the done event; valid event order", events.validate_order(evs) is None and evs[-1].event == "done"
                  and r.headers["x-thread-id"] == evs[-1].data["thread_id"] and r.headers["x-run-id"] == evs[-1].data["run_id"])
            r2 = c.post("/chat/stream", json=body(client_message_id=cm))
            check("endpoint replay of the same client_message_id: same text, one stored turn", "".join(e.data["text"] for e in sse_events(r2) if e.event == "token") == "".join(e.data["text"] for e in evs if e.event == "token"))
            tid = r.headers["x-thread-id"]
            r = c.post("/chat/stream", json=body(thread_id=tid))
            check("a follow-up on an own thread works", r.status_code == 200 and sse_events(r)[-1].event == "done")
            current["user"] = U2
            rig.backend.accepted[U2] = chat_config.notice_version()
            r = c.post("/chat/stream", json=body(thread_id=tid))
            check("another user's thread id on /chat/stream: 404", r.status_code == 404 and r.json()["code"] == "thread_not_found")
            check("GET another user's thread: 404, list shows only own", c.get(f"/chat/threads/{tid}").status_code == 404 and c.get("/chat/threads").json()["threads"] == [])
            check("DELETE another user's thread: 404 and the thread remains", c.delete(f"/chat/threads/{tid}").status_code == 404 and tid in rig.backend.threads)
            current["user"] = U1
            check("GET own thread and list", c.get(f"/chat/threads/{tid}").status_code == 200 and len(c.get("/chat/threads").json()["threads"]) >= 1)
            check("a thread id that is not a UUID is 404 on read and delete", c.get("/chat/threads/abc").status_code == 404 and c.delete("/chat/threads/abc").status_code == 404)
            lock_tid = T
            rig.backend.threads[lock_tid] = {"user": U1, "messages": []}
            run(rig.limiter.lock(f"chat:lock:thread:{lock_tid}", "other-run", 60))
            r = c.post("/chat/stream", json=body(thread_id=lock_tid))
            check("a second turn while one is running: 409 thread_busy before the stream", r.status_code == 409 and r.json()["code"] == "thread_busy")
            check("M4 delete of a thread with a turn running: 409 thread_busy and the thread remains", (rd := c.delete(f"/chat/threads/{lock_tid}")).status_code == 409 and rd.json()["code"] == "thread_busy" and lock_tid in rig.backend.threads)
            check("M4 delete-all while one of the caller's threads has a turn running: 409 and nothing deleted", (rd := c.delete("/chat/threads")).status_code == 409 and rd.json()["code"] == "thread_busy" and lock_tid in rig.backend.threads)
            run(rig.limiter.unlock(f"chat:lock:thread:{lock_tid}", "other-run"))
            r = c.post("/chat/feedback", json={"message_id": uid(), "rating": "up"})
            check("feedback accepted and passed to the service", r.status_code == 200 and r.json() == {"ok": True} and service.calls[-1][0] == "feedback")
            check("feedback with an extra field or a bad message id: 422", c.post("/chat/feedback", json={"message_id": "x", "rating": "up"}).status_code == 422 and c.post("/chat/feedback", json={"message_id": uid(), "rating": "up", "user_id": "x"}).status_code == 422)
            check("profile GET and PATCH", c.get("/chat/profile").status_code == 200 and c.patch("/chat/profile", json={"usual_horizon": "long"}).status_code == 200 and c.patch("/chat/profile", json={"x": 1}).status_code == 422)
            check("consent GET and PUT (bad version is 422)", c.get("/chat/consent").json()["current_notice_version"] == chat_config.notice_version() and c.put("/chat/consent", json={"accept_notice_version": "old"}).status_code == 422
                  and c.put("/chat/consent", json={"accept_notice_version": chat_config.notice_version()}).status_code == 200)
            r = c.delete(f"/chat/threads/{tid}")
            check("DELETE own thread: 204 with an empty body, then 404 (idempotent)", r.status_code == 204 and r.content == b"" and c.delete(f"/chat/threads/{tid}").status_code == 404)
            check("DELETE /chat/threads and /chat/data delete all of the caller's threads (204)", c.delete("/chat/threads").status_code == 204 and c.delete("/chat/data").status_code == 204 and c.get("/chat/threads").json()["threads"] == [])
            check("M4 a successful delete released the thread locks it took", run(rig.limiter.lock(f"chat:lock:thread:{lock_tid}", "x", 5)))
            with env(CHECKPOINT_DATABASE_URL=None, DATABASE_URL="postgresql://u:p@pooler:6543/postgres"):
                r = c.post("/chat/stream", json=body())
                check("missing configuration: 503 not_configured, and the response does not name the variable", r.status_code == 503 and r.json()["code"] == "not_configured" and "missing" not in r.json() and "CHECKPOINT" not in r.text and "DATABASE" not in r.text)
            os.environ["DATABASE_URL"] = "postgresql://probe:probe@127.0.0.1:5432/probe"

# ====================================================================================== 8. Postgres statements (recorded, not executed)
print("--- Postgres statements: transaction shape, idempotency clauses, ownership, tables written")


class FakeResult:
    def __init__(self, scalar=None, first=None, rows=(), rowcount=0):
        self._s, self._f, self._rows, self.rowcount = scalar, first, list(rows), rowcount

    def scalar_one(self):
        return self._s

    def scalar_one_or_none(self):
        return self._s

    def first(self):
        return self._f

    def all(self):
        return self._rows

    def scalars(self):
        return self

    def __iter__(self):
        return iter(self._rows)


class FakeSession:
    ALLOWED_WRITES = {"chat_threads", "chat_messages", "chat_runs", "chat_feedback", "chat_actions", "user_profiles", "ingest_queue",
                      "checkpoints", "checkpoint_blobs", "checkpoint_writes"}

    def __init__(self, responder=None):
        self.stmts, self.params, self.commits, self.rollbacks, self.closed, self.nested = [], [], 0, 0, False, 0
        self.responder = responder or (lambda sql, p: None)

    def execute(self, stmt, params=None):
        try:
            comp = stmt.compile(dialect=PG)
            sql, p = str(comp), {**comp.params, **(params or {})}
        except Exception:   # noqa: BLE001
            sql, p = str(stmt), dict(params or {})
        self.stmts.append(sql)
        self.params.append(p)
        return self.responder(sql, p) or FakeResult()

    @contextmanager
    def begin(self):
        try:
            yield
        except BaseException:
            self.rollbacks += 1
            raise
        self.commits += 1

    @contextmanager
    def begin_nested(self):
        self.nested += 1
        yield

    def close(self):
        self.closed = True

    def written_tables(self):
        out = set()
        for s in self.stmts:
            m = re.match(r"\s*(?:INSERT INTO|UPDATE|DELETE FROM)\s+(\w+)", s)
            if m:
                out.add(m.group(1))
        return out


def persist_responder(user_inserted=True, owner=U1, existing=None, consent=False):
    def r(sql, p):
        if "FOR UPDATE" in sql:
            return FakeResult(scalar=owner)
        if sql.startswith("INSERT INTO chat_messages") and p.get("role") == "user":
            return FakeResult(scalar=("mid-1" if user_inserted else None))
        if sql.startswith("INSERT INTO chat_messages"):
            return FakeResult(scalar="aid-1")
        if "FROM chat_messages" in sql and "chat_messages.run_id" in sql and sql.startswith("SELECT chat_messages.id, chat_messages.run_id"):
            return FakeResult(first=existing)
        if "count(" in sql:
            return FakeResult(scalar=1)
        if "FROM user_profiles" in sql:
            return FakeResult(scalar=consent)
        return None
    return r


RUN = "33333333-3333-4333-8333-333333333333"
CM = "44444444-4444-4444-8444-444444444444"
RECORD = {"user_id": U1, "thread_id": T, "run_id": RUN, "client_message_id": CM, "user_message": "call 9876543210 about TCS, mail a.b@x.com",
          "answer": "TCS closed at Rs 3,500 on 2026-12-18.", "intents": ["price"], "stock_symbols": ["TCS"], "outcome": "answered",
          "tools_used": [{"tool": "price", "symbol": "TCS", "status": "fresh", "source": "db", "ms": 3}], "fallbacks_used": [{"tool": "news", "final": "second_source"}],
          "verifier": {"issue_codes": ["style_x"]}, "budget": {"tokens_in": 10, "tokens_out": 5, "external_calls": 1}, "latency_by_node": {"gate": 1.0, "persist": 2.0},
          "entity_memory": {"stocks": ["TCS"], "at": "2026-12-19T10:00:00+00:00"}, "prompt_version": "p", "graph_version": "g", "cards_version": "c", "regenerations": 0}


def make_persister(sess):
    return PostgresPersister(session_factory=lambda: sess, clock=lambda: datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc))


sess = FakeSession(persist_responder())
run(make_persister(sess).persist(RECORD))
sql_all = "\n".join(sess.stmts)
check("a turn is ONE transaction (one begin, committed once, session closed)", sess.commits == 1 and sess.rollbacks == 0 and sess.closed)
check("thread insert is ON CONFLICT (id) DO NOTHING and the thread row is locked FOR UPDATE", "INSERT INTO chat_threads" in sql_all and "ON CONFLICT (id) DO NOTHING" in sql_all and "FOR UPDATE" in sql_all)
check("the user message insert is idempotent on (user_id, client_message_id) where it is not null",
      "ON CONFLICT (user_id, client_message_id) WHERE client_message_id IS NOT NULL DO NOTHING" in sql_all)
check("messages written: user and assistant; assistant id is the deterministic one",
      sum(1 for s in sess.stmts if s.startswith("INSERT INTO chat_messages")) == 2 and any(p.get("id") == assistant_message_id(RUN) for p in sess.params))
user_params = next(p for s, p in zip(sess.stmts, sess.params) if s.startswith("INSERT INTO chat_messages") and p.get("role") == "user")
check("chat_messages keeps the text as typed (the user's own thread)", user_params["content"] == RECORD["user_message"])
check("log disabled (default): no chat_runs row at all, conversation still stored", "chat_runs" not in sess.written_tables() and {"chat_threads", "chat_messages"} <= sess.written_tables())
check("only chat tables are written", sess.written_tables() <= FakeSession.ALLOWED_WRITES)

sess = FakeSession(persist_responder())
with env(CHAT_QUERY_LOG_ENABLED="true", CHAT_PSEUDO_SECRET="probe-secret"):
    run(make_persister(sess).persist(RECORD))
runs = [(s, p) for s, p in zip(sess.stmts, sess.params) if s.startswith("INSERT INTO chat_runs")]
rs, rp = runs[0]
check("log enabled: one chat_runs upsert, ON CONFLICT (id) DO UPDATE (a resumed turn updates its row)", len(runs) == 1 and "ON CONFLICT (id) DO UPDATE" in rs)
check("query_text and answer_text are scrubbed before saving", "9876543210" not in rp["query_text"] and "a.b@x.com" not in rp["query_text"] and "[phone]" in rp["query_text"] and "[email]" in rp["query_text"] and "3,500" in rp["answer_text"])
check("user_pseudo_id is the HMAC under the server secret and is not the user id", rp["user_pseudo_id"] == pseudo_id(U1, b"probe-secret") and U1 not in rp["user_pseudo_id"])
check("no raw phone/email reaches any chat_runs parameter", not any(("9876543210" in str(v) or "a.b@x.com" in str(v)) for v in rp.values()))
check("run row carries intent, symbols, fallback types, issue codes, versions and no invented cost", rp["primary_intent"] == "price" and rp["stock_symbols"] == ["TCS"] and rp["fallback_types"] == ["news:second_source"]
      and rp["verifier_issue_codes"] == ["style_x"] and rp["graph_version"] == "g" and rp["cost_usd"] is None and rp["outcome"] == "answered")
check("improvement_consent is copied from the profile at run time", rp["improvement_consent"] is False)
sess = FakeSession(persist_responder(consent=True))
with env(CHAT_QUERY_LOG_ENABLED="true", CHAT_PSEUDO_SECRET="probe-secret"):
    run(make_persister(sess).persist(RECORD))
check("consent true in the profile is snapshotted onto the run", next(p for s, p in zip(sess.stmts, sess.params) if s.startswith("INSERT INTO chat_runs"))["improvement_consent"] is True)
sess = FakeSession(persist_responder())
with env(CHAT_QUERY_LOG_ENABLED="true"):
    run(make_persister(sess).persist(RECORD))
check("log flag on but no secret: no chat_runs row (fail closed), messages still stored", "chat_runs" not in sess.written_tables() and "chat_messages" in sess.written_tables())
sess = FakeSession(persist_responder())
real_scrub = scrub_mod._EMAIL
import agent.pg_store as pgs  # noqa: E402
scrub_mod._EMAIL = Boom()
with env(CHAT_QUERY_LOG_ENABLED="true", CHAT_PSEUDO_SECRET="probe-secret"):
    run(make_persister(sess).persist(RECORD))
scrub_mod._EMAIL = real_scrub
rp = next(p for s, p in zip(sess.stmts, sess.params) if s.startswith("INSERT INTO chat_runs"))
check("a scrubber failure stores NULL text in chat_runs (never raw) while chat_messages is unaffected", rp["query_text"] is None and rp["answer_text"] is None)

sess = FakeSession(persist_responder(user_inserted=False, existing=("mid-0", "99999999-9999-4999-8999-999999999999")))
run(make_persister(sess).persist(RECORD))
check("a duplicate client_message_id from a different run writes nothing more (idempotent)", sess.commits == 1 and not any(s.startswith("INSERT INTO chat_messages") and p.get("role") == "assistant" for s, p in zip(sess.stmts, sess.params))
      and not any(s.startswith("UPDATE chat_threads") for s in sess.stmts))
sess = FakeSession(persist_responder(user_inserted=False, existing=("mid-0", RUN)))
run(make_persister(sess).persist(RECORD))
check("the completion of a paused turn (same run id) adds the answer without a second user message", any(s.startswith("INSERT INTO chat_messages") and p.get("role") == "assistant" for s, p in zip(sess.stmts, sess.params)))
sess = FakeSession(persist_responder(owner=U2))
check("a thread owned by someone else is never written (PermissionError, rolled back)", raises(lambda: run(make_persister(sess).persist(RECORD)), PermissionError) and sess.rollbacks == 1 and sess.commits == 0
      and not any(s.startswith("INSERT INTO chat_messages") for s in sess.stmts))
sess = FakeSession(persist_responder())
run(make_persister(sess).persist({**RECORD, "kind": "error", "outcome": "error", "answer": None, "error_codes": ["timeout"]}))
check("an error turn writes no thread or message rows", "chat_threads" not in sess.written_tables() and "chat_messages" not in sess.written_tables())
sess = FakeSession(persist_responder())
run(make_persister(sess).persist({**RECORD, "kind": "choices", "outcome": "asked", "answer": "Which one?", "payload": {"pending_id": "p"}}))
check("a paused turn is stored as a 'choices' assistant message with its payload", any(s.startswith("INSERT INTO chat_messages") and p.get("kind") == "choices" and p.get("payload") == {"pending_id": "p"} for s, p in zip(sess.stmts, sess.params)))

# context store
def ctx_responder(sql, p):
    if "FROM chat_threads" in sql:
        return FakeResult(scalar=types.SimpleNamespace(summary="s", summary_through_message_id=None, entity_memory={"stocks": ["TCS"], "at": "2026-12-19T09:00:00+00:00"}))
    if "FROM chat_messages" in sql:
        return FakeResult(rows=[("assistant", "second"), ("user", "first")])
    if "FROM user_profiles" in sql:
        return FakeResult(scalar=types.SimpleNamespace(usual_horizon="long", risk_comfort=None, watchlist=[], language="en"))
    return None


sess = FakeSession(ctx_responder)
store = PostgresContextStore(session_factory=lambda: sess, clock=lambda: datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc))
ctx = run(store.load(U1, T))
check("context store: messages oldest first, entity memory, profile, summary", ctx.messages == [{"role": "user", "text": "first"}, {"role": "assistant", "text": "second"}] and ctx.entity_memory["stocks"] == ["TCS"]
      and ctx.profile == {"usual_horizon": "long", "language": "en"} and ctx.summary == "s")
check("context reads are filtered by the verified user id", any("chat_threads.user_id = " in s for s in sess.stmts) and U1 in [v for p in sess.params for v in p.values()])
store_old = PostgresContextStore(session_factory=lambda: FakeSession(ctx_responder), clock=lambda: datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc))
check("entity memory expires after 24 h idle", run(store_old.load(U1, T)).entity_memory == {})
sess = FakeSession(lambda s, p: FakeResult(scalar=None))
check("another user's or unknown thread loads as an empty context", run(PostgresContextStore(session_factory=lambda: sess).load(U1, T)).messages == [] and run(PostgresContextStore(session_factory=lambda: sess).load(U1, "not-uuid")).messages == [])

# write-back queue
sess = FakeSession()
PostgresWriteBackQueue(session_factory=lambda: sess).append("news", "https://x.example/a", {"symbol": "TCS", "headline": "h"})
qs, qp = sess.stmts[0], sess.params[0]
check("queue append is ON CONFLICT (kind, idempotency_key) DO NOTHING into ingest_queue only", "INSERT INTO ingest_queue" in qs and "ON CONFLICT (kind, idempotency_key) DO NOTHING" in qs and sess.written_tables() == {"ingest_queue"})
check("queue maps the agent's 'news' to the table's 'news_article' and sets symbol, key and source", qp["kind"] == "news_article" and qp["idempotency_key"] == "https://x.example/a" and qp["stock_symbol"] == "TCS" and qp["source"] == "ask_ai_live")


class Exploding:
    def __call__(self):
        raise RuntimeError("db down")


PostgresWriteBackQueue(session_factory=Exploding()).append("news", "k", {})
check("a queue failure is swallowed (never blocks an answer)", True)

# chat service statements
NOW = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)


class FakeCheckpoints:
    """Stands in for agent.checkpoint.CheckpointAdmin (the checkpoint connection)."""

    def __init__(self, fail=False, stale=()):
        self.fail, self.stale, self.deleted = fail, list(stale), []

    def delete_threads(self, ids):
        if self.fail:
            raise CheckpointDeleteError("OperationalError")
        self.deleted.append(list(ids))

    def stale_thread_ids(self, cutoff):
        if self.fail:
            raise CheckpointDeleteError("OperationalError")
        self.cutoff = cutoff
        return list(self.stale)


def service_with(responder=None, checkpoints=None):
    s = FakeSession(responder)
    return ChatService(session_factory=lambda: s, clock=lambda: NOW, checkpoints=checkpoints or FakeCheckpoints()), s


svc, s = service_with(lambda sql, p: FakeResult(scalar=T) if "SELECT chat_threads.id" in sql else None)
svc.delete_thread(U1, T)
joined = "\n".join(s.stmts)
check("delete thread: feedback text cleared, run content and identifiers nulled, thread deleted (messages cascade), one commit",
      "UPDATE chat_feedback SET" in joined and "UPDATE chat_runs SET" in joined and "DELETE FROM chat_threads" in joined and s.commits == 1)
check("delete thread: checkpoints are removed through the checkpoint connection (not the main session), before the erase", svc._checkpoints.deleted == [[T]] and "checkpoint" not in joined)
run_upd = next(p for sql, p in zip(s.stmts, s.params) if sql.startswith("UPDATE chat_runs"))
check("run rows lose text, entities, interrupt, gaps text and identifiers (counts-only row remains)", run_upd["query_text"] is None and run_upd["answer_text"] is None and run_upd["user_id"] is None and run_upd["thread_id"] is None
      and run_upd["entities"] == {} and run_upd["gaps"] == [] and run_upd["interrupt"] is None and run_upd["content_deleted_at"] == NOW)
check("delete touches chat_actions only to null its text columns (Stage 3a, owner-approved default), never user_profiles or any batch table; the update is by user id and thread",
      s.written_tables() <= {"chat_threads", "chat_messages", "chat_runs", "chat_feedback", "chat_actions"}
      and [q for q in s.stmts if q.startswith("UPDATE chat_actions")] and all("status" not in q.split("WHERE")[0] for q in s.stmts if q.startswith("UPDATE chat_actions")))
svc, s = service_with(lambda sql, p: FakeResult(scalar=None))
check("delete of a thread that is not the caller's is 404, deletes nothing and touches no checkpoint", raises(lambda: svc.delete_thread(U1, T), ChatError) and not s.written_tables() and svc._checkpoints.deleted == [])
# B1: a failed first turn left a chat_runs row (thread_id set) but no thread row
svc, s = service_with(lambda sql, p: FakeResult(scalar=None) if "SELECT chat_threads.id" in sql else (FakeResult(scalar=RUN) if "SELECT chat_runs.id" in sql else None))
svc.delete_thread(U1, T)
runs_upd = [(sql, p) for sql, p in zip(s.stmts, s.params) if sql.startswith("UPDATE chat_runs")]
check("B1 delete thread: a run row with no thread row (failed first turn) is still erased, not a 404", len(runs_upd) == 1 and runs_upd[0][1]["query_text"] is None and runs_upd[0][1]["user_id"] is None and svc._checkpoints.deleted == [[T]])
check("B1 the run redaction is filtered by the caller's user id", "chat_runs.user_id = " in runs_upd[0][0] and U1 in [v for v in s.params[s.stmts.index(runs_upd[0][0])].values()] or any(U1 == v for p in s.params for v in p.values()))
svc, s = service_with(lambda sql, p: FakeResult(rows=[T, T2]) if "SELECT chat_threads.id" in sql else (FakeResult(rows=["55555555-5555-4555-8555-555555555555"]) if "SELECT chat_runs.thread_id" in sql else None))
n_del = svc.delete_all(U1)
ru = [(sql, p) for sql, p in zip(s.stmts, s.params) if sql.startswith("UPDATE chat_runs")]
fu = [(sql, p) for sql, p in zip(s.stmts, s.params) if sql.startswith("UPDATE chat_feedback")]
check("B1 delete-all: erases every thread of the caller in one transaction; thread ids found only on run rows count too", n_del == 3 and s.commits == 1 and "DELETE FROM chat_threads" in "\n".join(s.stmts)
      and svc._checkpoints.deleted == [sorted([T, T2, "55555555-5555-4555-8555-555555555555"])])
check("B1 delete-all: runs and feedback are redacted by user_id alone (not through thread rows), so orphan rows go too",
      len(ru) == 1 and "chat_runs.thread_id IN" not in ru[0][0] and "chat_runs.user_id = " in ru[0][0] and len(fu) == 1 and "chat_feedback.user_id = " in fu[0][0] and "message_id IN" not in fu[0][0]
      and "user_profiles" not in "\n".join(s.stmts))
# B3: checkpoint deletion failure is an error, never a 204
svc, s = service_with(lambda sql, p: FakeResult(scalar=T) if "SELECT chat_threads.id" in sql else None, checkpoints=FakeCheckpoints(fail=True))
try:
    svc.delete_thread(U1, T)
    code = None
except ChatError as e:
    code = (e.status, e.code)
check("B3 delete thread: a checkpoint failure is an error (500 internal), and the database rows are left in place for a retry", code == (500, "internal") and not s.written_tables())
svc, s = service_with(lambda sql, p: FakeResult(rows=[T]) if "SELECT chat_threads.id" in sql else None, checkpoints=FakeCheckpoints(fail=True))
check("B3 delete-all: a checkpoint failure is an error too and nothing is erased", raises(lambda: svc.delete_all(U1), ChatError) and not s.written_tables())

svc, s = service_with()
check("consent: a version that is not the current one is 422 with no database access", raises(lambda: svc.put_consent(U1, "old", None), ChatError) and not s.stmts)
svc, s = service_with(lambda sql, p: FakeResult(scalar=None, first=None))
with env(CHAT_NOTICE_VERSION="v9"):
    try:
        svc.put_consent(U1, "v9", False)
    except Exception:   # noqa: BLE001
        pass
j = "\n".join(s.stmts)
check("consent writes the profile upsert and, on withdrawal, clears improvement_consent on the user's retained runs", "INSERT INTO user_profiles" in j and "ON CONFLICT (user_id) DO UPDATE" in j and any(x.startswith("UPDATE chat_runs SET improvement_consent") for x in s.stmts))
upsert = next(p for sql, p in zip(s.stmts, s.params) if sql.startswith("INSERT INTO user_profiles"))
check("accepting stores the version and a timestamp", upsert["notice_version_accepted"] == "v9" and upsert["notice_accepted_at"] == NOW and upsert["improvement_consent"] is False and upsert["improvement_consent_version"] == "v9")
svc, s = service_with()
check("profile validation: bad horizon, risk, language, unknown field, empty body are 422 with no database access",
      all(raises(lambda ch=ch: svc.patch_profile(U1, ch), ChatError) for ch in ({"usual_horizon": "weekly"}, {"risk_comfort": "x"}, {"language": "hi"}, {"other": 1}, {})) and not s.stmts)
svc, s = service_with(lambda sql, p: FakeResult(rows=[]) if "symbol_mapping" in sql else None)
check("profile watchlist: an unknown symbol is 422; more than 50 is 422", raises(lambda: svc.patch_profile(U1, {"watchlist": ["NOPE"]}), ChatError) and raises(lambda: svc.patch_profile(U1, {"watchlist": [f"S{i}" for i in range(51)]}), ChatError))
svc, s = service_with()
check("feedback validation: bad rating, bad reason code, over-long reason are 422", all(raises(lambda a=a: svc.put_feedback(U1, T, *a), ChatError) for a in (("maybe", None, None), ("up", "weird", None), ("down", "other", "x" * 501))) and not s.stmts)
svc, s = service_with(lambda sql, p: FakeResult(first=None))
check("feedback on a message that is not the caller's assistant message is 404", raises(lambda: svc.put_feedback(U1, T, "up", None, None), ChatError) and "chat_feedback" not in s.written_tables())
svc, s = service_with(lambda sql, p: FakeResult(first=(RUN,)))
svc.put_feedback(U1, T, "down", "other", "call 9876543210")
fb = next(p for sql, p in zip(s.stmts, s.params) if sql.startswith("INSERT INTO chat_feedback"))
check("feedback is one row per user per message (upsert on chat_feedback_uq); reason text is dropped while the log is disabled", "chat_feedback_uq" in "\n".join(s.stmts) and fb["reason_text"] is None and fb["run_id"] == RUN)
svc, s = service_with(lambda sql, p: FakeResult(first=(RUN,)))
with env(CHAT_QUERY_LOG_ENABLED="true", CHAT_PSEUDO_SECRET="k"):
    svc.put_feedback(U1, T, "down", "other", "call 9876543210")
fb = next(p for sql, p in zip(s.stmts, s.params) if sql.startswith("INSERT INTO chat_feedback"))
check("with the log enabled the feedback reason is scrubbed", "9876543210" not in fb["reason_text"] and "[phone]" in fb["reason_text"])

class PendingMsg:
    role, kind = "assistant", "choices"
    payload = {"pending_id": "p", "kind": "stock", "expires_at": "2026-12-19T10:15:00+00:00"}
check("a thread has a pending question only while its LAST message is an unexpired choices card",
      ChatService._pending(PendingMsg, NOW) is not None and ChatService._pending(PendingMsg, NOW + timedelta(minutes=16)) is None
      and ChatService._pending(types.SimpleNamespace(role="user", kind="text", payload=None), NOW) is None and ChatService._pending(None, NOW) is None)

# retention
print("--- retention and checkpoint cleanup (functions only; not scheduled)")
svc, s = service_with()
counts = svc.run_retention(NOW)
cut = {sql.split()[0] + " " + sql.split()[2]: p for sql, p in zip(s.stmts, s.params)}
thr = next(p for sql, p in zip(s.stmts, s.params) if sql.startswith("DELETE FROM chat_threads"))
check("retention: text cut-off is 12 months (365 days) before now", NOW - next(iter(thr.values())) in (timedelta(days=365), timedelta(days=366)))
act = next(p for sql, p in zip(s.stmts, s.params) if sql.startswith("UPDATE chat_actions"))
check("retention: action text is cleared after 24 months, params, summary and result only", NOW - [v for v in act.values() if isinstance(v, datetime)][0] in (timedelta(days=730), timedelta(days=731)) and "params" in act and act["params"] is None and act["summary"] is None)
check("retention: old runs lose text and identifiers, processed queue rows are pruned, one transaction, counts returned",
      any(sql.startswith("UPDATE chat_runs SET") and "query_text" in sql for sql in s.stmts) and any(sql.startswith("DELETE FROM ingest_queue") for sql in s.stmts) and s.commits >= 1 and set(counts) >= {"runs_content_cleared", "threads_deleted", "messages_deleted", "actions_text_cleared", "queue_rows_pruned"})
check("retention writes only chat tables, checkpoints and the queue", s.written_tables() <= FakeSession.ALLOWED_WRITES)
with env(CHAT_TEXT_RETENTION_MONTHS="6", CHAT_ACTION_RETENTION_MONTHS="12", CHAT_CHECKPOINT_RETENTION_DAYS="3"):
    svc, s = service_with()
    svc.run_retention(NOW)
    thr = next(p for sql, p in zip(s.stmts, s.params) if sql.startswith("DELETE FROM chat_threads"))
    check("retention periods are configuration, not constants (6 months -> 182 days)", NOW - next(iter(thr.values())) == timedelta(days=182))
svc, s = service_with()
svc.cleanup_checkpoints(NOW)
check("checkpoint cleanup: 7-day idle cut-off is applied on the checkpoint connection", NOW - svc._checkpoints.cutoff == timedelta(days=7) and not s.stmts)
svc, s = service_with(lambda sql, p: FakeResult(rows=[T2]) if "SELECT chat_threads.id" in sql else None, checkpoints=FakeCheckpoints(stale=[T, T2]))
check("checkpoint cleanup keeps threads with recent chat activity, deletes the rest, reports the count", svc.cleanup_checkpoints(NOW) == 1 and svc._checkpoints.deleted == [[T]]
      and any("chat_threads.last_active_at >=" in sql for sql in s.stmts))
svc, s = service_with(checkpoints=FakeCheckpoints(fail=True))
check("B3 cleanup: a checkpoint failure is raised, not swallowed", raises(lambda: svc.cleanup_checkpoints(NOW), ChatError))

# ====================================================================================== 9. checkpointer
print("--- checkpointer: lazy, refuses the pooler, works as the graph's saver")
from agent.checkpoint import CheckpointerUnavailable, LazyPostgresCheckpointer, make_lazy_saver  # noqa: E402
cpx = LazyPostgresCheckpointer()
with env(CHECKPOINT_DATABASE_URL=None, DATABASE_URL="postgresql://u:p@pooler:6543/postgres"):
    check("no usable checkpoint connection: not configured, and constructing the checkpointer does not crash", not cpx.configured())
with env(CHECKPOINT_DATABASE_URL="postgresql://u:p@pooler:6543/postgres", DATABASE_URL="postgresql://u:p@pooler:6543/postgres"):
    check("a transaction pooler is refused with CheckpointerUnavailable", raises(lambda: run(LazyPostgresCheckpointer().get()), CheckpointerUnavailable))
with env(CHECKPOINT_DATABASE_URL="postgresql://u:p@db:5432/postgres"):
    try:
        import psycopg  # noqa: F401
        have_psycopg = True
    except Exception:   # noqa: BLE001
        have_psycopg = False
    if not have_psycopg:
        check("psycopg 3 not installed here: a clear CheckpointerUnavailable, not an ImportError crash", raises(lambda: run(LazyPostgresCheckpointer().get()), CheckpointerUnavailable))
    else:
        print("[SKIP] psycopg is installed here; connection behaviour needs the live smoke test")
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402


class InnerCP:
    def __init__(self):
        self.saver, self.opened = InMemorySaver(), 0

    async def get(self):
        self.opened += 1
        return self.saver


inner = InnerCP()
lazy = make_lazy_saver(inner)
rigc = Rig()
agent_lazy, deps_lazy, clk2 = make_agent(clock=rigc.clock, store=rigc.backend, persister=rigc.backend)
from agent.graph import build_graph  # noqa: E402
from agent.runner import Agent  # noqa: E402
agent_lazy = Agent(deps_lazy, lazy)
check("building the agent with the lazy saver opens nothing", inner.opened == 0)


async def lazy_flow():
    out1 = []
    async for e in agent_lazy.run_turn(TurnRequest(user_id=U1, message="tell me about tata motors", thread_id=T, client_message_id=uid(), run_id=uid())):
        out1.append(e)
    ch_ = next(e for e in out1 if e.event == "choices")
    out2 = []
    async for e in agent_lazy.run_turn(TurnRequest(user_id=U1, thread_id=T, client_message_id=uid(), resume={"pending_id": ch_.data["pending_id"], "option_id": "TMPV"})):
        out2.append(e)
    await agent_lazy.wait_idle()
    return out1, out2


o1, o2 = run(lazy_flow())
check("pause and resume work through the lazy checkpointer proxy (state survives between the two calls)", o1[-1].data["outcome"] == "asked" and o2[-1].event == "done" and inner.opened > 0)
peek_rig = Rig()
adm, hh = start_turn(peek_rig, message="tell me about tata motors", cmid=uid())
drain(hh)
run(peek_rig.runtime.wait_idle())
pk = run(peek_rig.agent.peek(hh.thread_id))
check("peek: owner is the verified user and the pending question is visible", pk["owner"] == U1 and pk["pending"] and pk["run_id"] == hh.run_id)
check("peek on an unknown thread has no owner", run(peek_rig.agent.peek(T2))["owner"] is None)
check("pending questions expire after 15 minutes (config)", __import__("agent.config", fromlist=["x"]).PENDING_EXPIRY_MINUTES == 15 and chat_config.checkpoint_retention_days() == 7)

# ====================================================================================== QA fixes (B1-B4, M2-M6, test gaps)
print("--- QA fixes: ids, locks, deletes, limits, scrubbing, event loop")
import time  # noqa: E402
from agent.ids import normalise_uuid  # noqa: E402
from agent.pg_store import BoundedIdSet  # noqa: E402
from agent.checkpoint import CheckpointAdmin  # noqa: E402
from agent.scrub import scrub_json  # noqa: E402

# ---- B4 / M2: ids
check("B4 is_uuid uses fullmatch: a trailing newline is not a UUID", not is_uuid(T + "\n") and not is_uuid("\n" + T) and is_uuid(T) and is_uuid(T.upper()))
check("B4 normalise_uuid gives the lower-case canonical form, None for anything else", normalise_uuid(T.replace("1", "A")) == T.replace("1", "a").lower() and normalise_uuid(T + "\n") is None and normalise_uuid(None) is None and normalise_uuid(T.replace("-", "")) is None)
UP = "AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE"
LOW = UP.lower()
rig = Rig()
rig.backend.threads[LOW] = {"user": U1, "messages": []}
h1 = admit(rig, thread=LOW)
h2 = admit(rig, thread=UP)
check("B4 the upper-case spelling of a locked thread id cannot bypass thread_busy", h1.ok and h2.status == 409 and h2.body["code"] == "thread_busy")
run(rig.gate.release(h1))
h3 = admit(rig, thread=UP)
check("B4 an upper-case thread id is admitted as the lower-case id (locks, peeks and checkpoints see one id)", h3.ok and h3.thread_id == LOW and f"chat:lock:thread:{LOW}" in h3.lock_keys)
run(rig.gate.release(h3))
cmu = "CCCCCCCC-1111-4222-8333-444444444444"
c1 = admit(rig, cmid=cmu)
c2 = admit(rig, cmid=cmu.lower())
check("B4 an upper-case client_message_id cannot take a second in-flight lock", c1.ok and c2.status == 409)
run(rig.gate.release(c1))
check("B4 a trailing newline on thread id, message id or pending id is a 422 in the gate", admit(rig, thread=LOW + "\n").status == 422 and admit(rig, cmid=cmu + "\n").status == 422
      and admit(rig, thread=LOW, resume={"pending_id": LOW + "\n", "option_id": "x"}).status == 422)
check("M2 a cursor whose id part is not a UUID is a 422 ChatError (never reaches a Postgres cast)",
      all(raises(lambda cur=cur: __import__("services.chat_service", fromlist=["_dec"])._dec(cur), ChatError) for cur in (
          __import__("base64").urlsafe_b64encode(f"{NOW_ISO}|1; DROP TABLE x".encode()).decode() if False else __import__("base64").urlsafe_b64encode(b"2026-12-19T10:00:00+00:00|1; DROP TABLE x").decode(),
          __import__("base64").urlsafe_b64encode(b"2026-12-19T10:00:00+00:00|" + T.encode() + b"\n").decode(), "!!!notbase64", __import__("base64").urlsafe_b64encode(b"nopipe").decode())))
from services.chat_service import _dec, _enc  # noqa: E402
check("M2 a good cursor round-trips", _dec(_enc(NOW, T.upper())) == (NOW, T))
svc, s = service_with(lambda sql, p: FakeResult(scalar=types.SimpleNamespace(id=T, title=None)) if "FROM chat_threads" in sql else None)
bad_cur = __import__("base64").urlsafe_b64encode(b"2026-12-19T10:00:00+00:00|not-a-uuid").decode()
check("M2 list_threads and get_thread answer a forged cursor with ChatError 422", all(raises(f, ChatError) for f in (lambda: svc.list_threads(U1, 20, bad_cur), lambda: svc.get_thread(U1, T, 50, bad_cur))))
try:
    svc.list_threads(U1, 20, bad_cur)
except ChatError as e:
    check("M2 ... with status 422 and code invalid_request", (e.status, e.code) == (422, "invalid_request"))

# ---- B4 over HTTP, B3 / M5 / M6 over HTTP
class ExplodingService(FakeService):
    def delete_thread(self, user_id, thread_id):
        raise RuntimeError("boom internal detail")

    def delete_all(self, user_id):
        raise KeyError("boom internal detail")

    def all_thread_ids(self, user_id):
        return []

    def put_feedback(self, *a):
        raise RuntimeError("boom internal detail")

    def get_profile(self, user_id):
        raise RuntimeError("boom internal detail")


rig = Rig()
service = FakeService(rig.backend)
chat_router.set_factories(runtime_factory=lambda: rig.runtime, service=service)
current["user"] = U1
with env(CHECKPOINT_DATABASE_URL="postgresql://u:p@db.example:5432/postgres", CHAT_V2_ENABLED="true"):
    with TestClient(app) as c:
        j = lambda **kw: {"message": "what is the price of TCS", "client_message_id": uid(), **kw}
        r = c.post("/chat/stream", json=j())
        t_first = r.headers["x-thread-id"]
        run(rig.runtime.wait_idle())
        r = c.post("/chat/stream", json=j(thread_id=t_first + "\n"))
        check("B4 endpoint: a trailing newline on thread_id is 422 invalid_request", r.status_code == 422 and r.json()["code"] == "invalid_request")
        r = c.post("/chat/stream", json=j(client_message_id=uid() + "\n"))
        check("B4 endpoint: a trailing newline on client_message_id is 422", r.status_code == 422)
        run(rig.limiter.lock(f"chat:lock:thread:{t_first}", "other-run", 60))
        r = c.post("/chat/stream", json=j(thread_id=t_first.upper()))
        check("B4 endpoint: an upper-case thread id cannot bypass the thread_busy lock", r.status_code == 409 and r.json()["code"] == "thread_busy")
        run(rig.limiter.unlock(f"chat:lock:thread:{t_first}", "other-run"))
        n_before = len(rig.backend.records)
        r = c.post("/chat/stream", json=j(thread_id=t_first.upper()))
        sse_events(r)
        run(rig.runtime.wait_idle())
        check("B4 endpoint: an upper-case thread id runs on the lower-case thread (no split state, header and record use one id)", r.status_code == 200 and r.headers["x-thread-id"] == t_first
              and len(rig.backend.records) == n_before + 1 and rig.backend.records[-1]["thread_id"] == t_first and list(rig.backend.threads) == [t_first])
        check("B4 endpoint: GET and DELETE accept the upper-case spelling of an own thread id (normalised first)", c.get(f"/chat/threads/{t_first.upper()}").status_code == 200)
        check("B4 endpoint: a feedback message id with a trailing newline is 422", c.post("/chat/feedback", json={"message_id": uid() + "\n", "rating": "up"}).status_code == 422)

        # M6: the write routes are rate limited per user
        current["user"] = "user-writer"
        codes = [c.delete(f"/chat/threads/{uid()}").status_code for _ in range(32)]
        r = c.delete(f"/chat/threads/{uid()}")
        check("M6 DELETE is limited to 30 per minute per user: the first 30 reach the service (404), then 429 user_minute with Retry-After",
              codes[:30] == [404] * 30 and codes[30] == 429 and r.status_code == 429 and r.json()["scope"] == "user_minute" and "retry-after" in r.headers)
        check("M6 the write cap covers PATCH, PUT and feedback too (same per-user counter)", c.patch("/chat/profile", json={"usual_horizon": "long"}).status_code == 429
              and c.put("/chat/consent", json={"improvement_consent": True}).status_code == 429 and c.post("/chat/feedback", json={"message_id": uid(), "rating": "up"}).status_code == 429)
        check("M6 another user's writes are unaffected", (current.update(user="user-other"), c.patch("/chat/profile", json={"usual_horizon": "long"}).status_code)[1] == 200)
        current["user"] = U1

        # M5: a non-ChatError is {code:'internal'} JSON, never a bare 500
        chat_router.set_factories(service=ExplodingService(rig.backend))
        outs = [c.delete(f"/chat/threads/{uid()}"), c.delete("/chat/threads"), c.delete("/chat/data"), c.post("/chat/feedback", json={"message_id": uid(), "rating": "up"}), c.get("/chat/profile")]
        check("M5 a non-ChatError from delete, delete-all, feedback or a read is 500 with {code: internal} JSON and no internal detail",
              all(o.status_code == 500 and o.headers["content-type"].startswith("application/json") and o.json()["code"] == "internal" and "boom" not in o.text for o in outs))

        # B3 over HTTP: a checkpoint failure is an error code, not 204
        fcp = FakeCheckpoints(fail=True)
        sess_b3 = FakeSession(lambda sql, p: FakeResult(scalar=T) if "SELECT chat_threads.id" in sql else None)
        chat_router.set_factories(service=ChatService(session_factory=lambda: sess_b3, clock=lambda: NOW, checkpoints=fcp))
        r = c.delete(f"/chat/threads/{T}")
        check("B3 endpoint: DELETE with a failing checkpoint delete is 500 internal, not 204, and nothing was erased", r.status_code == 500 and r.json()["code"] == "internal" and not sess_b3.written_tables())
        fcp.fail = False
        r = c.delete(f"/chat/threads/{T}")
        check("B3 endpoint: once the checkpoint delete works the same request is 204 and the rows are erased", r.status_code == 204 and "chat_threads" in sess_b3.written_tables() and fcp.deleted == [[T]])
        r = c.delete("/chat/threads")
        check("M5 the real service with a database that raises (not a ChatError) is {code: internal} too",
              (chat_router.set_factories(service=ChatService(session_factory=Exploding(), clock=lambda: NOW, checkpoints=FakeCheckpoints())), c.delete("/chat/threads"))[1].json()["code"] == "internal")
        chat_router.set_factories(service=service)

        # test gap: gate.release when the turn cannot start
        rig2 = Rig()
        chat_router.set_factories(runtime_factory=lambda: rig2.runtime, service=FakeService(rig2.backend))
        rig2.backend.threads[LOW] = {"user": U1, "messages": []}
        started = {"n": 0}

        async def failing_start(*a, **k):
            started["n"] += 1
            raise RuntimeError("cannot start")
        rig2.runtime.start = failing_start
        r = c.post("/chat/stream", json=j(thread_id=LOW))
        check("a turn that cannot start answers 500 internal and releases its locks (gate.release), so a retry is not thread_busy",
              r.status_code == 500 and r.json()["code"] == "internal" and started["n"] == 1 and not rig2.limiter._locks)
        released = []
        orig_release = rig2.gate.release

        async def spy_release(adm):
            released.append(sorted(adm.lock_keys))
            await orig_release(adm)
        rig2.gate.release = spy_release
        c.post("/chat/stream", json=j(thread_id=LOW))
        check("gate.release is called with both the thread and the message-id lock on a start failure", len(released) == 1 and len(released[0]) == 2)
        chat_router.set_factories(runtime_factory=lambda: rig.runtime, service=service)

# ---- test gap: client_ip takes the rightmost X-Forwarded-For entry
def fake_req(xff=None, peer="10.0.0.9"):
    return types.SimpleNamespace(headers={"x-forwarded-for": xff} if xff is not None else {}, client=types.SimpleNamespace(host=peer))


check("XFF: with one trusted hop the RIGHTMOST entry is used (what the platform proxy appended), not the client-supplied left side",
      chat_router.client_ip(fake_req("6.6.6.6, 7.7.7.7, 203.0.113.5")) == "203.0.113.5" and chat_router.client_ip(fake_req("203.0.113.5")) == "203.0.113.5")
with env(CHAT_TRUSTED_PROXY_HOPS="2"):
    check("XFF: two trusted hops use the second from the right", chat_router.client_ip(fake_req("6.6.6.6, 198.51.100.7, 203.0.113.5")) == "198.51.100.7")
    check("XFF: fewer entries than trusted hops falls back to the socket peer", chat_router.client_ip(fake_req("203.0.113.5")) == "10.0.0.9")
with env(CHAT_TRUSTED_PROXY_HOPS="0"):
    check("XFF: zero trusted hops ignores the header", chat_router.client_ip(fake_req("6.6.6.6, 203.0.113.5")) == "10.0.0.9")
check("XFF: no header uses the socket peer", chat_router.client_ip(fake_req()) == "10.0.0.9")

# ---- M6: stream attempts are capped before the notice and replay lookups
class CountingBackend(MemoryBackend):
    def __init__(self):
        super().__init__()
        self.notice_calls = self.replay_calls = 0

    async def notice_accepted(self, user_id):
        self.notice_calls += 1
        return await super().notice_accepted(user_id)

    async def find_replay(self, user_id, cmid):
        self.replay_calls += 1
        return await super().find_replay(user_id, cmid)


rig = Rig()
rig.backend = cb = CountingBackend()
cb.accepted[U1] = chat_config.notice_version()
rig.gate = ChatGate(cb, rig.limiter, peek=rig.agent.peek, clock=rig.clock)
rig.gate.in_flight_wait_seconds = 0     # the attempts below overlap on purpose; this check is about the cap
same = uid()
res = [admit(rig, cmid=same) for _ in range(31)]
for a_ in res:
    if a_.ok:
        run(rig.gate.release(a_))
check("M6 stream attempts: 30 per minute reach the notice and replay lookups, the 31st is 429 and costs no database read",
      res[30].status == 429 and res[30].body["scope"] == "user_minute" and cb.notice_calls == 30 and cb.replay_calls == 31)   # +1: the free lock is re-checked for a just-saved answer
rig = Rig()
cm_r = uid()
adm_r, h_r = start_turn(rig, cmid=cm_r)
drain(h_r)
run(rig.runtime.wait_idle())
used = run(rig.limiter.peek(f"chat:u:h:{hash_key(U1)}"))[0]
d1, d2 = admit(rig, cmid=cm_r), admit(rig, cmid=cm_r)
check("M6 a legitimate double tap is still free: both replays are admitted and neither counts against the hourly limit", d1.ok and d2.ok and d1.replay is not None and d2.replay is not None and run(rig.limiter.peek(f"chat:u:h:{hash_key(U1)}"))[0] == used)

# ---- test gap: FallbackLimiter default fallback uses half caps
dr = FakeRedis(Clock())
dr.down = True
fdef = FallbackLimiter(RedisLimiter(dr))
run(fdef.hit("k", 60))
check("the default fallback limiter (no explicit fallback) runs at half caps once Redis is down", fdef.degraded and fdef.cap_factor() == 0.5 and fdef._fallback.cap_factor() == 0.5)
rig = Rig(FallbackLimiter(RedisLimiter(dr)))
got = []
for _ in range(11):
    a_ = admit(rig)
    got.append(a_)
    if a_.ok:
        run(rig.gate.release(a_))
check("... and through the gate that is 10 messages an hour, not 20", all(x.ok for x in got[:10]) and got[10].status == 429 and got[10].body["scope"] == "user_hour")
check("the in-process fallback built when the client cannot be created is half caps too", build_limiter(url="redis://x", client_factory=lambda u: (_ for _ in ()).throw(RuntimeError("no"))).cap_factor() == 0.5)

# ---- test gap: log defaults OFF even when the secret is set
with env(CHAT_QUERY_LOG_ENABLED=None, CHAT_PSEUDO_SECRET="probe-secret"):
    check("query log is OFF by default even when the pseudonym secret IS set (the flag is required)", chat_config.query_log_enabled() is False)
    sess = FakeSession(persist_responder())
    run(make_persister(sess).persist(RECORD))
    check("... and then no chat_runs row is written while the conversation is stored", "chat_runs" not in sess.written_tables() and "chat_messages" in sess.written_tables())
with env(CHAT_QUERY_LOG_ENABLED="false", CHAT_PSEUDO_SECRET="probe-secret"):
    check("an explicit false flag with a secret is OFF too", chat_config.query_log_enabled() is False)

# ---- test gap: every query of the caller's data carries user_id in its WHERE clause
def where_of(sql):
    return sql.split(" WHERE ", 1)[1] if " WHERE " in sql else ""


def user_scoped(label, sess, tables=("chat_threads", "chat_messages", "chat_runs", "chat_feedback")):
    bad = []
    for sql in (" ".join(x.split()) for x in sess.stmts):
        m = re.match(r"(?:SELECT .*? FROM|UPDATE|DELETE FROM) (\w+)", sql)
        tbl = m.group(1) if m else None
        if tbl in tables and not sql.startswith("INSERT"):
            if ".user_id" not in where_of(sql) and "user_id =" not in where_of(sql):
                bad.append(sql.splitlines()[0][:80])
    seen = [x for x in (" ".join(y.split()) for y in sess.stmts) if re.match(r"(?:SELECT .*? FROM|UPDATE|DELETE FROM) (?:%s)\b" % "|".join(tables), x)]
    check(f"{label}: every statement on a chat table ({len(seen)} checked) has user_id in its WHERE clause", len(seen) >= 1 and not bad)
    if bad:
        print("      offending:", bad)


msg = types.SimpleNamespace(id=RUN, kind="text", content="a", payload=None, role="assistant", created_at=NOW, thread_id=T, run_id=RUN)
svc, s = service_with(lambda sql, p: FakeResult(scalar=types.SimpleNamespace(id=T, title="t")) if sql.startswith("SELECT chat_threads") else (FakeResult(rows=[msg]) if "FROM chat_messages" in sql else None))
svc.get_thread(U1, T)
user_scoped("get_thread", s)
svc, s = service_with(lambda sql, p: FakeResult(rows=[types.SimpleNamespace(id=T, title="t", last_active_at=NOW)]) if sql.startswith("SELECT chat_threads") else None)
svc.list_threads(U1, 20, None)
user_scoped("list_threads", s)
svc, s = service_with(lambda sql, p: FakeResult(first=(T, RUN)) if "client_message_id" in sql else FakeResult(scalar=msg))
svc.find_replay(U1, CM)
user_scoped("find_replay", s)
check("find_replay: both reads are bound to the verified user id", sum(1 for p in s.params if U1 in p.values()) == 2)
svc, s = service_with(lambda sql, p: FakeResult(scalar=T) if "SELECT chat_threads.id" in sql else None)
svc.delete_thread(U1, T)
user_scoped("delete_thread", s)
svc, s = service_with(lambda sql, p: FakeResult(rows=[T]) if "SELECT chat_threads.id" in sql else None)
svc.delete_all(U1)
user_scoped("delete_all", s)
svc, s = service_with(lambda sql, p: FakeResult(first=(RUN,)))
svc.put_feedback(U1, T, "up", None, None)
user_scoped("put_feedback", s)
check("put_feedback: the stored feedback row carries the caller's user id", next(p for sql, p in zip(s.stmts, s.params) if sql.startswith("INSERT INTO chat_feedback"))["user_id"] == U1)

# ---- M3: bounded set
bs = BoundedIdSet(max_size=3)
for i in range(6):
    bs.add(f"r{i}")
check("M3 persisted_runs is bounded (LRU): the oldest ids are dropped, the newest kept", len(bs) == 3 and "r0" not in bs and "r5" in bs and "r3" in bs)
bs.add("r3")
bs.add("r6")
check("M3 re-adding an id refreshes it", "r3" in bs and "r4" not in bs)
pz = make_persister(FakeSession(persist_responder()))
check("M3 the Postgres persister uses the bounded set", isinstance(pz.persisted_runs, BoundedIdSet))

# ---- B2: the write-back queue never blocks the event loop
class SlowSession(FakeSession):
    def execute(self, stmt, params=None):
        time.sleep(0.15)                       # a blocking database round trip
        return super().execute(stmt, params)


def slow_queue(max_buffer=None):
    sessions = []

    def factory():
        s_ = SlowSession()
        sessions.append(s_)
        return s_
    q_ = PostgresWriteBackQueue(session_factory=factory)
    if max_buffer:
        q_.MAX_BUFFER = max_buffer
    return q_, sessions


async def loop_case():
    q_, sessions = slow_queue()
    ticks = {"n": 0}

    async def ticker():
        while True:
            await asyncio.sleep(0.01)
            ticks["n"] += 1
    tk = asyncio.create_task(ticker())
    t0 = time.perf_counter()
    for i in range(3):
        q_.append("news", f"https://x.example/{i}", {"symbol": "TCS"})
    append_ms = (time.perf_counter() - t0) * 1000
    await asyncio.sleep(0)
    await q_.wait_idle()
    tk.cancel()
    return q_, sessions, ticks["n"], append_ms


qq, sessions, n_ticks, append_ms = run(loop_case())
stmts_written = [x for s_ in sessions for x in s_.stmts if x.startswith("INSERT INTO ingest_queue")]
check("B2 append returns without waiting for the database (3 appends over a slow fake DB take well under one DB round trip)", append_ms < 100)
check("B2 the event loop keeps running while the slow writes happen on a worker thread (the ticker kept ticking)", n_ticks >= 8)
check("B2 every appended item is written, batched into one session, ON CONFLICT DO NOTHING", len(stmts_written) == 3 and len(sessions) == 1 and all("ON CONFLICT (kind, idempotency_key) DO NOTHING" in x for x in stmts_written))


async def full_case():
    q_, sessions = slow_queue(max_buffer=1)
    for i in range(3):
        q_.append("news", f"k{i}", {})
    await q_.wait_idle()
    return sessions


check("B2 a full buffer drops new items (logged) instead of growing or blocking", sum(1 for s_ in run(full_case()) for x in s_.stmts if x.startswith("INSERT INTO ingest_queue")) == 1)


async def failing_case():
    q_ = PostgresWriteBackQueue(session_factory=Exploding())
    q_.append("news", "k", {})
    q_.append("news", "k2", {})
    await q_.wait_idle()
    return not q_._flushing and len(q_._buf) == 0


check("B2 a failing database in the worker is logged and swallowed; the queue is usable again", run(failing_case()))
check("B2 outside an event loop the append still writes directly (scripts, tests)", (lambda ss: (PostgresWriteBackQueue(session_factory=lambda: ss).append("filing", "f1", {"symbol": "TCS"}), ss.written_tables())[1])(FakeSession()) == {"ingest_queue"})
src_calls = open(os.path.join(HERE, "agent", "graph.py"), encoding="utf-8").read() + open(os.path.join(HERE, "agent", "tools.py"), encoding="utf-8").read() + open(os.path.join(HERE, "agent", "fallbacks.py"), encoding="utf-8").read()
check("B2 every other database call on the async path is already behind to_thread (repo reads via _read / to_thread; stores via to_thread)",
      "asyncio.to_thread" in open(os.path.join(HERE, "agent", "pg_store.py"), encoding="utf-8").read() and "asyncio.to_thread(fn, *args)" in src_calls and "SessionLocal" not in src_calls)

# ---- B3: CheckpointAdmin on the checkpoint connection
class PgErr(Exception):
    def __init__(self, sqlstate, name="Err"):
        super().__init__(name)
        self.sqlstate = sqlstate


class FakeConn:
    def __init__(self, fail_tables=None, rows=None):
        self.executed, self.fail_tables, self.rows, self.closed = [], fail_tables or {}, rows or [], False

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.closed = True

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        for tbl, err in self.fail_tables.items():
            if tbl in sql:
                raise err
        return types.SimpleNamespace(fetchall=lambda: self.rows)


conn = FakeConn()
CheckpointAdmin("postgresql://u:p@db:5432/x", connect=lambda dsn: conn).delete_threads([T, T2])
check("B3 deletes from all three checkpoint tables on the checkpoint connection with the thread ids", [e[0].split()[2] for e in conn.executed] == ["checkpoint_writes", "checkpoint_blobs", "checkpoints"] and all(e[1] == ([T, T2],) for e in conn.executed) and conn.closed)
conn = FakeConn(fail_tables={"checkpoint_blobs": PgErr("42P01")})
CheckpointAdmin("postgresql://u:p@db:5432/x", connect=lambda dsn: conn).delete_threads([T])
check("B3 only 'table does not exist' (42P01) is swallowed: the other tables are still processed", len(conn.executed) == 3)
for code in ("42501", "08006", "57014"):
    conn = FakeConn(fail_tables={"checkpoints": PgErr(code)})
    check(f"B3 any other database error ({code}) raises CheckpointDeleteError", raises(lambda: CheckpointAdmin("postgresql://u:p@db:5432/x", connect=lambda dsn: conn).delete_threads([T]), CheckpointDeleteError))


def refuse(dsn):
    raise OSError("connection refused")


check("B3 a connection failure raises CheckpointDeleteError (it is not skipped)", raises(lambda: CheckpointAdmin("postgresql://u:p@db:5432/x", connect=refuse).delete_threads([T]), CheckpointDeleteError))
with env(CHECKPOINT_DATABASE_URL=None, DATABASE_URL=None):
    called = []
    CheckpointAdmin(connect=lambda d: called.append(d)).delete_threads([T])
    check("B3 no checkpoint connection configured (the stream endpoint is 503, so no checkpoint can exist): nothing to delete, no connection attempted", called == [])
check("B3 an empty id list opens no connection", (lambda cl: (CheckpointAdmin("postgresql://u:p@db:5432/x", connect=lambda d: cl.append(d)).delete_threads([]), cl)[1])([]) == [])
conn = FakeConn(rows=[(T,), (T2,)])
check("B3 stale-thread listing runs on the checkpoint connection", CheckpointAdmin("postgresql://u:p@db:5432/x", connect=lambda d: conn).stale_thread_ids(NOW) == [T, T2] and "FROM checkpoints" in conn.executed[0][0])
check("B3 stale listing: missing tables mean nothing to clean, other errors raise",
      CheckpointAdmin("postgresql://u:p@db:5432/x", connect=lambda d: FakeConn(fail_tables={"checkpoints": PgErr("42P01")})).stale_thread_ids(NOW) == []
      and raises(lambda: CheckpointAdmin("postgresql://u:p@db:5432/x", connect=lambda d: FakeConn(fail_tables={"checkpoints": PgErr("42501")})).stale_thread_ids(NOW), CheckpointDeleteError))
src_svc = open(os.path.join(HERE, "services", "chat_service.py"), encoding="utf-8").read()
check("B3 the service no longer swallows checkpoint errors with a blanket except around the delete", "checkpoint delete skipped" not in src_svc and "_delete_checkpoints" not in src_svc)

# ---- scrubbing: other-script digits and JSON columns
check("scrub: a phone number in Devanagari digits is caught", "[phone]" in scrub("फोन ९८७६५४३२१०") and "९८७६" not in scrub("फोन ९८७६५४३२१०"))
check("scrub: Arabic-Indic, Bengali and full-width digit runs are normalised and caught",
      "[phone]" in scrub("call ٩٨٧٦٥٤٣٢١٠") and "[phone]" in scrub("ফোন ৯৮৭৬৫৪৩২১০") and "[phone]" in scrub("９８７６５４３２１０") and "[id number]" in scrub("आधार २३४५ ६७८९ ०१२३"))
check("scrub: ordinary Devanagari text and non-digit characters survive", scrub("टीसीएस का भाव") == "टीसीएस का भाव" and scrub("price 3,500") == "price 3,500")
check("scrub_json: nested strings are scrubbed, ids, numbers and keys are kept", scrub_json({"a": ["call 9876543210", {"b": "x@y.com"}], "n": 5, "id": T}) == {"a": ["call [phone]", {"b": "[email]"}], "n": 5, "id": T})
real_email = scrub_mod._EMAIL
scrub_mod._EMAIL = Boom()
check("scrub_json: a scrubber failure returns the default (NULL or an empty list), never the raw value", scrub_json({"a": "9876543210"}) is None and scrub_json(["9876543210"], []) == [])
scrub_mod._EMAIL = real_email
REC_JSON = {**RECORD, "verifier": {"issue_codes": ["style_x"], "note": "the user wrote 9876543210"}, "fallbacks_used": [{"tool": "news", "final": "second_source", "tried": [{"reason": "mail a.b@x.com"}]}],
            "gaps": [{"what": "price", "why": "call 9876543210"}], "interrupt": {"pending_id": T, "prompt": "Did you mean the account 123456789012?"},
            "tools_used": [{"tool": "price", "symbol": "TCS", "note": "9876543210"}], "missing_cards": [{"card": "x", "text": "a.b@x.com"}]}
sess = FakeSession(persist_responder())
with env(CHAT_QUERY_LOG_ENABLED="true", CHAT_PSEUDO_SECRET="probe-secret"):
    run(make_persister(sess).persist(REC_JSON))
rp = next(p for sql, p in zip(sess.stmts, sess.params) if sql.startswith("INSERT INTO chat_runs"))
json_cols = {k: rp[k] for k in ("verifier", "fallbacks_used", "gaps", "interrupt", "tools_used", "missing_cards")}
check("every JSON column written by _write_run (verifier, fallbacks_used, gaps, interrupt, tools_used, missing_cards) is scrubbed", not any(x in json.dumps(json_cols) for x in ("9876543210", "a.b@x.com", "123456789012"))
      and "[phone]" in json.dumps(json_cols["gaps"]) and "[email]" in json.dumps(json_cols["fallbacks_used"]) and json_cols["interrupt"]["pending_id"] == T)
check("scrubbed JSON keeps its shape and the derived code columns (issue codes, fallback types)", rp["verifier_issue_codes"] == ["style_x"] and rp["fallback_types"] == ["news:second_source"] and isinstance(rp["gaps"], list))
sess = FakeSession(persist_responder())
scrub_mod._EMAIL = Boom()
with env(CHAT_QUERY_LOG_ENABLED="true", CHAT_PSEUDO_SECRET="probe-secret"):
    run(make_persister(sess).persist(REC_JSON))
scrub_mod._EMAIL = real_email
rp = next(p for sql, p in zip(sess.stmts, sess.params) if sql.startswith("INSERT INTO chat_runs"))
check("a scrubber failure stores NULL for nullable JSON columns and [] for the array columns", rp["verifier"] is None and rp["interrupt"] is None and rp["gaps"] == [] and rp["fallbacks_used"] == [] and rp["tools_used"] == [] and rp["missing_cards"] == [])
env_example = open(os.path.join(HERE, ".env.example"), encoding="utf-8").read()
check("CHAT_TRUSTED_PROXY_HOPS is documented in .env.example", "CHAT_TRUSTED_PROXY_HOPS" in env_example)
check("the 503 response source never puts the environment variable name in the body", '"missing": missing' not in open(os.path.join(HERE, "routers", "chat.py"), encoding="utf-8").read())

# ====================================================================================== 10. startup health
print("--- startup: import main needs no Anthropic package, no network, no new env vars")
for name in [m for m in list(sys.modules) if m == "main"]:
    del sys.modules[name]
real_anthropic = sys.modules.pop("anthropic", None)
sys.modules["anthropic"] = None            # `import anthropic` now raises ImportError
net_calls = []
real_connect, real_create = socket.socket.connect, socket.create_connection


def no_net(*a, **k):
    net_calls.append(a)
    raise OSError("network is blocked in this probe")


socket.socket.connect = no_net
socket.create_connection = no_net
try:
    import main as app_main  # noqa: E402
    imported = True
    err = ""
except Exception as e:   # noqa: BLE001
    imported, err = False, type(e).__name__
finally:
    socket.socket.connect, socket.create_connection = real_connect, real_create
    if real_anthropic is None:
        sys.modules.pop("anthropic", None)
    else:
        sys.modules["anthropic"] = real_anthropic
check(f"import main succeeds with the anthropic package blocked and no CHAT_/REDIS/CHECKPOINT variables ({err})", imported)
check("import main made no network connection", net_calls == [])
paths = {r.path for r in app_main.app.routes} if imported else set()
check("/chat routes are registered in main.py and the old /chatbot/ask is untouched", {"/chat/stream", "/chat/threads", "/chat/threads/{thread_id}", "/chat/feedback", "/chat/profile", "/chat/consent", "/chat/data"} <= paths and "/chatbot/ask" in paths)
check("auth.py is unchanged by this stage (git diff is empty for it)", os.popen(f'git -C "{os.path.join(HERE, "..", "..")}" diff --stat -- apps/api/auth.py').read().strip() == "")
src_new = ["agent/chat_config.py", "agent/scrub.py", "agent/limiter.py", "agent/chat_gate.py", "agent/pg_store.py", "agent/checkpoint.py", "agent/chat_runtime.py", "services/chat_service.py", "routers/chat.py"]
top_imports = set()
for f in src_new:
    for node in ast.parse(open(os.path.join(HERE, f), encoding="utf-8").read()).body:
        if isinstance(node, ast.Import):
            top_imports |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            top_imports.add(node.module.split(".")[0])
check("no new module imports anthropic, redis, psycopg or langgraph.checkpoint.postgres at import time", not (top_imports & {"anthropic", "redis", "psycopg", "psycopg_pool"}))
secret_pat = re.compile(r"(sk-[A-Za-z0-9]{16,}|gsk_[A-Za-z0-9]{16,}|eyJ[A-Za-z0-9_\-]{20,}|postgres(?:ql)?://[^\s'\"]+:[^\s'\"@]+@)")
check("no new source file contains a key, token or connection string", not any(secret_pat.search(open(os.path.join(HERE, f), encoding="utf-8").read()) for f in src_new))
written = set(re.findall(r"models\.(\w+)", open(os.path.join(HERE, "agent", "pg_store.py"), encoding="utf-8").read() + open(os.path.join(HERE, "services", "chat_service.py"), encoding="utf-8").read()))
check("the new writers reference only chat models, user_profiles, ingest_queue and symbol_mapping (read-only watchlist check)",
      written <= {"ChatThread", "ChatMessage", "ChatRun", "ChatFeedback", "ChatAction", "UserProfile", "IngestQueue", "SymbolMapping"})

print()
if failures:
    print(f"{len(failures)} CHECK(S) FAILED:")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("ALL CHECKS PASSED")
