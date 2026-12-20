"""Ask AI chat data service (spec/api.md "Ask AI chatbot (rebuild)", ask-ai-query-log.md).

Thread list/load/delete, feedback, profile, consent, delete-my-chat, and the retention functions. Sync SQLAlchemy
(run by the router in a worker thread). Every query is filtered by the VERIFIED user id; another user's thread or
message is simply "not found". Nothing here writes a batch-owned table.
"""
from __future__ import annotations

import base64
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy import and_, delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from agent import chat_config
from agent.checkpoint import CheckpointAdmin, CheckpointDeleteError
from agent.ids import is_uuid, normalise_uuid
from agent.scrub import scrub

logger = logging.getLogger(__name__)

HORIZONS = ("short", "medium", "long")
RISKS = ("low", "moderate", "high")
FEEDBACK_REASONS = ("wrong_info", "unclear", "missing_data", "too_long", "other")
MAX_WATCHLIST = 50
DAYS_PER_MONTH = 30.4375


class ChatError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra: Any):
        super().__init__(code)
        self.status, self.code, self.message, self.extra = status, code, message, extra


def _enc(ts: datetime, ident: str) -> str:
    return base64.urlsafe_b64encode(f"{ts.isoformat()}|{ident}".encode()).decode()


def _dec(cursor: str) -> Tuple[datetime, str]:
    """The id part must be a UUID (checked here, so a forged cursor is a 422 and never reaches a Postgres cast)."""
    try:
        ts, ident = base64.urlsafe_b64decode(cursor.encode()).decode().split("|", 1)
        canonical = normalise_uuid(ident)
        if canonical is None:
            raise ValueError("cursor id is not a UUID")
        return datetime.fromisoformat(ts), canonical
    except Exception:   # noqa: BLE001
        raise ChatError(422, "invalid_request", "That page cursor is not valid.")


