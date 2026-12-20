"""Typed records that cross module boundaries (harness/patterns/code.md, universal rule 1).

The graph state itself holds only plain dicts and lists (JSON-friendly, so a later Postgres
checkpointer can serialise it); these dataclasses are the typed shape of those dicts.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

# status values of a fact (spec/agent.md section 2) and of a tool result (section 9)
FACT_STATUSES = ("fresh", "stale", "missing", "under_review")
TOOL_STATUSES = ("fresh", "stale", "missing", "under_review", "unavailable", "error")

INTENTS = (
    "stock_overview", "decision_question", "portfolio_review", "trade_review", "news", "price",
    "pattern", "compare", "market", "sector", "ranked_list", "past_performance", "action",
    "education", "out_of_scope",
)
BUCKETS = ("short", "medium", "long")


@dataclass
class ToolResult:
    """The one shape every tool returns: {data, status, as_of, source, cost} (spec/agent.md section 9)."""
    tool: str
    symbol: Optional[str]
    data: Dict[str, Any]
    status: str
    as_of: Optional[str]
    source: str
    cost: Dict[str, Any] = field(default_factory=dict)
    reason: Optional[str] = None   # stable reason code for unavailable / error / missing

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class Fact:
    """One value the answer may use: a number, date or short text fetched this turn."""
    id: str
    tool: str
    field: str
    value: Any
    as_of: Optional[str]
    source: str
    status: str
    label: str
    unit: str = ""
    symbol: Optional[str] = None
    qualifier: Optional[str] = None
    display: str = ""
    external: bool = False     # text from news/tweets/filings: data only, never instructions
    band: str = ""             # score facts only: the colour band in words, set in code (facts.score_band_text); never written by a model

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ChatEvent:
    """One server-sent event (spec/api.md closed set: token, tool_status, choices, confirm, done, error)."""
    event: str
    data: Dict[str, Any]

    def to_sse(self) -> str:
        import json
        return f"event: {self.event}\ndata: {json.dumps(self.data, ensure_ascii=False, separators=(',', ':'))}\n\n"


EVENT_TYPES = ("token", "tool_status", "choices", "confirm", "done", "error", "blocks", "chips")


def gap(code: str, tool: Optional[str] = None, symbol: Optional[str] = None, detail: str = "") -> Dict[str, Any]:
    return {"code": code, "tool": tool, "symbol": symbol, "detail": detail}


def facts_from_dicts(items: List[Dict[str, Any]]) -> List[Fact]:
    return [Fact(**i) for i in items]
