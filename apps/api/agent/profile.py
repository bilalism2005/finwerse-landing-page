"""Profile writes from the conversation (spec/agent.md section 11 "User profile"; ask-ai-chatbot.md).

`user_profiles` (usual_horizon, risk_comfort, watchlist, language) is set ONLY when the user states it in their own
message, in the first person and as a statement, for example "I'm a long term investor", "my risk appetite is high",
"add TCS to my watchlist" or "please answer in English". Each such setting records its source as `stated_in_chat` in
`setting_sources`. Nothing is ever inferred silently: a horizon asked about ("should I buy TCS for 3 months?"), a
holding's own holding period, the stocks a user keeps asking about, or the tone of a message set nothing. A sentence that
is a question or a hypothetical ("if I hold for a year", "should I ...") is never read as a statement.

Language: v1 answers in English only (C15), so only "English" can be stored (the profile endpoint refuses anything else
too); a stated wish for Hindi or Hinglish writes nothing.

Pure functions: no model call, no database. The Postgres write is `PostgresContextStore.apply_profile` (agent/pg_store.py).
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Sequence

from .text_rules import horizon_days_to_bucket, span_days

SOURCE_STATED = "stated_in_chat"
MAX_WATCHLIST = 50

_QUESTION_OR_HYPOTHETICAL = re.compile(r"\b(?:should i|can i|could i|would i|shall i|do i|am i|what if|if i|suppose i|when i|will i)\b|\?", re.IGNORECASE)
_BUCKET = {"short": "short", "medium": "medium", "mid": "medium", "long": "long"}
_RISK = {"conservative": "low", "cautious": "low", "low": "low", "risk-averse": "low", "risk averse": "low", "riskaverse": "low",
         "moderate": "moderate", "medium": "moderate", "balanced": "moderate",
         "aggressive": "high", "high": "high", "risk-taker": "high", "risk taker": "high", "risktaker": "high"}

_HORIZON_A = re.compile(r"\bmy\s+(?:usual\s+|typical\s+|normal\s+|preferred\s+)?(?:holding\s+period|horizon|time\s?frame)\s+is\s+(?:usually\s+|normally\s+)?(short|medium|mid|long)[- ]?(?:term)?\b", re.IGNORECASE)
_HORIZON_B = re.compile(r"\bi(?:'m|\s+am)\s+(?:a\s+|an\s+)?(short|medium|mid|long)[- ]?term\s+(?:investor|trader|holder)\b", re.IGNORECASE)
_HORIZON_C = re.compile(r"\bi\s+(?:usually|normally|typically|generally|mostly|always)\s+(?:hold|keep|trade|invest)\b[^.!?]*?\b(?:for\s+)?(?:about\s+|around\s+)?(\d+(?:\.\d+)?)\s*(days?|weeks?|months?|years?)\b", re.IGNORECASE)
_HORIZON_D = re.compile(r"\bi\s+(?:usually|normally|typically|generally|mostly)\s+(?:hold|keep|trade|invest)(?:\s+(?:my|the|all|most|stocks|shares|positions|investments|them|it|mostly|for|as|on|a|in))*\s+(short|medium|mid|long)[- ]?term\b", re.IGNORECASE)

_RISK_A = re.compile(r"\bi(?:'m|\s+am)\s+(?:a\s+|an\s+|quite\s+|very\s+|fairly\s+)*(conservative|cautious|moderate|balanced|aggressive|risk[- ]?averse|risk[- ]?taker)(?=\s+(?:investor|trader|person|type)\b|\s+by\s+nature\b|\s*[,.;!]|\s*$)", re.IGNORECASE)
_RISK_B = re.compile(r"\bmy\s+risk\s+(?:appetite|comfort|tolerance)\s+is\s+(low|moderate|medium|high)\b", re.IGNORECASE)
_RISK_C = re.compile(r"\bi(?:'m|\s+am)\s+comfortable\s+with\s+(low|moderate|medium|high)[- ]risk\b|\bi\s+prefer\s+(low|moderate|medium|high)[- ]risk\b", re.IGNORECASE)

_WATCH_ADD = re.compile(r"\b(?:add|put|include)\s+(.+?)\s+(?:to|on|in|into)\s+my\s+watch\s?list\b", re.IGNORECASE)
_WATCH_SET = re.compile(r"\bmy\s+watch\s?list\s+(is|includes|has|contains)\s*:?\s*(.+)$", re.IGNORECASE)

_LANG_EN = re.compile(r"\b(?:(?:please\s+)?(?:answer|reply|respond|speak|talk|write)(?:\s+to\s+me)?\s+in\s+english|my\s+language\s+is\s+english|i\s+(?:prefer|speak)\s+english)\b", re.IGNORECASE)


def _clauses(message: str) -> List[str]:
    return [c.strip() for c in re.split(r"(?<=[.!?])\s+|\n+", message) if c.strip()]


def _split_names(raw: str) -> List[str]:
    parts = re.split(r",|\band\b|&|\bplus\b", raw, flags=re.IGNORECASE)
    return [p.strip(" .'\"") for p in parts if p.strip(" .'\"")]


def extract_profile_statements(message: str, resolve_symbol: Optional[Callable[[str], Optional[str]]] = None,
                               existing_watchlist: Sequence[str] = ()) -> Dict[str, Any]:
    """The profile fields the user STATED in `message`: a dict of usual_horizon / risk_comfort / watchlist / language.
    Empty when they stated nothing. `resolve_symbol(phrase)` returns a symbol only for a clear single match (the watchlist
    never takes a guess)."""
    out: Dict[str, Any] = {}
    for clause in _clauses(message):
        statement = not _QUESTION_OR_HYPOTHETICAL.search(clause)
        if statement:
            for rx in (_HORIZON_A, _HORIZON_B, _HORIZON_D):
                m = rx.search(clause)
                if m and "usual_horizon" not in out:
                    out["usual_horizon"] = _BUCKET[m.group(1).lower()]
            m = _HORIZON_C.search(clause)
            if m and "usual_horizon" not in out:
                unit = m.group(2).lower().rstrip("s")
                bucket = horizon_days_to_bucket(span_days(float(m.group(1)), unit))
                if bucket:
                    out["usual_horizon"] = bucket
            for rx in (_RISK_A, _RISK_B, _RISK_C):
                m = rx.search(clause)
                if m and "risk_comfort" not in out:
                    word = next(g for g in m.groups() if g).lower()
                    risk = _RISK.get(word) or _RISK.get(word.replace("-", " "))
                    if risk:
                        out["risk_comfort"] = risk
            if _LANG_EN.search(clause) and "language" not in out:
                out["language"] = "en"
        # A watchlist edit is an instruction ("add X to my watchlist"), read even though phrased as a request, but a question
        # or a hypothetical about it is not.
        if resolve_symbol is not None:
            m = _WATCH_ADD.search(clause) if statement else None      # "Should I add TCS ...?" and "what if I add ..." set nothing
            mode, raw = ("add", m.group(1)) if m else (None, "")
            if not m and statement:
                m2 = _WATCH_SET.search(clause)
                if m2:
                    mode, raw = ("set" if m2.group(1).lower() == "is" else "add"), m2.group(2)
            if mode:
                symbols = [s for s in (resolve_symbol(n) for n in _split_names(raw)) if s]
                if symbols:
                    base = [] if mode == "set" else list(out.get("watchlist", existing_watchlist))
                    merged = sorted({*base, *symbols})
                    if len(merged) <= MAX_WATCHLIST:
                        out["watchlist"] = merged
    return out
