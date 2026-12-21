"""Conversation context and persistence interfaces (nodes 2 `load_context` and 15 `persist`).

Stage 1: an in-memory store stands in for chat_threads / chat_messages / user_profiles, and the
default persister is a no-op. Stage 2 replaces both with Postgres implementations behind the same
interfaces. Numbers are never stored in entity memory or the summary (agent.md section 11).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Protocol

from . import config


_MESSAGE_NS = uuid.UUID("5f1c9f0e-6a63-4d0e-9a52-0c4f7a1b2d33")


def assistant_message_id(run_id: str, kind: str = "answer", pending_id: Optional[str] = None) -> str:
    """The id of the assistant message a run produces. Deterministic, so the `done` event's message_id (used by
    POST /chat/feedback) is exactly the id the persister stores, with no extra round trip."""
    name = "answer"
    if kind in ("choices", "confirm"):      # one run can ask several questions: each card is its own message
        name = f"choices:{pending_id}" if pending_id else "choices"
    return str(uuid.uuid5(_MESSAGE_NS, f"{run_id}:{name}"))


def context_text(content: Any, payload: Any) -> str:
    """What the router, the writer window and the rolling summary read of an earlier assistant message: for a v3 answer only its summary prose,
    never the block texts (they hold numbers and, for news, third-party headlines). Older messages are read as stored."""
    if isinstance(payload, dict) and payload.get("v") == 3 and isinstance(payload.get("prose"), dict):
        return str(payload["prose"].get("summary") or "")
    return content or ""


@dataclass
class ThreadContext:
    summary: str = ""
    profile: Dict[str, Any] = field(default_factory=dict)
    messages: List[Dict[str, str]] = field(default_factory=list)       # [{role, text}], oldest first
    entity_memory: Dict[str, Any] = field(default_factory=dict)        # {"stocks": [symbols], "at": iso}
    summary_through: Optional[str] = None                              # id of the last message the summary covers


class ContextStore(Protocol):
    async def load(self, user_id: str, thread_id: str) -> ThreadContext: ...


class Persister(Protocol):
    async def persist(self, record: Dict[str, Any]) -> None: ...


class NoopPersister:
    """Stage 1 default: nothing is written. `last` keeps the most recent record for inspection."""

    def __init__(self) -> None:
        self.last: Optional[Dict[str, Any]] = None
        self.count = 0

    async def persist(self, record: Dict[str, Any]) -> None:
        self.last = record
        self.count += 1


class InMemoryContextStore:
    """Fake store used by tests and local runs; implements both interfaces."""

    def __init__(self, clock: Callable[[], datetime], profiles: Optional[Dict[str, Dict[str, Any]]] = None):
        self._clock = clock
        self._threads: Dict[str, ThreadContext] = {}
        self._profiles = profiles or {}
        self.profile_sources: Dict[str, Dict[str, str]] = {}               # user -> {field: "stated_in_chat"}
        self.records: List[Dict[str, Any]] = []
        self._seq = 0

    async def load(self, user_id: str, thread_id: str) -> ThreadContext:
        t = self._threads.get(f"{user_id}:{thread_id}")
        if t is None:
            return ThreadContext(profile=dict(self._profiles.get(user_id, {})))
        mem = dict(t.entity_memory)
        if mem.get("at"):
            idle = self._clock() - datetime.fromisoformat(mem["at"])
            if idle > timedelta(hours=config.ENTITY_MEMORY_IDLE_HOURS):
                mem = {}
        return ThreadContext(t.summary, dict(self._profiles.get(user_id, {})), [dict(m) for m in t.messages], mem, t.summary_through)

    async def persist(self, record: Dict[str, Any]) -> None:
        self.records.append(record)
        key = f"{record['user_id']}:{record['thread_id']}"
        t = self._threads.setdefault(key, ThreadContext())
        self._seq += 2
        t.messages.append({"id": f"m{self._seq - 1}", "role": "user", "text": record["user_message"]})
        t.messages.append({"id": f"m{self._seq}", "role": "assistant", "text": context_text(record["answer"], record.get("payload"))})
        if record.get("entity_memory"):
            t.entity_memory = record["entity_memory"]

    # ---- rolling summary (agent/summary.py SummaryStore)
    async def summary_state(self, user_id: str, thread_id: str):
        from .summary import SummaryState
        t = self._threads.get(f"{user_id}:{thread_id}")
        if t is None:
            return None
        older = t.messages[:-config.WRITER_WINDOW_MESSAGES]
        if t.summary_through:
            ids = [m["id"] for m in older]
            older = older[ids.index(t.summary_through) + 1:] if t.summary_through in ids else older
        return SummaryState(t.summary, sum(1 for m in t.messages if m["role"] == "user"),
                            [{"id": m["id"], "role": m["role"], "text": m["text"]} for m in older])

    async def save_summary(self, user_id: str, thread_id: str, summary: str, through_message_id: str) -> None:
        t = self._threads.get(f"{user_id}:{thread_id}")
        if t is not None:
            t.summary, t.summary_through = summary, through_message_id

    # ---- profile writes from the conversation (agent/profile.py)
    async def apply_profile(self, user_id: str, updates: Dict[str, Any]) -> None:
        self._profiles[user_id] = {**self._profiles.get(user_id, {}), **updates}
        self.profile_sources.setdefault(user_id, {}).update({k: "stated_in_chat" for k in updates})
