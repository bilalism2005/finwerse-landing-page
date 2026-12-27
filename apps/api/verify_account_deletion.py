"""Developer probe for DELETE /account (2026-12-27; spec/capabilities/account-deletion.md, spec/api.md).

Run from apps/api:  venv/Scripts/python.exe verify_account_deletion.py   (exit code 1 on failure)
Two FAKE users only, a fake in-memory session that runs the real SQLAlchemy statements compiled against the
PostgreSQL dialect (with transaction and savepoint rollback), a fake Supabase admin API, a fake chat lock gate. No
network, no database. It cannot prove real PostgreSQL or Supabase behaviour (a live staging run on a throw-away test
account does that).
"""
import copy
import logging
import os
import re
import sys
import warnings
from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["DATABASE_URL"] = "postgresql://probe:probe@127.0.0.1:5432/probe"
os.environ["SUPABASE_URL"] = "https://probe.example.supabase.co"
FAKE_KEY = "srk-FAKE-KEY-0000-not-real"
os.environ["SUPABASE_SERVICE_ROLE_KEY"] = FAKE_KEY
os.environ.pop("CHAT_V2_ENABLED", None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.dialects import postgresql  # noqa: E402

import auth  # noqa: E402
import httpx  # noqa: E402
from main import app  # noqa: E402
from routers import chat as chat_router  # noqa: E402
from services import account_deletion as ad  # noqa: E402
from services.chat_service import ChatService  # noqa: E402

PG = postgresql.dialect()
failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


USER_A = "11111111-1111-4111-8111-111111111111"
USER_B = "22222222-2222-4222-8222-222222222222"
T_A, T_B = "aaaaaaaa-0000-4000-8000-000000000001", "bbbbbbbb-0000-4000-8000-000000000002"


def seed():
    rows = {
        "portfolio_holdings": [{"id": 1, "user_id": USER_A}, {"id": 2, "user_id": USER_A}, {"id": 3, "user_id": USER_B}],
        "alerts": [{"id": 1, "user_id": USER_A}, {"id": 2, "user_id": USER_B}],
        "user_devices": [{"id": 1, "user_id": USER_A}, {"id": 2, "user_id": USER_B}],
        "chat_threads": [{"id": T_A, "user_id": USER_A}, {"id": T_B, "user_id": USER_B}],
        "chat_messages": [{"id": 1, "thread_id": T_A, "user_id": USER_A}, {"id": 2, "thread_id": T_B, "user_id": USER_B}],
        "chat_runs": [{"id": 1, "user_id": USER_A, "thread_id": T_A, "query_text": "q", "answer_text": "a", "content_deleted_at": None},
                      {"id": 2, "user_id": USER_B, "thread_id": T_B, "query_text": "q", "answer_text": "a", "content_deleted_at": None}],
        "chat_feedback": [{"id": 1, "user_id": USER_A, "reason_text": "x"}, {"id": 2, "user_id": USER_B, "reason_text": "y"}],
        "chat_actions": [{"id": 1, "user_id": USER_A, "params": {"s": "TCS"}, "summary": "add", "result": {"ok": 1}},
                         {"id": 2, "user_id": USER_B, "params": {"s": "INFY"}, "summary": "add", "result": {"ok": 1}}],
        "user_profiles": [{"user_id": USER_A}, {"user_id": USER_B}],
        "stock_news": [{"id": 1, "user_id": None}],
    }
    return rows


class UndefinedTable(Exception):
    sqlstate = "42P01"


class FakeResult:
    def __init__(self, rows=None, rowcount=0, scalar=None):
        self._rows, self.rowcount, self._scalar = rows or [], rowcount, scalar

    def scalars(self):
        return iter(self._rows)

    def scalar(self):
        return self._scalar


class FakeDB:
    """Shared store; each session runs statements against it with transaction/savepoint snapshots."""

    def __init__(self):
        self.tables = seed()
        self.missing = set()
        self.fail_on = None
        self.sql = []
        self.commits = 0

    def session(self):
        return FakeSession(self)


class FakeSession:
    def __init__(self, store):
        self.s = store

    @contextmanager
    def begin(self):
        snap = copy.deepcopy(self.s.tables)
        try:
            yield self
        except BaseException:
            self.s.tables = snap
            raise
        self.s.commits += 1

    @contextmanager
    def begin_nested(self):
        snap = copy.deepcopy(self.s.tables)
        try:
            yield self
        except BaseException:
            self.s.tables = snap
            raise

    def close(self):
        pass

    def execute(self, stmt, *a, **k):
        comp = stmt.compile(dialect=PG)
        sql, params = str(comp), dict(comp.params)
        self.s.sql.append(sql)
        table = (re.search(r"(?:DELETE FROM|UPDATE|FROM)\s+(\w+)", sql) or [None, None])[1]
        if table in self.s.missing:
            raise UndefinedTable(f"relation {table} does not exist")
        if self.s.fail_on and self.s.fail_on in sql:
            raise RuntimeError("database down")
        uid = params.get("user_id_1")
        rows = self.s.tables.setdefault(table, [])
        match = [r for r in rows if r.get("user_id") == uid]
        if sql.startswith("DELETE"):
            self.s.tables[table] = [r for r in rows if r not in match]
            if table == "chat_threads":   # messages cascade
                gone = {r["id"] for r in match}
                self.s.tables["chat_messages"] = [m for m in self.s.tables["chat_messages"] if m["thread_id"] not in gone]
            return FakeResult(rowcount=len(match))
        if sql.startswith("UPDATE"):
            sets = {k: v for k, v in params.items() if not re.search(r"_\d+$", k)}
            for r in match:
                r.update(sets)
            return FakeResult(rowcount=len(match))
        if "count(*)" in sql:
            return FakeResult(scalar=len(match))
        if sql.startswith("SELECT chat_threads.id"):
            return FakeResult(rows=[r["id"] for r in match])
        if sql.startswith("SELECT chat_runs.thread_id"):
            return FakeResult(rows=[r["thread_id"] for r in match if r.get("thread_id")])
        raise AssertionError(f"unexpected SQL: {sql}")


class FakeCheckpoints:
    def __init__(self):
        self.deleted = []

    def delete_threads(self, ids):
        self.deleted.append(list(ids))


class FakeGate:
    def __init__(self, busy=False):
        self.busy, self.acquired, self.released = busy, [], 0

    async def acquire_thread_locks(self, ids):
        self.acquired.append(list(ids))
        return None if self.busy else SimpleNamespace(lock_keys={i: "t" for i in ids})

    async def release(self, adm):
        self.released += 1


ADMIN = []
ADMIN_STATUS = [204]


def fake_admin_delete(url, headers=None, timeout=None):
    ADMIN.append((url, headers, timeout))
    return SimpleNamespace(status_code=ADMIN_STATUS[0])


httpx.delete = fake_admin_delete


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


CAP = Capture()
logging.getLogger().addHandler(CAP)
logging.getLogger().setLevel(logging.INFO)

CURRENT = {"user": USER_A}
app.dependency_overrides[auth.get_current_user] = lambda: CURRENT["user"]
client = TestClient(app)


def setup(busy=False, chat_on=False):
    store = FakeDB()
    cps = FakeCheckpoints()
    svc = ChatService(session_factory=store.session, checkpoints=cps)
    gate = FakeGate(busy)
    chat_router.set_factories(runtime_factory=lambda: SimpleNamespace(gate=gate), service=svc)
    if chat_on:
        os.environ["CHAT_V2_ENABLED"] = "true"
    else:
        os.environ.pop("CHAT_V2_ENABLED", None)
    ADMIN.clear()
    ADMIN_STATUS[0] = 204
    CAP.lines.clear()
    return store, cps, gate


def call(body={"confirm": "DELETE"}):
    return client.request("DELETE", "/account", json=body)


def user_rows(store, uid):
    return {t: [r for r in rows if r.get("user_id") == uid] for t, rows in store.tables.items()}


# ====================================================================================== 1. who, body
print("--- who and what")
app.dependency_overrides.pop(auth.get_current_user)
store, cps, gate = setup()
r = call()
check("without a token: 401 and nothing changes", r.status_code == 401 and store.tables == seed() and not ADMIN)
app.dependency_overrides[auth.get_current_user] = lambda: CURRENT["user"]
for body, name in (({"confirm": "delete"}, "lower-case delete"), ({"confirm": "DELETE", "user_id": USER_B}, "a user_id field"), ({}, "no confirm"), (None, "no body")):
    store, cps, gate = setup()
    r = client.request("DELETE", "/account", json=body) if body is not None else client.request("DELETE", "/account")
    check(f"body with {name}: 422 and nothing changes", r.status_code == 422 and store.tables == seed() and not ADMIN)

# ====================================================================================== 2. the happy path
print("--- a full deletion (chat switch on, two fake users)")
store, cps, gate = setup(chat_on=True)
r = call()
a = user_rows(store, USER_A)
b_before, b_after = user_rows(FakeDB(), USER_B), user_rows(store, USER_B)
check("204 with no body", r.status_code == 204 and r.content == b"")
check("user A has 0 rows in portfolio_holdings, alerts, user_devices, chat_threads, chat_messages, chat_feedback, user_profiles",
      all(not a[t] for t in ("portfolio_holdings", "alerts", "user_devices", "chat_threads", "chat_messages", "chat_feedback", "user_profiles"))
      and not [m for m in store.tables["chat_messages"] if m["thread_id"] == T_A])
run_a = [x for x in store.tables["chat_runs"] if x["id"] == 1][0]
act_a = [x for x in store.tables["chat_actions"] if x["id"] == 1][0]
check("user A's chat_runs row is redacted: user_id NULL, thread_id NULL, text NULL, content_deleted_at set (the delete-all rule)",
      run_a["user_id"] is None and run_a["thread_id"] is None and run_a["query_text"] is None and run_a["content_deleted_at"] is not None)
check("user A's chat_actions audit row stays with params, summary, result NULL (chat_actions.user_id is NOT NULL)",
      act_a["user_id"] == USER_A and act_a["params"] is None and act_a["summary"] is None and act_a["result"] is None)
check("user B's rows are unchanged", b_after == b_before)
check("stock_news (market data) is untouched", store.tables["stock_news"] == seed()["stock_news"])
check("one database transaction committed, then the login deleted (the admin call came after the commit)",
      store.commits == 1 and len(ADMIN) == 1)
url, headers, timeout = ADMIN[0]
check("the admin call: DELETE {SUPABASE_URL}/auth/v1/admin/users/{user id} with the service role key as apikey and bearer",
      url == f"https://probe.example.supabase.co/auth/v1/admin/users/{USER_A}" and headers == {"apikey": FAKE_KEY, "Authorization": f"Bearer {FAKE_KEY}"} and timeout)
check("the chat checkpoints of the user's threads were deleted, and the thread lock was held and released",
      cps.deleted == [[T_A]] and gate.acquired == [[T_A]] and gate.released == 1)
log = "\n".join(CAP.lines)
line = [ln for ln in CAP.lines if ln.startswith("ACCOUNT_DELETED")]
check("one log line ACCOUNT_DELETED with counts per table and the outcome",
      len(line) == 1 and "outcome=ok" in line[0] and "portfolio_holdings=2" in line[0] and "alerts=1" in line[0] and "user_devices=1" in line[0]
      and "chat_threads=1" in line[0] and "chat_feedback=1" in line[0] and "user_profiles=1" in line[0])
check("the logs carry no user id, no key and no token", USER_A not in log and FAKE_KEY not in log and "Bearer" not in log)
check("the reuse is the delete-all function itself (ChatService._erase), not a copy",
      "chat_service._erase(db, user_id, thread_ids, everything=True)" in open(os.path.join(HERE, "services", "account_deletion.py"), encoding="utf-8").read())

r2 = call()
check("idempotent: a repeat call finds nothing, deletes nothing more, repeats the admin delete and answers 204",
      r2.status_code == 204 and len(ADMIN) == 2 and user_rows(store, USER_B) == b_before and "portfolio_holdings=0" in [ln for ln in CAP.lines if ln.startswith("ACCOUNT_DELETED")][-1])

# ====================================================================================== 3. failures
print("--- failures")
store, cps, gate = setup()
store.fail_on = "DELETE FROM alerts"
r = call()
check("a database failure mid-way: 500 with the plain message, every row as it was, and no admin call",
      r.status_code == 500 and r.json()["message"] == "We could not delete your account. Nothing was changed. Please try again."
      and store.tables == seed() and not ADMIN)
store, cps, gate = setup()
ADMIN_STATUS[0] = 500
r = call()
check("admin API failure after the commit: 502 'Your data is deleted, but we could not close your login...'",
      r.status_code == 502 and r.json()["message"] == "Your data is deleted, but we could not close your login. Please try again."
      and not user_rows(store, USER_A)["portfolio_holdings"] and any("outcome=login_not_deleted" in ln for ln in CAP.lines))
ADMIN_STATUS[0] = 204
r = call()
check("...and a repeat call returns 204 after one more admin call", r.status_code == 204 and len(ADMIN) == 2)
store, cps, gate = setup()
ADMIN_STATUS[0] = 404
r = call()
check("an admin 404 (login already gone) counts as success: 204", r.status_code == 204)
store, cps, gate = setup()
os.environ.pop("SUPABASE_SERVICE_ROLE_KEY")
r = call()
os.environ["SUPABASE_SERVICE_ROLE_KEY"] = FAKE_KEY
check("no service role key configured: 503, nothing deleted at all, no admin call",
      r.status_code == 503 and store.tables == seed() and not ADMIN and FAKE_KEY not in r.text)

# ====================================================================================== 4. chat switch off, missing tables, busy
print("--- chat switch off, missing chat tables, a running chat turn")
store, cps, gate = setup(chat_on=False)
store.missing = {"chat_threads", "chat_runs", "chat_feedback", "chat_actions", "user_profiles", "chat_messages"}
r = call()
a = user_rows(store, USER_A)
check("CHAT_V2_ENABLED off and the chat tables missing: still 204, portfolio, alerts and devices deleted, chat steps skipped",
      r.status_code == 204 and not a["portfolio_holdings"] and not a["alerts"] and not a["user_devices"] and len(ADMIN) == 1)
check("with the chat switch off no chat lock is taken", gate.acquired == [])
r_chat = client.request("DELETE", "/chat/threads")
check("the /chat family is still a 404 with the switch off while /account works", r_chat.status_code == 404)
store, cps, gate = setup(chat_on=True, busy=True)
r = call()
check("a running chat turn: 409 'Ask AI is still answering...' and nothing changes",
      r.status_code == 409 and r.json()["message"] == "Ask AI is still answering. Wait for it to finish, then try again." and store.tables == seed() and not ADMIN)
os.environ.pop("CHAT_V2_ENABLED", None)

# ====================================================================================== 5. the secret
print("--- the secret")
src_router = open(os.path.join(HERE, "routers", "account.py"), encoding="utf-8").read()
src_svc = open(os.path.join(HERE, "services", "account_deletion.py"), encoding="utf-8").read()
check("the service role key is read only from the environment (no literal value, no default)",
      'env.get("SUPABASE_SERVICE_ROLE_KEY")' in src_svc and "SUPABASE_SERVICE_ROLE_KEY" not in src_router and FAKE_KEY not in src_svc)
check("DELETE /account is registered on the app", any(getattr(rt, "path", "") == "/account" and "DELETE" in rt.methods for rt in app.routes))

chat_router.set_factories(runtime_factory=None, service=None)
print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f_ in failures:
        print("  - " + f_)
    sys.exit(1)
print("ALL CHECKS PASSED")