class ChatService:
    def __init__(self, session_factory: Optional[Callable[[], Any]] = None, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 checkpoints: Optional[Any] = None):
        self._factory, self._clock = session_factory, clock
        self._checkpoints = checkpoints if checkpoints is not None else CheckpointAdmin()

    def _session(self):
        if self._factory is None:
            from database import SessionLocal
            self._factory = SessionLocal
        return self._factory()

    # ============================================================== gate data (ChatData)
    def notice_accepted(self, user_id: str) -> Optional[str]:
        import models
        db = self._session()
        try:
            return db.execute(select(models.UserProfile.notice_version_accepted).where(models.UserProfile.user_id == user_id)).scalar_one_or_none()
        finally:
            db.close()

    def thread_owner(self, thread_id: str) -> Optional[str]:
        import models
        db = self._session()
        try:
            return db.execute(select(models.ChatThread.user_id).where(models.ChatThread.id == thread_id)).scalar_one_or_none()
        finally:
            db.close()

    def find_replay(self, user_id: str, client_message_id: str) -> Optional[Dict[str, Any]]:
        """The stored answer to an already-answered client_message_id of this user, or None."""
        import models
        db = self._session()
        try:
            um = db.execute(select(models.ChatMessage.thread_id, models.ChatMessage.run_id).where(
                models.ChatMessage.user_id == user_id, models.ChatMessage.client_message_id == client_message_id)).first()
            if um is None or um[1] is None:
                return None
            am = db.execute(select(models.ChatMessage).where(
                models.ChatMessage.thread_id == um[0], models.ChatMessage.user_id == user_id, models.ChatMessage.run_id == um[1], models.ChatMessage.role == "assistant")
                .order_by(models.ChatMessage.created_at.desc()).limit(1)).scalar_one_or_none()
            if am is None:
                return None
            return {"thread_id": str(um[0]), "run_id": str(um[1]), "message_id": str(am.id), "kind": am.kind,
                    "content": am.content, "payload": self.client_payload(am.payload), "outcome": "asked" if am.kind in ("choices", "confirm") else "answered"}
        finally:
            db.close()

    def find_chip(self, user_id: str, thread_id: str, message_id: str, chip_id: str) -> Optional[Dict[str, Any]]:
        """The stored chip `{label, intent}` on the caller's own assistant message in the caller's own thread, or None. The intent lives in the
        message payload (`chip_intents`) and is never returned to a client."""
        import models
        db = self._session()
        try:
            m = db.execute(select(models.ChatMessage).where(
                models.ChatMessage.id == message_id, models.ChatMessage.user_id == user_id, models.ChatMessage.thread_id == thread_id,
                models.ChatMessage.role == "assistant")).scalar_one_or_none()
            pl = m.payload if m is not None and isinstance(m.payload, dict) else None
            if not pl:
                return None
            chip = next((c for c in pl.get("chips") or [] if c.get("id") == chip_id), None)
            intent = (pl.get("chip_intents") or {}).get(chip_id)
            return {"label": chip["label"], "intent": intent} if chip and isinstance(intent, dict) else None
        finally:
            db.close()

    @staticmethod
    def client_payload(payload: Any) -> Any:
        """A stored payload as a client may see it: the server-side chip intents are removed."""
        if isinstance(payload, dict) and "chip_intents" in payload:
            return {k: v for k, v in payload.items() if k != "chip_intents"}
        return payload

    # ============================================================== threads
    def list_threads(self, user_id: str, limit: int = 20, cursor: Optional[str] = None) -> Dict[str, Any]:
        import models
        limit = max(1, min(int(limit), 50))
        db = self._session()
        try:
            q = select(models.ChatThread).where(models.ChatThread.user_id == user_id)
            if cursor:
                ts, ident = _dec(cursor)
                q = q.where(or_(models.ChatThread.last_active_at < ts, and_(models.ChatThread.last_active_at == ts, models.ChatThread.id < ident)))
            rows = db.execute(q.order_by(models.ChatThread.last_active_at.desc(), models.ChatThread.id.desc()).limit(limit + 1)).scalars().all()
            more = len(rows) > limit
            rows = rows[:limit]
            last_msg: Dict[str, Any] = {}
            if rows:
                for m in db.execute(select(models.ChatMessage).where(models.ChatMessage.thread_id.in_([t.id for t in rows]), models.ChatMessage.user_id == user_id)
                                    .distinct(models.ChatMessage.thread_id)
                                    .order_by(models.ChatMessage.thread_id, models.ChatMessage.created_at.desc())).scalars():
                    last_msg[str(m.thread_id)] = m
            now = self._clock()
            return {"threads": [{"id": str(t.id), "title": t.title, "last_active_at": t.last_active_at.isoformat(),
                                 "has_pending": self._pending(last_msg.get(str(t.id)), now) is not None} for t in rows],
                    "next_cursor": _enc(rows[-1].last_active_at, str(rows[-1].id)) if more and rows else None}
        finally:
            db.close()

    @staticmethod
    def _pending(last: Any, now: datetime) -> Optional[Dict[str, Any]]:
        """An open question is the thread's LAST message being an unexpired choices card (anything after it
        means the question was answered or dropped)."""
        if last is None or last.role != "assistant" or last.kind not in ("choices", "confirm") or not last.payload:
            return None
        try:
            if now > datetime.fromisoformat(last.payload["expires_at"]):
                return None
            return {"pending_id": last.payload["pending_id"], "kind": "confirm" if last.kind == "confirm" else last.payload.get("kind"), "expires_at": last.payload["expires_at"]}
        except (KeyError, ValueError, TypeError):
            return None

    def get_thread(self, user_id: str, thread_id: str, limit: int = 50, before: Optional[str] = None) -> Dict[str, Any]:
        import models
        limit = max(1, min(int(limit), 100))
        db = self._session()
        try:
            t = db.execute(select(models.ChatThread).where(models.ChatThread.id == thread_id, models.ChatThread.user_id == user_id)).scalar_one_or_none()
            if t is None:
                raise ChatError(404, "thread_not_found", "That conversation was not found.")
            q = select(models.ChatMessage).where(models.ChatMessage.thread_id == thread_id, models.ChatMessage.user_id == user_id)
            if before:
                ts, ident = _dec(before)
                q = q.where(or_(models.ChatMessage.created_at < ts, and_(models.ChatMessage.created_at == ts, models.ChatMessage.id < ident)))
            rows = db.execute(q.order_by(models.ChatMessage.created_at.desc(), models.ChatMessage.id.desc()).limit(limit + 1)).scalars().all()
            more = len(rows) > limit
            page = list(reversed(rows[:limit]))
            fb = {str(m): r for m, r in db.execute(select(models.ChatFeedback.message_id, models.ChatFeedback.rating).where(
                models.ChatFeedback.user_id == user_id, models.ChatFeedback.message_id.in_([m.id for m in page])))} if page else {}
            newest = db.execute(select(models.ChatMessage).where(models.ChatMessage.thread_id == thread_id, models.ChatMessage.user_id == user_id).order_by(
                models.ChatMessage.created_at.desc(), models.ChatMessage.id.desc()).limit(1)).scalar_one_or_none()
            return {"id": str(t.id), "title": t.title,
                    "messages": [{"id": str(m.id), "role": m.role, "kind": m.kind, "content": m.content, "payload": self.client_payload(m.payload),
                                  "created_at": m.created_at.isoformat(), "feedback": fb.get(str(m.id))} for m in page],
                    "pending": self._pending(newest, self._clock()),
                    "next_before": _enc(page[0].created_at, str(page[0].id)) if more and page else None}
        finally:
            db.close()

    # ============================================================== delete my chat (query-log rule 9, Q6)
    def all_thread_ids(self, user_id: str) -> List[str]:
        """Every thread id this user has: thread rows plus the thread ids still on their chat_runs rows (a failed first
        turn leaves a run row and a checkpoint but no thread row)."""
        import models
        db = self._session()
        try:
            ids = {str(i) for i in db.execute(select(models.ChatThread.id).where(models.ChatThread.user_id == user_id)).scalars()}
            ids |= {str(i) for i in db.execute(select(models.ChatRun.thread_id).where(
                models.ChatRun.user_id == user_id, models.ChatRun.thread_id.isnot(None))).scalars()}
            return sorted(ids)
        finally:
            db.close()

    def _thread_known(self, user_id: str, thread_id: str) -> bool:
        import models
        db = self._session()
        try:
            if db.execute(select(models.ChatThread.id).where(models.ChatThread.id == thread_id, models.ChatThread.user_id == user_id)).scalar_one_or_none() is not None:
                return True
            return db.execute(select(models.ChatRun.id).where(models.ChatRun.thread_id == thread_id, models.ChatRun.user_id == user_id).limit(1)).scalar_one_or_none() is not None
        finally:
            db.close()

    def _remove_checkpoints(self, ids: List[str]) -> None:
        """Before the database erase, so a failure leaves everything in place and the user can retry. Only a missing
        checkpoint table counts as 'nothing to delete'; any other failure is reported to the caller."""
        try:
            self._checkpoints.delete_threads(ids)
        except CheckpointDeleteError as e:
            logger.error("checkpoint delete failed (%s)", type(e).__name__)
            raise ChatError(500, "internal", "Your conversation could not be deleted completely. Please try again.")

    def delete_thread(self, user_id: str, thread_id: str) -> None:
        import models
        if not self._thread_known(user_id, thread_id):
            raise ChatError(404, "thread_not_found", "That conversation was not found.")
        self._remove_checkpoints([thread_id])
        db = self._session()
        try:
            with db.begin():
                self._erase(db, user_id, [thread_id], everything=False)
        finally:
            db.close()

    def delete_all(self, user_id: str) -> int:
        ids = self.all_thread_ids(user_id)
        if ids:
            self._remove_checkpoints(ids)
        db = self._session()
        try:
            with db.begin():
                self._erase(db, user_id, ids, everything=True)
        finally:
            db.close()
        return len(ids)

    def _erase(self, db, user_id: str, ids: List[str], everything: bool) -> None:
        """Inside the caller's transaction: success is reported only after commit. Rows are found by user_id (and
        thread id), not only through thread rows, so the run row of a failed first turn is erased too. Per
        ask-ai-query-log.md rule 9 the counts-only run row stays: text, entities, interrupt and gaps are nulled and
        user_id and thread_id set NULL; feedback keeps its rating with the reason text and user_id nulled."""
        import models
        now = self._clock()
        if everything:
            fb_where = models.ChatFeedback.user_id == user_id
            run_where = models.ChatRun.user_id == user_id
            thread_where = models.ChatThread.user_id == user_id
        else:
            msg_ids = select(models.ChatMessage.id).where(models.ChatMessage.thread_id.in_(ids))
            run_ids = select(models.ChatRun.id).where(models.ChatRun.thread_id.in_(ids), models.ChatRun.user_id == user_id)
            fb_where = and_(models.ChatFeedback.user_id == user_id, or_(models.ChatFeedback.message_id.in_(msg_ids), models.ChatFeedback.run_id.in_(run_ids)))
            run_where = and_(models.ChatRun.thread_id.in_(ids), models.ChatRun.user_id == user_id)
            thread_where = and_(models.ChatThread.id.in_(ids), models.ChatThread.user_id == user_id)
        db.execute(update(models.ChatFeedback).where(fb_where).values(reason_text=None, user_id=None))
        db.execute(update(models.ChatRun).where(run_where).values(
            query_text=None, answer_text=None, entities={}, interrupt=None, gaps=[], user_id=None, thread_id=None,
            user_message_id=None, assistant_message_id=None, content_deleted_at=now))
        # Delete-my-data (owner-approved default, pending legal): the action audit rows keep their skeleton (id, type, status, error
        # code, confirmed_via, timestamps, thread id, idempotency key, token hash) but lose the text that describes the user's
        # holdings and alerts. Same transaction; only this user's rows, and for a single thread only that thread's.
        act_where = models.ChatAction.user_id == user_id if everything else and_(models.ChatAction.user_id == user_id, models.ChatAction.thread_id.in_(ids))
        db.execute(update(models.ChatAction).where(act_where).values(params=None, summary=None, result=None))
        db.execute(delete(models.ChatThread).where(thread_where))   # messages cascade

    # ============================================================== feedback
    def put_feedback(self, user_id: str, message_id: str, rating: str, reason_code: Optional[str], reason_text: Optional[str]) -> None:
        import models
        if rating not in ("up", "down"):
            raise ChatError(422, "invalid_request", "Rating must be up or down.")
        if reason_code is not None and reason_code not in FEEDBACK_REASONS:
            raise ChatError(422, "invalid_request", "That reason is not recognised.")
        if reason_text is not None and len(reason_text) > 500:
            raise ChatError(422, "invalid_request", "The reason is too long (500 characters at most).")
        # reason text is stored only when logging is on, and always scrubbed (rule 4); NULL if the scrubber fails
        stored_text = scrub(reason_text) if (reason_text and chat_config.query_log_enabled()) else None
        db = self._session()
        try:
            with db.begin():
                msg = db.execute(select(models.ChatMessage.run_id).where(models.ChatMessage.id == message_id, models.ChatMessage.user_id == user_id,
                                                                         models.ChatMessage.role == "assistant")).first()
                if msg is None or msg[0] is None:
                    raise ChatError(404, "message_not_found", "That message was not found.")
                now = self._clock()
                stmt = pg_insert(models.ChatFeedback).values(run_id=msg[0], message_id=message_id, user_id=user_id, rating=rating,
                                                             reason_code=reason_code, reason_text=stored_text, created_at=now, updated_at=now)
                db.execute(stmt.on_conflict_do_update(constraint="chat_feedback_uq", set_={
                    "rating": stmt.excluded.rating, "reason_code": stmt.excluded.reason_code, "reason_text": stmt.excluded.reason_text, "updated_at": now}))
        finally:
            db.close()

    # ============================================================== profile and consent
    def get_profile(self, user_id: str) -> Dict[str, Any]:
        import models
        db = self._session()
        try:
            p = db.execute(select(models.UserProfile).where(models.UserProfile.user_id == user_id)).scalar_one_or_none()
            return {"usual_horizon": p.usual_horizon if p else None, "risk_comfort": p.risk_comfort if p else None,
                    "watchlist": list(p.watchlist or []) if p else [], "language": p.language if p else "en",
                    "setting_sources": dict(p.setting_sources or {}) if p else {}}
        finally:
            db.close()

    def patch_profile(self, user_id: str, changes: Dict[str, Any]) -> Dict[str, Any]:
        import models
        allowed = {"usual_horizon", "risk_comfort", "watchlist", "language"}
        if not changes or set(changes) - allowed:
            raise ChatError(422, "invalid_request", "Send one or more of usual_horizon, risk_comfort, watchlist, language.")
        if "usual_horizon" in changes and changes["usual_horizon"] is not None and changes["usual_horizon"] not in HORIZONS:
            raise ChatError(422, "invalid_request", "usual_horizon must be short, medium or long.")
        if "risk_comfort" in changes and changes["risk_comfort"] is not None and changes["risk_comfort"] not in RISKS:
            raise ChatError(422, "invalid_request", "risk_comfort must be low, moderate or high.")
        if "language" in changes and changes["language"] != "en":
            raise ChatError(422, "invalid_request", "Only English (en) is available for now.")
        db = self._session()
        try:
            with db.begin():
                if "watchlist" in changes:
                    wl = changes["watchlist"]
                    if not isinstance(wl, list) or len(wl) > MAX_WATCHLIST or not all(isinstance(s, str) and s.strip() for s in wl):
                        raise ChatError(422, "invalid_request", f"watchlist must be a list of at most {MAX_WATCHLIST} symbols.")
                    wl = sorted({s.strip().upper() for s in wl})
                    known = set(db.execute(select(models.SymbolMapping.stock_symbol).where(models.SymbolMapping.stock_symbol.in_(wl))).scalars()) if wl else set()
                    if set(wl) - known:
                        raise ChatError(422, "invalid_request", "One or more watchlist symbols are not recognised.")
                    changes = {**changes, "watchlist": wl}
                existing = db.execute(select(models.UserProfile.setting_sources).where(models.UserProfile.user_id == user_id)).scalar_one_or_none() or {}
                sources = {**existing, **{k: "user_edited" for k in changes}}
                now = self._clock()
                stmt = pg_insert(models.UserProfile).values(user_id=user_id, setting_sources=sources, created_at=now, updated_at=now, **changes)
                db.execute(stmt.on_conflict_do_update(index_elements=[models.UserProfile.user_id],
                                                      set_={**{k: stmt.excluded[k] for k in changes}, "setting_sources": sources, "updated_at": now}))
        finally:
            db.close()
        return self.get_profile(user_id)

    def get_consent(self, user_id: str) -> Dict[str, Any]:
        import models
        db = self._session()
        try:
            p = db.execute(select(models.UserProfile).where(models.UserProfile.user_id == user_id)).scalar_one_or_none()
            return {"current_notice_version": chat_config.notice_version(),
                    "notice_version_accepted": p.notice_version_accepted if p else None,
                    "improvement_consent": bool(p.improvement_consent) if p else False,
                    "improvement_consent_version": p.improvement_consent_version if p else None}
        finally:
            db.close()

    def put_consent(self, user_id: str, accept_notice_version: Optional[str], improvement_consent: Optional[bool]) -> Dict[str, Any]:
        import models
        if accept_notice_version is None and improvement_consent is None:
            raise ChatError(422, "invalid_request", "Send accept_notice_version, improvement_consent, or both.")
        current = chat_config.notice_version()
        if accept_notice_version is not None and accept_notice_version != current:
            raise ChatError(422, "invalid_request", "That is not the current notice version.", current_notice_version=current)
        if improvement_consent is not None and not isinstance(improvement_consent, bool):
            raise ChatError(422, "invalid_request", "improvement_consent must be true or false.")
        now = self._clock()
        values: Dict[str, Any] = {}
        if accept_notice_version is not None:
            values.update(notice_version_accepted=current, notice_accepted_at=now)
        if improvement_consent is not None:
            values.update(improvement_consent=improvement_consent, improvement_consent_version=current, improvement_consent_at=now)
        db = self._session()
        try:
            with db.begin():
                stmt = pg_insert(models.UserProfile).values(user_id=user_id, created_at=now, updated_at=now, **values)
                db.execute(stmt.on_conflict_do_update(index_elements=[models.UserProfile.user_id], set_={**{k: stmt.excluded[k] for k in values}, "updated_at": now}))
                if improvement_consent is False:    # withdrawal reaches the retained runs (query-log rule 8)
                    db.execute(update(models.ChatRun).where(models.ChatRun.user_id == user_id).values(improvement_consent=False))
        finally:
            db.close()
        return self.get_consent(user_id)

    # ============================================================== retention (query-log Q1, rule 10); NOT scheduled yet
    def run_retention(self, now: Optional[datetime] = None) -> Dict[str, int]:
        """Safe to re-run: a second run finds nothing left to change. Numbers come from chat_config (owner/legal pending).
        Returns counts per step (also logged). Not wired to any schedule; the daily job will call it later."""
        import models
        now = now or self._clock()
        text_cut = now - timedelta(days=int(chat_config.text_retention_months() * DAYS_PER_MONTH))
        act_cut = now - timedelta(days=int(chat_config.action_retention_months() * DAYS_PER_MONTH))
        queue_cut = now - timedelta(days=chat_config.queue_prune_days())
        counts: Dict[str, int] = {}
        db = self._session()
        try:
            with db.begin():
                old_runs = select(models.ChatRun.id).where(models.ChatRun.created_at < text_cut, models.ChatRun.content_deleted_at.is_(None))
                counts["feedback_text_cleared"] = db.execute(update(models.ChatFeedback).where(models.ChatFeedback.run_id.in_(old_runs))
                                                            .values(reason_text=None, user_id=None)).rowcount or 0
                counts["runs_content_cleared"] = db.execute(update(models.ChatRun).where(models.ChatRun.created_at < text_cut, models.ChatRun.content_deleted_at.is_(None)).values(
                    query_text=None, answer_text=None, entities={}, interrupt=None, gaps=[], user_id=None, thread_id=None,
                    user_message_id=None, assistant_message_id=None, content_deleted_at=now)).rowcount or 0
                counts["threads_deleted"] = db.execute(delete(models.ChatThread).where(models.ChatThread.last_active_at < text_cut)).rowcount or 0
                counts["messages_deleted"] = db.execute(delete(models.ChatMessage).where(models.ChatMessage.created_at < text_cut)).rowcount or 0
                counts["actions_text_cleared"] = db.execute(update(models.ChatAction).where(
                    models.ChatAction.proposed_at < act_cut, or_(models.ChatAction.params.isnot(None), models.ChatAction.summary.isnot(None), models.ChatAction.result.isnot(None)))
                    .values(params=None, summary=None, result=None)).rowcount or 0
                counts["queue_rows_pruned"] = db.execute(delete(models.IngestQueue).where(
                    models.IngestQueue.status.in_(("done", "skipped")), models.IngestQueue.processed_at < queue_cut)).rowcount or 0
            counts["checkpoint_threads_deleted"] = self.cleanup_checkpoints(now)
        finally:
            db.close()
        logger.info("chat retention: %s", counts)
        return counts

    def cleanup_checkpoints(self, now: Optional[datetime] = None) -> int:
        """Delete LangGraph checkpoint rows for threads idle longer than CHAT_CHECKPOINT_RETENTION_DAYS (7). Runs on the
        checkpoint connection (not the main database session). A thread is idle when its newest checkpoint is older
        than the cutoff and chat_threads shows no later activity. Returns the number of threads cleaned. A failure
        other than 'checkpoint tables not created yet' is raised, never swallowed. Not wired to any schedule yet."""
        import models
        now = now or self._clock()
        cutoff = now - timedelta(days=chat_config.checkpoint_retention_days())
        try:
            candidates = list(self._checkpoints.stale_thread_ids(cutoff))
        except CheckpointDeleteError as e:
            logger.error("checkpoint cleanup failed (%s)", type(e).__name__)
            raise ChatError(500, "internal", "Checkpoint clean-up failed.")
        if not candidates:
            return 0
        db = self._session()
        try:
            active = set()
            valid = [c for c in candidates if is_uuid(c)]
            for i in range(0, len(valid), 500):
                active |= {str(x) for x in db.execute(select(models.ChatThread.id).where(
                    models.ChatThread.id.in_(valid[i:i + 500]), models.ChatThread.last_active_at >= cutoff)).scalars()}
        finally:
            db.close()
        ids = [c for c in candidates if c not in active]
        for i in range(0, len(ids), 500):
            self._remove_checkpoints(ids[i:i + 500])
        return len(ids)
