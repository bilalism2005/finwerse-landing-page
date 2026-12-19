"""Banned-wording check and in-code repair for model-written prose.

Platform rule 1 (owner decision 2026-12-19): buy, sell, avoid and invest wording, and
instruction-style hold, exit, add, trim and reduce wording, is not allowed anywhere in Finwerse.
Pure code: no model call, no network, no database. Written so the Ask AI verifier can reuse it
later (it is deliberately independent of `agent/`, which has its own, differently-tuned
`agent/text_rules.py`; the two lists are NOT merged here, see the build report).

Matching rules (all word-boundary, case-insensitive):
  * Each root is matched in its listed inflections only, so a word that merely contains a root
    ("address", "additional", "holdings", "buyback" as a different token) never matches.
  * buy / sell / avoid / invest families: EVERY inflection is banned, including past and noun
    forms (bought, sold, avoided, invested, investment, investor, reinvest), because the report
    has no need for them. The report must say "weight" instead of "invested value".
  * hold / holds: banned (instruction or verb use). "holding", "holdings", "held" and "holder"
    are NOT banned: they are the product's own data terms (a user's "holdings", a "holding
    period", "Held" status) and are descriptive. Instruction use of "holding" is caught by the
    phrase rules below ("keep holding", "continue holding", "stay holding").
  * exit, add, trim, reduce: all inflections banned (conservative; a sentence that uses them
    descriptively is simply dropped by the repair step).
  * liquidate, offload, dump, accumulate, "book profit", "take profit", "cut losses": banned.
  * Instruction phrasing: "you should", "you could", "you may want to", "you might want to",
    "you need to", "you ought to", "you must", "you had better", bare "should",
    "recommend/advise" forms, and "consider <verb>ing".
A quoted company or stock name can be protected by passing `protected_phrases`.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# Roots and their banned inflections. One place to edit.
BANNED_FORMS = {
    "buy": ["buy", "buys", "buying", "buyer", "buyers", "bought"],
    "sell": ["sell", "sells", "selling", "seller", "sellers", "sold"],
    "avoid": ["avoid", "avoids", "avoiding", "avoided", "avoidance"],
    "invest": ["invest", "invests", "investing", "invested", "investment", "investments",
               "investor", "investors", "reinvest", "reinvests", "reinvesting", "reinvested"],
    "hold": ["hold", "holds"],
    "exit": ["exit", "exits", "exiting", "exited"],
    "add": ["add", "adds", "adding", "added"],
    "trim": ["trim", "trims", "trimming", "trimmed"],
    "reduce": ["reduce", "reduces", "reducing", "reduced"],
    "liquidate": ["liquidate", "liquidates", "liquidating", "liquidated", "liquidation"],
    "offload": ["offload", "offloads", "offloading", "offloaded"],
    "dump": ["dump", "dumps", "dumping", "dumped"],
    "accumulate": ["accumulate", "accumulates", "accumulating", "accumulated"],
}

# Phrase rules, regex source strings (applied with word boundaries and IGNORECASE).
BANNED_PHRASES = [
    r"you\s+(?:should|could|may\s+want\s+to|might\s+want\s+to|need\s+to|ought\s+to|must|had\s+better)",
    r"should",
    r"recommend\w*",
    r"advis(?:e|es|ed|ing)",
    r"consider\s+(?:(?:a|an|the|your|this|that|its|some|any)\s+)?\w+",
    r"must",
    r"ought",
    r"time\s+to",
    r"better\s+off",
    r"(?:may|might|could)\s+be\s+(?:wise|time|worth|prudent|better|sensible)",
    r"(?:rotate|rotating|rotated)\s+(?:out|into)",
    r"(?:switch|switching|switched)\s+(?:to|out|into)",
    r"(?:get|gets|getting)\s+rid",
    r"(?:cash|cashing)\s+out",
    r"mov(?:e|es|ing)\s+out",
    r"unload\w*",
    r"ditch\w*",
    r"lighten\w*",
    r"pare(?:s|d)?\s+back",
    r"top(?:s|ping)?\s+up",
    r"(?:increase|increasing|lower|lowering|raise|raising|cut|cutting|trim|trimming)\s+(?:the\s+|your\s+|its\s+)?exposure",
    r"(?:keep|keeps|continue|continues|continuing|stay|stays|staying)\s+holding",
    r"book(?:ing)?\s+(?:profit|profits|loss|losses|gain|gains)",
    r"take\s+(?:profit|profits)",
    r"cut(?:ting)?\s+(?:your\s+)?(?:loss|losses)",
]

_WORDS = [w for forms in BANNED_FORMS.values() for w in forms]
BANNED_RE = re.compile(
    r"\b(?:" + "|".join(BANNED_PHRASES + [re.escape(w) for w in sorted(_WORDS, key=len, reverse=True)]) + r")\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Hit:
    text: str
    start: int
    end: int


def _normalise(text: str) -> str:
    """Fold look-alike and invisible characters before matching, so "ｓｅｌｌ", "sell" with a
    soft hyphen or a zero-width space inside it cannot slip past. Used for matching only; repaired
    output keeps the original characters."""
    folded = unicodedata.normalize("NFKC", text or "")
    return "".join(ch for ch in folded if unicodedata.category(ch) != "Cf")


def _mask(text: str, protected_phrases: Sequence[str]) -> str:
    """Blank out company names that legitimately contain a banned word.

    Matching is whole-word and case-insensitive on the same string that is later checked (no
    index drift). A phrase that is itself banned wording ("sell", "buy") is never protected, so a
    ticker or name cannot be used to hide advice."""
    chars = list(text)
    for phrase in protected_phrases:
        p = _normalise(phrase or "").strip()
        if len(p) < 3 or BANNED_RE.fullmatch(p):
            continue
        for m in re.finditer(r"(?<!\w)" + re.escape(p) + r"(?!\w)", text, re.IGNORECASE):
            for k in range(m.start(), m.end()):
                chars[k] = " "
    return "".join(chars)


def find_banned(text: str, protected_phrases: Sequence[str] = ()) -> List[Hit]:
    """Hit offsets refer to the normalised text, not the original string."""
    body = _mask(_normalise(text), protected_phrases)
    return [Hit(m.group(0).lower(), m.start(), m.end()) for m in BANNED_RE.finditer(body)]


def has_banned(text: str, protected_phrases: Sequence[str] = ()) -> bool:
    return bool(find_banned(text, protected_phrases))


# Sentence units: split into lines first (bullets and headings are their own units), then split
# each line on sentence-ending punctuation followed by a capital letter, digit, bullet or quote.
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"“(\*\-•])")


def _units(text: str) -> List[Tuple[str, str]]:
    """Return (kind, text) units; kind is 'sep' for blank-line separators, 'u' for a unit."""
    out: List[Tuple[str, str]] = []
    for line in text.splitlines():
        if not line.strip():
            out.append(("sep", ""))
            continue
        for part in _SENT_SPLIT_RE.split(line):
            if part.strip():
                out.append(("u", part))
        out.append(("nl", ""))
    return out


@dataclass(frozen=True)
class RepairResult:
    text: Optional[str]      # repaired text, or None when repair failed
    reason: str              # short code: ok | repaired | empty | repair_failed
    dropped: int = 0
    total: int = 0


MIN_REPAIRED_CHARS = 60
MAX_DROPPED_FRACTION = 0.5


def repair(text: str, protected_phrases: Sequence[str] = ()) -> RepairResult:
    """Drop every sentence or bullet that contains banned wording.

    Fails (text=None) when nothing is left, when more than half of the sentences had to go, when
    less than MIN_REPAIRED_CHARS survive, or when the result still checks dirty.
    """
    if not text or not text.strip():
        return RepairResult(None, "empty")
    if not has_banned(text, protected_phrases):
        return RepairResult(text.strip(), "ok")
    units = _units(text)
    real = [(i, u) for i, (k, u) in enumerate(units) if k == "u"]
    dropped = {i for i, u in real if has_banned(u, protected_phrases)}
    if len(dropped) > MAX_DROPPED_FRACTION * len(real):
        return RepairResult(None, "repair_failed", len(dropped), len(real))
    kept: List[str] = []
    line: List[str] = []
    for i, (k, u) in enumerate(units):
        if k == "u":
            if i not in dropped:
                line.append(u)
        elif k == "nl":
            if line:
                kept.append(" ".join(x.strip() for x in line))
            line = []
        else:
            kept.append("")
    if line:
        kept.append(" ".join(x.strip() for x in line))
    # Remove trailing heading-only lines (a heading ending in ':' whose content was dropped) and
    # collapse repeated blank lines.
    cleaned: List[str] = []
    for s in kept:
        if s == "" and (not cleaned or cleaned[-1] == ""):
            continue
        cleaned.append(s)
    while cleaned and (cleaned[-1] == "" or cleaned[-1].rstrip().endswith(":")):
        cleaned.pop()
    out = "\n".join(cleaned).strip()
    if len(out) < MIN_REPAIRED_CHARS or has_banned(out, protected_phrases):
        return RepairResult(None, "repair_failed", len(dropped), len(real))
    return RepairResult(out, "repaired", len(dropped), len(real))


def guard_text(text: str, protected_phrases: Sequence[str] = (), label: str = "text") -> Tuple[Optional[str], str]:
    """Check, repair, and log a reason code only (never the text). Returns (text_or_None, code).
    None means the caller must use its safe fallback built from structured data."""
    result = repair(text, protected_phrases)
    if result.reason != "ok":
        logger.warning("banned_wording guard label=%s code=%s dropped=%d total=%d",
                       label, result.reason, result.dropped, result.total)
    return result.text, result.reason
