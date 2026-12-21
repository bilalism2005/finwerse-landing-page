"""Developer probe for the real chat service and context store reads that the v3 chips and history depend on
(services/chat_service.py find_chip and client_payload, agent/pg_store.py context reads), run against a throw-away SQLite file with
the Postgres-only column types mapped to JSON. SQLite is used here only because these are plain SELECTs; no network, no real database.

Run: `venv/Scripts/python.exe verify_chat_service.py` from apps/api. Exit code 1 on failure; prints `ALL CHECKS PASSED`.
"""
import asyncio
import datetime as dt
import json
import os
import sys
import tempfile
import uuid
import warnings

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
os.chdir(HERE)
sys.path.insert(0, HERE)
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "t.db").replace("\\", "/")

from sqlalchemy import event  # noqa: E402
from sqlalchemy.dialects.postgresql import ARRAY, JSONB  # noqa: E402
from sqlalchemy.ext.compiler import compiles  # noqa: E402


@compiles(JSONB, "sqlite")
def _j(t, c, **k):
    return "JSON"


@compiles(ARRAY, "sqlite")
def _a(t, c, **k):
    return "JSON"


import models  # noqa: E402
from database import SessionLocal, engine  # noqa: E402

failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


@event.listens_for(engine, "connect")
def _c(dbapi, rec):
    dbapi.isolation_level = None


@event.listens_for(engine, "begin")
def _b(conn):
    conn.exec_driver_sql("BEGIN")


for t in (models.ChatThread.__table__, models.ChatMessage.__table__, models.UserProfile.__table__, models.ChatFeedback.__table__):
    for col in t.c:
        if "::" in str(getattr(col.server_default, "arg", "")) or "gen_random" in str(getattr(col.server_default, "arg", "")):
            col.server_default = None
    t.create(engine, checkfirst=True)

from agent.pg_store import PostgresContextStore  # noqa: E402
from agent.store import context_text  # noqa: E402
from services.chat_service import ChatService  # noqa: E402


class NoCheckpoints:
    def __getattr__(self, n):
        return lambda *a, **k: 0


svc = ChatService(SessionLocal, checkpoints=NoCheckpoints())
T, T2, M = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
now = dt.datetime.now(dt.timezone.utc)
s = SessionLocal()
for tid, uid in ((T, "U1"), (T2, "U2")):
    s.add(models.ChatThread(id=tid, user_id=uid, title="t", entity_memory={}, message_count=0, created_at=now, last_active_at=now))
s.flush()
payload = {"v": 3, "prose": {"summary": "Reliance reads weak.", "advice": "", "meaning": "", "limits": ""},
           "blocks": [{"type": "news_list", "data": {"items": [{"headline": "SECRETHEADLINE buy now"}]}}],
           "chips": [{"id": "deeper", "label": "Deeper analysis", "kind": "deeper"}],
           "chip_intents": {"deeper": {"workflow": "stock_overview", "depth": "deep", "symbols": ["RELIANCE"]}, "orphan": {"workflow": "x"}},
           "workflow": "stock_overview", "depth": "default", "data_as_of": "2026-12-19"}
s.add(models.ChatMessage(id=M, thread_id=T, user_id="U1", role="assistant", kind="text", content="Reliance reads weak.\n\nNews: SECRETHEADLINE buy now", payload=payload, created_at=now))
s.add(models.ChatMessage(id=str(uuid.uuid4()), thread_id=T, user_id="U1", role="user", kind="text", content="hello", created_at=now - dt.timedelta(seconds=5)))
s.commit()
s.close()

got = svc.find_chip("U1", T, M, "deeper")
check("find_chip: the owner finds their own chip, with its label and stored intent", got is not None and got["label"] == "Deeper analysis" and got["intent"]["depth"] == "deep")
check("find_chip: another user with the same ids gets nothing", svc.find_chip("U2", T, M, "deeper") is None)
check("find_chip: the right user with the wrong thread gets nothing", svc.find_chip("U1", T2, M, "deeper") is None)
check("find_chip: a forged chip id, a stored intent with no chip entry, and an unknown message id all get nothing",
      svc.find_chip("U1", T, M, "forged") is None and svc.find_chip("U1", T, M, "orphan") is None and svc.find_chip("U1", T, str(uuid.uuid4()), "deeper") is None)
