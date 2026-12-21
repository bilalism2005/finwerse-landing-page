"""Postgres implementations behind the Stage 1 interfaces (spec/data.md Ask AI tables).

* PostgresContextStore  - `ContextStore`: thread, last messages, entity memory and profile for the VERIFIED user id only.
* PostgresPersister     - `Persister`: chat_threads + chat_messages + chat_runs in ONE transaction per turn,
                          idempotent on client_message_id.
* PostgresWriteBackQueue- `WriteBackQueue`: append to ingest_queue, ON CONFLICT (kind, idempotency_key) DO NOTHING.

The agent writes only to the chat tables and ingest_queue, never to a batch-owned table. All SQL is sync SQLAlchemy
(the project's existing driver) run in a worker thread so the event loop is never blocked. `session_factory`
defaults to database.SessionLocal and is injected in tests.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from collections import OrderedDict, deque
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import chat_config, config
from .scrub import pseudo_id, scrub, scrub_json
from .store import ThreadContext, assistant_message_id, context_text

logger = logging.getLogger(__name__)

SUMMARY_SCAN_LIMIT = 400            # newest text messages read to find the ones outside the writer's window
CONTEXT_MESSAGE_LIMIT = 12          # the router reads at most 10, the writer 4; a little headroom
TITLE_MAX_CHARS = 60
OUTCOMES = {"answered", "partial", "asked", "declined", "refused", "error", "cancelled", "expired"}


def _default_factory() -> Callable[[], Any]:
    from database import SessionLocal     # lazy: needs DATABASE_URL
    return SessionLocal


def _uuid_or_none(value: Any) -> Optional[str]:
    try:
        return str(uuid.UUID(str(value))) if value else None
    except (ValueError, AttributeError, TypeError):
        return None


class BoundedIdSet:
    """The ids written by this process, newest kept: a long-running API never grows this without bound."""

    def __init__(self, max_size: int = 2048):
        self._max, self._items = max_size, OrderedDict()

    def add(self, item: str) -> None:
        self._items[item] = None
        self._items.move_to_end(item)
        while len(self._items) > self._max:
            self._items.popitem(last=False)

    def __contains__(self, item: object) -> bool:
        return item in self._items

    def __len__(self) -> int:
        return len(self._items)


class _Base:
    def __init__(self, session_factory: Optional[Callable[[], Any]] = None, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self._factory = session_factory
        self._clock = clock

    def _session(self):
        if self._factory is None:
            self._factory = _default_factory()
        return self._factory()


# ====================================================================================== context store
class PostgresContextStore(_Base):
    async def load(self, user_id: str, thread_id: str) -> ThreadContext:
        return await asyncio.to_thread(self._load, user_id, thread_id)

    def _load(self, user_id: str, thread_id: str) -> ThreadContext:
        import models
        tid = _uuid_or_none(thread_id)
        db = self._session()
        try:
            profile = self._profile(db, user_id)
            if tid is None:
                return ThreadContext(profile=profile)
            thread = db.execute(select(models.ChatThread).where(models.ChatThread.id == tid, models.ChatThread.user_id == user_id)).scalar_one_or_none()
            if thread is None:                       # unknown or someone else's thread: a fresh, empty context
                return ThreadContext(profile=profile)
            rows = db.execute(
                select(models.ChatMessage.role, models.ChatMessage.content, models.ChatMessage.payload)
                .where(models.ChatMessage.thread_id == tid, models.ChatMessage.user_id == user_id)
                .order_by(models.ChatMessage.created_at.desc(), models.ChatMessage.id.desc())
                .limit(CONTEXT_MESSAGE_LIMIT)).all()
            messages = [{"role": row[0], "text": context_text(row[1], row[2] if len(row) > 2 else None)} for row in reversed(rows)]
            mem = dict(thread.entity_memory or {})
            if mem.get("at"):
                try:
                    if self._clock() - datetime.fromisoformat(mem["at"]) > timedelta(hours=config.ENTITY_MEMORY_IDLE_HOURS):
                        mem = {}
                except ValueError:
                    mem = {}
            return ThreadContext(thread.summary or "", profile, messages, mem, str(thread.summary_through_message_id) if thread.summary_through_message_id else None)
        finally:
            db.close()

    # ---- rolling summary (agent/summary.py SummaryStore). Only this user's own thread, only text messages.
    async def summary_state(self, user_id: str, thread_id: str):
        return await asyncio.to_thread(self._summary_state, user_id, thread_id)

    def _summary_state(self, user_id: str, thread_id: str):
        import models
        from .summary import SummaryState
        tid = _uuid_or_none(thread_id)
        if tid is None:
            return None
        db = self._session()
        try:
            thread = db.execute(select(models.ChatThread).where(models.ChatThread.id == tid, models.ChatThread.user_id == user_id)).scalar_one_or_none()
            if thread is None:
                return None
            turns = db.execute(select(func.count()).select_from(models.ChatMessage).where(
                models.ChatMessage.thread_id == tid, models.ChatMessage.user_id == user_id,
                models.ChatMessage.role == "user", models.ChatMessage.kind == "text")).scalar_one()
            rows = db.execute(
                select(models.ChatMessage.id, models.ChatMessage.role, models.ChatMessage.content, models.ChatMessage.payload)
                .where(models.ChatMessage.thread_id == tid, models.ChatMessage.user_id == user_id, models.ChatMessage.kind == "text")
                .order_by(models.ChatMessage.created_at.desc(), models.ChatMessage.id.desc()).limit(SUMMARY_SCAN_LIMIT)).all()
            ordered = [{"id": str(row[0]), "role": row[1], "text": context_text(row[2], row[3] if len(row) > 3 else None)} for row in reversed(rows)]
            older = ordered[:-config.WRITER_WINDOW_MESSAGES]
            through = str(thread.summary_through_message_id) if thread.summary_through_message_id else None
            if through:
                ids = [m["id"] for m in older]
                older = older[ids.index(through) + 1:] if through in ids else older
            return SummaryState(thread.summary or "", int(turns), older)
        finally:
            db.close()

    async def save_summary(self, user_id: str, thread_id: str, summary: str, through_message_id: str) -> None:
        await asyncio.to_thread(self._save_summary, user_id, thread_id, summary, through_message_id)

    def _save_summary(self, user_id: str, thread_id: str, summary: str, through_message_id: str) -> None:
        import models
        tid, mid = _uuid_or_none(thread_id), _uuid_or_none(through_message_id)
        if tid is None or mid is None:
            return
        db = self._session()
        try:
            with db.begin():
                db.execute(models.ChatThread.__table__.update()
                           .where(models.ChatThread.id == tid, models.ChatThread.user_id == user_id)
                           .values(summary=summary, summary_through_message_id=mid))
        finally:
            db.close()

    # ---- profile writes from the conversation (agent/profile.py): only what the user stated, source recorded
    async def apply_profile(self, user_id: str, updates: Dict[str, Any]) -> None:
        await asyncio.to_thread(self._apply_profile, user_id, dict(updates))

    def _apply_profile(self, user_id: str, updates: Dict[str, Any]) -> None:
        import models
        allowed = {k: v for k, v in updates.items() if k in ("usual_horizon", "risk_comfort", "watchlist", "language")}
        if not allowed or not user_id:
            return
        now = self._clock()
        db = self._session()
        try:
            with db.begin():
                existing = db.execute(select(models.UserProfile.setting_sources).where(models.UserProfile.user_id == user_id)).scalar_one_or_none() or {}
                sources = {**existing, **{k: "stated_in_chat" for k in allowed}}
                stmt = pg_insert(models.UserProfile).values(user_id=user_id, setting_sources=sources, created_at=now, updated_at=now, **allowed)
                db.execute(stmt.on_conflict_do_update(index_elements=[models.UserProfile.user_id],
                                                      set_={**{k: stmt.excluded[k] for k in allowed}, "setting_sources": sources, "updated_at": now}))
        finally:
            db.close()

    @staticmethod
    def _profile(db, user_id: str) -> Dict[str, Any]:
        import models
        p = db.execute(select(models.UserProfile).where(models.UserProfile.user_id == user_id)).scalar_one_or_none()
        if p is None:
            return {}
        out = {"usual_horizon": p.usual_horizon, "risk_comfort": p.risk_comfort, "watchlist": list(p.watchlist or []), "language": p.language}
        return {k: v for k, v in out.items() if v not in (None, [])}


# ====================================================================================== persister
class PostgresPersister(_Base):
    """Writes one turn. `record` is the dict built by the graph's `persist` node (agent/graph.py), or the one the
    chat service builds for a paused (`kind="choices"`) or failed (`kind="error"`) turn."""

    def __init__(self, session_factory=None, clock=lambda: datetime.now(timezone.utc)):
        super().__init__(session_factory, clock)
        self.persisted_runs = BoundedIdSet()      # recent run ids written in this process (lets the service avoid a second row)

    async def persist(self, record: Dict[str, Any]) -> None:
        await asyncio.to_thread(self._persist, record)
        if record.get("run_id"):
            self.persisted_runs.add(record["run_id"])

    # ---- the transaction
    def _persist(self, rec: Dict[str, Any]) -> None:
        import models
        kind = rec.get("kind") or "text"
        uid, tid, run_id = rec["user_id"], _uuid_or_none(rec["thread_id"]), _uuid_or_none(rec.get("run_id")) or str(uuid.uuid4())
        if not uid or tid is None:
            raise ValueError("persist needs a user id and a thread id")
        cmid = _uuid_or_none(rec.get("client_message_id"))
        now = self._clock()
        db = self._session()
        try:
            with db.begin():
                if kind == "error":                                     # an error turn leaves no message rows
                    self._write_run(db, rec, uid, tid, run_id, None, None, 0, now)
                    return
                db.execute(pg_insert(models.ChatThread).values(id=tid, user_id=uid, created_at=now, last_active_at=now)
                           .on_conflict_do_nothing(index_elements=[models.ChatThread.id]))
                owner = db.execute(select(models.ChatThread.user_id).where(models.ChatThread.id == tid).with_for_update()).scalar_one()
                if owner != uid:
                    raise PermissionError("thread belongs to another user")      # never write into someone else's thread
                added = 0
                user_msg_id = db.execute(
                    pg_insert(models.ChatMessage).values(id=str(uuid.uuid4()), thread_id=tid, user_id=uid, role="user", kind="text",
                                                         content=rec.get("user_message") or "", run_id=run_id, client_message_id=cmid, created_at=now)
                    .on_conflict_do_nothing(index_elements=[models.ChatMessage.user_id, models.ChatMessage.client_message_id],
                                            index_where=models.ChatMessage.client_message_id.isnot(None))
                    .returning(models.ChatMessage.id)).scalar_one_or_none()
                if user_msg_id is None:
                    existing = db.execute(select(models.ChatMessage.id, models.ChatMessage.run_id).where(
                        models.ChatMessage.user_id == uid, models.ChatMessage.client_message_id == cmid)).first()
                    if existing is None or str(existing[1]) != run_id:
                        return                  # a replay of an answered message id: nothing is written twice
                    user_msg_id = str(existing[0])          # the completion of a paused turn: same run, same user message
                else:
                    added += 1
                # The reply to an open question is its own message under its own id: a retry of that request then finds
                # this run's answer (find_replay) instead of being told the question expired.
                reply = rec.get("reply") or {}
                reply_cmid = _uuid_or_none(reply.get("client_message_id"))
                if reply_cmid and reply_cmid != cmid:
                    if db.execute(pg_insert(models.ChatMessage).values(
                            id=str(uuid.uuid4()), thread_id=tid, user_id=uid, role="user", kind="text", content=reply.get("text") or "",
                            run_id=run_id, client_message_id=reply_cmid, created_at=now)
                            .on_conflict_do_nothing(index_elements=[models.ChatMessage.user_id, models.ChatMessage.client_message_id],
                                                    index_where=models.ChatMessage.client_message_id.isnot(None))
                            .returning(models.ChatMessage.id)).scalar_one_or_none():
                        added += 1
                answer = rec.get("answer")
                asst_id = None
                if answer is not None and answer != "":
                    asst_id = assistant_message_id(run_id, "choices" if kind in ("choices", "confirm") else "answer",
                                                   (rec.get("payload") or {}).get("pending_id"))
                    if db.execute(pg_insert(models.ChatMessage).values(
                            id=asst_id, thread_id=tid, user_id=uid, role="assistant", kind=kind if kind in ("choices", "confirm") else "text",
                            content=answer, payload=rec.get("payload"), run_id=run_id, created_at=now + timedelta(milliseconds=1))
                            .on_conflict_do_nothing(index_elements=[models.ChatMessage.id]).returning(models.ChatMessage.id)).scalar_one_or_none():
                        added += 1
                values: Dict[str, Any] = {"message_count": models.ChatThread.message_count + added, "last_active_at": now}
                if rec.get("entity_memory"):
                    values["entity_memory"] = rec["entity_memory"]
                db.execute(models.ChatThread.__table__.update().where(models.ChatThread.id == tid).values(**values))
                db.execute(models.ChatThread.__table__.update().where(models.ChatThread.id == tid, models.ChatThread.title.is_(None))
                           .values(title=(rec.get("user_message") or "").strip()[:TITLE_MAX_CHARS] or None))
                turn_index = db.execute(select(func.count()).select_from(models.ChatMessage).where(
                    models.ChatMessage.thread_id == tid, models.ChatMessage.role == "user")).scalar_one()
                self._write_run(db, rec, uid, tid, run_id, user_msg_id, asst_id, int(turn_index), now)
        finally:
            db.close()

    @staticmethod
    def _write_run(db, rec, uid, tid, run_id, user_msg_id, asst_id, turn_index, now) -> None:
        """chat_runs row, only when logging is enabled (CHAT_QUERY_LOG_ENABLED and a pseudonym secret). Text
        columns are scrubbed first; a scrubber failure stores NULL. One row per run: a resumed turn updates it."""
        if not chat_config.query_log_enabled():
            return
        import models
        pseudo = pseudo_id(uid)
        if pseudo is None:
            return
        consent = bool(db.execute(select(models.UserProfile.improvement_consent).where(models.UserProfile.user_id == uid)).scalar_one_or_none())
        outcome = rec.get("outcome") if rec.get("outcome") in OUTCOMES else ("error" if rec.get("kind") == "error" else "answered")
        trace = rec.get("latency_by_node") or {}
        budget = rec.get("budget") or {}
        # every JSON column that could carry user text goes through the same scrubber as query_text; a failure
        # stores NULL (or an empty list for the columns that must be arrays)
        fb = scrub_json(rec.get("fallbacks_used") or [], []) or []
        verifier = scrub_json(rec.get("verifier") or None)
        gaps = scrub_json(rec.get("gaps") or [], []) or []
        interrupt = scrub_json(rec.get("interrupt"))
        tools_used = scrub_json(rec.get("tools_used") or [], []) or []
        missing_cards = scrub_json(rec.get("missing_cards") or [], []) or []
        intents = list(rec.get("intents") or [])
        row = {
            "id": run_id, "user_id": uid, "user_pseudo_id": pseudo, "thread_id": tid, "turn_index": turn_index or None,
            "user_message_id": user_msg_id, "assistant_message_id": asst_id,
            "query_text": scrub(rec.get("user_message")), "answer_text": scrub(rec.get("answer")),
            "primary_intent": intents[0] if intents else None, "intents": intents,
            "stock_symbols": list(rec.get("stock_symbols") or []),
            "entities": {"stocks": list(rec.get("stock_symbols") or []), "horizon": (rec.get("horizon") or {}).get("buckets")} if rec.get("horizon") else {"stocks": list(rec.get("stock_symbols") or [])},
            "slots_missing": list(rec.get("slots_missing") or []), "tools_used": tools_used,
            "fallback_types": sorted({f"{f.get('tool')}:{f.get('final')}" for f in fb if isinstance(f, dict)}), "fallbacks_used": fb,
            "gaps": gaps, "missing_cards": missing_cards,
            "verifier": verifier, "verifier_issue_codes": list((verifier or {}).get("issue_codes") or []) if isinstance(verifier, dict) else [],
            "regenerations": int(rec.get("regenerations") or 0), "safe_template_used": bool(rec.get("safe_template_used")),
            "cache_hit": False, "models": rec.get("models") or [], "external_calls": [{"count": budget.get("external_calls", 0)}] if budget else [],
            "tokens_in": budget.get("tokens_in"), "tokens_out": budget.get("tokens_out"),
            "cost_usd": None,                                  # price table is a later stage; never invented
            "latency_ms": int(sum(trace.values())) if trace else None, "latency_by_node": trace or None,
            "error_codes": list(rec.get("error_codes") or []), "interrupt": interrupt,
            "pause_resolution": rec.get("pause_resolution"), "outcome": outcome, "improvement_consent": consent,
            "prompt_version": rec.get("prompt_version"), "graph_version": rec.get("graph_version"), "cards_version": rec.get("cards_version"),
            "created_at": now,
        }
        stmt = pg_insert(models.ChatRun).values(**row)
        keep = {"id", "user_id", "user_pseudo_id", "thread_id", "user_message_id", "turn_index", "created_at", "improvement_consent", "query_text"}
        stmt = stmt.on_conflict_do_update(index_elements=[models.ChatRun.id], set_={k: stmt.excluded[k] for k in row if k not in keep})
        db.execute(stmt)


# ====================================================================================== write-back queue
class PostgresWriteBackQueue(_Base):
    """`WriteBackQueue.append` is sync (the fallback code calls it from async code), so it must never block the
    event loop: it only puts the item in a small in-memory buffer and hands the database write to a worker thread
    (asyncio.to_thread), which writes the buffered items in one short transaction. With no running event loop
    (a script) it writes directly. A failure is logged and swallowed: the queue never blocks or changes an answer,
    and a full buffer drops the newest item (logged). Only ingest_queue is written."""

    KIND_MAP = {"news": "news_article", "news_article": "news_article", "filing": "filing"}
    MAX_BUFFER = 500
    BATCH = 50

    def __init__(self, session_factory=None, clock=lambda: datetime.now(timezone.utc)):
        super().__init__(session_factory, clock)
        self._buf: deque = deque()
        self._lock = threading.Lock()
        self._flushing = False
        self._tasks: set = set()

    def append(self, kind: str, key: str, payload: Dict[str, Any]) -> None:
        with self._lock:
            if len(self._buf) >= self.MAX_BUFFER:
                logger.error("ingest_queue buffer full; item dropped")
                return
            self._buf.append((kind, key, payload))
            if self._flushing:
                return                      # the running flush picks it up
            self._flushing = True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._drain()                   # no event loop to protect
            return
        task = loop.create_task(asyncio.to_thread(self._drain))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def wait_idle(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    def _drain(self) -> None:
        while True:
            with self._lock:
                batch = [self._buf.popleft() for _ in range(min(self.BATCH, len(self._buf)))]
                if not batch:
                    self._flushing = False
                    return
            try:
                self._append_batch(batch)
            except Exception as e:   # noqa: BLE001
                logger.error("ingest_queue append failed: %s", type(e).__name__)

    def _append_batch(self, batch) -> None:
        import models
        db = self._session()
        try:
            with db.begin():
                for kind, key, payload in batch:
                    db.execute(pg_insert(models.IngestQueue).values(
                        kind=self.KIND_MAP.get(kind, "other"), idempotency_key=str(key)[:500], stock_symbol=(payload or {}).get("symbol"),
                        payload=payload or {}, source="ask_ai_live")
                        .on_conflict_do_nothing(index_elements=[models.IngestQueue.kind, models.IngestQueue.idempotency_key]))
        finally:
            db.close()
