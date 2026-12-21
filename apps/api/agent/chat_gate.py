"""Node 1 `gate`, real version (spec/capabilities/ask-ai-chatbot.md rules 1-4, spec/api.md error table).

`ChatGate.admit` runs BEFORE the stream starts, so failures are real HTTP statuses:
notice_required 403, thread_not_found 404, thread_busy 409, invalid_request 422, pending_expired 410,
rate_limited 429 with Retry-After. The user id is the verified login's, passed in by the endpoint; this module
never reads an id from a message or body. Order: input shape, attempt cap, notice, replay (free, so retries cost nothing),
rate limits, daily AI budget, thread ownership, resume check, run locks (thread and client message id).

The in-graph `gate` node keeps the lightweight StubGate (identity and length) so a restart edge inside the
graph does not count limits a second time.
"""
from __future__ import annotations

import hashlib
import asyncio
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Optional, Protocol, Tuple

from . import chat_config, config
from .gate import _CONTROL_RE
from .ids import is_uuid, normalise_uuid      # noqa: F401  (is_uuid is re-exported for the router)
from .limiter import Limiter

LOCK_TTL_SECONDS = int(config.TURN_HARD_CAP_SECONDS) + 30
# The app gives up on a silent response after 45 s, so a retry waits less than that for the first attempt's answer.
IN_FLIGHT_WAIT_SECONDS = 30.0
IN_FLIGHT_POLL_SECONDS = 1.0


class ChatData(Protocol):
    """What the gate needs from storage (Postgres in production, a fake in tests)."""
    async def notice_accepted(self, user_id: str) -> Optional[str]: ...
    async def find_replay(self, user_id: str, client_message_id: str) -> Optional[Dict[str, Any]]: ...
    async def thread_owner(self, thread_id: str) -> Optional[str]: ...


class Peeker(Protocol):
    async def __call__(self, thread_id: str) -> Dict[str, Any]: ...      # {owner, run_id, pending}


@dataclass
class Admission:
    ok: bool
    status: int = 200
    body: Dict[str, Any] = field(default_factory=dict)
    headers: Dict[str, str] = field(default_factory=dict)
    clean_message: str = ""
    thread_id: str = ""
    replay: Optional[Dict[str, Any]] = None
    chip: Optional[Dict[str, Any]] = None                       # a tapped chip, loaded from the caller's own stored message: {label, intent}
    lock_keys: Dict[str, str] = field(default_factory=dict)     # key -> token, released by the caller
    ip_hash: str = ""


def _fail(status: int, code: str, message: str, **extra: Any) -> Admission:
    return Admission(False, status, {"code": code, "message": message, **extra})


def hash_key(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]


