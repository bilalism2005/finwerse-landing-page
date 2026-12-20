"""Node 7 `plan`: fixed templates per intent (spec/agent.md section 8, per-intent table). No model
decides which tools run for these intents; an AI planner for open questions is a later extension
(`ai_planner` hook in the graph deps, unused in Stage 1).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from . import config

STOCK_FULL = ("price", "scores", "indicators", "fundamentals", "news", "twitter", "filings")
COMPARE_TOOLS = ("price", "scores", "indicators", "fundamentals")
STOCK_INTENTS = frozenset({"stock_overview", "decision_question", "price", "pattern", "news", "compare"})
FAST_INTENTS = frozenset({"price", "news", "pattern", "education", "market"})
# Intents whose data product does not exist yet: the tool answers `unavailable` (spec/capabilities/ask-ai-chatbot.md section J).
# Market (Nifty 50 live quote), ranked lists (stored scores) and trade review (Impulse Analyzer) are real tools since Stage 2b.
UNAVAILABLE_ONLY = {"sector": "sector", "past_performance": "base_rates"}
OVERVIEW_UNAVAILABLE = ("probability", "patterns", "base_rates")
MAX_COMPARE_STOCKS = 4


def _dedupe(steps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    seen = set()
    out = []
    for s in steps:
        key = (s["tool"], s.get("symbol"), s.get("trade_id"))
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


TAGS = "ABCDEFGHIJ"


def is_loss(trade: Dict[str, Any]) -> bool:
    """A closed trade that lost money, from the user's own saved prices (the Impulse Analyzer only looks at these)."""
    try:
        return float(trade["sold_price"]) < float(trade["avg_price"])
    except (KeyError, TypeError, ValueError):
        return False


def trade_review_steps(trades: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Trade review (rule 26, D2): the deterministic facts of every chosen closed trade, profit or loss; one trade is given in full,
    several as compact blocks (each tagged so its facts can be told apart); a losing trade also gets the Impulse Analyzer's own
    evaluation as an extra fact. No "which trade?" step."""
    steps: List[Dict[str, Any]] = []
    many = len(trades) > 1
    for i, t in enumerate(trades[:config.TRADE_REVIEW_MAX_TRADES]):
        base = {"symbol": t.get("symbol"), "trade_id": t["id"], "compact": many, "tag": TAGS[i] if many else None}
        steps.append({"tool": "trade_facts", **base})
        if is_loss(t):
            steps.append({"tool": "impulse", **base, "extra_only": True})
    return steps


def build_steps(intents: Sequence[str], symbols: Sequence[str], holding_symbols: Sequence[str],
                step_index: int, followup: Optional[Dict[str, Any]] = None,
                trades: Sequence[Dict[str, Any]] = (), horizons: Sequence[str] = ()) -> List[Dict[str, Any]]:
    steps: List[Dict[str, Any]] = []
    syms = list(symbols)
    for intent in intents:
        if intent == "price":
            steps += [{"tool": "price", "symbol": s} for s in syms]
        elif intent in ("stock_overview", "decision_question"):
            for s in syms:
                steps += [{"tool": t, "symbol": s} for t in STOCK_FULL]
                if s in holding_symbols:
                    steps.append({"tool": "portfolio", "symbol": s})
            if syms:
                steps += [{"tool": t, "symbol": syms[0]} for t in OVERVIEW_UNAVAILABLE]
        elif intent == "news":
            for s in syms:
                steps += [{"tool": "news", "symbol": s}, {"tool": "twitter", "symbol": s}]
        elif intent == "pattern":
            for s in syms:
                steps += [{"tool": "price", "symbol": s}, {"tool": "indicators", "symbol": s}, {"tool": "patterns", "symbol": s}]
        elif intent == "compare":
            for s in syms[:MAX_COMPARE_STOCKS]:
                steps += [{"tool": t, "symbol": s} for t in COMPARE_TOOLS]
        elif intent == "portfolio_review":
            if step_index == 0:
                steps += [{"tool": "portfolio", "symbol": None}, {"tool": "portfolio_health", "symbol": None}]
            else:
                for s in (followup or {}).get("symbols", []):
                    steps += [{"tool": t, "symbol": s} for t in ("scores", "price", "indicators")]
        elif intent == "trade_review":
            steps += trade_review_steps(trades)
        elif intent == "market":
            steps.append({"tool": "market", "symbol": None})
        elif intent == "ranked_list":
            steps.append({"tool": "ranked", "symbol": None, "horizons": list(horizons)})
        elif intent in UNAVAILABLE_ONLY:
            steps.append({"tool": UNAVAILABLE_ONLY[intent], "symbol": None})
    return _dedupe(steps)
