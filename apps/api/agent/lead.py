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
ANSWER_MAX_WORDS_GENERAL = 60    # no period named: the answer may cover the three periods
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
            share = float(rank["value"]) / max(float(total["value"]), 1.0)
            where = ("in the top tenth" if share <= 0.1 else "in the top quarter" if share <= 0.25 else "in the top half" if share <= 0.5
                     else "in the bottom half" if share <= 0.75 else "in the bottom quarter")
            out[f"rank_{p}"] = Slot(f"#{int(round(float(rank['value']))):,} of {int(round(float(total['value']))):,}",
                                    f"its place among all stocks today for {dur} (1 is the best); that is {where} of the list")
    _mark_largest(out, [p for p in periods if f"move_{p}" in out])
    return out


def _num_of(v: str) -> Optional[float]:
    m = re.search(r"\d+(?:\.\d+)?", v.replace(",", ""))
    return float(m.group(0)) if m else None


def _mark_largest(out: Dict[str, Slot], ps: List[str]) -> None:
    """The writer never sees a value, so code tells it which period stands out (so 'the 6-month rise stands out' is grounded)."""
    if len(ps) < 2:
        return
    for kind, words in (("move", "the biggest move of the periods shown"), ("accuracy", "the highest accuracy of the periods shown")):
        vals = {p: _num_of(out[f"{kind}_{p}"].value) for p in ps if f"{kind}_{p}" in out}
        vals = {p: v for p, v in vals.items() if v is not None}
        if len(vals) >= 2 and list(vals.values()).count(max(vals.values())) == 1:
            top = max(vals, key=vals.get)
            out[f"{kind}_{top}"] = Slot(out[f"{kind}_{top}"].value, out[f"{kind}_{top}"].means + f"; this is {words}")


def pick_period(stated: Sequence[str], slots: Dict[str, Slot]) -> Optional[str]:
    """The period the answer leads with when the user named one or more (the first with a move). None = the user named no period
    (or none of the named ones has a move): the answer then gives the general picture over every period with a move."""
    for p in stated:
        if f"move_{p}" in slots:
            return p
    return None


def general_periods(slots: Dict[str, Slot]) -> List[str]:
    return [p for p in PERIODS if f"move_{p}" in slots]


# why the stock page shows its side: the same codes and words as agent/tools.py SIDE_WHY (fall-side codes: 3, 5, 8)
PAGE_WHY = {1: "it ranks in the top half of today's stocks",
            2: "its rise reading came true clearly more often than its fall reading",
            3: "it ranks in the bottom half of today's stocks",
            4: "its rise reading came true more often, at 60 in 100 or more",
            5: "its fall reading came true more often, at 60 in 100 or more",
            6: "it ranks in the top fifth of today's stocks",
            7: "its rise reading came true at least as often as its fall reading",
            8: "its fall reading came true more often"}
FALL_WHY = frozenset({3, 5, 8})


def page_side_note(ctx: BlockContext, symbol: str, name: str, periods: Sequence[str] = PERIODS) -> Optional[str]:
    """Owner 2026-12-25: when the user asks for the other side than the stock page shows (fall when the page shows the rise, or the
    reverse), one plain sentence says which side the page shows and why. Built from stored facts only; None when the sides agree."""
    groups: Dict[Tuple[str, int], List[str]] = {}
    for p in periods:
        f = ctx.ix.get("probability", f"page_side_why_{p}", symbol)
        if f is None or not is_num(f.get("value")) or int(f["value"]) not in PAGE_WHY:
            continue
        why = int(f["value"])
        groups.setdefault(("fall" if why in FALL_WHY else "rise", why), []).append(DURATION[p])
    if not groups:
        return None
    parts = []
    for (side, why), durs in groups.items():
        when = durs[0] if len(durs) == 1 else ", ".join(durs[:-1]) + " and " + durs[-1]
        parts.append(f"For {when}, the stock page shows the {side} side, because {PAGE_WHY[why]}.")
    return " ".join(parts)


# ------------------------------------------------------------------------------------------------ code-built answer and points
def code_answer(name: str, slots: Dict[str, Slot], period: Optional[str]) -> Optional[str]:
    """The short answer from the facts: how the stock did before in times like now, for one period, or (no period) for every period."""
    if not period:
        ps = general_periods(slots)
        if not ps:
            return None
        out = []
        for i, p in enumerate(ps):          # one short sentence for each period (plain-language rule)
            mv = slots[f"move_{p}"]
            who = f"In times like now, {name}" if i == 0 else "It"
            out.append(f"{who} went {'up' if 'UP' in mv.means else 'down'} {mv.value} or more within {DURATION[p]}.")
        return " ".join(out)
    if f"move_{period}" not in slots:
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
        out = []
        for p in general_periods(slots):
            acc, most = slots.get(f"accuracy_{p}"), slots.get(f"most_{p}")
            bits = [f"this reading was right {acc.value} of the time before" if acc else "",
                    f"it beat most stocks {most.value} times out of 100" if most and "better than" in most.means.split(";")[0] else ""]
            bits = [b for b in bits if b]
            if bits:
                out.append(f"For {DURATION[p]}, " + ", and ".join(bits) + ".")
        if band_word and len(out) < POINTS_MAX:
            out.append(f"The Finwerse score reads {band_word}. It looks at price trend, company finances and news.")
        return out[:POINTS_MAX]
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
    else:
        lines.append("PERIOD: the user named none, so give the general picture over the periods in the SLOTS, most useful first.")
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


