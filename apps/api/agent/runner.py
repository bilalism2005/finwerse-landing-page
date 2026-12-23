"""Runs one turn of the agent and yields the stream events (node 14 `stream_out`'s consumer).

`Agent.run_turn` is an async generator of ChatEvent objects: tool_status, token, choices, confirm,
done, error (spec/api.md). The graph runs in its own task and feeds a queue, so a client that
disconnects mid-stream does not cancel the run: it finishes and persists (spec/architecture.md
"Persisting after the answer").
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from itertools import count
from typing import Any, AsyncIterator, Dict, Optional, Set

from langgraph.types import Command

from . import events
from .graph import AgentDeps, build_graph
from .schema import ChatEvent
from .store import assistant_message_id

logger = logging.getLogger(__name__)

# LangGraph counts supersteps; 6 agent steps of ~5 nodes plus the fixed nodes need more than the default 25.
RECURSION_LIMIT = 120


@dataclass
class TurnRequest:
    user_id: Optional[str]                       # from the verified login only
    message: Optional[str] = None
    thread_id: Optional[str] = None
    client_message_id: Optional[str] = None
    resume: Optional[Dict[str, Any]] = None      # {pending_id, option_id | text}
    run_id: Optional[str] = None                 # set by the endpoint for a NEW turn so the X-Run-Id header matches
    blocks_v: int = 0                            # 1 = the client renders blocks and chips (spec/api.md, Answer experience v3)
    chip_intent: Optional[Dict[str, Any]] = None # a tapped chip's stored intent, loaded by the server from the caller's own message


class Agent:
    def __init__(self, deps: AgentDeps, checkpointer: Any = None):
        self.deps = deps
        self.graph = build_graph(deps, checkpointer)
        self._tasks: Set[asyncio.Task] = set()

    async def run_turn(self, req: TurnRequest) -> AsyncIterator[ChatEvent]:
        queue: asyncio.Queue = asyncio.Queue()
        task = asyncio.create_task(self._drive(req, queue))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        while True:
            item = await queue.get()
            if item is None:
                return
            yield item

    async def peek(self, thread_id: str) -> Dict[str, Any]:
        """Read-only view of a thread's checkpoint: {owner, run_id, pending, values}. `pending` is set only
        while the graph is paused on a question. Used by the endpoint before the stream starts (404 / 410)."""
        snap = await self.graph.aget_state({"configurable": {"thread_id": thread_id}})
        values = (snap.values if snap else None) or {}
        paused = bool(snap and snap.next and any(t.interrupts for t in snap.tasks))
        return {"owner": values.get("user_id") or None, "run_id": values.get("run_id") if paused else None,
                "pending": values.get("pending") if paused else None, "values": values}

    async def wait_idle(self) -> None:
        """Wait for background runs (persist) to finish; used by tests and by graceful shutdown."""
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
        background = list(getattr(self.deps, "background", ()))       # the rolling summary runs after the answer
        if background:
            await asyncio.gather(*background, return_exceptions=True)

    # ------------------------------------------------------------------ internals
    async def _drive(self, req: TurnRequest, queue: asyncio.Queue) -> None:
        seq = count(1)

        def put(raw: Dict[str, Any]) -> None:
            queue.put_nowait(events.stamp(raw, next(seq)))

        try:
            await self._run(req, put)
        except Exception as e:   # noqa: BLE001  -- no stack trace or internals reach the user
            logger.error("agent run failed: %s", type(e).__name__)
            put(events.error("internal", "Something went wrong. Please try again.", True))
        finally:
            queue.put_nowait(None)

    async def _run(self, req: TurnRequest, put) -> None:
        thread_id = req.thread_id or str(uuid.uuid4())
        cfg = {"configurable": {"thread_id": thread_id}, "recursion_limit": RECURSION_LIMIT}
        snap = await self.graph.aget_state(cfg)
        # A thread belongs to the user who started it. Anyone else gets "not found" (never "forbidden", so
        # existence is not revealed) before the graph runs or resumes (spec/api.md: another user's thread is 404).
        owner = (snap.values or {}).get("user_id") if snap else None
        if owner and owner != (req.user_id or ""):
            logger.warning("thread %s requested by a user who does not own it", thread_id)
            put(events.error("thread_not_found", "That conversation was not found.", False))
            return
        paused = bool(snap and snap.next and any(t.interrupts for t in snap.tasks))
        pending = (snap.values or {}).get("pending") if paused else None
        now = self.deps.clock()
        run_id = req.run_id or str(uuid.uuid4())
        graph_input: Any

        if pending is not None:
            expired = now > datetime.fromisoformat(pending["expires_at"])
            if req.resume is not None and pending.get("kind") == "confirm":
                put(events.error("invalid_request", "Confirm or cancel this change with the buttons on the card.", False))
                return
            if req.resume is not None:
                if expired or req.resume.get("pending_id") != pending["pending_id"]:
                    put(events.error("pending_expired", "That question has expired. Please ask again.", False))
                    return
                graph_input = Command(resume={**req.resume, "typed": False}, update={"reply": self._reply(req, pending)})
                run_id = snap.values.get("run_id") or run_id
            elif req.message is not None and not expired:
                graph_input = Command(resume={"text": req.message, "typed": True}, update={"reply": self._reply(req, pending)})
                run_id = snap.values.get("run_id") or run_id
            else:
                if expired and pending.get("kind") == "confirm" and getattr(self.deps, "actions", None) is not None and pending.get("action_id"):
                    try:        # the card ran out: record the expiry (audit) before the new message starts a fresh turn
                        await asyncio.to_thread(self.deps.actions.cancel_open, req.user_id or "", pending["action_id"], "expired")
                    except Exception as e:   # noqa: BLE001
                        logger.warning("could not record the expiry of an action (%s)", type(e).__name__)
                graph_input = self._new_input(req, thread_id, run_id)
        else:
            if req.resume is not None:
                put(events.error("pending_expired", "That question has expired or was already answered. Please ask again.", False))
                return
            graph_input = self._new_input(req, thread_id, run_id)

        state = {"paused_now": False, "done_sent": False}
        try:
            await asyncio.wait_for(self._stream(graph_input, cfg, put, thread_id, run_id, state), self.deps.turn_hard_cap_seconds)
        except asyncio.TimeoutError:
            # The loop_check deadline only stops FURTHER steps; this cap bounds a single slow model or tool call too.
            logger.error("agent turn exceeded the hard cap of %.0f s", self.deps.turn_hard_cap_seconds)
            if not state["done_sent"]:
                put(events.error("timeout", "That took too long and was stopped. Please try again.", True))
            return
        paused_now, done_sent = state["paused_now"], state["done_sent"]
        st = (await self.graph.aget_state(cfg)).values
        if done_sent:
            return
        if paused_now:
            put(self._done(st, thread_id, run_id, outcome="asked"))
        elif st.get("refusal"):
            code = st["refusal"]["code"]
            put(events.error(code, st["refusal"]["message"], False))
        elif st.get("terminal_error"):
            e = st["terminal_error"]
            put(events.error(e["code"], e["message"], e["retryable"]))
        else:
            put(events.error("internal", "Something went wrong. Please try again.", True))

    async def _stream(self, graph_input: Any, cfg: Dict[str, Any], put, thread_id: str, run_id: str, state: Dict[str, Any]) -> None:
        async for mode, payload in self.graph.astream(graph_input, cfg, stream_mode=["custom", "updates"]):
            if mode == "custom":
                put(payload)
            elif "__interrupt__" in payload:
                pend = payload["__interrupt__"][0].value["pending"]
                if pend.get("kind") != "confirm":          # the confirm event (with its one-time token) was sent by the proposing node
                    put(events.choices(pend))
                state["paused_now"] = True
            elif "stream_out" in payload and not state["done_sent"]:
                state["done_sent"] = True
                st = (await self.graph.aget_state(cfg)).values
                # The date and outcome come from stream_out's OWN update, not from the saved state: the Postgres checkpointer saves
                # in the background, so reading the state here could return a checkpoint from before this turn's answer (owner
                # screenshot 2026-12-23: a same-day answer still read "Data as of 31 Oct" on staging, never in the in-memory tests).
                out = payload.get("stream_out") or {}
                put(self._done(st, thread_id, run_id, outcome=out.get("outcome"), as_of=((out.get("answer_payload") or {}).get("data_as_of"))))

    @staticmethod
    def _reply(req: TurnRequest, pending: Dict[str, Any]) -> Dict[str, str]:
        """What the user just answered an open question with: their words, or the label of the button they tapped."""
        value = req.resume or {}
        label = next((o.get("label") for o in pending.get("options", []) if o.get("id") == value.get("option_id")), None)
        return {"client_message_id": req.client_message_id or "",
                "text": req.message or value.get("text") or label or value.get("option_id") or ""}

    @staticmethod
    def _new_input(req: TurnRequest, thread_id: str, run_id: str) -> Dict[str, Any]:
        return {"user_id": req.user_id or "", "thread_id": thread_id, "run_id": run_id,
                "client_message_id": req.client_message_id or "", "message": req.message or "", "reply": None,
                "blocks_v": int(req.blocks_v or 0), "chip_intent": req.chip_intent}

    @staticmethod
    def _done(st: Dict[str, Any], thread_id: str, run_id: str, outcome: Optional[str] = None, as_of: Optional[str] = None) -> Dict[str, Any]:
        # The streamed footer date is the answer's own "Data as of" (answer.answer_as_of: the date of its main data), the same date the
        # stored message carries, handed over by the caller from stream_out's update. A turn with no composed answer (a fixed message,
        # a question card) has no footer date: the old fallback, the OLDEST fact in the state, could include facts of earlier turns and
        # made a same-day answer read "Data as of 31 Oct".
        dates = [as_of] if as_of else []
        outcome = outcome or st.get("outcome") or "answered"
        pending_id = (st.get("pending") or {}).get("pending_id") if outcome == "asked" else None
        return events.done(run_id, thread_id, assistant_message_id(run_id, "choices" if outcome == "asked" else "answer", pending_id), outcome,
                           dates[0] if dates else None)
