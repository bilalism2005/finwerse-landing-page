"""The Ask AI agent graph (spec/agent.md sections 2-7): state, the 15 nodes and the conditional edges.

Topology is the contract; each node is a plain async function over the state dict, so the shape
does not depend on LangGraph beyond StateGraph, interrupt() and the stream writer. State values are
plain dicts and lists only (a later Postgres checkpointer must be able to serialise them).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from . import actions as actions_mod, answer as answer_mod, blocks as blocks_mod, calc, config, events, prompts, router as router_mod, templates, trades as trades_mod
from .cards import CardLibrary
from .facts import build_facts, merge_facts
from .fallbacks import FallbackEnv, needs_fallback, run_fallbacks
from .gate import Gate, StubGate
from .live import CURRENT_USER, NoopWriteBackQueue, NullLiveNews, NullLiveQuote, NullTwitter
from .llm import LLMRequest, ModelError, Models
from .plan import FAST_INTENTS, STOCK_INTENTS, UNAVAILABLE_ONLY, build_steps
from . import profile as profile_mod
from . import lead as lead_mod
from .repo import Repository
from .resolver import EntityResolver, Mention, build_index, index_from_rows, normalize
from .schema import Fact, facts_from_dicts, gap
from .store import ContextStore, InMemoryContextStore, NoopPersister, Persister
from .tools import TOOL_LABELS, ToolEnv, run_step
from .verifier import VerifierContext, issue_codes, long_sentences, prose_issues, repair_prose, split_semicolons, verify
from .text_rules import find_banned_wording

logger = logging.getLogger(__name__)

STEP_TIMEOUT_SECONDS = 8.0
ORDINALS = {"1": 0, "one": 0, "first": 0, "2": 1, "two": 1, "second": 1, "3": 2, "three": 2, "third": 2, "4": 3, "four": 3, "fourth": 3, "5": 4, "five": 4, "fifth": 4}


class AgentState(TypedDict, total=False):
    # identity (user_id only ever comes from the verified login)
    thread_id: str
    user_id: str
    turn_id: str
    run_id: str
    client_message_id: str
    message: str
    # a reply to an open question: {"client_message_id", "text"}; saved as its own user message so a retry finds the answer
    reply: Optional[Dict[str, str]]
    started_at: str
    # context
    context: Dict[str, Any]
    holdings: List[Dict[str, Any]]
    # understanding
    router: Dict[str, Any]
    mentions: List[Dict[str, Any]]
    route_kind: str
    fixed: Optional[Dict[str, Any]]
    intents: List[str]
    entities: Dict[str, Any]
    horizon: Optional[Dict[str, Any]]
    slots: Dict[str, Any]
    flags: Dict[str, Any]
    # action branch (Stage 3a): the draft lives in state, the confirmation token never does (only its hash is stored, in chat_actions)
    action_draft: Optional[Dict[str, Any]]
    action_answer: Optional[Dict[str, Any]]
    action_text: str
    action_outcome: str
    # D8/D9 (rules 21e, 21f): the trade question. `trade_ctx` is what was understood; `trade_choice` the button just picked; `action_prefill` what the
    # action planner starts from; `lead_text` a confirmed-save sentence that opens the review which follows it
    trade_ctx: Optional[Dict[str, Any]]
    trade_choice: Optional[str]
    action_prefill: Optional[Dict[str, Any]]
    lead_text: str
    # pause
    pending: Optional[Dict[str, Any]]
    resolved_answer: Optional[Dict[str, Any]]
    pause_resolution: Optional[str]
    prior_ask: bool            # a 'which stock?' question was already asked for this question (ask at most once, rule 17a)
    # planning and tools
    plan: Dict[str, Any]
    step: int
    followup: Optional[Dict[str, Any]]
    more_data: bool
    tool_results: List[Dict[str, Any]]
    step_results: List[Dict[str, Any]]
    facts: List[Dict[str, Any]]
    gaps: List[Dict[str, Any]]
    fallbacks_used: List[Dict[str, Any]]
    cards: List[Dict[str, Any]]
    missing_cards: List[Dict[str, Any]]
    # answer
    draft: str
    verifier: Dict[str, Any]
    regenerations: int
    compose_attempt: int
    compose_failed: bool
    safe_template_used: bool
    models_used: List[Dict[str, Any]]
    # answer experience v3 (spec/agent.md 15): the client's capability, a tapped chip's stored intent, the workflow, the blocks and the assembled answer
    blocks_v: int
    chip_intent: Optional[Dict[str, Any]]
    depth: str
    workflow: str
    blocks: List[Dict[str, Any]]
    block_traces: Dict[str, Any]
    blocks_dropped: List[str]
    answer: Optional[Dict[str, Any]]
    answer_payload: Optional[Dict[str, Any]]
    writer_raw: str
    shorter_note: bool
    lead_verified: bool          # the answer came from agent/lead.py (numbers filled in code): verify skips the summary checks
    lead_points: List[str]       # the "What this means" bullets of that answer
    # output
    refusal: Optional[Dict[str, Any]]
    terminal_error: Optional[Dict[str, Any]]
    outcome: str
    final_text: str
    budget: Dict[str, Any]
    trace: List[Dict[str, Any]]


class ResolverProvider:
    """Builds the entity resolver from symbol_mapping once and refreshes it hourly. Tests pass a prebuilt one.

    A failed refresh keeps serving the last good resolver (and retries after RETRY_SECONDS, not on every
    turn). A failed first load serves an empty resolver, so the turn degrades to "which stock?" instead
    of crashing, and the load is retried after RETRY_SECONDS."""

    RETRY_SECONDS = 60.0

    def __init__(self, repo: Optional[Repository] = None, clock: Optional[Callable[[], datetime]] = None, ttl_seconds: float = 3600.0,
                 prebuilt: Optional[EntityResolver] = None):
        self._repo, self._clock, self._ttl = repo, clock, ttl_seconds
        self._resolver = prebuilt
        self._loaded_at: Optional[float] = time.monotonic() if prebuilt else None
        self._retry_at: float = 0.0
        self._lock = asyncio.Lock()

    async def get(self) -> EntityResolver:
        async with self._lock:
            now = time.monotonic()
            fresh = self._loaded_at is not None and (self._repo is None or now - self._loaded_at < self._ttl)
            if self._resolver is not None and fresh:
                return self._resolver
            if now < self._retry_at:                       # a recent load failed: do not hit the database every turn
                return self._resolver if self._resolver is not None else EntityResolver(index_from_rows([], {}))
            try:
                rows = await asyncio.to_thread(self._repo.symbol_rows)
                try:
                    from services.stock_aliases import load_curated_file
                    priorities = load_curated_file()[1]
                except Exception:   # noqa: BLE001  -- priorities are optional
                    priorities = {}
                self._resolver = EntityResolver(index_from_rows(rows, priorities))
                self._loaded_at = time.monotonic()
                self._retry_at = 0.0
            except Exception as e:   # noqa: BLE001  -- the symbol table being unreachable must not crash a turn
                self._retry_at = time.monotonic() + self.RETRY_SECONDS
                logger.warning("resolver load failed (%s); %s", type(e).__name__,
                               "serving the previous one" if self._resolver is not None else "serving an empty one until it loads")
                if self._resolver is None:
                    return EntityResolver(index_from_rows([], {}))
            return self._resolver


@dataclass
class AgentDeps:
    repo: Repository
    models: Models
    cards: CardLibrary
    resolver: ResolverProvider
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)
    gate: Gate = field(default_factory=StubGate)
    store: Optional[ContextStore] = None
    persister: Optional[Persister] = None
    twitter: Any = field(default_factory=NullTwitter)
    live_quote: Any = field(default_factory=NullLiveQuote)
    live_news: Any = field(default_factory=NullLiveNews)
    queue: Any = field(default_factory=NoopWriteBackQueue)
    max_steps: int = config.AGENT_MAX_STEPS
    turn_deadline_seconds: float = config.TURN_DEADLINE_SECONDS
    turn_hard_cap_seconds: float = config.TURN_HARD_CAP_SECONDS   # whole-turn cap enforced by the runner
    loop_policy: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None   # test/extension hook
    ai_planner: Optional[Callable[..., Any]] = None                                      # open questions: later stage
    summarizer: Any = None            # agent.summary.Summarizer: the rolling summary after persist (None = off)
    actions: Any = None               # agent.action_service.ActionService (None = actions off: the old 'not available yet' reply)
    profile_store: Any = None         # writes user_profiles from what the user states in the chat (None = the context store, if it can)
    # Owner 2026-12-23: stock answers open with one code-built line, no writer model. True puts the writer back for stock answers; only the
    # writer-safety tests use it (the same writer, verifier and safe-template code also serves compare and portfolio answers).
    stock_writer: bool = False
    # Owner 2026-12-24: a stock answer is a short answer, the cards, then short points (agent/lead.py). True = the writer model chooses the
    # words (numbers only through slots filled in code); False, busy or a failed check = the same shape built in code from the facts.
    lead_writer: bool = False

    def __post_init__(self) -> None:
        self.background: set = set()
        if self.store is None:
            self.store = InMemoryContextStore(self.clock)
        if self.persister is None:
            self.persister = self.store if hasattr(self.store, "persist") else NoopPersister()
        self.tool_env = ToolEnv(self.repo, self.clock, self.twitter, self.live_quote)
        self.fallback_env = FallbackEnv(self.tool_env, self.live_quote, self.live_news, self.queue)
        if self.profile_store is None and hasattr(self.store, "apply_profile"):
            self.profile_store = self.store

    def spawn(self, coro: Any) -> None:
        """Run a coroutine off the critical path (the rolling summary). Tracked so tests and shutdown can wait for it;
        a failure is logged and never reaches the turn."""
        async def guarded() -> None:
            try:
                await coro
            except Exception as e:   # noqa: BLE001
                logger.warning("background task failed: %s", type(e).__name__)
        task = asyncio.get_running_loop().create_task(guarded())
        self.background.add(task)
        task.add_done_callback(self.background.discard)


# ------------------------------------------------------------------------------------ helpers
def _now(deps: AgentDeps) -> datetime:
    return deps.clock()


def _emit(raw: Dict[str, Any]) -> None:
    try:
        get_stream_writer()(raw)
    except RuntimeError:   # not running under a streaming call
        pass


def _fresh_turn() -> Dict[str, Any]:
    """Per-turn fields reset at the start of every turn: numbers are never carried over (rule 11)."""
    return {
        "intents": [], "entities": {"stocks": [], "holdings": [], "trades": []}, "horizon": None, "slots": {},
        "flags": {}, "plan": {"steps": [], "step_count": 0}, "step": 0, "followup": None, "more_data": False,
        "tool_results": [], "step_results": [], "facts": [], "gaps": [], "fallbacks_used": [], "cards": [],
        "missing_cards": [], "draft": "", "verifier": {}, "regenerations": 0, "compose_attempt": 0,
        "compose_failed": False, "safe_template_used": False, "models_used": [], "pending": None,
        "resolved_answer": None, "pause_resolution": None, "fixed": None, "route_kind": "", "mentions": [],
        "terminal_error": None, "outcome": "", "final_text": "", "trace": [],
        "action_draft": None, "action_answer": None, "action_text": "", "action_outcome": "",
        "trade_ctx": None, "trade_choice": None, "action_prefill": None, "lead_text": "",
        "depth": "default", "workflow": "", "blocks": [], "block_traces": {}, "blocks_dropped": [], "answer": None, "answer_payload": None, "writer_raw": "", "shorter_note": False,
        "lead_verified": False, "lead_points": [],
    }


def make_pending(deps: AgentDeps, kind: str, prompt: str, options: List[Dict[str, Any]], allow_free_text: bool, resume_at: str) -> Dict[str, Any]:
    return {
        "pending_id": str(uuid.uuid4()), "kind": kind, "prompt": prompt, "options": options,
        "allow_free_text": allow_free_text, "resume_at": resume_at,
        "expires_at": (_now(deps) + timedelta(minutes=config.PENDING_EXPIRY_MINUTES)).isoformat(),
    }


def _mention_to_dict(m: Mention) -> Dict[str, Any]:
    return {
        "phrase": m.phrase, "kind": m.kind, "assumed": m.assumed,
        "chosen": m.chosen.symbol if m.chosen else None,
        "candidates": [{"symbol": c.symbol, "name": c.name, "match_tier": c.match_tier, "distance": c.distance, "exact": c.exact} for c in m.candidates],
    }


def _conversation_state(state: Dict[str, Any], now: datetime) -> Dict[str, Any]:
    """The thread's conversation state after this answer (spec/agent.md 11.1): the stocks in focus (this turn's first, then the earlier
    ones, at most 3), the single period in use, the side asked, what the answer was for. Labels only, never a number."""
    ents = state.get("entities", {})
    old = (state.get("context") or {}).get("entity_memory") or {}
    stocks = list(dict.fromkeys([s["symbol"] for s in ents.get("stocks", [])] + list(old.get("stocks") or [])))[:3]
    hz = state.get("horizon") or {}
    buckets = hz.get("buckets") or []
    flags = state.get("flags") or {}
    return {"stocks": stocks, "period": buckets[0] if hz.get("source") == "user_words" and len(buckets) == 1 else None,
            "side": flags.get("card_side"), "wants": list(flags.get("wants") or []), "workflow": state.get("workflow") or "",
            "at": now.isoformat()}


def _plain_state(v: Any) -> Any:
    from .tools import _plain
    return _plain(v)


def _stock_entry(resolver: EntityResolver, symbol: str, how: str, phrase: str = "", assumed: bool = False, confidence: str = "high") -> Dict[str, Any]:
    return {"symbol": symbol, "name": resolver.display(symbol), "how": how, "phrase": phrase, "assumed": assumed, "confidence": confidence}


def _protected_names(state: AgentState, resolver: EntityResolver) -> List[str]:
    names: List[str] = ["Nifty 50"]       # the index's name contains a number that is not a figure
    symbols = {s["symbol"] for s in state.get("entities", {}).get("stocks", [])} | {h["symbol"] for h in state.get("holdings", [])}
    symbols |= {c["symbol"] for m in state.get("mentions", []) for c in m.get("candidates", [])}
    for s in symbols:
        raw = resolver.name_of(s)
        if raw:
            names += [raw, resolver.display(s)]
    return names


def traced(name: str):
    def deco(fn: Callable[..., Awaitable[Dict[str, Any]]]):
        async def wrapper(state: AgentState) -> Dict[str, Any]:
            t0 = time.perf_counter()
            out = await fn(state)
            # Plain Python values only before LangGraph saves the state (numpy numbers from the price adjustment failed the turn: "Type is
            # not msgpack serializable: numpy.float64", found 2026-12-23 on HAL / GLENMARK detail pages).
            out = _plain_state(dict(out or {}))
            out["trace"] = list(out.get("trace", state.get("trace", []))) + [{"node": name, "ms": round((time.perf_counter() - t0) * 1000, 2)}]
            return out
        wrapper.__name__ = name
        return wrapper
    return deco


def build_graph(deps: AgentDeps, checkpointer: Any = None):
    """Compile the graph. The default checkpointer is in memory (Stage 1); Postgres is Stage 2."""
    from langgraph.checkpoint.memory import InMemorySaver

    # ============================================================ 1 gate
    @traced("gate")
    async def gate(state: AgentState) -> Dict[str, Any]:
        res = await deps.gate.check(state.get("user_id"), state.get("message", ""), state.get("client_message_id"))
        if not res.ok:
            return {"refusal": {"code": res.code, "message": res.message}, "outcome": "refused", "trace": []}
        return {**_fresh_turn(), "pause_resolution": state.get("pause_resolution") if state.get("route_kind") == "restart" else None,
                "prior_ask": bool(state.get("prior_ask")) if state.get("route_kind") == "restart" else False,
                "message": res.clean_message, "refusal": None, "turn_id": str(uuid.uuid4()),
                "started_at": _now(deps).isoformat(), "budget": {"tokens_in": 0, "tokens_out": 0, "external_calls": 0, "db_reads": 0}}

    # ============================================================ 2 load_context
    @traced("load_context")
    async def load_context(state: AgentState) -> Dict[str, Any]:
        uid, tid = state["user_id"], state["thread_id"]
        ctx, held = await asyncio.gather(deps.store.load(uid, tid), asyncio.to_thread(deps.repo.holdings, uid, "held"), return_exceptions=True)
        if isinstance(ctx, Exception):
            logger.warning("load_context: thread read failed (%s); starting fresh", type(ctx).__name__)
            ctx = None
        if isinstance(held, Exception):
            logger.warning("load_context: holdings read failed (%s)", type(held).__name__)
            held = []
        return {"context": {"summary": ctx.summary if ctx else "", "profile": ctx.profile if ctx else {},
                            "messages": ctx.messages if ctx else [], "entity_memory": ctx.entity_memory if ctx else {}},
                "holdings": held}

    # ============================================================ 3 intent_router (3a model, 3b pre-match, 3c pending check)
    @traced("intent_router")
    async def intent_router(state: AgentState) -> Dict[str, Any]:
        message = state["message"]
        resolver = await deps.resolver.get()
        if state.get("chip_intent"):
            return _chip_route(state, state["chip_intent"], resolver)
        ctx = state.get("context", {})
        mem = ctx.get("entity_memory") or {}
        focus_syms = mem.get("stocks") or []
        focus = f"{resolver.display(focus_syms[0])} ({focus_syms[0]})" if focus_syms else ""
        if focus:      # conversation state (spec/agent.md 11.1): the period and side in use ride along with the stock
            extra = [f"also discussed {', '.join(focus_syms[1:3])}" if len(focus_syms) > 1 else "",
                     f"period in use {mem['period'].capitalize()}" if mem.get("period") in ("short", "medium", "long") else "",
                     f"side asked {mem['side']}" if mem.get("side") in ("rise", "fall") else ""]
            focus += "".join(f"; {x}" for x in extra if x)
        prev_user = next((m_.get("text") or "" for m_ in reversed(ctx.get("messages", [])) if m_.get("role") == "user"), "")
        found_now, found_prev = await asyncio.gather(asyncio.to_thread(resolver.lookup_words, message),
                                                     asyncio.to_thread(resolver.lookup_words, prev_user) if prev_user else asyncio.sleep(0, []))
        rr, scan = await asyncio.gather(
            router_mod.route(deps.models.router, message, ctx.get("messages", []), ctx.get("summary", ""), focus=focus,
                             stock_lookup=resolver.describe_lookup(found_now), earlier_lookup=resolver.describe_lookup(found_prev or [])),
            asyncio.to_thread(resolver.scan_message, message))
        # D12 (rule 15c): the router model is the authority on whether a company was NAMED. Its phrases are resolved; the free scan of the
        # whole message adds a stock only when it is an exact ticker/name/alias hit while the model is up, and never from an ordinary word.
        mentions: List[Mention] = []
        unresolved: List[str] = []
        _norm = lambda x: re.sub(r"[^a-z0-9]", "", (x or "").lower())  # noqa: E731
        earlier = _norm(" ".join(m_.get("text") or "" for m_ in ctx.get("messages", [])))
        for phrase in list(rr.stock_mentions):
            # The model must name only what the user wrote NOW ("All 3 periods" came back naming the stock of the earlier message): a phrase
            # found only in the earlier messages is dropped, and the stock in focus answers as for any message that names no stock.
            m = resolver.resolve_phrase(phrase)
            if _norm(phrase) and _norm(phrase) not in _norm(message) and _norm(phrase) in earlier:
                # ...but "I meant the stock" after "PW" (owner 2026-12-25) points back to a word that was NOT the stock in focus: kept.
                if not (m.kind == "clear" and m.chosen and m.chosen.symbol not in focus_syms):
                    rr.stock_mentions.remove(phrase)
                    continue
            if m.kind != "none":
                mentions.append(m)
            else:
                unresolved.append(phrase)
        # Owner 2026-12-25 ("Cairn oil" found nothing, "Microsoft" matched Kernex): the router model may say which listed company a name
        # now is (merger, rename, brand) or that it is not listed in India. Code checks it: an exact match on the user's own words always
        # wins; the model's company must be an exact name in our stock list, and it is only ever a "Do you mean ...?", never used silently.
        not_listed: List[str] = []
        for h in rr.company_hints:
            said, listed, key = h["said"], h["listed_as"], _norm(h["said"])
            if not key or (key not in _norm(message) and key not in earlier):
                continue                                   # only words the user wrote
            idx = next((i for i, x in enumerate(mentions) if _norm(x.phrase) == key), None)
            own = mentions[idx] if idx is not None else None
            if own is not None and own.kind == "clear" and own.chosen and own.chosen.exact:
                continue
            if own is not None and own.kind == "choices" and listed != router_mod.NOT_LISTED:
                hit = resolver.resolve_phrase(listed)
                if hit.chosen and any(c.symbol == hit.chosen.symbol for c in own.candidates):
                    continue                               # "Aditya birla": the user picks from the list, the model's pick is one of them
            if listed == router_mod.NOT_LISTED:
                if idx is not None:
                    mentions.pop(idx)
                unresolved = [u for u in unresolved if _norm(u) != key]
                not_listed.append(said)
                continue
            mm = resolver.resolve_phrase(listed)
            if not (mm.kind == "clear" and mm.chosen and mm.chosen.exact):
                continue                                   # the model's company is not exactly one of ours: ignored
            if own is not None and own.chosen and own.chosen.symbol == mm.chosen.symbol:
                continue
            ask = Mention(said, "confirm", mm.chosen, [mm.chosen], assumed=True, confidence="confirm")
            if idx is not None:
                mentions[idx] = ask
            else:
                mentions.append(ask)
            unresolved = [u for u in unresolved if _norm(u) != key]
        seen = {m.chosen.symbol for m in mentions if m.chosen}
        # The model says this is about a stock but named none (seen with short tickers after a mistyped turn: "tell me about hal"
        # after "tell me about half"): an exact hit of the free scan, which never takes an ordinary word, is the stock meant.
        named_none = bool(not rr.stock_mentions and set(rr.intents) & STOCK_INTENTS and not (rr.uses_my_stock or rr.uses_that_stock)
                          and not rr.wants_stock_ideas and rr.criteria_request == "none")
        for m in scan:
            if m.chosen and m.chosen.symbol in seen:
                continue
            if m.kind == "choices" and any(m.phrase.lower() == x.phrase.lower() for x in mentions):
                continue
            if rr.source == "model":
                # B2: while the router model is up, a scan-only hit counts only when it is typed as a ticker (capitals, "AMBER"); a word the
                # model did not name ("small cap", "beta", "bond") is never a stock. The model-down fallback keeps the stricter scan tiers.
                typed_ticker = (" " not in m.phrase and len(m.phrase) >= 2 and m.phrase.isupper() and m.kind == "clear"
                                and bool(m.chosen) and m.chosen.exact)
                # only a company: funds carry no company name or say ETF/BeES in it ("any news on the infra push" is not INFRA)
                company = (m.chosen.name or "") if m.chosen else ""
                exact_hit = (named_none and m.kind == "clear" and bool(company) and m.chosen.exact
                             and not re.search(r"\b(ETF|BeES|Fund)\b", company, re.I))
                if not (typed_ticker or exact_hit):
                    continue
            elif not any(c.exact for c in ([m.chosen] if m.chosen else m.candidates)):
                continue
            mentions.append(m)
        if not rr.intents and not mentions and not unresolved:
            # "Tell me about half": the router model named no stock and no intent, so the user got the general help text. The words after
            # "tell me about" / "about" / "analyse" / "how is" are looked up; a close stock becomes a "Do you mean ...?" (owner 2026-12-23).
            mt = re.match(r"^\s*(?:tell\s+me\s+about|what\s+about|about|analy[sz]e|how\s+is|show\s+me)\s+([A-Za-z&.\- ]{2,40}?)[\s?.!]*$", message, re.I)
            if mt:
                mm = resolver.resolve_phrase(mt.group(1).strip())
                if mm.kind != "none":
                    mentions = [mm]
                    rr.intents = ["stock_overview"]
        solid =[m for m in mentions if m.kind in ("clear", "choices")]
        my_or_that = rr.uses_my_stock or rr.uses_that_stock
        if solid:
            mentions = solid                                  # a clear mention suppresses weaker typo candidates

        intents = list(rr.intents)
        # Owner 2026-12-23 ("Tell me about the fall scores" right after a stock answer got "What would you like to know?"): a message that
        # names no company but asks about a stock's data is about the stock in focus, whatever the router model labelled it. Checked in code
        # so a model slip cannot drop the conversation's stock; a newly named stock always wins (solid), and an unfound name is not this.
        follow = router_mod.follow_up_form(message)
        period_only = follow and router_mod.parse_horizon(message, rr.horizon_words) is not None      # "for 6 months?"
        in_focus = (bool(focus_syms) and not solid and not unresolved and (router_mod.stock_data_cue(message) or period_only)
                    and not rr.wants_stock_ideas and rr.criteria_request == "none" and "ranked_list" not in rr.intents)
        if in_focus and not intents:
            intents = ["stock_overview"]
        # "Does it beat Nifty" was read as compare and asked "Which stocks would you like to compare?" (owner 2026-12-23). One stock and a
        # beat / outperform cue is that stock's scores card (its vs most stocks and vs Nifty 50 rows), not a comparison of stocks.
        if "compare" in intents and len(solid) < 2 and (solid or focus_syms) and router_mod.beat_cue(message):
            intents = ["stock_overview"]
        # "compare with TCS" after HAL: the stock in focus is the other side of the comparison (spec/agent.md 11.1).
        if "compare" in intents and len(solid) == 1 and focus_syms and solid[0].chosen and solid[0].chosen.symbol != focus_syms[0]:
            fm = resolver.resolve_phrase(focus_syms[0])
            if fm.kind == "clear":
                mentions = [fm] + mentions
                solid = [fm] + solid
        if "past_performance" in intents and (solid or my_or_that or in_focus) and router_mod.card_cue(message):
            intents = list(dict.fromkeys("stock_overview" if i == "past_performance" else i for i in intents))   # rule 10r: the scores card answers it
        criteria = router_mod.is_criteria_request(rr, bool(solid) or my_or_that or in_focus) and set(intents) <= (router_mod.DISCOVERY_GENERIC | {"sector"})
        # D10 (rule 15b): discovery is decided by structure over the model's judgement, not by words.
        discovery = not criteria and router_mod.is_discovery(intents, rr.wants_stock_ideas, bool(solid) or bool(unresolved) or my_or_that or in_focus)
        if criteria or discovery:
            mentions = [m for m in mentions if m.kind != "confirm"]     # a loose typo is never a stock the user named here
        if discovery:
            intents = ["ranked_list"]
        # Owner 2026-12-25 ("Cairn oil" / "Pnb" after a pattern question got only "Chart patterns are not available yet." twice): what is
        # not built yet is never the whole answer. A stock question that asks only for chart patterns gets the stock's normal analysis,
        # with one line first saying patterns are not built yet.
        pattern_missing = bool(intents) and set(intents) <= {"pattern"} and bool(solid or my_or_that or in_focus or focus_syms)
        if pattern_missing:
            intents = ["stock_overview"]
        # D3 / M4: "my <stock> trace / trade / trades" (the model's refers_to_own_trade, or the typed pattern as the fallback) is a trade review. A stock
        # without a saved closed trade then reaches the D9 flow (slot_check): "no such trade is saved" with "Add this trade" / "Record the sale".
        own_trade = rr.refers_to_own_trade or bool(router_mod.MY_TRADE_RE.search(message))
        if own_trade and "trade_review" not in intents and not ({"action", "education", "out_of_scope"} & set(intents)) \
                and not (rr.trade_statement != "none") and not discovery and not criteria:
            clear_m = [m for m in mentions if m.kind == "clear" and m.chosen]
            if rr.refers_to_own_trade and (clear_m or not (rr.uses_my_stock or rr.uses_that_stock)):
                intents = ["trade_review"]
            elif clear_m:
                owned = {h["symbol"] for h in state.get("holdings", [])}
                try:
                    owned |= {t["symbol"] for t in await asyncio.to_thread(deps.repo.holdings, state["user_id"], "sold")}
                except Exception:   # noqa: BLE001  -- an unreadable list simply leaves the model's reading
                    logger.warning("intent_router: closed-trade read failed")
                if any(m.chosen.symbol in owned for m in clear_m):
                    intents = ["trade_review"]
        horizon = router_mod.parse_horizon(message, rr.horizon_words)
        carry = bool(mem) and (follow or not solid)
        carried_period = None
        if rr.source == "model":
            # Owner 2026-12-24 ("Tasty bites" after a 1.5-month question got 1.5 months only; "All 3 periods" got it again): WHICH periods
            # the answer covers is judged by the router model from the whole conversation (its `periods`). Code keeps only what the user's
            # own words fix: a span typed now ("for 6 months") and the under-7-days / over-12-months rules. No period = all three.
            if rr.periods and not (horizon and (horizon.explicit_span or horizon.under_7_days)):
                horizon = router_mod.Horizon(list(rr.periods), "user_words", beyond_12_months=bool(horizon and horizon.beyond_12_months))
                if mem.get("period") in rr.periods and router_mod.parse_horizon(message, rr.horizon_words) is None:
                    carried_period = mem.get("period")
        elif horizon is None and carry and mem.get("period") in ("short", "medium", "long") and not ({"ranked_list"} & set(intents)):
            # router model down (keyword fallback): a short follow-up that names no new stock keeps the period in use
            if not solid:
                horizon = router_mod.Horizon([mem["period"]], "user_words")
                carried_period = mem["period"]
        # Rule 10g (F5): a whether-to-act question gets the fixed line in code, about a stock or not. The signal is structural: the model's own
        # `asks_to_act` or its decision_question label, with the keyword decision rule as the safety net when the model labelled it otherwise or nothing.
        act_signal = rr.asks_to_act or "decision_question" in rr.intents or "decision_question" in router_mod.keyword_route(message).intents
        asks_to_act = bool(act_signal and not discovery and not criteria and not ({"education", "out_of_scope", "action", "trade_review", "ranked_list"} & set(intents)))
        flags = {"guarantee": rr.guarantee, "asks_to_act": asks_to_act, "non_english": rr.non_english, "unresolved_phrases": unresolved,
                 "beyond_12_months": bool(horizon and horizon.beyond_12_months), "topic": rr.topic,
                 "asks_forecast": bool(rr.asks_forecast) and router_mod.forecast_cue(message) and not discovery and not criteria, "router_source": rr.source,
                 "router_unavailable": rr.unavailable_reason,
                 # Owner 2026-12-25: "Fall scores" on Tasty Bite made every later stock (RIL, PW) show its fall side, unlike the stock page.
                 # The side asked belongs to the stock it was asked about: a different stock named now starts from the page's own choice.
                 # Owner 2026-12-25: the side shown is the stock page's own choice unless THIS message asks about one side. The router model
                 # judges that from the conversation (`side`); the word list is only the fallback when the model is down. Never carried over.
                 "card_side": (rr.side or None) if rr.source == "model" else router_mod.card_side(message),
                 "carried_period": carried_period, "pattern_missing": pattern_missing,
                 # what this stock question asks for (owner 2026-12-23): the model's reading, else the words; empty = a general question
                 "wants": (["card"] if router_mod.beat_cue(message) and "compare" not in intents else []) or list(rr.wants) or router_mod.wants_from_words(message)}
        if flags["card_side"] and flags["wants"] and "card" not in flags["wants"]:
            # Owner 2026-12-25 ("Profit scores?" got the rise sentence but only the overall score card): an answer that leads with a rise or
            # fall side is a scores-card answer, so the card is always shown with it.
            flags["wants"] = ["card"] + list(flags["wants"])
        if discovery and rr.criteria_text.strip() and router_mod.parse_horizon(rr.criteria_text, []) is None:       # 'short term' is a period, not a filter
            flags["criteria_note"] = templates.criteria_sentence(rr.criteria_text)        # M1: the picks are shown, and the extra wish is named as not filterable
        # D8 (rule 21e): the router MODEL judged this a past-tense trade statement; code reads its details and decides what happens next.
        trade_ctx = None
        if rr.trade_statement != "none" and deps.actions is not None and not ({"education", "out_of_scope"} & set(intents)):
            trade_ctx = trades_mod.statement_context(message, rr.trade_statement, [_mention_to_dict(m) for m in mentions], unresolved, actions_mod.ist_today(_now(deps)))
        fixed: Optional[Dict[str, Any]] = None
        kind = "stock"
        has_letters = bool(re.search(r"[A-Za-z]", message))
        if not_listed and not any(m.chosen for m in mentions) and not unresolved:
            kind, fixed = "out_of_scope", {"text": templates.not_listed_in_india(not_listed), "outcome": "declined"}
        elif "out_of_scope" in intents:
            kind, fixed = "out_of_scope", {"text": templates.fixed_out_of_scope(message), "outcome": "declined"}
        elif trade_ctx:
            kind = "trade_choice"
        elif "action" in intents:
            if deps.actions is None:
                kind, fixed = "action", {"text": templates.ACTION_NOT_YET, "outcome": "declined"}
            else:
                kind = "action_flow"
        elif "education" in intents:
            kind = "education"
        elif criteria:
            # Rule 15c: the user described stock criteria; say plainly that Ask AI has no such filter and offer what it can do.
            intents = []
            sentence = templates.criteria_sentence(rr.criteria_text)
            if state.get("prior_ask"):
                kind, fixed = "clarify", {"text": sentence, "outcome": "asked"}
            else:
                kind = "menu"
                flags["menu"] = {"prompt": sentence, "options": templates.menu_options(templates.CRITERIA_OPTIONS)}
        else:
            if not intents:
                if mentions or rr.uses_my_stock or rr.uses_that_stock:
                    intents = ["stock_overview"]
                elif rr.source == "keyword" and not state.get("prior_ask"):
                    # Rule 15b: the router model was unavailable and the keyword fallback cannot tell: ONE question with buttons.
                    kind = "menu"
                    flags["menu"] = {"prompt": templates.MENU_PROMPT, "options": templates.menu_options(templates.MENU_OPTIONS)}
                else:
                    kind, fixed = "clarify", {"text": templates.CLARIFY, "outcome": "asked"}
            if not has_letters or len(message.strip()) < 2:
                kind, fixed = "clarify", {"text": templates.CLARIFY, "outcome": "asked"}
            if kind == "stock" and horizon and horizon.under_7_days and (horizon.explicit_span or "decision_question" in intents or (discovery and not router_mod.under_7_is_today_only(message, rr.horizon_words))):
                kind, fixed = "under_7", {"text": templates.UNDER_7_DAYS, "outcome": "declined"}
        return {"router": rr.to_dict(), "mentions": [_mention_to_dict(m) for m in mentions], "intents": intents, "route_kind": kind,
                "fixed": fixed, "horizon": horizon.to_dict() if horizon else None, "flags": flags, "trade_ctx": trade_ctx,
                "budget": {**state.get("budget", {}), "tokens_in": state.get("budget", {}).get("tokens_in", 0) + rr.tokens_in,
                           "tokens_out": state.get("budget", {}).get("tokens_out", 0) + rr.tokens_out},
                "models_used": list(state.get("models_used", [])) + ([{"role": "router", "model": rr.model, "source": rr.source}])}


    def _ranked_detail(raw: Any) -> Optional[Dict[str, Any]]:
        """The stored "in detail" page of a highest-scores list (a server-stored chip intent): period, the list's order, the page."""
        if not isinstance(raw, dict) or raw.get("period") not in ("short", "medium", "long"):
            return None
        order = [s for s in (raw.get("order") or []) if isinstance(s, str)][:20]
        return {"period": raw["period"], "order": order, "page": max(0, int(raw.get("page") or 0))} if order else None

    def _chip_route(state: AgentState, chip: Dict[str, Any], resolver: EntityResolver) -> Dict[str, Any]:
        """A tapped chip (spec/agent.md 15.5): the stored intent, loaded by the SERVER from the caller's own message, is the route. No router model
        runs and no client text is used; the message is only the chip's label, shown as the user's side of the thread."""
        syms = [s for s in (chip.get("symbols") or []) if isinstance(s, str)]
        periods = [p for p in (chip.get("periods") or []) if p in ("short", "medium", "long")]
        intents = [i for i in (chip.get("intents") or []) if i in answer_mod.INTENT_SET] or ["stock_overview"]
        depth = "deep" if chip.get("depth") == "deep" else "default"
        wf = chip.get("workflow")
        if depth == "deep" and wf in ("price_check", "stock_news"):
            intents = ["stock_overview"]                     # the deeper answer needs the scores, fundamentals and news the overview reads
        mentions = [{"phrase": s_, "kind": "clear", "assumed": False, "chosen": s_,
                     "candidates": [{"symbol": s_, "name": resolver.display(s_), "match_tier": "exact", "distance": 0, "exact": True}]} for s_ in syms]
        horizon = {"buckets": periods, "source": "user_words", "under_7_days": False, "beyond_12_months": False} if periods else None
        kind, fixed, prefill = "stock", None, None
        if chip.get("action") == "create_alert" and syms and deps.actions is not None:
            kind, prefill, intents = "action_flow", {"type": "create_alert", "symbol": syms[0], "details": {}}, ["action"]
        elif wf == "education":
            kind, intents = "education", ["education"]
        trade_ids = [str(t) for t in (chip.get("trade_ids") or [])]
        extra: Dict[str, Any] = {}
        if trade_ids:        # the "Analyse this trade" chip after a tapped add-this-trade save: the review of exactly those saved rows (rule 21f)
            kind = "trade_choice"
            extra = {"trade_ctx": {"origin": "chip", "symbol": None, "trade_ids": trade_ids, "details": {}}, "trade_choice": "analyse"}
        flags = {"guarantee": False, "asks_to_act": wf in ("stock_decision", "my_stock"), "non_english": False, "unresolved_phrases": [], "beyond_12_months": False,
                 "topic": chip.get("topic") or "", "asks_forecast": False, "router_source": "chip", "router_unavailable": "",
                 "compare_with": syms[0] if intents == ["compare"] and syms else None,
                 "ranked_detail": _ranked_detail(chip.get("ranked_detail"))}
        return {"router": {"source": "chip", "uses_my_stock": bool(chip.get("uses_my_stock")), "uses_that_stock": False}, "mentions": mentions, "intents": intents,
                "route_kind": kind, "fixed": fixed, "horizon": horizon, "flags": flags, "trade_ctx": None, "action_prefill": prefill, "depth": depth, **extra,
                "models_used": list(state.get("models_used", [])) + [{"role": "router", "model": None, "source": "chip"}]}

    def after_router(state: AgentState) -> str:
        if state.get("route_kind") == "action_flow" and state.get("action_prefill") and state.get("router", {}).get("source") == "chip":
            return "propose_action"
        kind = state["route_kind"]
        if kind in ("out_of_scope", "action", "clarify", "under_7"):
            return "answer_fixed"
        if kind == "education":
            return "education"
        if kind == "action_flow":
            return "propose_action"
        if kind == "trade_choice":
            return "trade_intent"
        return "resolve_entities"

    # ============================================================ education branch (stub: card text, no model)
    @traced("education")
    async def education(state: AgentState) -> Dict[str, Any]:
        topic = (state.get("flags", {}).get("topic") or state["message"]).strip()
        # Education mode allows draft cards (the library is all draft until the owner reviews it): the card text is still
        # Finwerse's own, and the answer says it is draft (templates.education_answer). No model call is needed.
        statuses = ("reviewed", "draft")
        found = deps.cards.find_topic(topic, statuses=statuses) or deps.cards.find_topic(state["message"], statuses=statuses)
        if found:
            card = found[0]
            attached = {"card_id": card.card_id, "name": card.name, "version": card.raw["version"], "status": card.status,
                        "what_it_is": card.raw["what_it_is"], "usually_implies": card.raw["usually_implies"],
                        "would_change_it": card.raw["would_change_it"], "common_mistake": card.raw["common_mistake"],
                        "bands": [], "fact_readings": [], "bands_full": card.bands}
            return {"cards": [attached], "draft": _with_prefix(state, templates.education_answer(attached)), "outcome": "answered", "intents": ["education"]}
        related = deps.cards.related()
        text = templates.EDU_NO_CARD
        if related:
            text += " I can explain: " + ", ".join(c.name for c in related) + "."
        return {"missing_cards": [{"tool": "education", "field": topic[:60], "count": 1}], "draft": _with_prefix(state, text),
                "outcome": "partial", "intents": ["education"]}

    @traced("answer_fixed")
    async def answer_fixed(state: AgentState) -> Dict[str, Any]:
        fx = state.get("fixed") or {"text": templates.CLARIFY, "outcome": "asked"}
        return {"draft": _with_prefix(state, fx["text"], skip_guarantee=True), "outcome": fx["outcome"]}

    # ============================================================ action branch: propose (code only; the model writes nothing)
    @traced("propose_action")
    async def propose_action(state: AgentState) -> Dict[str, Any]:
        uid = state["user_id"]
        resolver = await deps.resolver.get()
        held, alert_rows, sold_rows = await asyncio.gather(asyncio.to_thread(deps.repo.holdings, uid, "held"), asyncio.to_thread(deps.repo.alerts, uid),
                                                           asyncio.to_thread(deps.repo.holdings, uid, "sold"), return_exceptions=True)
        if isinstance(sold_rows, Exception):
            sold_rows = []                      # only the duplicate check of "add this trade" needs it; the execution re-checks
        if isinstance(held, Exception) or isinstance(alert_rows, Exception):
            logger.warning("propose_action: read failed")
            return {"action_text": "I could not read your holdings and alerts just now, so I have not changed anything. Please try again.", "action_outcome": "partial",
                    "action_draft": None, "action_answer": None, "pending": None}

        def review(symbol: str) -> bool:
            return any((deps.repo.review_flags(symbol) or {}).values())

        def close_lookup(symbol: str, day: Any) -> Optional[Dict[str, Any]]:
            return deps.repo.close_on_or_before(symbol, day)         # runs in the planner's worker thread; a bounded read (rule 21d)

        planner = actions_mod.ActionPlanner(resolver, held, alert_rows, actions_mod.ist_today(_now(deps)), review, close_lookup, sold_rows)
        draft, ans = state.get("action_draft"), state.get("action_answer")
        prefill = state.get("action_prefill")
        if draft and ans:
            res, draft = await asyncio.to_thread(planner.answer, draft, ans.get("text") or "", ans.get("option_id"))
        elif draft:
            res, draft = await asyncio.to_thread(planner.answer, draft, "", None)
        elif prefill:                       # from the trade question (D8/D9): the stock and the details are already known
            res, draft = await asyncio.to_thread(planner.start, state["message"], prefill.get("type"), prefill)
        else:
            res, draft = await asyncio.to_thread(planner.start, state["message"])
        protected = planner.protected() + [resolver.display(s) for s in (draft or {}).get("offered_symbols", [])]
        if isinstance(res, actions_mod.Reply):
            text = actions_mod.clean_text(res.text, protected) or "I have not changed anything."
            return {"action_text": text, "action_outcome": res.outcome, "action_draft": None, "action_answer": None, "pending": None,
                    "pause_resolution": "cancelled" if res.outcome == "cancelled" else state.get("pause_resolution")}
        if isinstance(res, actions_mod.Offer):
            # D9 duplicate: the trade is already saved; nothing is proposed. One question: analyse it, or never mind.
            pend = make_pending(deps, "option", actions_mod.clean_text(res.text, protected) or "That trade is already saved.", res.options, True, "trade_intent")
            pend["slot"] = "offer"
            return {"pending": pend, "trade_ctx": {"origin": "offer", "symbol": res.ctx.get("symbol"), "trade_ids": res.ctx.get("trade_ids", []), "details": {}},
                    "trade_choice": None, "action_draft": None, "action_answer": None, "action_prefill": None}
        if isinstance(res, actions_mod.Ask):
            prompt = actions_mod.clean_text(res.prompt, protected) or "Please tell me more."
            pend = make_pending(deps, res.kind, prompt, res.options, res.allow_free_text, "propose_action")
            pend["slot"] = res.slot
            return {"pending": pend, "action_draft": draft, "action_answer": None}
        # Ready: record the proposal, show the card. NOTHING is written to the user's data here.
        pending_id = str(uuid.uuid4())
        token = actions_mod.new_token()
        expires = _now(deps) + timedelta(minutes=config.PENDING_EXPIRY_MINUTES)
        try:
            action_id = await asyncio.to_thread(deps.actions.propose, uid, state["thread_id"], state.get("run_id"), res.action_type, res.params,
                                                res.summary, pending_id, actions_mod.hash_token(token), expires)
        except Exception as e:   # noqa: BLE001
            code = getattr(e, "code", "")
            logger.warning("propose failed (%s)", type(e).__name__)
            text = getattr(e, "message", None) if code == "action_limit" else "I could not prepare that change just now, so I have not changed anything. Please try again."
            return {"action_text": text, "action_outcome": "declined", "action_draft": None, "action_answer": None, "pending": None}
        _emit(events.confirm(pending_id, action_id, token, res.summary, res.fields, expires.isoformat()))
        pend = {"pending_id": pending_id, "kind": "confirm", "prompt": res.summary, "options": [], "allow_free_text": True, "resume_at": "execute_action",
                "action_id": action_id, "expires_at": expires.isoformat(), "summary": res.summary, "fields": res.fields,
                "then_analyse": bool(res.then_analyse)}
        return {"pending": pend, "action_draft": None, "action_answer": None, "outcome": "asked"}

    @traced("action_reply")
    async def action_reply(state: AgentState) -> Dict[str, Any]:
        """A result, a cancellation or a refusal of the action branch: code-written text, checked for banned wording, no verifier
        (its numbers are the user's own and the stored holding's, not facts of a data tool)."""
        text = state.get("action_text") or "I have not changed anything."
        return {"draft": text, "outcome": state.get("action_outcome") or "answered", "safe_template_used": False}

    # ============================================================ D8/D9 the trade question (the model only labelled the statement; code decides)
    @traced("trade_intent")
    async def trade_intent(state: AgentState) -> Dict[str, Any]:
        """Rules 21e and 21f. First entry: ask which stock if it is not settled, then ONE question with two buttons ("Record it in my
        portfolio" / "Analyse this trade"). Re-entered with the button that was picked (`trade_choice`): record -> the action flow with the
        stated details prefilled; analyse -> the trade review of a SAVED closed trade, or, when none matches, the offer to add it.
        Nothing is analysed, guessed or written here."""
        uid = state["user_id"]
        resolver = await deps.resolver.get()
        ctx = dict(state.get("trade_ctx") or {})
        choice = state.get("trade_choice")
        details = ctx.get("details") or {}
        sym = ctx.get("symbol")
        done: Dict[str, Any] = {"trade_choice": None, "action_prefill": None, "pending": None}

        def ask(kind: str, prompt: str, opts: List[Dict[str, Any]], slot: str, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
            names = [n for n in ([resolver.display(sym), resolver.name_of(sym) or ""] if sym else []) if n]
            prompt = actions_mod.clean_text(prompt, names) or "What would you like to do with this trade?"        # authored text keeps to the wording rule
            pend = make_pending(deps, kind, prompt, opts, True, "trade_intent")
            pend["slot"] = slot
            return {**done, "pending": pend, "trade_ctx": extra if extra is not None else ctx}

        if choice in (None, "stock_set"):
            if not sym:                                              # rule 15: a stock that is not settled is asked about first
                opts = [{"id": s, "label": resolver.display(s), "sublabel": s} for s in ctx.get("options", [])]
                prompt = f"Which one do you mean by \"{ctx.get('ask_phrase')}\"?" if opts else templates.NOT_FOUND_STOCK
                return {**ask("stock", actions_mod.clean_text(prompt, [resolver.display(s["id"]) for s in opts]) or templates.NOT_FOUND_STOCK, opts, "stock"), "prior_ask": True}
            nm = resolver.display(sym)
            protected = [nm, resolver.name_of(sym) or ""]
            prompt = actions_mod.clean_text(f"{trades_mod.CHOICE_QUESTION} {trades_mod.echo_line(nm, sym, details)}", protected) or trades_mod.CHOICE_QUESTION
            return ask("option", prompt, trades_mod.options("record", "analyse"), "intent")
        if choice == "record":
            side = details.get("side")
            forced = "add_holding" if side == "purchase" else "record_sale" if side == "sale" else None
            prefill = {"type": forced, "symbol": sym, "details": details, "closed": side == "both", "closed_if_not_held": side == "sale", "analyse_after": False}
            return {**done, "action_prefill": prefill, "route_kind": "action_flow"}
        if choice in ("add_trade", "record_sale"):                   # the offer of rule 21f; the review is offered once the trade is saved
            prefill = ({"closed": True, "symbol": sym, "details": details, "analyse_after": True} if choice == "add_trade" else
                       {"type": "record_sale", "symbol": sym, "details": details, "analyse_after": True})
            return {**done, "action_prefill": prefill, "route_kind": "action_flow"}
        # ---- choice == "analyse": only a SAVED closed trade is analysed
        try:
            sold = await asyncio.to_thread(deps.repo.holdings, uid, "sold")
        except Exception as e:   # noqa: BLE001
            logger.warning("trade_intent: closed-trade read failed (%s)", type(e).__name__)
            return {**done, "action_text": "I could not read your closed trades just now, so I have not analysed anything. Please try again.", "action_outcome": "partial"}
        ids = {str(i) for i in (ctx.get("trade_ids") or [])}
        matches = [t for t in sold if str(t["id"]) in ids] if ids else trades_mod.match_closed(sold, sym, details)
        if matches:
            chosen = matches[:config.TRADE_REVIEW_MAX_TRADES]
            stocks, seen = [], set()
            for t in chosen:
                if t["symbol"] not in seen:
                    seen.add(t["symbol"])
                    stocks.append(_stock_entry(resolver, t["symbol"], "trade", confidence="user"))
            return {**done, "intents": ["trade_review"], "route_kind": "stock", "entities": {"stocks": stocks, "holdings": [], "trades": chosen}}
        if details.get("side") == "purchase" and not ids:
            return ask("option", trades_mod.PURCHASE_ONLY, trades_mod.options("record", "never_mind"), "offer")
        text, opts = trades_mod.offer(resolver.display(sym) if sym else None, sym, [h["symbol"] for h in state.get("holdings", [])], [t["symbol"] for t in sold])
        return ask("option", text, opts, "offer")

    def after_trade_intent(state: AgentState) -> str:
        if state.get("pending"):
            return "ask_user"
        if state.get("action_text"):
            return "action_reply"
        if state.get("action_prefill"):
            return "propose_action"
        return "slot_check"

    # ============================================================ 4 resolve_entities
    @traced("resolve_entities")
    async def resolve_entities(state: AgentState) -> Dict[str, Any]:
        resolver = await deps.resolver.get()
        intents = state.get("intents", [])
        ents: Dict[str, Any] = {"stocks": [], "holdings": [], "trades": list(state.get("entities", {}).get("trades", []))}
        held = state.get("holdings", [])
        held_symbols = [h["symbol"] for h in held]
        out: Dict[str, Any] = {"resolved_answer": None, "pending": None}

        ra = state.get("resolved_answer")
        if state.get("route_kind") == "menu" and not ra:
            # Rules 15b/15c: ONE question with buttons (router model down and nothing understood, or a criteria request).
            menu = state.get("flags", {}).get("menu") or {"prompt": templates.MENU_PROMPT, "options": templates.menu_options(templates.MENU_OPTIONS)}
            return {"pending": make_pending(deps, "menu", menu["prompt"], menu["options"], True, "resolve_entities"), "prior_ask": True,
                    "entities": ents, "resolved_answer": None}
        if ra and ra.get("symbols"):
            chosen_syms = list(ra["symbols"])
            base_sym = state.get("flags", {}).get("compare_with")
            if base_sym and "compare" in intents and base_sym not in chosen_syms:      # the compare chip: the first stock stays, the reply adds the second
                chosen_syms = [base_sym] + chosen_syms
            ents["stocks"] = [_stock_entry(resolver, s, "chosen", confidence="user") for s in chosen_syms]
            out["entities"] = ents
            out["horizon"] = _resolve_horizon(state, ents, held)
            return out
        if not (set(intents) & STOCK_INTENTS):
            out["entities"] = ents
            return out

        mentions = state.get("mentions", [])
        rr = state.get("router", {})
        memory = state.get("context", {}).get("entity_memory", {}).get("stocks", [])
        clear = [m for m in mentions if m["kind"] == "clear"]
        gave_up = bool(ra and ra.get("gave_up"))          # the user's reply named no stock we can find: do not ask again (rule 17a)
        ambiguous = [] if gave_up else [m for m in mentions if m["kind"] == "choices"]
        # A loose typo ("confirm" tier, rule 15c) is asked about once: "Do you mean <Company>?". Never used silently.
        confirms = [] if (gave_up or state.get("prior_ask")) else [m for m in mentions if m["kind"] == "confirm"]
        stocks = []
        seen = set()
        for m in clear:
            if m["chosen"] not in seen:
                seen.add(m["chosen"])
                stocks.append(_stock_entry(resolver, m["chosen"], "matched", m["phrase"], m["assumed"], "high" if not m["assumed"] else "medium"))
        pending = None
        if not stocks and not ambiguous and not confirms:
            if rr.get("uses_my_stock"):
                stocks, pending, extra = await _my_stock(state, resolver, held, memory)
                ents["others_not_shown"] = extra
            elif rr.get("uses_that_stock") and memory:
                stocks = [_stock_entry(resolver, memory[0], "memory", confidence="medium")]
            elif memory and "ranked_list" not in intents and not state.get("flags", {}).get("unresolved_phrases"):
                # A follow-up that names no stock ("tell me about the probabilities" after "tell me about airtel") is about the
                # stock just discussed: use it instead of asking "which stock?" (owner 2026-12-22). A new stock name always wins.
                stocks = [_stock_entry(resolver, memory[0], "memory", confidence="medium")]
            elif "ranked_list" in intents:
                pass                      # a ranked question needs no stock (rule 15a): the highest-scores answer
            elif state.get("prior_ask") or gave_up:
                # Ask at most once (D1, rule 17a): the question was already asked, so answer with what is known: the ranked answer for a
                # decision question with no stock, otherwise the plain "tell me a stock" text.
                if "decision_question" in intents:
                    out["intents"] = ["ranked_list"]
                else:
                    out["fixed"] = {"text": templates.CLARIFY, "outcome": "asked"}
            elif state.get("flags", {}).get("unresolved_phrases") or any(m["kind"] == "none" for m in mentions):
                pending = make_pending(deps, "stock", templates.NOT_FOUND_STOCK, [], True, "resolve_entities")
                out["prior_ask"] = True
            else:
                pending = make_pending(deps, "stock", templates.STOCK_QUESTION, [], True, "resolve_entities")
                out["prior_ask"] = True
        elif ambiguous and (not stocks or "compare" in intents):
            m = ambiguous[0]
            opts = [{"id": c["symbol"], "label": resolver.display(c["symbol"]), "sublabel": c["symbol"]} for c in m["candidates"]]
            pending = make_pending(deps, "stock", f"Which one do you mean by \"{m['phrase']}\"?", opts, True, "resolve_entities")
            out["prior_ask"] = True
        elif confirms and not stocks:
            cands = [(c["symbol"], resolver.display(c["symbol"])) for c in confirms[0]["candidates"]]
            pending = make_pending(deps, "stock_confirm", templates.CONFIRM_PROMPT.format(company=cands[0][1]), templates.confirm_options(cands), True, "resolve_entities")
            out["prior_ask"] = True
        ents["stocks"] = stocks
        out["entities"] = ents
        out["pending"] = pending
        out["horizon"] = _resolve_horizon(state, ents, held)
        return out

    async def _resolve_choice_card(state: AgentState, p: Dict[str, Any], value: Dict[str, Any], chosen: Optional[Dict[str, Any]], text: str,
                                   trace: List[Dict[str, Any]]) -> Dict[str, Any]:
        """The answer to the buttons card (kind "menu", rules 15b/15c) or the "Do you mean <Company>?" card (kind "stock_confirm", rule 15c).
        A tap or a typed button label chooses; for the confirm card a typed yes/no is understood; anything else drops the card and runs as a
        new question (the user ignored it)."""
        n = normalize(text)
        if p["kind"] == "menu":
            oid = chosen["id"] if chosen else None
            base = {"pending": None, "pause_resolution": "answered", "route_kind": "stock", "fixed": None, "trace": trace}
            if oid == templates.MENU_TOP[0]:
                return {**base, "intents": ["ranked_list"], "resolved_answer": {"symbols": [], "menu": oid}}
            if oid == templates.MENU_PORTFOLIO[0]:
                return {**base, "intents": ["portfolio_review"], "resolved_answer": {"symbols": [], "menu": oid}}
            if oid == templates.MENU_STOCK[0]:
                return {**base, "pending": make_pending(deps, "stock", templates.STOCK_QUESTION, [], True, "resolve_entities"), "intents": ["stock_overview"], "pause_resolution": None}
            return _drop(state, value, "dropped", trace)
        if chosen is None and n in ("yes", "y", "yeah", "yep", "yup", "haan", "ha", "ok", "okay", "sure"):
            chosen = next((o for o in p.get("options", []) if o["id"] != templates.CONFIRM_NO[0]), None)
        elif chosen is None and n in ("no", "n", "nope", "nah", "nahi", "nahin"):
            chosen = next((o for o in p.get("options", []) if o["id"] == templates.CONFIRM_NO[0]), None)
        if chosen is None:
            return _drop(state, value, "dropped", trace)
        if chosen["id"] == templates.CONFIRM_NO[0]:
            return {"pending": make_pending(deps, "stock", templates.STOCK_QUESTION, [], True, "resolve_entities"), "trace": trace}      # ask for the name, once
        return {"pending": None, "pause_resolution": "answered", "resolved_answer": {"symbols": [chosen["id"]]}, "trace": trace}

    async def _my_stock(state: AgentState, resolver: EntityResolver, held: List[Dict[str, Any]], memory: List[str]):
        """Rule 16 order: stock just discussed, single holding, several holdings, none held."""
        if memory:
            return [_stock_entry(resolver, memory[0], "memory", confidence="medium")], None, 0
        if len(held) == 1:
            return [_stock_entry(resolver, held[0]["symbol"], "holding")], None, 0
        if len(held) > 1:
            scores = await asyncio.gather(*(asyncio.to_thread(deps.repo.stock_score, h["symbol"]) for h in held))
            ranked = []
            for h, sc in zip(held, scores):
                v = sc.get(f"overall_score_{h['period']}") if sc else None
                ranked.append((v, h))
            known = sorted([r for r in ranked if r[0] is not None], key=lambda r: r[0])
            if len({round(r[0], 6) for r in known}) >= 2:
                top = [h for _, h in known[:3]]
                return [_stock_entry(resolver, h["symbol"], "holding") for h in top], None, len(held) - len(top)
            opts = [{"id": h["symbol"], "label": resolver.display(h["symbol"]), "sublabel": h["symbol"]} for h in held[:10]]
            return [], make_pending(deps, "holding", templates.NOTHING_STANDS_OUT, opts, True, "resolve_entities"), 0
        return [], make_pending(deps, "stock", "I could not find a holding of yours to look at. Which stock do you mean?", [], True, "resolve_entities"), 0

    def _resolve_horizon(state: AgentState, ents: Dict[str, Any], held: List[Dict[str, Any]]) -> Dict[str, Any]:
        h = state.get("horizon")
        if h and h.get("buckets"):
            return h
        held_by_symbol = {x["symbol"]: x["period"] for x in held}
        periods = sorted({held_by_symbol[s["symbol"]] for s in ents["stocks"] if s["symbol"] in held_by_symbol}, key=("short", "medium", "long").index)
        if periods:
            return {"buckets": periods, "source": "holding", "under_7_days": False, "beyond_12_months": False}
        usual = state.get("context", {}).get("profile", {}).get("usual_horizon")
        if usual in ("short", "medium", "long"):
            return {"buckets": [usual], "source": "profile", "under_7_days": False, "beyond_12_months": False}
        return {"buckets": ["short", "medium", "long"], "source": "default", "under_7_days": False, "beyond_12_months": False}

    # ============================================================ 5 slot_check
    @traced("slot_check")
    async def slot_check(state: AgentState) -> Dict[str, Any]:
        intents = state.get("intents", [])
        ents = state.get("entities", {"stocks": [], "holdings": [], "trades": []})
        required: List[str] = []
        filled: List[str] = []
        missing: List[str] = []
        out: Dict[str, Any] = {}
        resolver = await deps.resolver.get()
        pending = None
        fixed = None

        def need(name: str, ok: bool) -> None:
            required.append(name)
            (filled if ok else missing).append(name)

        if set(intents) & STOCK_INTENTS:
            need("stock", bool(ents["stocks"]))
        if "compare" in intents:
            need("two_stocks", len(ents["stocks"]) >= 2)
            if len(ents["stocks"]) < 2 and not state.get("pending"):
                pending = make_pending(deps, "stock", "Which stocks would you like to compare?", [], True, "resolve_entities")
        if "portfolio_review" in intents:
            need("holdings", bool(state.get("holdings")))
            if not state.get("holdings"):
                fixed = {"text": templates.NO_HOLDINGS, "outcome": "answered"}
        if "trade_review" in intents:
            # Rule 26 (D2): every closed trade, profit or loss; a named stock narrows it; no forced "which trade?" question.
            sold = await asyncio.to_thread(deps.repo.holdings, state["user_id"], "sold")
            named_m = [m for m in state.get("mentions", []) if m.get("kind") == "clear" and m.get("chosen")]
            named = {m["chosen"] for m in named_m}
            chosen = list(ents.get("trades") or [])
            stated = trades_mod.extract_details(state.get("message", ""), actions_mod.ist_today(_now(deps)), "unknown", lone_qty=False)
            if not chosen:
                chosen = [t for t in sold if t["symbol"] in named] if named else list(sold)
                if trades_mod.has_details(stated):                      # a described trade must agree with EVERY stated detail (rule 21f)
                    chosen = trades_mod.match_closed(chosen, None, stated)
                chosen = sorted(chosen, key=lambda t: str(t.get("sold_date") or ""), reverse=True)[:config.TRADE_REVIEW_MAX_TRADES]
            need("trade", bool(chosen))
            if not chosen:
                # D9 (rule 21f): no matching saved closed trade, or none at all: never analyse, never guess; say so and offer to add it.
                sym = sorted(named)[0] if named else None
                text, opts = trades_mod.offer(resolver.display(sym) if sym else None, sym, [h["symbol"] for h in state.get("holdings", [])], [t["symbol"] for t in sold])
                pending = make_pending(deps, "option", text, opts, True, "trade_intent")
                pending["slot"] = "offer"
                out["trade_ctx"] = {"origin": "question", "symbol": sym, "details": stated, "trade_ids": []}
            else:
                stocks, seen = [], set()
                for m in named_m:
                    if m["chosen"] not in seen and any(t["symbol"] == m["chosen"] for t in chosen):
                        seen.add(m["chosen"])
                        stocks.append(_stock_entry(resolver, m["chosen"], "matched", m["phrase"], m["assumed"], "high" if not m["assumed"] else "medium"))
                for t in chosen:
                    if t["symbol"] not in seen:
                        seen.add(t["symbol"])
                        stocks.append(_stock_entry(resolver, t["symbol"], "trade", confidence="user"))
                ents = {**ents, "trades": chosen, "stocks": stocks}
                out["entities"] = ents
        out["slots"] = {"required": required, "filled": filled, "missing": missing}
        if pending:
            out["pending"] = pending
        if fixed:
            out["fixed"] = fixed
        return out

    def _trade_sublabel(t: Dict[str, Any]) -> str:
        """'bought 2026-08-01, sold 2026-11-20, ended in a gain of 10%': the caller's own closed trade, from the stored row."""
        pct = calc.percent_change(t.get("sold_price"), t.get("avg_price"))
        result = "" if pct is None else (", ended with no gain or loss" if pct == 0 else f", ended in a {'gain' if pct > 0 else 'loss'} of {abs(pct):g}%")
        return f"bought {str(t.get('purchase_date') or '')[:10]}, sold {str(t.get('sold_date') or '')[:10]}{result}".strip()

    def after_resolve(state: AgentState) -> str:
        return "ask_user" if state.get("pending") else "slot_check"

    def after_slot(state: AgentState) -> str:
        if state.get("pending"):
            return "ask_user"
        return "answer_fixed" if state.get("fixed") else "plan"

    # ============================================================ 6 ask_user (interrupt and resume)
    async def ask_user(state: AgentState) -> Dict[str, Any]:
        t0 = time.perf_counter()
        p = state["pending"]
        value = interrupt({"type": "choices", "pending": p})
        # ---- resumed: this body runs again from the top, after the user answered
        now = _now(deps)
        trace = list(state.get("trace", [])) + [{"node": "ask_user", "ms": round((time.perf_counter() - t0) * 1000, 2)}]
        value = value if isinstance(value, dict) else {"text": str(value), "typed": True}
        typed = bool(value.get("typed"))
        expired = now > datetime.fromisoformat(p["expires_at"])
        wrong_id = value.get("pending_id") not in (None, p["pending_id"])
        if p.get("resume_at") == "execute_action":
            return await _resolve_confirm(state, p, value, typed, expired, trace)
        if p.get("resume_at") == "propose_action":
            return await _resolve_action_slot(state, p, value, typed, expired, wrong_id, trace)
        if p.get("resume_at") == "trade_intent":
            return await _resolve_trade_slot(state, p, value, typed, expired, wrong_id, trace)
        if expired or wrong_id:
            if typed and expired:
                return _drop(state, value, "expired", trace)
            return {"pending": None, "pause_resolution": "expired", "outcome": "expired", "trace": trace,
                    "terminal_error": {"code": "pending_expired", "message": "That question has expired. Please ask again.", "retryable": False}}
        resolver = await deps.resolver.get()
        text = (value.get("text") or "").strip()
        chosen = _match_option(p, value.get("option_id"), text)
        if p["kind"] in ("menu", "stock_confirm"):
            return await _resolve_choice_card(state, p, value, chosen, text, trace)
        symbols: List[str] = []
        if chosen:
            symbols = [chosen["id"]]
        elif text and p["kind"] in ("stock", "holding") and p.get("allow_free_text") and not (len(text.split()) > 3 and router_mod.keyword_route(text).intents):
            found = await asyncio.to_thread(resolver.scan_message, text)
            clear = [m for m in found if m.kind == "clear"]
            amb = [m for m in found if m.kind == "choices"]
            if clear:
                symbols = [m.chosen.symbol for m in clear]
            elif amb:
                opts = [{"id": c.symbol, "label": resolver.display(c.symbol), "sublabel": c.symbol} for c in amb[0].candidates]
                newp = make_pending(deps, "stock", f"Which one do you mean by \"{amb[0].phrase}\"?", opts, True, p["resume_at"])
                return {"pending": newp, "trace": trace}
            elif p["kind"] == "stock":
                # Ask at most once (D1, rule 17a): a typed reply with no stock we can find is not asked about again; the original
                # question is answered with what is known.
                return {"pending": None, "pause_resolution": "answered", "resolved_answer": {"symbols": [], "gave_up": True}, "trace": trace}
            else:
                rr = await router_mod.route(deps.models.router, text, state.get("context", {}).get("messages", []), "", p["prompt"])
                if rr.answers_pending:
                    newp = make_pending(deps, "stock", templates.NOT_FOUND_STOCK, [], True, p["resume_at"])
                    return {"pending": newp, "trace": trace}
                return _drop(state, value, "dropped", trace)
        else:
            return _drop(state, value, "dropped", trace)
        out: Dict[str, Any] = {"pending": None, "pause_resolution": "answered", "trace": trace}
        if p["kind"] == "trade":
            sold = await asyncio.to_thread(deps.repo.holdings, state["user_id"], "sold")
            trade = next((t for t in sold if t["id"] == symbols[0]), None)
            ents = dict(state.get("entities", {}))
            ents["trades"] = [trade] if trade else []
            if trade:
                ents["stocks"] = [_stock_entry(resolver, trade["symbol"], "chosen", confidence="user")]
            out["entities"] = ents
        else:
            out["resolved_answer"] = {"symbols": symbols}
        return out

    async def _resolve_trade_slot(state: AgentState, p: Dict[str, Any], value: Dict[str, Any], typed: bool, expired: bool, wrong_id: bool,
                                  trace: List[Dict[str, Any]]) -> Dict[str, Any]:
        """The answer to a trade question (rules 21e, 21f, 17): a button, or typed text naming it ("record", "analyse", "analyze", its label,
        its number). Anything else drops the question and runs as a new message; "never mind" cancels."""
        text = (value.get("text") or "").strip()
        if expired or wrong_id:
            if typed and expired:
                return _drop(state, value, "expired", trace)
            return {"pending": None, "pause_resolution": "expired", "outcome": "expired", "trace": trace,
                    "terminal_error": {"code": "pending_expired", "message": "That question has expired. Please ask again.", "retryable": False}}
        option_id = value.get("option_id")
        if p.get("slot") == "stock":
            sym = None
            chosen = _match_option(p, option_id, text)
            if chosen:
                sym = chosen["id"]
            elif text:
                resolver = await deps.resolver.get()
                clear = [m for m in await asyncio.to_thread(resolver.scan_message, text) if m.kind == "clear" and m.chosen]
                sym = clear[0].chosen.symbol if clear else None
            if sym is None:                                           # asked once already (rule 17a): the reply starts a new turn
                return _drop(state, value, "dropped", trace)
            ctx = {**(state.get("trade_ctx") or {}), "symbol": sym, "options": []}
            return {"pending": None, "pause_resolution": "answered", "trade_ctx": ctx, "trade_choice": "stock_set", "trace": trace}
        picked = trades_mod.match_option(text, option_id, p.get("options", []))
        if picked is None:
            return _drop(state, value, "dropped", trace)
        if picked == "never_mind":
            return {"pending": None, "pause_resolution": "cancelled", "trace": trace, "action_text": actions_mod.CANCEL_TYPED_SENTENCE, "action_outcome": "cancelled"}
        return {"pending": None, "pause_resolution": "answered", "trade_choice": picked, "trace": trace}

    async def _review_after_save(state: AgentState, p: Dict[str, Any], dec: Any, trace: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """The user asked to analyse a trade that was not saved; it is now. The result sentence opens the answer and the review of the
        saved trade follows in the same conversation, with no further question (rule 21f)."""
        ids = {str(i) for i in ((dec.result or {}).get("sold_holding_ids") or [])}
        if not ids:
            return None
        try:
            sold = await asyncio.to_thread(deps.repo.holdings, state["user_id"], "sold")
        except Exception:   # noqa: BLE001  -- the save is done; the review is simply not run
            return None
        chosen = [t for t in sold if str(t["id"]) in ids]
        if not chosen:
            return None
        resolver = await deps.resolver.get()
        stocks = [_stock_entry(resolver, t["symbol"], "trade", confidence="user") for t in chosen[:1]]
        return {"pending": None, "pause_resolution": "answered", "trace": trace, "lead_text": dec.text, "intents": ["trade_review"], "route_kind": "stock",
                "entities": {"stocks": stocks, "holdings": [], "trades": chosen}, "fixed": None,
                "outcome": ""}       # the card's "asked" must not stick to the review that follows: done.message_id is built from it

    async def _resolve_confirm(state: AgentState, p: Dict[str, Any], value: Dict[str, Any], typed: bool, expired: bool, trace: List[Dict[str, Any]]) -> Dict[str, Any]:
        """A message typed while a confirmation card is open. Only exactly "yes" / "confirm" inside the window confirms (rule 21a); a tap is
        answered at /chat/confirm, never here. Anything else drops the card (the action is cancelled) and runs as a new message."""
        uid, text = state["user_id"], (value.get("text") or "").strip()
        if not typed:
            return {"pending": None, "pause_resolution": "dropped", "outcome": "refused", "trace": trace,
                    "terminal_error": {"code": "invalid_request", "message": "Confirm or cancel this change with the buttons on the card.", "retryable": False}}
        if expired:
            await asyncio.to_thread(deps.actions.cancel_open, uid, p["action_id"], "expired")
            return _drop(state, value, "expired", trace)
        if actions_mod.is_typed_confirm(text):
            try:
                dec = await asyncio.to_thread(deps.actions.decide, uid, state["thread_id"], p["pending_id"], p["action_id"], None, "confirm", "typed")
            except Exception as e:   # noqa: BLE001  -- not live any more (already used, replaced): treat the typed word as a new message
                if getattr(e, "status", None) == 410 or getattr(e, "status", None) == 404:
                    return _drop(state, value, "dropped", trace)
                logger.error("typed confirm failed: %s", type(e).__name__)
                return {"pending": None, "pause_resolution": "answered", "trace": trace, "action_text": "I could not make that change just now. Nothing was changed.",
                        "action_outcome": "partial"}
            if dec.status == "executed" and p.get("then_analyse"):
                follow = await _review_after_save(state, p, dec, trace)
                if follow is not None:
                    return follow
            return {"pending": None, "pause_resolution": "answered", "trace": trace, "action_text": dec.text,
                    "action_outcome": "answered" if dec.status == "executed" else "partial"}
        await asyncio.to_thread(deps.actions.cancel_open, uid, p["action_id"], "dropped")
        if actions_mod.is_cancel_reply(text):        # 'no' / 'cancel' / 'never mind': answer directly, no new turn, no model
            return {"pending": None, "pause_resolution": "cancelled", "trace": trace, "action_text": actions_mod.CANCEL_TYPED_SENTENCE, "action_outcome": "cancelled"}
        return _drop(state, value, "dropped", trace)

    async def _resolve_action_slot(state: AgentState, p: Dict[str, Any], value: Dict[str, Any], typed: bool, expired: bool, wrong_id: bool,
                                   trace: List[Dict[str, Any]]) -> Dict[str, Any]:
        text = (value.get("text") or "").strip()
        if expired or wrong_id:
            if typed and expired:
                return _drop(state, value, "expired", trace)
            return {"pending": None, "pause_resolution": "expired", "outcome": "expired", "trace": trace,
                    "terminal_error": {"code": "pending_expired", "message": "That question has expired. Please ask again.", "retryable": False}}
        option_id = value.get("option_id")
        if typed and text and not actions_mod.is_cancel_word(text) and len(text.split()) > 3 and router_mod.keyword_route(text).intents:
            return _drop(state, value, "dropped", trace)         # an unrelated new request, not an answer
        return {"pending": None, "pause_resolution": "answered", "action_answer": {"text": text, "option_id": option_id}, "trace": trace}

    def _drop(state: AgentState, value: Dict[str, Any], why: str, trace: List[Dict[str, Any]]) -> Dict[str, Any]:
        """An unrelated (or too-late) typed message: forget the open question and run it as a new turn."""
        return {"pending": None, "pause_resolution": why, "message": (value.get("text") or "").strip(), "trace": trace,
                "resolved_answer": None, "route_kind": "restart"}

    def _match_option(p: Dict[str, Any], option_id: Optional[str], text: str) -> Optional[Dict[str, Any]]:
        opts = p.get("options", [])
        if option_id is not None:
            return next((o for o in opts if o["id"] == option_id), None)
        if not text or not opts:
            return None
        n = normalize(text)
        if n in ORDINALS and ORDINALS[n] < len(opts):
            return opts[ORDINALS[n]]
        for o in opts:
            keys = {normalize(o["id"]), normalize(o["label"]), normalize(o.get("sublabel") or "")} - {""}
            if n in keys:
                return o
        return None

    def after_ask(state: AgentState) -> str:
        if state.get("terminal_error"):
            return END
        if state.get("route_kind") == "restart":
            return "gate"
        if state.get("pending"):
            return "ask_user"
        if state.get("trade_choice"):
            return "trade_intent"
        if state.get("action_text"):
            return "action_reply"
        if state.get("action_answer"):
            return "propose_action"
        ra = state.get("resolved_answer")
        if ra:
            return "resolve_entities"
        return "slot_check"

    # ============================================================ 7 plan
    @traced("plan")
    async def plan(state: AgentState) -> Dict[str, Any]:
        ents = state.get("entities", {})
        symbols = [s["symbol"] for s in ents.get("stocks", [])]
        held = [h["symbol"] for h in state.get("holdings", [])]
        hz = state.get("horizon") or {}
        wanted = hz.get("buckets") or [] if hz.get("source") == "user_words" else []
        steps = build_steps(state.get("intents", []), symbols, held, state.get("step", 0), state.get("followup"),
                            trades=ents.get("trades") or [], horizons=wanted)
        side = (state.get("flags") or {}).get("card_side")
        if side:                                   # rule 10r: a question about only falls (or only rises) shows that side of the scores card
            steps = [{**s, "side": side} if s["tool"] == "probability" else s for s in steps]
        if set(state.get("intents", [])) & {"stock_overview", "decision_question"} and ents.get("others_not_shown", 0) and state.get("step", 0) == 0:
            steps.append({"tool": "portfolio", "symbol": None})
        return {"plan": {"steps": steps, "step_count": state.get("step", 0) + 1}}

    # ============================================================ 8 run_tools
    @traced("run_tools")
    async def run_tools(state: AgentState) -> Dict[str, Any]:
        steps = state["plan"]["steps"]
        fast = bool(set(state.get("intents", [])) and set(state["intents"]) <= FAST_INTENTS)
        step_no = state.get("step", 0) + 1
        resolver = await deps.resolver.get()

        async def one(i: int, s: Dict[str, Any]):
            try:
                res = await asyncio.wait_for(run_step(deps.tool_env, s, state["user_id"], fast), STEP_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                from .schema import ToolResult
                res = ToolResult(s["tool"], s.get("symbol"), {}, "error", None, "database", {}, "timeout")
            return i, res

        visible = {i for i, s in enumerate(steps) if s["tool"] in TOOL_LABELS}
        for i in sorted(visible):
            _emit(events.tool_status(step_no, _label(steps[i], resolver), "started"))
        tasks = [asyncio.ensure_future(one(i, s)) for i, s in enumerate(steps)]
        results: Dict[int, Any] = {}
        for fut in asyncio.as_completed(tasks):
            i, res = await fut
            results[i] = res
            if i in visible:
                _emit(events.tool_status(step_no, _label(steps[i], resolver), "failed" if res.status == "error" else "done"))
        ordered = [results[i].to_dict() for i in range(len(steps))]
        # Owner 2026-12-23: a highest-scores list shows each listed stock's scores-card move next to its score, so those stocks' stored
        # scores-card rows are read too (read only, in parallel, at most RANKED_PROB_MAX stocks).
        have = {r["symbol"] for r in ordered if r["tool"] == "probability"}
        listed = list(dict.fromkeys(row["symbol"] for r in ordered if r["tool"] == "ranked" for rows in (r["data"].get("lists") or {}).values() for row in rows))
        extra = [s_ for s_ in listed if s_ not in have][:config.RANKED_PROB_MAX]
        if extra:
            from .tools import tool_probability
            got = await asyncio.gather(*(asyncio.wait_for(tool_probability(deps.tool_env, s_), STEP_TIMEOUT_SECONDS) for s_ in extra), return_exceptions=True)
            # only rows that exist are added: a listed stock with none (or under review) simply shows no move, and adds no limits line
            ordered += [g.to_dict() for g in got if not isinstance(g, BaseException) and g.status in ("fresh", "stale")]
        budget = dict(state.get("budget", {}))
        budget["db_reads"] = budget.get("db_reads", 0) + sum(r["cost"].get("db_reads", 0) for r in ordered)
        budget["external_calls"] = budget.get("external_calls", 0) + sum(r["cost"].get("external_calls", 0) for r in ordered)
        return {"step_results": ordered, "budget": budget}

    def _label(step: Dict[str, Any], resolver: EntityResolver) -> str:
        base = TOOL_LABELS[step["tool"]]
        return base if not step.get("symbol") else base[:-3] + f" for {resolver.display(step['symbol'])}..."

    def after_tools(state: AgentState) -> str:
        return "fallbacks" if any(needs_fallback(r) for r in state.get("step_results", [])) else "annotate"

    # ============================================================ 9 fallbacks
    @traced("fallbacks")
    async def fallbacks(state: AgentState) -> Dict[str, Any]:
        fast = bool(set(state.get("intents", [])) <= FAST_INTENTS)
        step_no = state.get("step", 0) + 1
        needing = [r for r in state["step_results"] if needs_fallback(r)]
        for r in needing:
            _emit(events.tool_status(step_no, "Trying another source...", "started"))
        token = CURRENT_USER.set(state.get("user_id"))      # the live news client's per-user cap reads this
        try:
            updated, used = await run_fallbacks(deps.fallback_env, state["step_results"], list(state.get("tool_results", [])), fast)
        finally:
            CURRENT_USER.reset(token)
        for e in used:
            _emit(events.tool_status(step_no, "Trying another source...", "done" if e["final"] in ("recovered", "second_source") else "failed"))
        return {"step_results": updated, "fallbacks_used": list(state.get("fallbacks_used", [])) + used}

    # ============================================================ 10 annotate
    @traced("annotate")
    async def annotate(state: AgentState) -> Dict[str, Any]:
        results = list(state.get("step_results", []))
        new_facts, new_gaps = build_facts(results)
        all_facts = merge_facts(state.get("facts", []), new_facts)
        gaps = list(state.get("gaps", []))
        for g in new_gaps:
            if g not in gaps:
                gaps.append(g)
        # A live news refresh that failed (allowance used up, refused, breaker open, timeout) is a labelled gap, so the
        # answer says news could not be refreshed even when Twitter or stored news still answered.
        for e in state.get("fallbacks_used", []):
            if e.get("tool") == "news":
                bad = next((t for t in e.get("tried", []) if t.get("source") == "live_news" and t.get("outcome") == "failed"), None)
                if bad:
                    g = gap("news_not_refreshed", "news", e.get("symbol"), templates.news_reason_words(bad.get("reason")))
                    if g not in gaps:
                        gaps.append(g)
        context = set()
        if set(state.get("intents", [])) & {"stock_overview", "decision_question", "compare", "portfolio_review", "pattern"}:
            context.add("horizon")
        match = deps.cards.match(facts_from_dicts(all_facts), context)
        ents = state.get("entities", {})
        flags = dict(state.get("flags", {}))
        return {"tool_results": list(state.get("tool_results", [])) + results, "facts": all_facts, "gaps": gaps,
                "cards": match.cards, "missing_cards": match.missing_cards, "flags": flags}

    # ============================================================ 11 loop_check
    @traced("loop_check")
    async def loop_check(state: AgentState) -> Dict[str, Any]:
        step = state.get("step", 0) + 1
        gaps = list(state.get("gaps", []))
        follow = None
        if deps.loop_policy:
            follow = deps.loop_policy(state)
        elif "portfolio_review" in state.get("intents", []) and step == 1:
            rows = [f for f in state.get("facts", []) if f["tool"] == "portfolio" and f["field"] == "overall_score" and f["value"] is not None]
            rows.sort(key=lambda f: f["value"])
            syms = [f["symbol"] for f in rows[:3]]
            follow = {"symbols": syms} if syms else None
        started = datetime.fromisoformat(state["started_at"])
        if follow and step >= deps.max_steps:
            gaps.append(gap("step_limit_reached"))
            follow = None
        elif follow and (_now(deps) - started).total_seconds() > deps.turn_deadline_seconds:
            gaps.append(gap("turn_deadline_reached"))
            follow = None
        return {"step": step, "more_data": bool(follow), "followup": follow, "gaps": gaps}

    def after_loop(state: AgentState) -> str:
        return "plan" if state.get("more_data") else "build_blocks"


    # ============================================================ 11b build_blocks (code; spec/agent.md 15.9)
    def _block_ctx(state: AgentState, resolver: EntityResolver) -> blocks_mod.BlockContext:
        hz = state.get("horizon") or {}
        stocks = [{"symbol": s["symbol"], "name": s["name"]} for s in state.get("entities", {}).get("stocks", [])]
        return blocks_mod.BlockContext(facts=state.get("facts", []), stocks=stocks, periods=hz.get("buckets") or [], period_source=hz.get("source", "default"),
                                       cards=state.get("cards", []), depth=state.get("depth", "default"), display=resolver.display)

    def _ranked_periods(state: AgentState) -> List[str]:
        hz = state.get("horizon") or {}
        return [b for b in (hz.get("buckets") or []) if hz.get("source") == "user_words"] or ["short", "medium", "long"]

    def _effective_intents(state: AgentState) -> List[str]:
        symbols = state.get("entities", {}).get("stocks", [])
        return [i for i in state.get("intents", []) if not (i == "ranked_list" and symbols)]

    @traced("build_blocks")
    async def build_blocks_node(state: AgentState) -> Dict[str, Any]:
        """Answer blocks from the facts of the turn, in importance order. Not every route builds blocks: fixed messages, education and the
        action branch never reach this node, and the data-less intents (sector, past performance) keep their fixed sentence."""
        if state.get("route_kind") != "stock":
            return {}
        flags = state.get("flags", {})
        wf = answer_mod.pick_workflow(_effective_intents(state), bool(flags.get("asks_to_act")), bool(state.get("router", {}).get("uses_my_stock")))
        if flags.get("ranked_detail") and wf is not None:
            wf = "ranked_detail"
        if wf is None:
            return {}
        resolver = await deps.resolver.get()
        ctx = _block_ctx(state, resolver)
        depth = state.get("depth", "default") if wf in answer_mod.DEEPABLE else "default"
        ctx.depth = depth
        fl = state.get("flags") or {}
        built = answer_mod.build_blocks(wf, ctx, depth, _ranked_periods(state), wants=fl.get("wants") or [],
                                        forecast=bool(fl.get("asks_forecast") or fl.get("card_side")))
        blocks = answer_mod.limit_blocks(built.blocks, depth, wf)
        missing = list(state.get("missing_cards", []))
        for m in built.missing_cards:
            if not any(x.get("field") == m["field"] and x.get("tool") == m["tool"] for x in missing):
                missing.append(m)
        return {"workflow": wf, "depth": depth, "blocks": blocks, "block_traces": {b["id"]: built.traces.get(b["id"], []) for b in blocks}, "missing_cards": missing}

    # Owner 2026-12-23: a stock answer opens with ONE code-built line ("Belrise: Okayish for all three periods.") and the blocks carry the
    # rest, so the writer model only words compare and portfolio answers.
    _WRITER_WORKFLOWS = frozenset({"compare_stocks", "portfolio_review"}) | (
        frozenset({"stock_overview", "stock_decision", "my_stock"}) if deps.stock_writer else frozenset())

    def _summary_inputs(state: AgentState, resolver: EntityResolver):
        ctx = _block_ctx(state, resolver)
        hz = state.get("horizon") or {}
        periods_asked = [b for b in (hz.get("buckets") or []) if hz.get("source") in ("user_words", "holding", "profile")]
        return ctx, periods_asked

    def _code_summary(state: AgentState, resolver: EntityResolver) -> str:
        ctx, periods_asked = _summary_inputs(state, resolver)
        stocks = [{"symbol": s["symbol"], "name": s["name"]} for s in state.get("entities", {}).get("stocks", [])]
        return answer_mod.code_summary(state["workflow"], ctx, stocks, state.get("blocks", []), state.get("gaps", []), periods_asked, _ranked_periods(state))

    def _decorate_summary(state: AgentState, text: str) -> str:
        """The fixed first sentences added in code (rules 10g and 10h) and the answer-prefix notes, around the summary."""
        flags = state.get("flags", {})
        if state.get("workflow") in ("stock_decision", "my_stock") or flags.get("asks_to_act"):
            text = templates.with_decision_line(text)
        if flags.get("pattern_missing"):
            text = templates.PATTERN_NOT_BUILT_LINE + "\n\n" + text
        if flags.get("asks_forecast"):
            text = templates.with_forecast_sentence(text)
        return _with_prefix(state, text)

    _LEAD_WORKFLOWS = frozenset({"stock_overview", "stock_decision", "my_stock"})

    async def _compose_lead(state: AgentState, resolver: EntityResolver) -> Optional[Dict[str, Any]]:
        """Owner 2026-12-24: answer first (with the scores card's numbers), the cards, then short points. None = no scores card for this
        stock, so the older summary path runs."""
        stocks = state.get("entities", {}).get("stocks", [])
        if not stocks:
            return None
        ctx, periods_asked = _summary_inputs(state, resolver)
        sym, name = stocks[0]["symbol"], resolver.display(stocks[0]["symbol"]) if hasattr(resolver, "display") else stocks[0]["name"]
        name = stocks[0].get("name") or name
        asked = list(dict.fromkeys(periods_asked))
        # two or more periods asked ("all 3 periods") = the general picture over those; one = lead with it; none = over all three
        slots = lead_mod.slots_for(ctx, sym, asked if len(asked) >= 2 else lead_mod.PERIODS)
        period = lead_mod.pick_period(asked if len(asked) == 1 else [], slots)
        if not period and not lead_mod.general_periods(slots):
            return None
        bands = {}
        for p in lead_mod.PERIODS:
            c = blocks_mod._score_cell(blocks_mod._score_fact(ctx, "overall", p, sym))
            if c.get("score") is not None and c.get("band"):
                bands[blocks_mod.PERIOD_NAME[p]] = {"Red": "weak", "Amber": "okayish", "Green": "strong"}.get(c["band"], "")
        if period:
            band_word = bands.get(blocks_mod.PERIOD_NAME[period])
        else:       # no period named: one word when the three agree, else each period's word
            words = [bands.get(blocks_mod.PERIOD_NAME[p]) for p in lead_mod.PERIODS if bands.get(blocks_mod.PERIOD_NAME[p])]
            band_word = (f"{words[0]} for all three periods" if len(words) == 3 and len(set(words)) == 1 else
                         ", ".join(f"{w} for {lead_mod.DURATION[p]}" for p, w in zip(lead_mod.PERIODS, [bands.get(blocks_mod.PERIOD_NAME[p]) for p in lead_mod.PERIODS]) if w)) or None
        flags = state.get("flags", {})
        decision = state.get("workflow") in ("stock_decision", "my_stock") or bool(flags.get("asks_to_act"))
        answer = points = None
        models_used = list(state.get("models_used", []))
        budget = dict(state.get("budget", {}))
        reasons: List[str] = []
        if deps.lead_writer and flags.get("writer_unavailable") != "rate_limited":
            view = lead_mod.writer_view(name, slots, period, bands, decision, bool(flags.get("asks_forecast")))
            window = [m for m in state.get("context", {}).get("messages", [])][-config.WRITER_WINDOW_MESSAGES:]
            user_msg = prompts.build_lead_user_message(state["message"], view, state.get("context", {}).get("summary", ""))
            msgs = _alternate([{"role": m["role"], "content": m["text"]} for m in window] + [{"role": "user", "content": user_msg}])
            req = LLMRequest(role="writer", system=prompts.LEAD_SYSTEM, messages=msgs, max_tokens=config.WRITER_MAX_TOKENS_SUMMARY,
                             reasoning_effort=config.WRITER_REASONING_EFFORT, timeout_s=config.WRITER_MODEL_TIMEOUT_SECONDS,
                             meta={"lead": True, "view": view, "question": state["message"], "workflow": state.get("workflow")})
            names = _protected_names(state, resolver) + [s_["symbol"] for s_ in stocks]
            # Generate, check, and on a refusal ONE more try with the reasons in plain words (owner 2026-12-24: the writer decides the words;
            # the code-built text is the last resort, not the usual answer). The checks are the same on both tries.
            for attempt in range(1 + config.LEAD_WRITER_RETRIES):
                try:
                    res = await deps.models.complex_writer.complete(req, start=0)
                except ModelError as e:
                    models_used.append({"role": "writer", "model": None, "outcome": "all_failed"})
                    reasons = [f"model:{getattr(e, 'reason', 'error')}"]
                    break
                budget["tokens_in"] = budget.get("tokens_in", 0) + res.response.tokens_in
                budget["tokens_out"] = budget.get("tokens_out", 0) + res.response.tokens_out
                models_used.append({"role": "writer", "model": res.response.model, "attempts": res.attempts, "try": attempt + 1})
                parsed = lead_mod.parse_writer(res.response.text)
                reasons = lead_mod.check(parsed[0], parsed[1], slots, names, state["message"], name, period, ticker=sym) if parsed else ["shape"]
                if not reasons:
                    answer = lead_mod.fill(parsed[0], slots)
                    points = [lead_mod.fill(x, slots) for x in parsed[1]]
                    break
                logger.warning("lead writer text rejected (try %d): %s", attempt + 1, reasons[:4])
                logger.debug("lead writer rejected text: %s", (res.response.text or "")[:400])
                msgs = _alternate(msgs + [{"role": "assistant", "content": res.response.text or ""},
                                          {"role": "user", "content": lead_mod.retry_note(reasons, name, period)}])
                req = LLMRequest(role=req.role, system=req.system, messages=msgs, max_tokens=req.max_tokens, reasoning_effort=req.reasoning_effort,
                                 timeout_s=req.timeout_s, meta={**(req.meta or {}), "retry": attempt + 1})
        if answer is None:
            answer = lead_mod.code_answer(name, slots, period)
            points = lead_mod.code_points(slots, period, band_word)
        if not answer:
            return None
        if flags.get("card_side"):
            note = lead_mod.page_side_note(ctx, sym, name, [period] if period else lead_mod.general_periods(slots))
            if note:
                answer = answer.rstrip() + " " + note
        return {"draft": _decorate_summary(state, answer), "writer_raw": "", "compose_failed": False, "lead_verified": True, "lead_points": points or [],
                "budget": budget, "models_used": models_used,
                "verifier": {"passed": True, "repaired": False, "repairs": [], "issue_codes": reasons}}

    async def _compose_v3(state: AgentState) -> Dict[str, Any]:
        wf = state["workflow"]
        resolver = await deps.resolver.get()
        # The old digit-free summary writer for stock answers (deps.stock_writer) is kept for its safety tests; the new shape runs otherwise.
        if wf in _LEAD_WORKFLOWS and state.get("depth", "default") != "deep" and (deps.lead_writer or not deps.stock_writer):
            led = await _compose_lead(state, resolver)
            if led is not None:
                return led
        facts = state.get("facts", [])
        has_scores = any(f["tool"] in ("scores", "portfolio_health", "portfolio") and f.get("value") is not None and f["status"] not in ("missing", "under_review") for f in facts)
        if wf not in _WRITER_WORKFLOWS or not has_scores:
            return {"draft": _decorate_summary(state, _code_summary(state, resolver)), "compose_failed": False, **({} if state.get("blocks") else {"outcome": "partial"})}
        ctx, periods_asked = _summary_inputs(state, resolver)
        stocks = [{"symbol": s["symbol"], "name": s["name"]} for s in state.get("entities", {}).get("stocks", [])]
        view = answer_mod.words_view(wf, ctx, stocks, periods_asked)
        notes = [n for n in _notes(state, resolver) if not n.startswith(("These are facts about the user's own closed", "For a trade where", "Several closed"))]
        notes = [n for n in notes if "closed trades" not in n]
        if state.get("shorter_note"):
            notes.append("Your last try had long sentences. Use short sentences: at most 15 words each, one sentence for each period, about 35 words in all.")
        max_words = answer_mod.SUMMARY_MAX_WORDS_DEEP if state.get("depth") == "deep" else answer_mod.SUMMARY_MAX_WORDS
        window = [m for m in state.get("context", {}).get("messages", [])][-config.WRITER_WINDOW_MESSAGES:]
        user_msg = prompts.build_summary_user_message(state["message"], view, state.get("horizon") or {}, notes, state.get("context", {}).get("summary", ""))
        msgs = _alternate([{"role": m["role"], "content": m["text"]} for m in window] + [{"role": "user", "content": user_msg}])
        req = LLMRequest(role="writer", system=prompts.summary_system(max_words), messages=msgs, max_tokens=config.WRITER_MAX_TOKENS_SUMMARY, reasoning_effort=config.WRITER_REASONING_EFFORT,
                         timeout_s=config.WRITER_MODEL_TIMEOUT_SECONDS,
                         meta={"facts": facts, "cards": state.get("cards", []), "gaps": state.get("gaps", []), "intents": state.get("intents", []), "question": state["message"],
                               "attempt": state.get("compose_attempt", 0), "notes": notes, "view": view, "v3": True, "workflow": wf, "max_words": max_words})
        try:
            res = await deps.models.complex_writer.complete(req, start=state.get("compose_attempt", 0))
        except ModelError as e:
            return {"compose_failed": True, "flags": {**state.get("flags", {}), "writer_unavailable": getattr(e, "reason", "error")},
                    "models_used": list(state.get("models_used", [])) + [{"role": "writer", "model": None, "outcome": "all_failed"}]}
        budget = dict(state.get("budget", {}))
        budget["tokens_in"] = budget.get("tokens_in", 0) + res.response.tokens_in
        budget["tokens_out"] = budget.get("tokens_out", 0) + res.response.tokens_out
        return {"draft": _decorate_summary(state, res.response.text.strip()), "writer_raw": res.response.text.strip(), "compose_failed": False, "budget": budget,
                "flags": {**state.get("flags", {}), "writer_unavailable": ""},
                "models_used": list(state.get("models_used", [])) + [{"role": "writer", "model": res.response.model, "attempts": res.attempts}]}

    def _assemble(state: AgentState, resolver: EntityResolver, summary: str, busy: bool) -> Dict[str, Any]:
        """Parts 2 to 5 of the answer anatomy, from code. Blocks that do not match their facts, or whose authored text holds banned wording,
        are dropped here (spec 15.2, items 4 and 5) and the limits line says so."""
        from .blocks import trace_mismatches, wording_hits
        wf, depth = state["workflow"], state.get("depth", "default")
        facts_by_id = {f["id"]: f for f in state.get("facts", [])}
        protected = _protected_names(state, resolver)
        kept, dropped = [], []
        for b in state.get("blocks", []):
            bad = trace_mismatches(b, state.get("block_traces", {}).get(b["id"], []), facts_by_id)
            hits = wording_hits(b, protected)
            if bad or hits:
                dropped.append(b["id"])
                logger.warning("block %s dropped (%s) %s", b["type"], "trace" if bad else "wording", (bad or hits)[:2])
            else:
                kept.append(b)
        ctx = _block_ctx(state, resolver)
        items = answer_mod.meaning_items(kept, ctx, depth)
        gaps = list(state.get("gaps", []))
        if any(e.get("tool") == "price" and e.get("final") != "recovered" for e in state.get("fallbacks_used", [])):
            gaps.append(gap("price_live_failed", "price"))             # the last stored price is shown: say so (the answer still carries its date)
        if wf == "market_view" and not any(g["code"] == "nifty_history_not_stored" for g in gaps):
            gaps.append(gap("nifty_history_not_stored", "market"))
        if wf != "stock_news" and not any(b["type"] == "news_list" for b in kept):
            # design review 2026-12-23 (H3): the news note only when the answer is about news or shows news
            gaps = [g for g in gaps if g["code"] != "news_not_refreshed"]
        limits = answer_mod.limits_text(gaps, kept, dropped, busy, templates.unavailable_sentence, templates.GAP_SENTENCES)
        explain = None
        for b in kept:
            if b["type"] == "driver_list":
                for r in b["data"]["rows"]:
                    cid = blocks_mod.PILLAR_CARD.get(r["key"])
                    if cid and ctx.meanings.name(cid):
                        explain = (cid, ctx.meanings.name(cid))
                        break
            if b["type"] == "compare_grid" and not explain:
                for r in b["data"]["rows"]:
                    cid = blocks_mod.PILLAR_CARD.get(r["key"])
                    if cid and ctx.meanings.name(cid):
                        explain = (cid, ctx.meanings.name(cid))
                        break
            if explain:
                break
        chips = answer_mod.build_chips(wf, ctx, kept, depth, [i for i in state.get("intents", [])], _ranked_periods(state), explain, can_alert=deps.actions is not None,
                                       ranked_ctx=(state.get("flags") or {}).get("ranked_detail"))
        as_of = answer_mod.answer_as_of(kept)
        # A decision answer that already opens with "Ask AI cannot advise whether to act on a stock." does not repeat it as the generic line (owner, 2026-12-21).
        # Owner 2026-12-23 (answers readable in 3-5 seconds): no not-advice line on top and no "What this means" section; the
        # app's footer carries "Data <date> · Not advice", and a whether-to-act question still opens with the can't-advise line.
        advice = ""
        ans = answer_mod.Answer(summary, advice, kept, "", limits, chips, wf, depth, as_of)
        return {"answer": {"summary": ans.summary, "advice": ans.advice, "blocks": ans.blocks, "meaning": ans.meaning, "limits": ans.limits, "chips": ans.chips,
                           "workflow": wf, "depth": depth, "data_as_of": ans.data_as_of}, "blocks": kept, "blocks_dropped": dropped}

    # ============================================================ 12 compose
    @traced("compose")
    async def compose(state: AgentState) -> Dict[str, Any]:
        if state.get("workflow"):
            return await _compose_v3(state)
        intents = state.get("intents", [])
        facts = state.get("facts", [])
        resolver = await deps.resolver.get()
        names = {s["symbol"]: s["name"] for s in state.get("entities", {}).get("stocks", [])}
        symbols = [s["symbol"] for s in state.get("entities", {}).get("stocks", [])]

        if intents and set(intents) <= set(UNAVAILABLE_ONLY):
            sentences = sorted({templates.unavailable_sentence(g["code"].split(":", 1)[1]) for g in state.get("gaps", []) if g["code"].startswith("unavailable:")})
            return {"draft": _with_prefix(state, " ".join(sentences) or "That information is not available yet."), "outcome": "partial"}
        if intents == ["market"]:
            market_text = templates.market_answer(facts, state.get("gaps", []))
            if state.get("flags", {}).get("asks_to_act"):
                market_text = templates.with_decision_line(market_text)
            return {"draft": _with_prefix(state, market_text), "outcome": "partial"}
        if "ranked_list" in intents and set(intents) <= {"ranked_list", "decision_question", "stock_overview"} and not symbols:
            hz = (state.get("horizon") or {})
            order = [b for b in (hz.get("buckets") or []) if hz.get("source") == "user_words"] or ["short", "medium", "long"]
            has_rows = any(f["tool"] == "ranked" and f["value"] is not None for f in facts)
            return {"draft": _with_prefix(state, templates.ranked_answer(facts, order, resolver.display)), "outcome": "answered" if has_rows else "partial"}
        if intents == ["trade_review"] and not any(f["tool"] in ("trade_facts", "impulse") for f in facts):
            failed = any(g["code"].startswith("tool_error:") for g in state.get("gaps", []))
            return {"draft": _with_prefix(state, templates.TRADE_REVIEW_FAILED if failed else templates.TRADE_NOT_FOUND), "outcome": "partial"}
        if intents == ["price"] and symbols:
            lines = [templates.price_answer(s, names.get(s, s), facts, state.get("gaps", []), state.get("fallbacks_used", [])) for s in symbols]
            return {"draft": _with_prefix(state, "\n\n".join(lines)), "outcome": "answered"}
        if not any(f["value"] is not None for f in facts):
            return {"compose_failed": True}

        complex_ = bool(set(intents) & config.COMPLEX_INTENTS)
        chain = deps.models.complex_writer if complex_ else deps.models.simple_writer
        system = prompts.WRITER_SYSTEM if complex_ else prompts.WRITER_SIMPLE_SYSTEM
        notes = _notes(state, resolver)
        window = [m for m in state.get("context", {}).get("messages", [])][-config.WRITER_WINDOW_MESSAGES:]
        user_msg = prompts.build_writer_user_message(state["message"], facts, state.get("cards", []), state.get("gaps", []),
                                                     state.get("horizon") or {}, notes, state.get("context", {}).get("summary", ""))
        msgs = _alternate([{"role": m["role"], "content": m["text"]} for m in window] + [{"role": "user", "content": user_msg}])
        req = LLMRequest(role="writer", system=system, messages=msgs, max_tokens=config.WRITER_MAX_TOKENS_COMPLEX if complex_ else config.WRITER_MAX_TOKENS_SIMPLE,
                         reasoning_effort=config.WRITER_REASONING_EFFORT,
                         timeout_s=config.WRITER_MODEL_TIMEOUT_SECONDS, meta={"facts": facts, "cards": state.get("cards", []), "gaps": state.get("gaps", []),
                                                                               "intents": intents, "question": state["message"], "attempt": state.get("compose_attempt", 0),
                                                                               "notes": notes})
        try:
            res = await chain.complete(req, start=state.get("compose_attempt", 0))
        except ModelError as e:
            # The provider was rate limited or down: remembered so the fallback can say so (rule 10h) and skip a pointless second call.
            return {"compose_failed": True, "flags": {**state.get("flags", {}), "writer_unavailable": getattr(e, "reason", "error")}, "models_used": list(state.get("models_used", [])) + [{"role": "writer", "model": None, "outcome": "all_failed"}]}
        budget = dict(state.get("budget", {}))
        budget["tokens_in"] = budget.get("tokens_in", 0) + res.response.tokens_in
        budget["tokens_out"] = budget.get("tokens_out", 0) + res.response.tokens_out
        text = _ensure_gap_statements(state, res.response.text)
        if "decision_question" in intents or state.get("flags", {}).get("asks_to_act"):
            text = templates.with_decision_line(text)           # M2: Ask AI cannot advise whether to act, said first in code
        text = _name_trade_stocks(state, text)
        if state.get("flags", {}).get("asks_forecast"):
            text = templates.with_forecast_sentence(text)       # rule 10h: said in code, whatever the writer wrote
        return {"draft": _with_prefix(state, text), "compose_failed": False, "budget": budget, "flags": {**state.get("flags", {}), "writer_unavailable": ""},
                "models_used": list(state.get("models_used", [])) + [{"role": "writer", "model": res.response.model, "attempts": res.attempts}]}

    def _name_trade_stocks(state: AgentState, text: str) -> str:
        """M4: a trade review's first line names the stock(s) it is about, added in code when the writer's first line does not."""
        if state.get("intents") != ["trade_review"]:
            return text
        names = [s["name"] for s in state.get("entities", {}).get("stocks", []) if s.get("name")]
        if not names or any(n.lower() in text.split("\n", 1)[0].lower() for n in names):
            return text
        return f"Closed trade review for {', '.join(names)}.\n\n{text}"

    def _ensure_gap_statements(state: AgentState, text: str) -> str:
        """The user must be told when live news could not be refreshed: if the writer left it out, add the plain sentence."""
        if any(g["code"] == "news_not_refreshed" for g in state.get("gaps", [])) and "could not be refreshed" not in text.lower():
            return text.rstrip() + "\n\n" + templates.GAP_SENTENCES["news_not_refreshed"]
        return text

    def _alternate(msgs: List[Dict[str, str]]) -> List[Dict[str, str]]:
        out: List[Dict[str, str]] = []
        for m in msgs:
            if not out and m["role"] != "user":
                continue
            if out and out[-1]["role"] == m["role"]:
                out[-1] = {"role": m["role"], "content": out[-1]["content"] + "\n\n" + m["content"]}
            else:
                out.append(dict(m))
        return out

    def _is_alias(resolver: EntityResolver, entry: Dict[str, Any]) -> bool:
        """True when the phrase the user wrote is not the symbol or the company's own name (an old name such as Zomato for Eternal)."""
        known = {normalize(entry["symbol"]), normalize(entry.get("name") or ""), normalize(resolver.name_of(entry["symbol"]) or "")} - {""}
        return normalize(entry["phrase"]) not in known

    def _notes(state: AgentState, resolver: EntityResolver) -> List[str]:
        notes: List[str] = []
        ents = state.get("entities", {})
        if ents.get("others_not_shown"):
            notes.append(f"The user holds {ents['others_not_shown']} more holdings that are not covered; offer to look at them.")
        if state.get("flags", {}).get("guarantee"):
            notes.append("The user asked for a guarantee: say plainly that no one can know.")
        if state.get("horizon", {}) and state["horizon"].get("beyond_12_months"):
            notes.append("The user asked beyond 12 months: read it as Long and say 12 months is the longest period covered.")
        for s_ in ents.get("stocks", []):
            if s_.get("phrase") and (s_.get("assumed") or _is_alias(resolver, s_)):
                notes.append(f'The user wrote "{s_["phrase"]}"; this is {s_["symbol"]} ({s_["name"]}). All facts below are about it.')
        if "trade_review" in state.get("intents", []):
            many = len(ents.get("trades") or []) > 1
            notes.append("These are facts about the user's own closed trades, profit or loss alike. Describe them: when the trade started and ended, how long it was "
                         "held and its holding period, the gain or loss from the user's own prices, how the technical score read on the purchase and sale dates, "
                         "and how far up the range of daily closes the sale price was (and where the purchase sat). Say what each number means in plain words. "
                         "Never judge the user or say what they should have done; this is not advice and not a forecast. "
                         "Where an Impulse Analyzer result is given (losing trades only), say what it compared and what it does not mean. Use only the facts given.")
            if any(f.get("field") == "price_range_check" for f in state.get("facts", [])):
                notes.append("For a trade where a saved price is outside the recorded price range: say plainly that the saved price is outside the price range "
                             "recorded for that period and that saved prices may differ from market prices. Do not describe where the price sat in the range "
                             "(never say bottom or top of the range).")
            if many:
                notes.append("Several closed trades are given: one short block each, then offer to go deeper on one of them.")
        if state.get("flags", {}).get("asks_forecast"):
            notes.append("The user asks how likely a price is to rise or fall. Ask AI cannot forecast: this is said in the first sentence by the system, "
                         "so do not repeat it and do not say or imply what the price will do. If scores card facts are given (tool probability), "
                         "say in words what happened in similar past cases for the holding period the user stated: whether the price rose or fell "
                         "at some point, and how often that reading came true before. Then give the overall score for that period with its band.")
        for g in state.get("gaps", []):
            if g["code"] == "step_limit_reached":
                notes.append("The agent stopped gathering more data; say the picture may be incomplete.")
        return notes

    # ============================================================ 13 verify
    @traced("verify")
    async def verify_node(state: AgentState) -> Dict[str, Any]:
        if state.get("workflow"):
            return await _verify_v3(state)
        resolver = await deps.resolver.get()
        facts = facts_from_dicts(state.get("facts", []))
        names = {s["symbol"]: s["name"] for s in state.get("entities", {}).get("stocks", [])}
        draft = state.get("draft", "")
        attempt_failed = state.get("compose_failed", False)
        out: Dict[str, Any] = {}
        if not attempt_failed:
            ctx = VerifierContext(facts, state.get("message", ""), _protected_names(state, resolver),
                                  deps.cards.reference_numbers([c["card_id"] for c in state.get("cards", [])]) +
                                  [c.get("what_it_is", "") + " " + c.get("usually_implies", "") for c in state.get("cards", [])])
            res = verify(draft, ctx)
            out["verifier"] = res.to_dict() | {"issue_codes": issue_codes(res)}
            if res.passed:
                out["draft"] = res.text
                out.setdefault("outcome", state.get("outcome") or _outcome(state))
                return out
        busy = state.get("flags", {}).get("writer_unavailable") or ""
        if state.get("regenerations", 0) < config.VERIFIER_MAX_REGENERATIONS and _can_regenerate(state) and busy != "rate_limited":
            out["regenerations"] = state.get("regenerations", 0) + 1
            out["compose_attempt"] = state.get("compose_attempt", 0) + 1
            out["compose_failed"] = False
            return out
        safe = templates.safe_template(state.get("facts", []), names, state.get("gaps", []), cards=state.get("cards"),
                                       horizon=state.get("horizon"), intents=state.get("intents"),
                                       asks_forecast=bool(state.get("flags", {}).get("asks_forecast")), model_busy=(busy == "rate_limited"))
        if state.get("flags", {}).get("asks_to_act") and "decision_question" not in (state.get("intents") or []):
            safe = templates.with_decision_line(safe)
        out.update({"draft": safe, "safe_template_used": True, "compose_failed": False, "outcome": "partial"})
        return out


    async def _verify_v3(state: AgentState) -> Dict[str, Any]:
        """Verify and assemble a v3 answer (spec/agent.md 15.2): the summary must hold no digit (a sentence that does is dropped in code, never
        costing a regeneration) and pass the banned-wording and horizon checks; the blocks are checked against their facts; then the fixed parts
        are built. When the writer failed twice, or nothing is left of the summary, the code-built verdict takes its place (same anatomy)."""
        resolver = await deps.resolver.get()
        facts = facts_from_dicts(state.get("facts", []))
        names = _protected_names(state, resolver) + [s_["symbol"] for s_ in state.get("entities", {}).get("stocks", [])]
        wf = state["workflow"]
        flags = state.get("flags", {})
        busy_reason = flags.get("writer_unavailable") or ""
        if state.get("lead_verified"):
            # agent/lead.py: the words were checked there and every number was copied from a fact by code. Only the wording scan runs again.
            summary = state.get("draft", "")
            asm = _assemble(state, resolver, summary, busy_reason == "rate_limited")
            pts = [x for x in state.get("lead_points", []) if not find_banned_wording(x, names, state.get("message", ""))]
            asm["answer"]["meaning"] = lead_mod.points_text(pts)
            out = dict(asm)
            out.update({"draft": summary, "compose_failed": False, "safe_template_used": False,
                        "outcome": state.get("outcome") or _outcome({**state, "safe_template_used": False}),
                        "verifier": {**(state.get("verifier") or {}), "passed": True, "blocks_dropped": asm["blocks_dropped"]}})
            return out
        out: Dict[str, Any] = {}
        summary: Optional[str] = None
        emptied = False
        repairs: List[Dict[str, Any]] = []
        codes: List[str] = []
        if not state.get("compose_failed", False):
            raw = state.get("writer_raw") or ""
            if raw:       # the model's own words are cleaned BEFORE the fixed sentences are added around them
                text, repairs = repair_prose(raw, names, strict=True)
                text = split_semicolons(text)
                cap = answer_mod.SUMMARY_MAX_WORDS_DEEP if state.get("depth") == "deep" else answer_mod.SUMMARY_MAX_WORDS
                if (long_sentences(text) or len(text.split()) > cap) and wf in _WRITER_WORKFLOWS and busy_reason != "rate_limited" \
                        and state.get("regenerations", 0) < config.VERIFIER_MAX_REGENERATIONS and text.strip():
                    # long sentences or too many words: the single existing regeneration, with a 'shorter sentences' note (never the safe template for length)
                    return {"regenerations": state.get("regenerations", 0) + 1, "compose_attempt": state.get("compose_attempt", 0) + 1, "compose_failed": False,
                            "shorter_note": True, "verifier": {"passed": False, "repaired": True, "repairs": repairs, "issue_codes": ["sentence_too_long"]}}
                text = _decorate_summary(state, text) if text.strip() else ""
            else:
                text, repairs = state.get("draft", ""), []
            words = text.split()
            limit = int((answer_mod.SUMMARY_MAX_WORDS_DEEP if state.get("depth") == "deep" else answer_mod.SUMMARY_MAX_WORDS) * 1.5)
            if wf in _WRITER_WORKFLOWS and len(words) > limit:       # a rambling writer: whole sentences are dropped from the end, the first stays
                kept_s = []
                for seg in re.findall(r".*?(?:[.!?]+(?=\s|$)|$)\s*", text, flags=re.DOTALL):
                    if seg.strip() and (not kept_s or len(" ".join(kept_s + [seg]).split()) <= limit):
                        kept_s.append(seg.strip())
                text = " ".join(kept_s)
                repairs.append({"type": "trim_summary"})
            emptied = not text.strip()
            if text.strip():
                ctx = VerifierContext(facts, state.get("message", ""), names, deps.cards.reference_numbers([c["card_id"] for c in state.get("cards", [])]))
                res = verify(text, ctx)
                codes = [c for c in issue_codes(res) if c != "missing_as_of"]      # dates live in the blocks in v3, so this soft note is moot
                if res.passed:
                    summary = res.text
                repairs += list(res.repairs)
            out["verifier"] = {"passed": summary is not None, "repaired": bool(repairs), "repairs": repairs, "issue_codes": codes + (["prose_digit"] if any("prose_digit" in str(r.get("codes")) for r in repairs) else [])}
        can_regen = (wf in _WRITER_WORKFLOWS and busy_reason != "rate_limited" and state.get("regenerations", 0) < config.VERIFIER_MAX_REGENERATIONS
                     and not (not state.get("compose_failed", False) and emptied and any(r.get("type") == "drop_sentence" for r in repairs)))      # a digit problem never costs a regeneration
        if summary is None and can_regen and bool(state.get("facts")):
            return {"regenerations": state.get("regenerations", 0) + 1, "compose_attempt": state.get("compose_attempt", 0) + 1, "compose_failed": False,
                    "verifier": out.get("verifier", {})}
        safe = False
        if summary is None:
            summary = _decorate_summary(state, _code_summary(state, resolver))
            safe = wf in _WRITER_WORKFLOWS
        asm = _assemble(state, resolver, summary, busy_reason == "rate_limited")
        ans = asm["answer"]
        # last gate on every sentence part: no digit, no banned wording (all code-built, so a hit is a bug, and the part is withheld rather than shown)
        for part in ("advice", "meaning", "limits"):
            bad_digits = prose_issues(ans[part], names + [c.get("name", "") for c in state.get("cards", [])], allow_constants=True)
            bad_words = find_banned_wording(ans[part], names, state.get("message", ""))
            if ans[part] and (bad_digits or bad_words):
                logger.error("v3 prose part %s withheld (digit or banned wording)", part)
                ans[part] = ""
        out.update(asm)
        out.update({"draft": summary, "compose_failed": False, "safe_template_used": safe, "outcome": "partial" if safe else (state.get("outcome") or _outcome({**state, "safe_template_used": False}))})
        if "verifier" not in out:
            out["verifier"] = {"passed": True, "repairs": [], "issue_codes": []}
        out["verifier"]["passed"] = True
        out["verifier"]["blocks_dropped"] = asm["blocks_dropped"]
        return out

    def _can_regenerate(state: AgentState) -> bool:
        """Only a model-written draft can be regenerated; fixed and template answers go to the safe template."""
        return bool(state.get("facts")) and not state.get("fixed") and state.get("route_kind") == "stock" \
            and state.get("intents") != ["price"] and not (set(state.get("intents", [])) <= (set(UNAVAILABLE_ONLY) | {"market", "ranked_list"}))

    def after_verify(state: AgentState) -> str:
        if state.get("safe_template_used"):
            return "stream_out"
        if state.get("verifier", {}).get("passed") and not state.get("compose_failed"):
            return "stream_out"
        return "compose"

    def _outcome(state: AgentState) -> str:
        if state.get("safe_template_used"):
            return "partial"
        if state.get("outcome") in ("declined", "asked", "refused", "expired", "partial"):
            return state["outcome"]
        real_gaps = [g for g in state.get("gaps", []) if not g["code"].startswith("unavailable:")]
        return "partial" if real_gaps else "answered"

    # ============================================================ 14 stream_out
    @traced("stream_out")
    async def stream_out(state: AgentState) -> Dict[str, Any]:
        raw = state.get("answer")
        if raw and state.get("workflow"):
            return _stream_v3(state, raw)
        text = state.get("draft") or prompts.SAFE_TEMPLATE_NO_FACTS
        if state.get("lead_text"):               # the confirmed-save sentence opens the review that follows it (rule 21f); code-written, not a fact claim
            text = state["lead_text"].rstrip() + "\n\n" + text
        try:
            for piece in events.chunk_text(text):
                _emit(events.token(piece))
        except Exception:   # noqa: BLE001  -- fall back to one message
            _emit(events.token(text))
        outcome = state.get("outcome") or _outcome(state)
        if state.get("safe_template_used"):
            outcome = "partial"
        return {"final_text": text, "outcome": outcome if outcome else "answered"}

    def _stream_v3(state: AgentState, raw: Dict[str, Any]) -> Dict[str, Any]:
        """Parts in order (spec/api.md): token(part=summary) with the not-advice line as its final paragraph, blocks, token(part=meaning) with the
        limits line as its last paragraph, chips. A client without `blocks_v` gets the plain version in the token stream instead."""
        ans = answer_mod.Answer(**raw)
        if state.get("lead_text"):
            ans.summary = state["lead_text"].rstrip() + "\n\n" + ans.summary
        if int(state.get("blocks_v") or 0) >= 1:
            for piece in events.chunk_text(ans.summary_part()):
                _emit(events.token(piece, "summary"))
            if ans.blocks:
                _emit(events.blocks(ans.blocks))
            for piece in events.chunk_text(ans.meaning_part()) if ans.meaning_part() else []:
                _emit(events.token(piece, "meaning"))
            if ans.chips:
                _emit(events.chips(answer_mod.client_chips(ans.chips)))
        else:
            for piece in events.chunk_text(ans.legacy_text()):
                _emit(events.token(piece))
        outcome = state.get("outcome") or _outcome(state)
        if state.get("safe_template_used"):
            outcome = "partial"
        return {"final_text": ans.plain(), "answer_payload": ans.payload(), "outcome": outcome or "answered"}

    # ============================================================ 15 persist
    @traced("persist")
    async def persist(state: AgentState) -> Dict[str, Any]:
        try:
            ents = state.get("entities", {})
            record = {
                "user_id": state.get("user_id"), "thread_id": state.get("thread_id"), "run_id": state.get("run_id"), "turn_id": state.get("turn_id"),
                "client_message_id": state.get("client_message_id"), "user_message": state.get("message"), "answer": state.get("final_text", ""),
                "reply": state.get("reply"),
                "intents": state.get("intents", []), "stock_symbols": [s["symbol"] for s in ents.get("stocks", [])],
                "tools_used": [{"tool": r["tool"], "symbol": r["symbol"], "status": r["status"], "source": r["source"], "ms": r["cost"].get("ms")} for r in state.get("tool_results", [])],
                "facts": [{k: f[k] for k in ("id", "tool", "field", "value", "as_of", "source", "status", "symbol", "unit", "label", "display")} for f in state.get("facts", [])],
                "card_ids": [c["card_id"] for c in state.get("cards", [])],
                "fallbacks_used": state.get("fallbacks_used", []), "gaps": state.get("gaps", []), "missing_cards": state.get("missing_cards", []),
                "verifier": state.get("verifier", {}), "regenerations": state.get("regenerations", 0), "safe_template_used": state.get("safe_template_used", False),
                "models": state.get("models_used", []), "budget": state.get("budget", {}), "latency_by_node": {t["node"]: t["ms"] for t in state.get("trace", [])},
                "outcome": state.get("outcome"), "pause_resolution": state.get("pause_resolution"), "cards_version": deps.cards.version,
                "prompt_version": config.PROMPT_VERSION, "graph_version": config.GRAPH_VERSION, "slots_missing": state.get("slots", {}).get("missing", []),
                "steps": state.get("step", 0), "horizon": state.get("horizon"), "payload": state.get("answer_payload"),
                "entity_memory": _conversation_state(state, _now(deps)) if ents.get("stocks") else None,
            }
            await deps.persister.persist(record)
        except Exception as e:   # noqa: BLE001  -- persist never blocks or changes the answer
            logger.error("persist failed: %s", type(e).__name__)
        await _profile_writes(state)
        if deps.summarizer is not None and state.get("user_id") and state.get("thread_id"):
            deps.spawn(deps.summarizer.maybe_update(state["user_id"], state["thread_id"]))
        return {}

    async def _profile_writes(state: AgentState) -> None:
        """user_profiles gets a value ONLY when the user stated it in this message (agent/profile.py); the source is
        recorded as stated_in_chat. Nothing is inferred from behaviour, holdings or questions. Never blocks the answer."""
        if deps.profile_store is None or not state.get("user_id"):
            return
        try:
            resolver = await deps.resolver.get()
            existing = (state.get("context", {}).get("profile") or {})
            updates = profile_mod.extract_profile_statements(state.get("message", ""), resolver.resolve_phrase_symbol, existing.get("watchlist") or [])
            if updates:
                await deps.profile_store.apply_profile(state["user_id"], updates)
        except Exception as e:   # noqa: BLE001
            logger.warning("profile write skipped: %s", type(e).__name__)

    # ------------------------------------------------------------ answer prefix (assumed names, language, guarantee)
    def _with_prefix(state: AgentState, text: str, skip_guarantee: bool = False) -> str:
        """Answer first (owner decision 2026-12-20): the first line of the answer always comes first. The required notes follow the
        first paragraph (or the first line when there is no paragraph break): the language note, the no-guarantee sentence and the
        beyond-12-months note; the 'Assuming you mean ...' line closes the answer as a small line. Every sentence is kept."""
        after_first: List[str] = []
        closing: List[str] = []
        flags = state.get("flags", {})
        if flags.get("non_english"):
            after_first.append(templates.NON_ENGLISH)
        leading: List[str] = []
        for s in state.get("entities", {}).get("stocks", []):
            # Design review 2026-12-23 (M3): an assumed match is said FIRST, so a wrong guess is seen before the numbers; and not at all
            # when the answer's first line already starts with that company's name (every stock answer now does).
            # Kept when the typed words are not visibly part of the name (a renamed company "zomato" -> Eternal, a typo, a nickname).
            typed = re.sub(r"[^a-z0-9]", "", (s.get("phrase") or "").lower())
            shown = re.sub(r"[^a-z0-9]", "", (s.get("name") or "").lower())
            # Owner 2026-12-24 (answer first): the name may sit anywhere in the first paragraph ("In times like now, Aditya Birla Capital went up").
            first_para = text.lstrip().split("\n\n")[0]
            short_nm = re.sub(r"\s+(?:limited|ltd\.?)$", "", s.get("name") or "", flags=re.IGNORECASE)
            # the typed words are visibly the name: each word (a plural "s" aside: "Tasty bites") is part of it
            words = re.findall(r"[a-z0-9]+", (s.get("phrase") or "").lower())
            visible = bool(typed) and (typed in shown or all(w in shown or w.rstrip("s") in shown for w in words))
            obvious = visible and (text.lstrip().startswith(s["name"]) or (short_nm and short_nm in first_para))
            if s.get("assumed") and not obvious:
                leading.append(f"Assuming you mean {s['name']}.")
        if flags.get("guarantee") and not skip_guarantee and state.get("route_kind") == "stock":
            after_first.append(templates.GUARANTEE)
        if flags.get("criteria_note") and state.get("route_kind") == "stock":
            after_first.append(flags["criteria_note"])
        if flags.get("beyond_12_months") and state.get("route_kind") == "stock":
            after_first.append(templates.BEYOND_12_MONTHS)
        if not after_first and not closing:
            return ("\n\n".join([" ".join(leading), text]) if leading else text)
        body = text.strip("\n")
        for sep in ("\n\n", "\n"):
            first, found, rest = body.partition(sep)
            if found:
                break
        blocks = [first]
        if after_first:
            blocks.append(" ".join(after_first))
        if found and rest.strip():
            blocks.append(rest.strip("\n"))
        if closing:
            blocks.append(" ".join(closing))
        if leading:
            blocks.insert(0, " ".join(leading))
        return "\n\n".join(blocks)

    # ============================================================ assemble
    g = StateGraph(AgentState)
    g.add_node("gate", gate)
    g.add_node("load_context", load_context)
    g.add_node("intent_router", intent_router)
    g.add_node("education", education)
    g.add_node("answer_fixed", answer_fixed)
    g.add_node("propose_action", propose_action)
    g.add_node("trade_intent", trade_intent)
    g.add_node("action_reply", action_reply)
    g.add_node("resolve_entities", resolve_entities)
    g.add_node("slot_check", slot_check)
    g.add_node("ask_user", ask_user)
    g.add_node("plan", plan)
    g.add_node("run_tools", run_tools)
    g.add_node("fallbacks", fallbacks)
    g.add_node("annotate", annotate)
    g.add_node("loop_check", loop_check)
    g.add_node("build_blocks", build_blocks_node)
    g.add_node("compose", compose)
    g.add_node("verify", verify_node)
    g.add_node("stream_out", stream_out)
    g.add_node("persist", persist)

    g.add_edge(START, "gate")
    g.add_conditional_edges("gate", lambda s: END if s.get("refusal") else "load_context", {END: END, "load_context": "load_context"})
    g.add_edge("load_context", "intent_router")
    g.add_conditional_edges("intent_router", after_router, {"answer_fixed": "answer_fixed", "education": "education", "resolve_entities": "resolve_entities", "propose_action": "propose_action", "trade_intent": "trade_intent"})
    g.add_conditional_edges("propose_action", lambda s: "ask_user" if s.get("pending") else "action_reply", {"ask_user": "ask_user", "action_reply": "action_reply"})
    g.add_conditional_edges("trade_intent", after_trade_intent, {"ask_user": "ask_user", "action_reply": "action_reply", "propose_action": "propose_action", "slot_check": "slot_check"})
    g.add_edge("action_reply", "stream_out")
    g.add_edge("education", "verify")
    g.add_edge("answer_fixed", "verify")
    g.add_conditional_edges("resolve_entities", after_resolve, {"ask_user": "ask_user", "slot_check": "slot_check"})
    g.add_conditional_edges("slot_check", after_slot, {"ask_user": "ask_user", "answer_fixed": "answer_fixed", "plan": "plan"})
    g.add_conditional_edges("ask_user", after_ask, {END: END, "gate": "gate", "ask_user": "ask_user", "resolve_entities": "resolve_entities", "slot_check": "slot_check",
                                                  "action_reply": "action_reply", "propose_action": "propose_action", "trade_intent": "trade_intent"})
    g.add_edge("plan", "run_tools")
    g.add_conditional_edges("run_tools", after_tools, {"fallbacks": "fallbacks", "annotate": "annotate"})
    g.add_edge("fallbacks", "annotate")
    g.add_edge("annotate", "loop_check")
    g.add_conditional_edges("loop_check", after_loop, {"plan": "plan", "build_blocks": "build_blocks"})
    g.add_edge("build_blocks", "compose")
    g.add_edge("compose", "verify")
    g.add_conditional_edges("verify", after_verify, {"stream_out": "stream_out", "compose": "compose"})
    g.add_edge("stream_out", "persist")
    g.add_edge("persist", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver())