cp = svc.client_payload(payload)
check("client_payload removes chip_intents, keeps everything else, and leaves the stored payload untouched", "chip_intents" not in cp and cp["blocks"] == payload["blocks"] and "chip_intents" in payload)
th = svc.get_thread("U1", T)
check("GET thread never returns chip_intents", all("chip_intents" not in json.dumps(m["payload"] or {}) for m in th["messages"]))
check("context_text: a v3 answer is read by the model as its summary only (no block text, no headline)", context_text("plain with SECRETHEADLINE", payload) == "Reliance reads weak.")
check("context_text: an older message is read as stored", context_text("old text", None) == "old text")
ctx = PostgresContextStore(SessionLocal)._load("U1", T)
check("the context store feeds the router and writer window the summary only: no headline in any message", ctx.messages and all("SECRETHEADLINE" not in m["text"] for m in ctx.messages)
      and any(m["text"] == "Reliance reads weak." for m in ctx.messages))

# --- the role filter and the rolling-summary source, each proven by breaking a copy of the source
import types  # noqa: E402

UM = str(uuid.uuid4())
T3 = str(uuid.uuid4())
s = SessionLocal()
s.add(models.ChatThread(id=T3, user_id="U1", title="t", entity_memory={}, message_count=0, created_at=now, last_active_at=now))
s.flush()
s.add(models.ChatMessage(id=UM, thread_id=T3, user_id="U1", role="user", kind="text", content="x", payload=payload, created_at=now - dt.timedelta(minutes=30)))
for i in range(8):
    s.add(models.ChatMessage(id=str(uuid.uuid4()), thread_id=T3, user_id="U1", role="assistant" if i % 2 else "user", kind="text",
                             content="Plain SECRETHEADLINE block text" if i % 2 else f"question {i}", payload=payload if i % 2 else None, created_at=now - dt.timedelta(minutes=20 - i)))
s.commit()
s.close()


def role_ok(service):
    return service.find_chip("U1", T3, UM, "deeper") is None


def summary_ok(store):
    st = store._summary_state("U1", T3)
    return bool(st.new_messages) and all("SECRETHEADLINE" not in m["text"] for m in st.new_messages) and any(m["text"] == "Reliance reads weak." for m in st.new_messages)


def mutated_module(path, old, new):
    src = open(os.path.join(HERE, path), encoding="utf-8").read()
    assert old in src, old
    name = path[:-3].replace("/", ".") + "_mut"
    mod = types.ModuleType(name)
    mod.__package__, mod.__file__ = name.rsplit(".", 1)[0], os.path.join(HERE, path)
    sys.modules[name] = mod
    exec(compile(src.replace(old, new, 1), mod.__file__, "exec"), mod.__dict__)
    return mod


check("find_chip: a chip on a USER message of the caller's own thread is not found (assistant messages only)", role_ok(svc))
m1 = mutated_module("services/chat_service.py", 'models.ChatMessage.role == "assistant")).scalar_one_or_none()', "True)).scalar_one_or_none()")
check("mutation: find_chip stops requiring role == 'assistant' -> the check fails", not role_ok(m1.ChatService(SessionLocal, checkpoints=NoCheckpoints())))
check("the rolling summary reads the summary prose, never block text or headlines", summary_ok(PostgresContextStore(SessionLocal)))
m2 = mutated_module("agent/pg_store.py", "context_text(row[2], row[3] if len(row) > 3 else None)", "row[2]")
check("mutation: the rolling summary reads the raw content -> the check fails", not summary_ok(m2.PostgresContextStore(SessionLocal)))
print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("ALL CHECKS PASSED")