_MISPLACED = re.compile(r"\]\s*(?:or more\s+)?(?:2 weeks|1\.5 months|6 months)\b")
_SHORT_NAME = re.compile(r"\s+(?:limited|ltd\.?)$", re.IGNORECASE)
_WRONG_VERB = re.compile(r"\b(?:match(?:ed|es)?|equal(?:led|ed|s)?|tied?)\b", re.IGNORECASE)


def check(answer: str, points: Sequence[str], slots: Dict[str, Slot], names: Sequence[str], user_message: str, stock_name: str = "",
          period: Optional[str] = None, ticker: str = "") -> List[str]:
    """Reasons the writer's text cannot be shown (empty = fine). Checked BEFORE the slots are filled."""
    reasons: List[str] = []
    if SLOT_RE.search(answer) and not any(d in _HYPHENS.sub("-", answer).replace("-", " ") for d in DURATION_PHRASES):
        reasons.append("no_period")           # a number in the answer always says over how long
    periods_used = {k.rsplit("_", 1)[-1] for x in [answer, *points] for k in SLOT_RE.findall(x)}
    if not period and len(periods_used) > 1:
        # several periods in one answer: a point with a number says which period it is for, or the reader cannot tell 57 from 52
        for x in points:
            if SLOT_RE.search(x) and not any(d in _HYPHENS.sub("-", x).replace("-", " ") for d in DURATION_PHRASES):
                reasons.append("point_no_period")
                break
    if any(_MISPLACED.search(_HYPHENS.sub("-", x)) for x in [answer, *points]):
        reasons.append("period_misplaced")     # "52 1.5 months out of 100", "right [accuracy_medium] 1.5 months of the time"
    short = _SHORT_NAME.sub("", stock_name or "").strip()
    if short and short.lower() not in answer.lower() and not (ticker and re.search(rf"\b{re.escape(ticker)}\b", answer, re.IGNORECASE)):
        reasons.append("stock_name")          # the answer names the resolved company (not an old name or a nickname)
    if any(_WRONG_VERB.search(x) for x in [answer, *points]):
        reasons.append("count_verb")          # "matched the market 49 out of 100" misstates what the count counts
    if not points:
        reasons.append("no_points")
    if len(points) > POINTS_MAX:
        reasons.append("too_many_points")
    if len(SLOT_RE.sub("N", answer).split()) > (ANSWER_MAX_WORDS if period else ANSWER_MAX_WORDS_GENERAL):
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


_MOVE_NO_MORE = re.compile(r"(?<!at least )(\[move_[a-z]+\])(?!\s+or\s+more)")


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


def retry_note(reasons: Sequence[str], stock_name: str, period: Optional[str]) -> str:
    """What was wrong with the writer's last text, in plain words, for ONE more try (the checks stay exactly the same)."""
    short = _SHORT_NAME.sub("", stock_name or "").strip()
    hints = {
        "no_period": "In the ANSWER, say over how long with the word 'within', for example 'went up [move_" + (period or "medium") + "] or more within "
                     + (DURATION[period] if period else "1.5 months") + "'. Say it once, after the move.",
        "point_no_period": "This answer covers several periods, so start each point that has a number with its period, for example "
                           "'Within 6 months, it beat most stocks [most_long] times out of 100.'",
        "period_misplaced": "A period name never comes straight after a number. Write 'within 1.5 months' after the whole phrase, "
                            "for example 'beat most stocks [most_medium] times out of 100 within 1.5 months', or leave it out of the points.",
        "stock_name": f"Call the stock {short}.",
        "count_verb": "Say exactly what a count counts: 'it beat most stocks [slot] times out of 100'. Never 'matched'.",
        "no_points": "Write two to four POINTS.",
        "too_many_points": f"Write at most {POINTS_MAX} POINTS.",
        "answer_too_long": f"The ANSWER is too long. Keep it under {ANSWER_MAX_WORDS if period else ANSWER_MAX_WORDS_GENERAL} words: "
                           "the cards show every number, so say only the most useful thing.",
        "point_too_long": f"Each point must be under {POINT_MAX_WORDS} words.",
        "sentence_too_long": f"Use shorter sentences: under {SENTENCE_MAX} words each, counting each slot as one word.",
        "prose": "Do not write any digit or number word yourself. Use the slots.",
        "wording": "Describe only. Do not use words that tell the user what to do with a stock.",
        "shape": "Use exactly the shape ANSWER: then POINTS: with one point on each line starting with '- '.",
    }
    out = []
    for r in reasons:
        if r.startswith("unknown_slot:"):
            out.append(f"[{r.split(':', 1)[1]}] is not a slot. Use only the slots listed.")
        elif r in hints:
            out.append(hints[r])
    return "Your last text could not be shown. Fix this and write it again:\n" + "\n".join(f"- {x}" for x in dict.fromkeys(out))