class ChatGate:
    def __init__(self, data: ChatData, limiter: Limiter, peek: Optional[Callable[[str], Awaitable[Dict[str, Any]]]] = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.data, self.limiter, self._peek, self._clock = data, limiter, peek, clock
        self.in_flight_wait_seconds = IN_FLIGHT_WAIT_SECONDS

    # ------------------------------------------------------------------ limits
    def _limit(self, base: int) -> int:
        return max(1, int(base * self.limiter.cap_factor()))

    async def _hit(self, scope: str, key: str, ttl: int, base: int) -> Optional[Admission]:
        count, reset = await self.limiter.hit(key, ttl)
        if count > self._limit(base):
            return rate_limited(scope, reset)
        return None

    async def check_read(self, user_id: str) -> Optional[Admission]:
        """Read endpoints: 60 per minute per user (api.md)."""
        return await self._hit("user_minute", f"chat:read:{hash_key(user_id)}", 60, chat_config.READS_PER_MINUTE)

    async def check_write(self, user_id: str) -> Optional[Admission]:
        """DELETE, PATCH, PUT and feedback routes: a cheap per-user cap (30 per minute) so they cannot be hammered."""
        return await self._hit("user_minute", f"chat:write:{hash_key(user_id)}", 60, chat_config.WRITES_PER_MINUTE)

    # ------------------------------------------------------------------ thread locks for deletes
    async def acquire_thread_locks(self, thread_ids) -> Optional[Admission]:
        """Take the per-thread run lock of every id, or none: used by delete so a running turn cannot persist into a
        thread that is being deleted. None means at least one of the threads is busy (the caller answers 409)."""
        keys: Dict[str, str] = {}
        for tid in thread_ids:
            key, token = f"chat:lock:thread:{tid}", uuid.uuid4().hex
            if await self.limiter.lock(key, token, LOCK_TTL_SECONDS):
                keys[key] = token
            else:
                await self.release(Admission(True, lock_keys=keys))
                return None
        return Admission(True, lock_keys=keys)

    async def admit_confirm(self, user_id: Optional[str], thread_id: str) -> Admission:
        """POST /chat/confirm: login, 30 per minute, the notice, and the thread's run lock (409 while a turn is running)."""
        if not user_id or not str(user_id).strip() or user_id == "anonymous":
            return _fail(401, "unauthenticated", "Please sign in to use Ask AI.")
        blocked = await self._hit("user_minute", f"chat:confirm:{hash_key(user_id)}", 60, chat_config.WRITES_PER_MINUTE)
        if blocked:
            return blocked
        accepted = await self.data.notice_accepted(user_id)
        current = chat_config.notice_version()
        if accepted != current:
            return _fail(403, "notice_required", "Please read and accept the Ask AI notice first.", current_notice_version=current)
        key, token = f"chat:lock:thread:{thread_id}", uuid.uuid4().hex
        if not await self.limiter.lock(key, token, LOCK_TTL_SECONDS):
            return _fail(409, "thread_busy", "This conversation already has an answer in progress. Please wait a moment.")
        return Admission(True, 200, thread_id=thread_id, lock_keys={key: token})

    # ------------------------------------------------------------------ the gate
    async def admit(self, user_id: Optional[str], ip: str, message: Optional[str], thread_id: Optional[str],
                    client_message_id: Optional[str], resume: Optional[Dict[str, Any]] = None, chip: Optional[Dict[str, Any]] = None) -> Admission:
        if not user_id or not str(user_id).strip() or user_id == "anonymous":
            return _fail(401, "unauthenticated", "Please sign in to use Ask AI.")
        if not is_uuid(client_message_id):
            return _fail(422, "invalid_request", "The request is missing a valid message id.")
        if thread_id is not None and not is_uuid(thread_id):
            return _fail(422, "invalid_request", "The thread id is not valid.")
        # canonical form for every id used below (lock keys, hashed keys, peeks, the pending-id comparison)
        client_message_id = normalise_uuid(client_message_id)
        thread_id = normalise_uuid(thread_id) if thread_id is not None else None
        clean = ""
        if chip is not None:
            if message is not None or resume is not None:
                return _fail(422, "invalid_request", "Send either a message, an answer to an open question or a chip, not more than one.")
            if not thread_id or not is_uuid(chip.get("message_id")) or not isinstance(chip.get("chip_id"), str) or not (1 <= len(chip["chip_id"]) <= 40):
                return _fail(422, "invalid_request", "The chip request is not valid.")
            chip = {"message_id": normalise_uuid(chip["message_id"]), "chip_id": chip["chip_id"]}
        elif resume is not None:
            if message is not None:
                return _fail(422, "invalid_request", "Send either a message or an answer to an open question, not both.")
            if not is_uuid(resume.get("pending_id")):
                return _fail(422, "invalid_request", "The question id is not valid.")
            resume = {**resume, "pending_id": normalise_uuid(resume["pending_id"])}
            has_opt, has_text = resume.get("option_id") is not None, resume.get("text") is not None
            if has_opt == has_text:
                return _fail(422, "invalid_request", "Answer an open question with exactly one of option_id or text.")
            if has_text and not (1 <= len(str(resume["text"])) <= config.MAX_MESSAGE_CHARS):
                return _fail(422, "invalid_request", "Please send an answer between 1 and 2,000 characters.")
            if not thread_id:
                return _fail(422, "invalid_request", "An answer to an open question needs the thread id.")
        else:
            clean = _CONTROL_RE.sub("", message or "").strip()
            if not clean or len(clean) > config.MAX_MESSAGE_CHARS:
                return _fail(422, "invalid_request", "Please send a message between 1 and 2,000 characters.")

        # Cheap per-user cap on stream attempts, ahead of the notice and replay lookups (two database reads) so they
        # cannot be hammered. A legitimate double tap is two attempts, far under the cap; replay itself stays free.
        blocked = await self._hit("user_minute", f"chat:pre:{hash_key(user_id)}", 60, chat_config.STREAM_ATTEMPTS_PER_MINUTE)
        if blocked:
            return blocked

        # Notice (rule 3).
        accepted = await self.data.notice_accepted(user_id)
        current = chat_config.notice_version()
        if accepted != current:
            return _fail(403, "notice_required", "Please read and accept the Ask AI notice first.", current_notice_version=current)

        # Replay of an already-answered client message id: free, runs nothing.
        replay = await self.data.find_replay(user_id, client_message_id)
        if replay is None:
            replay, still_running = await self._await_in_flight(user_id, client_message_id)
            if still_running:
                return _fail(409, "thread_busy", "This conversation already has an answer in progress. Please wait a moment.")
        if replay is not None:
            return Admission(True, 200, replay=replay, thread_id=replay.get("thread_id", thread_id or ""))

        # A chip is loaded from the CALLER'S OWN stored assistant message: the client sent only ids, so it cannot forge an intent or inject text.
        # A chip that is not the caller's, not on that message or not in that thread is "not found", never "forbidden" (spec/api.md).
        chip_found: Optional[Dict[str, Any]] = None
        if chip is not None:
            finder = getattr(self.data, "find_chip", None)
            chip_found = await finder(user_id, thread_id, chip["message_id"], chip["chip_id"]) if finder else None
            if chip_found is None:
                return _fail(404, "thread_not_found", "That conversation was not found.")
            clean = chip_found["label"]

        # Rate limits (counted only for requests that will run).
        ip_hash = hash_key(ip or "unknown")
        uh = hash_key(user_id)
        for scope, key, ttl, base in (
            ("user_hour", f"chat:u:h:{uh}", chat_config.HOUR_SECONDS, chat_config.USER_PER_HOUR),
            ("user_day", f"chat:u:d:{uh}", chat_config.DAY_SECONDS, chat_config.USER_PER_DAY),
            ("ip", f"chat:ip:h:{ip_hash}", chat_config.HOUR_SECONDS, chat_config.IP_PER_HOUR),
        ):
            blocked = await self._hit(scope, key, ttl, base)
            if blocked:
                return blocked
        spent, reset = await self.limiter.peek(f"chat:budget:{uh}")
        if spent >= int(chat_config.daily_ai_budget_usd() * 1_000_000 * self.limiter.cap_factor()):
            return rate_limited("ai_budget", reset or chat_config.DAY_SECONDS)

        # Thread ownership: a thread that is not the caller's is "not found", never "forbidden".
        if thread_id:
            owner = await self.data.thread_owner(thread_id)
            if owner is None and self._peek is not None:
                owner = (await self._peek(thread_id)).get("owner")       # a first turn that paused is checkpoint-only
            if owner is None or owner != user_id:
                return _fail(404, "thread_not_found", "That conversation was not found.")
        if resume is not None:
            peeked = await self._peek(thread_id) if self._peek is not None else {}
            pending = peeked.get("pending")
            expired = bool(pending) and self._clock() > datetime.fromisoformat(pending["expires_at"])
            if not pending or expired or pending.get("pending_id") != resume.get("pending_id"):
                return _fail(410, "pending_expired", "That question has expired or was already answered. Please ask again.")

        # One run per thread at a time; also one run per client message id (a retry of an in-flight request).
        tid = thread_id or str(uuid.uuid4())
        keys: Dict[str, str] = {}
        for key in (f"chat:lock:thread:{tid}", f"chat:lock:cmid:{hash_key(user_id + client_message_id)}"):
            token = uuid.uuid4().hex
            if await self.limiter.lock(key, token, LOCK_TTL_SECONDS):
                keys[key] = token
            else:
                for k, t in keys.items():
                    await self.limiter.unlock(k, t)
                return _fail(409, "thread_busy", "This conversation already has an answer in progress. Please wait a moment.")
        return Admission(True, 200, clean_message=clean, thread_id=tid, lock_keys=keys, ip_hash=ip_hash, chip=chip_found)

    async def _await_in_flight(self, user_id: str, client_message_id: str) -> Tuple[Optional[Dict[str, Any]], bool]:
        """A retry that arrives while its first attempt is still being answered (the connection dropped mid-answer): wait
        for that answer and replay it. Returns (replay or None, still running after the wait)."""
        key = f"chat:lock:cmid:{hash_key(user_id + client_message_id)}"
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.in_flight_wait_seconds
        while True:
            token = uuid.uuid4().hex
            if await self.limiter.lock(key, token, LOCK_TTL_SECONDS):        # free: nothing (or no longer anything) in flight
                await self.limiter.unlock(key, token)
                # read once more: the first attempt may have saved and unlocked just after the caller's lookup
                return await self.data.find_replay(user_id, client_message_id), False
            if loop.time() >= deadline:
                return None, True
            await asyncio.sleep(IN_FLIGHT_POLL_SECONDS)
            replay = await self.data.find_replay(user_id, client_message_id)
            if replay is not None:
                return replay, False

    async def release(self, adm: Admission) -> None:
        for key, token in adm.lock_keys.items():
            try:
                await self.limiter.unlock(key, token)
            except Exception:   # noqa: BLE001  -- the lock also expires by itself
                pass
        adm.lock_keys = {}

    async def record_cost(self, user_id: str, tokens_in: int, tokens_out: int) -> None:
        """Add the turn's estimated cost to the user's daily counter (micro-USD, estimate only)."""
        usd = (tokens_in / 1000.0) * chat_config.cost_per_1k_in() + (tokens_out / 1000.0) * chat_config.cost_per_1k_out()
        micro = int(round(usd * 1_000_000))
        if micro > 0:
            await self.limiter.add(f"chat:budget:{hash_key(user_id)}", micro, chat_config.DAY_SECONDS)


def rate_limited(scope: str, retry_after: int) -> Admission:
    retry_after = max(1, int(retry_after))
    return Admission(False, 429, {"code": "rate_limited", "scope": scope, "retry_after_seconds": retry_after,
                                  "message": "You have reached the limit for now. Please try again later."},
                     headers={"Retry-After": str(retry_after)})
