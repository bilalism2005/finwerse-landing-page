"""Glue between the HTTP endpoints and the agent: wiring, the detached turn pump, replay, SSE framing.

The pump runs each turn in its own task, so a client that disconnects does not stop it: the answer is still
persisted and the thread/message locks are released only after the persist (spec/architecture.md "Persisting
after the answer"; ask-ai-chatbot.md edge case "user goes quiet mid-stream"). The terminal `done` or `error`
event is held back until the persist has finished (tokens are NOT held), so the app's next message never meets a
thread that is still being written.
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List, Optional, Set

from . import chat_config, config, events
from .chat_gate import Admission, ChatGate
from .runner import Agent, TurnRequest
from .schema import ChatEvent

logger = logging.getLogger(__name__)

KEEPALIVE_SECONDS = 15.0
PERSISTED_ERROR_CODES = {"timeout", "internal", "provider_unavailable"}


def sse_frame(ev: ChatEvent) -> bytes:
    return f"event: {ev.event}\ndata: {json.dumps(ev.data, ensure_ascii=False, separators=(',', ':'))}\n\n".encode("utf-8")


KEEPALIVE_FRAME = b": keepalive\n\n"


@dataclass
class TurnHandle:
    thread_id: str
    run_id: str
    queue: "asyncio.Queue[Optional[ChatEvent]]"

    async def frames(self, keepalive_seconds: float = KEEPALIVE_SECONDS) -> AsyncIterator[bytes]:
        while True:
            try:
                item = await asyncio.wait_for(self.queue.get(), keepalive_seconds)
            except asyncio.TimeoutError:
                yield KEEPALIVE_FRAME
                continue
            if item is None:
                return
            yield sse_frame(item)


class ChatRuntime:
    def __init__(self, agent: Agent, gate: ChatGate, persister: Any, clock=lambda: datetime.now(timezone.utc), actions: Any = None):
        self.agent, self.gate, self.persister, self._clock = agent, gate, persister, clock
        self.actions = actions                      # ActionService: the only place a confirmed action is executed (POST /chat/confirm)
        self._tasks: Set[asyncio.Task] = set()

    # ------------------------------------------------------------------ replay (no agent, nothing written)
    def replay(self, stored: Dict[str, Any], blocks_v: int = 0) -> TurnHandle:
        q: asyncio.Queue = asyncio.Queue()
        seq = iter(range(1, 10_000))
        thread_id, run_id = stored["thread_id"], stored["run_id"]
        if stored.get("kind") == "confirm":
            card = stored.get("payload") or {}
            if stored.get("token") and card.get("action_id"):       # a fresh token was issued: the card again, with working buttons
                q.put_nowait(events.stamp(events.confirm(card["pending_id"], card["action_id"], stored["token"], card.get("summary") or stored.get("content") or "",
                                                         card.get("fields") or [], card.get("expires_at")), next(seq)))
                q.put_nowait(events.stamp(events.done(run_id, thread_id, stored["message_id"], "asked", None), next(seq)))
                q.put_nowait(None)
                return TurnHandle(thread_id, run_id, q)
            for piece in events.chunk_text(stored.get("content") or ""):      # the one-time token is not stored, so only the text is replayed
                q.put_nowait(events.stamp(events.token(piece), next(seq)))
            q.put_nowait(events.stamp(events.done(run_id, thread_id, stored["message_id"], "asked", None), next(seq)))
            q.put_nowait(None)
            return TurnHandle(thread_id, run_id, q)
        if stored.get("kind") == "choices" and stored.get("payload"):
            q.put_nowait(events.stamp(events.choices({**stored["payload"]}), next(seq)))
            outcome = "asked"
        elif isinstance(stored.get("payload"), dict) and stored["payload"].get("v") == 3:
            pl = stored["payload"]
            pr = pl.get("prose") or {}
            if blocks_v >= 1:           # a client that knows blocks: the stored parts, blocks and chips, in the live order
                summary = (pr.get("summary") or "") + (("\n\n" + pr["advice"]) if pr.get("advice") else "")
                for piece in events.chunk_text(summary):
                    q.put_nowait(events.stamp(events.token(piece, "summary"), next(seq)))
                if pl.get("blocks"):
                    q.put_nowait(events.stamp(events.blocks(pl["blocks"]), next(seq)))
                tail = "\n\n".join(x for x in (pr.get("meaning"), pr.get("limits")) if x)
                for piece in events.chunk_text(tail) if tail else []:
                    q.put_nowait(events.stamp(events.token(piece, "meaning"), next(seq)))
                if pl.get("chips"):
                    q.put_nowait(events.stamp(events.chips(pl["chips"]), next(seq)))
            else:                       # an older client: the complete plain version, then the chips as one plain line
                line = ("You can also ask: " + "; ".join(c["label"] for c in pl.get("chips") or []) + ".") if pl.get("chips") else ""
                for piece in events.chunk_text("\n\n".join(x for x in ((stored.get("content") or ""), line) if x)):
                    q.put_nowait(events.stamp(events.token(piece), next(seq)))
            outcome = "answered"
        else:
            for piece in events.chunk_text(stored.get("content") or ""):
                q.put_nowait(events.stamp(events.token(piece), next(seq)))
            outcome = "answered"
        q.put_nowait(events.stamp(events.done(run_id, thread_id, stored["message_id"], outcome, None), next(seq)))
        q.put_nowait(None)
        return TurnHandle(thread_id, run_id, q)

    def decision_stream(self, thread_id: str, run_id: str, text: str, outcome: str, message_id: str, chips: Optional[List[Dict[str, Any]]] = None) -> TurnHandle:
        """The answer to a tap on a confirmation card: the result sentence as tokens, then (for a client that declared blocks_v) the follow-up chips,
        then done. No agent runs."""
        q: asyncio.Queue = asyncio.Queue()
        seq = iter(range(1, 10_000))
        for piece in events.chunk_text(text):
            q.put_nowait(events.stamp(events.token(piece), next(seq)))
        if chips:
            q.put_nowait(events.stamp(events.chips(chips), next(seq)))
        q.put_nowait(events.stamp(events.done(run_id, thread_id, message_id, outcome, None), next(seq)))
        q.put_nowait(None)
        return TurnHandle(thread_id, run_id, q)

    # ------------------------------------------------------------------ a real turn
    async def start(self, adm: Admission, user_id: str, message: Optional[str], client_message_id: str, resume: Optional[Dict[str, Any]],
                    thread_supplied: bool, blocks_v: int = 0) -> TurnHandle:
        thread_id = adm.thread_id
        run_id = str(uuid.uuid4())
        if resume is not None or thread_supplied:
            try:
                peeked = await self.agent.peek(thread_id)
                pend = peeked.get("pending")
                if pend and peeked.get("run_id") and self._clock() <= datetime.fromisoformat(pend["expires_at"]):
                    run_id = peeked["run_id"]
            except Exception as e:   # noqa: BLE001
                logger.warning("peek failed (%s); using a new run id", type(e).__name__)
        req = TurnRequest(user_id=user_id, message=message, thread_id=thread_id, client_message_id=client_message_id, resume=resume, run_id=run_id,
                          blocks_v=blocks_v, chip_intent=(adm.chip or {}).get("intent"))
        q: asyncio.Queue = asyncio.Queue()
        task = asyncio.create_task(self._pump(req, adm, q))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return TurnHandle(thread_id, run_id, q)

    async def wait_idle(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
        await self.agent.wait_idle()

    async def _pump(self, req: TurnRequest, adm: Admission, q: asyncio.Queue) -> None:
        held: List[ChatEvent] = []
        seen: List[ChatEvent] = []
        try:
            try:
                async for ev in self.agent.run_turn(req):
                    seen.append(ev)
                    if ev.event in ("done", "error"):
                        held.append(ev)
                    else:
                        q.put_nowait(ev)
            except Exception as e:   # noqa: BLE001
                logger.error("turn pump failed: %s", type(e).__name__)
            await self._after(req, seen)
        except Exception as e:   # noqa: BLE001  -- bookkeeping must never break the stream
            logger.error("post-turn bookkeeping failed: %s", type(e).__name__)
        finally:
            try:
                await self.gate.release(adm)
            finally:
                if not held:
                    seq = (seen[-1].data["seq"] + 1) if seen else 1
                    held.append(events.stamp(events.error("internal", "Something went wrong. Please try again.", True), seq))
                for ev in held:
                    q.put_nowait(ev)
                q.put_nowait(None)

    async def _after(self, req: TurnRequest, seen: List[ChatEvent]) -> None:
        """Persist what the graph did not (paused and failed turns) and book the estimated AI cost."""
        terminal = seen[-1] if seen and seen[-1].event in ("done", "error") else None
        values: Dict[str, Any] = {}
        try:
            values = (await self.agent.peek(req.thread_id)).get("values") or {}
        except Exception as e:   # noqa: BLE001
            logger.warning("state read failed (%s)", type(e).__name__)
        run_id = (terminal.data.get("run_id") if terminal and terminal.event == "done" else None) or req.run_id
        if terminal is not None and terminal.event == "done" and terminal.data.get("outcome") == "asked" and any(e.event == "confirm" for e in seen):
            cf = next(e for e in reversed(seen) if e.event == "confirm")
            payload = {k: v for k, v in cf.data.items() if k not in ("seq", "confirmation_token")}      # the token is never stored
            await self._safe_persist({**self._base_record(req, values, run_id), "kind": "confirm", "outcome": "asked",
                                      "answer": payload.get("summary") or "Please confirm.", "payload": payload, "interrupt": None})
        elif terminal is not None and terminal.event == "done" and terminal.data.get("outcome") == "asked":
            ch = next((e for e in reversed(seen) if e.event == "choices"), None)
            if ch is not None:
                payload = {k: v for k, v in ch.data.items() if k != "seq"}
                await self._safe_persist({**self._base_record(req, values, run_id), "kind": "choices", "outcome": "asked",
                                          "answer": payload.get("prompt") or "Please choose.", "payload": payload,
                                          "interrupt": values.get("pending")})
        elif terminal is not None and terminal.event == "error" and terminal.data.get("code") in PERSISTED_ERROR_CODES \
                and run_id not in getattr(self.persister, "persisted_runs", set()):
            await self._safe_persist({**self._base_record(req, values, run_id), "kind": "error", "outcome": "error",
                                      "error_codes": [terminal.data["code"]]})
        budget = values.get("budget") or {}
        try:
            await self.gate.record_cost(req.user_id or "", int(budget.get("tokens_in") or 0), int(budget.get("tokens_out") or 0))
        except Exception as e:   # noqa: BLE001
            logger.warning("cost booking failed (%s)", type(e).__name__)

    @staticmethod
    def _base_record(req: TurnRequest, st: Dict[str, Any], run_id: str) -> Dict[str, Any]:
        ents = st.get("entities") or {}
        return {"user_id": req.user_id, "thread_id": req.thread_id, "run_id": run_id,
                "client_message_id": st.get("client_message_id") or req.client_message_id, "reply": st.get("reply"),
                "user_message": st.get("message") or req.message or "", "intents": st.get("intents") or [],
                "stock_symbols": [s["symbol"] for s in ents.get("stocks", [])], "slots_missing": (st.get("slots") or {}).get("missing", []),
                "budget": st.get("budget") or {}, "latency_by_node": {t["node"]: t["ms"] for t in st.get("trace", [])},
                "pause_resolution": st.get("pause_resolution"), "horizon": st.get("horizon")}

    async def _safe_persist(self, record: Dict[str, Any]) -> None:
        try:
            await self.persister.persist(record)
        except Exception as e:   # noqa: BLE001  -- the log never blocks or changes an answer already sent
            logger.error("persist failed: %s", type(e).__name__)


# ====================================================================================== production wiring
class DataAdapter:
    """Presents ChatService's sync reads to the gate's async ChatData interface."""

    def __init__(self, service: Any):
        self._s = service

    async def notice_accepted(self, user_id: str):
        return await asyncio.to_thread(self._s.notice_accepted, user_id)

    async def find_replay(self, user_id: str, client_message_id: str):
        return await asyncio.to_thread(self._s.find_replay, user_id, client_message_id)

    async def thread_owner(self, thread_id: str):
        return await asyncio.to_thread(self._s.thread_owner, thread_id)

    async def find_chip(self, user_id: str, thread_id: str, message_id: str, chip_id: str):
        return await asyncio.to_thread(self._s.find_chip, user_id, thread_id, message_id, chip_id)


_runtime: Optional[ChatRuntime] = None


def missing_configuration() -> List[str]:
    """Names (never values) of what the stream endpoint still needs."""
    missing = []
    if not chat_config.checkpoint_dsn():
        missing.append("CHECKPOINT_DATABASE_URL")
    return missing


def get_runtime() -> ChatRuntime:
    """Built on first use, never at import: needs no network and no Anthropic package (its client is created
    lazily inside the model call). The Postgres checkpointer connects on the first turn that needs it."""
    global _runtime
    if _runtime is None:
        from services.chat_service import ChatService
        from .cards import CardLibrary
        from .checkpoint import LazyPostgresCheckpointer, make_lazy_saver
        from .graph import AgentDeps, ResolverProvider
        from .limiter import build_limiter
        from .live import TwitterApiClient
        from .live_news import IndianApiNewsClient, SqlChatLaneStore
        from .live_quote import AngelQuoteClient
        from .live_support import CircuitBreaker, build_value_cache
        from .llm import default_models
        from .action_service import ActionService
        from .pg_store import PostgresContextStore, PostgresPersister, PostgresWriteBackQueue
        from .repo import SqlRepository
        from .summary import Summarizer

        repo = SqlRepository()
        actions = ActionService()
        persister = PostgresPersister()
        limiter = build_limiter()                       # one limiter: the gate's counters and the live lanes' buckets share Key Value
        cache = build_value_cache(limiter)              # quote and news caches, breaker state: Key Value, else in this process
        models = default_models()
        store = PostgresContextStore()
        deps = AgentDeps(repo=repo, models=models, cards=CardLibrary.load(), resolver=ResolverProvider(repo=repo),
                         store=store, persister=persister, queue=PostgresWriteBackQueue(), twitter=TwitterApiClient(),
                         live_quote=AngelQuoteClient(repo.angel_token, cache, limiter, CircuitBreaker("angel_one", cache), batch_running=repo.batch_running_today),
                         live_news=IndianApiNewsClient(SqlChatLaneStore(), cache, limiter, CircuitBreaker("indianapi", cache)),
                         summarizer=Summarizer(models.summary, store), actions=actions,
                         lead_writer=config.CHAT_LEAD_WRITER)
        agent = Agent(deps, make_lazy_saver(LazyPostgresCheckpointer()))
        gate = ChatGate(DataAdapter(ChatService()), limiter, peek=agent.peek)
        _runtime = ChatRuntime(agent, gate, persister, actions=actions)
    return _runtime
