"""The answer shape for a stock question (owner 2026-12-24): a short answer first, then the cards, then short points on what they mean.

  1. ANSWER  one or two short sentences that answer the question with the data closest to what the user needs to decide. For a
             "should I ..." question that is how the stock did before in times like now (the scores card), never advice.
  2. cards   the blocks, the scores card first (agent/answer.py WORKFLOWS).
  3. POINTS  two to four short bullets: what each number shown means for this question.

The writer model chooses WHAT to say and in what order; it never writes a number. It is shown named SLOTS ("[move_medium]") with a
plain description and no value, and writes the slot name where the number goes. This module checks the writer's text (only known slots,
no digit or number word of its own, no advice wording, short sentences) and then fills each slot with the stored fact's own display.
So every number shown is a stored fact, copied by code. When the writer is off, busy or its text fails a check, the same shape is
built here from the facts (code_answer, code_points).

Nothing in this module calls a model or the network. Words follow the plain-language rule (a 10 year old understands them).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .blocks import BlockContext, is_num
from .text_rules import find_banned_wording
from .verifier import long_sentences, prose_issues

# The scores card's periods, said the way the stock screen says them (platform rule 3: the same three buckets).
DURATION = {"short": "2 weeks", "medium": "1.5 months", "long": "6 months"}
DURATION_PHRASES = tuple(DURATION.values())
# Fixed phrases the writer may use as words (they hold digits but are not data): the periods and "out of 100".
ALLOWED_PHRASES = DURATION_PHRASES + ("1.5-month", "2-week", "6-month", "out of 100", "of 100", "Nifty 50")
_HYPHENS = re.compile("[\u2010\u2011\u2012\u2013\u2014\u2212]")
PERIODS = ("short", "medium", "long")
SLOT_RE = re.compile(r"\[([a-z_]+)\]")
POINTS_MAX = 4
ANSWER_MAX_WORDS = 45
POINT_MAX_WORDS = 22
SENTENCE_MAX = 22          # a slot fills to one token, so a sentence of the writer is counted with slots as words


@dataclass
class Slot:
    value: str            # what the user sees, copied from the stored fact
    means: str            # what the writer is told the slot is (no number)


def _n(v: Any) -> str:
    return str(int(round(float(v))))


def _compare(n: float, avg: Optional[float]) -> str:
    """How a count of 100 compares with the same count for the average stock, in words."""
    if avg is None:
        return ""
    d = n - avg
    return "more often than other stocks" if d >= 5 else "less often than other stocks" if d <= -5 else "about as often as other stocks"


def _side(ctx: BlockContext, symbol: str, key: str, p: str) -> Optional[Tuple[str, float, Optional[float]]]:
    for pre, side in (("beat", "better"), ("worse", "worse")):
        f = ctx.ix.get("probability", f"{pre}_{key}_{p}", symbol)
        if f is not None and is_num(f.get("value")) and f.get("status") != "missing":
            a = ctx.ix.get("probability", f"{pre}_{key}_avg_{p}", symbol)
            return side, float(f["value"]), (float(a["value"]) if a is not None and is_num(a.get("value")) else None)
    return None


def slots_for(ctx: BlockContext, symbol: str, periods: Sequence[str] = PERIODS) -> Dict[str, Slot]:
    """The named numbers of the scores card for one stock, each with what it means. Only stored facts become slots."""
    out: Dict[str, Slot] = {}
    for p in periods:
        dur = DURATION[p]
        move = ctx.ix.get("probability", f"move_{p}", symbol)
        if move is not None and move.get("status") != "missing" and is_num(move.get("value")):
            up = float(move["value"]) >= 0
            # the direction is in the words ("went up"), so the number carries no sign: "went up 4.8%", never "went up +4.8%"
            out[f"move_{p}"] = Slot(str(move.get("display") or move["value"]).lstrip("+-\u2212"),
                                    f"in times like now, the price went {'UP' if up else 'DOWN'} at least this much at some point within {dur}")
            came = ctx.ix.get("probability", f"move_came_true_{p}", symbol)
            if came is not None and is_num(came.get("value")):
                out[f"accuracy_{p}"] = Slot(f"{_n(came['value'])}%", f"accuracy: how often this reading came true before (for {dur})")
        for key, what in (("most", "most stocks"), ("nifty", "the market (Nifty 50)")):
            sc = _side(ctx, symbol, key, p)
            if sc:
                side, n, avg = sc
                cmp = _compare(n, avg)
                verb = "did better than" if side == "better" else "did worse than"
                out[f"{key}_{p}"] = Slot(_n(n), f"times out of 100 it {verb} {what} within {dur}" + (f"; that is {cmp}" if cmp else ""))
        rank, total = ctx.ix.get("probability", f"rank_{p}", symbol), ctx.ix.get("probability", f"rank_total_{p}", symbol)
        if rank is not None and total is not None and is_num(rank.get("value")) and is_num(total.get("value")):
            out[f"rank_{p}"] = Slot(f"#{int(round(float(rank['value']))):,} of {int(round(float(total['value']))):,}",
                                    f"its place among all stocks today for {dur} (1 is the best)")
    return out


def pick_period(stated: Sequence[str], slots: Dict[str, Slot]) -> Optional[str]:
    """The period the answer leads with: the one the user named, else the middle one, else any with a move."""
    for p in list(stated) + ["medium", "short", "long"]:
        if f"move_{p}" in slots:
            return p
    return None


# ------------------------------------------------------------------------------------------------ code-built answer and points
def code_answer(name: str, slots: Dict[str, Slot], period: Optional[str]) -> Optional[str]:
    """The short answer from the facts: how the stock did before in times like now, for one period."""
    if not period or f"move_{period}" not in slots:
        return None
    mv = slots[f"move_{period}"]
    up = "UP" in mv.means
    s = f"In times like now, {name} went {'up' if up else 'down'} {mv.value} or more within {DURATION[period]}."
    acc = slots.get(f"accuracy_{period}")
    if acc:
        s += f" This reading was right {acc.value} of the time before."
    return s


def code_points(slots: Dict[str, Slot], period: Optional[str], band_word: Optional[str] = None) -> List[str]:
    """Up to four short bullets: what each number on the scores card means, for the lead period."""
    if not period:
        return []
    dur = DURATION[period]
    out: List[str] = []
    mv = slots.get(f"move_{period}")
    if mv:
        up = "UP" in mv.means
        out.append(f"{'Up' if up else 'Down'} {mv.value} is how far the price {'rose' if up else 'fell'} at some point within {dur} in past times like now. It is not a promise.")
    acc = slots.get(f"accuracy_{period}")
    if acc:
        out.append(f"Accuracy {acc.value} means this kind of reading was right about {acc.value.rstrip('%')} times out of 100 before.")
    for key, what in (("most", "most stocks"), ("nifty", "the market")):
        sl = slots.get(f"{key}_{period}")
        if sl and len(out) < POINTS_MAX:
            cmp = sl.means.split("; that is ")[-1] if "; that is " in sl.means else ""
            verb = "beat" if "better than" in sl.means.split(";")[0] else "did worse than"
            out.append(f"It {verb} {what} {sl.value} times out of 100." + (f" That is {cmp}." if cmp else ""))
    if band_word and len(out) < POINTS_MAX:
        out.append(f"The Finwerse score reads {band_word}. It looks at price trend, company finances and news.")
    return out[:POINTS_MAX]


# ------------------------------------------------------------------------------------------------ the writer's text
def writer_view(name: str, slots: Dict[str, Slot], period: Optional[str], band_words: Dict[str, str], decision: bool, forecast: bool) -> str:
    """What the writer model is shown: the slots with their meaning (never a value), the score band words, and what the system adds."""
    lines = [f"STOCK: {name}"]
    if period:
        lines.append(f"PERIOD TO LEAD WITH: {DURATION[period]}")
    lines.append("SLOTS (write the slot name in square brackets where its number goes; the system puts the number in):")
    lines += [f"- [{k}]: {v.means}" for k, v in slots.items()] or ["- (none)"]
    if band_words:
        lines.append("FINWERSE SCORE (a separate score, -100 to 100): " + ", ".join(f"{k} {v}" for k, v in band_words.items()))
    if decision:
        lines.append("The system already starts with: \"Ask AI can't advise what to do with a stock.\" Do not write that yourself.")
    if forecast:
        lines.append("The system already starts with: \"Ask AI can't forecast prices.\" Do not write that yourself.")
    return "\n".join(lines)


def parse_writer(text: str) -> Optional[Tuple[str, List[str]]]:
    """ANSWER: ... / POINTS: - ... into (answer, points). None when the shape is not there."""
    t = (text or "").strip()
    m = re.search(r"ANSWER:\s*(.+?)(?:\n\s*POINTS:\s*(.*))?$", t, flags=re.DOTALL | re.IGNORECASE)
    if not m:
        return None
    answer = " ".join(m.group(1).split())
    points = []
    for line in (m.group(2) or "").splitlines():
        line = re.sub(r"^\s*(?:[-*\u2022]|\d+[.)])\s*", "", line).strip()
        if line:
            points.append(" ".join(line.split()))
    return (answer, points) if answer else None


_SHORT_NAME = re.compile(r"\s+(?:limited|ltd\.?)$", re.IGNORECASE)
_WRONG_VERB = re.compile(r"\b(?:match(?:ed|es)?|equal(?:led|ed|s)?|tied?)\b", re.IGNORECASE)


def check(answer: str, points: Sequence[str], slots: Dict[str, Slot], names: Sequence[str], user_message: str, stock_name: str = "",
          period: Optional[str] = None) -> List[str]:
    """Reasons the writer's text cannot be shown (empty = fine). Checked BEFORE the slots are filled."""
    reasons: List[str] = []
    if period and SLOT_RE.search(answer) and not any(d in _HYPHENS.sub("-", answer).replace("-", " ") for d in DURATION_PHRASES):
        reasons.append("no_period")           # a number in the answer always says over how long
    short = _SHORT_NAME.sub("", stock_name or "").strip()
    if short and short.lower() not in answer.lower():
        reasons.append("stock_name")          # the answer names the resolved company (not an old name or a nickname)
    if any(_WRONG_VERB.search(x) for x in [answer, *points]):
        reasons.append("count_verb")          # "matched the market 49 out of 100" misstates what the count counts
    if not points:
        reasons.append("no_points")
    if len(points) > POINTS_MAX:
        reasons.append("too_many_points")
    if len(SLOT_RE.sub("N", answer).split()) > ANSWER_MAX_WORDS:
        reasons.append("answer_too_long")
    for part in [answer, *points]:
        for s in SLOT_RE.findall(part):
            if s not in slots:
                reasons.append(f"unknown_slot:{s}")
        bare = SLOT_RE.sub("N", part)
        if any(len(x.split()) > POINT_MAX_WORDS for x in [bare]) and part is not answer:
            reasons.append("point_too_long")
        if long_sentences(bare, SENTENCE_MAX):
            reasons.append("sentence_too_long")
        masked = _HYPHENS.sub("-", SLOT_RE.sub(" ", part))
        for p in ALLOWED_PHRASES:
            masked = masked.replace(p, " ")
        if prose_issues(masked, names, allow_constants=True, strict=True):
            reasons.append("prose")
        if find_banned_wording(SLOT_RE.sub("N", part), names, user_message):
            reasons.append("wording")
    return sorted(set(reasons))


_MOVE_NO_MORE = re.compile(r"(\[move_[a-z]+\])(?!\s+or\s+more)")


def tidy(part: str) -> str:
    """Small safe repairs before filling: a move is 'at least this much', so it always reads 'X or more'; a point starts with a capital
    letter and ends with a full stop."""
    t = _MOVE_NO_MORE.sub(r"\1 or more", part.strip())
    if t and t[0].islower():
        t = t[0].upper() + t[1:]
    if t and t[-1] not in ".!?":
        t += "."
    return t


def fill(part: str, slots: Dict[str, Slot]) -> str:
    return SLOT_RE.sub(lambda m: slots[m.group(1)].value, tidy(part))


def points_text(points: Sequence[str]) -> str:
    return "\n".join(f"- {p}" for p in points)
