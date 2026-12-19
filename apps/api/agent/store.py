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


def assistant_message_id(run_id: str, kind: str = "answer") -> str:
    """The id of the assistant message a run produces. Deterministic, so the `done` event's message_id (used by
    POST /chat/feedback) is exactly the id the persister stores, with no extra round trip."""
    return str(uuid.uuid5(_MESSAGE_NS, f"{run_id}:{'choices' if kind == 'choices' else 'answer'}"))


@dataclass
class ThreadContext:
    summary: str = ""
    profile: Dict[str, Any] = field(default_factory=dict)
    messages: List[Dict[str, str]] = field(default_factory=list)       # [{role, text}], oldest first
    entity_memory: Dict[str, Any] = field(default_factory=dict)        # {"stocks": [symbols], "at": iso}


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
        self.records: List[Dict[str, Any]] = []

    async def load(self, user_id: str, thread_id: str) -> ThreadContext:
        t = self._threads.get(f"{user_id}:{thread_id}")
        if t is None:
            return ThreadContext(profile=dict(self._profiles.get(user_id, {})))
        mem = dict(t.entity_memory)
        if mem.get("at"):
            idle = self._clock() - datetime.fromisoformat(mem["at"])
            if idle > timedelta(hours=config.ENTITY_MEMORY_IDLE_HOURS):
                mem = {}
        return ThreadContext(t.summary, dict(self._profiles.get(user_id, {})), list(t.messages), mem)

    async def persist(self, record: Dict[str, Any]) -> None:
        self.records.append(record)
        key = f"{record['user_id']}:{record['thread_id']}"
        t = self._threads.setdefault(key, ThreadContext())
        t.messages.append({"role": "user", "text": record["user_message"]})
        t.messages.append({"role": "assistant", "text": record["answer"]})
        if record.get("entity_memory"):
            t.entity_memory = record["entity_memory"]
