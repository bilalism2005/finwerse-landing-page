"""The verifier (spec/agent.md node 13; ask-ai-chatbot.md rules 10, 10a-10d).

Deterministic code: no model call, no network, no clock. Every number and date in a draft must
exist in the facts fetched this turn after normalisation; banned wording and a horizon outside the
three buckets are the other hard failures. Soft style issues are logged and never block. On a
hard failure it first repairs in code (substitute the matching fact's value, or drop the
offending sentence), re-checks, and only then reports that a regeneration is needed.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import config
from .schema import Fact
from .text_rules import (
    DateToken, NumberToken, date_matches, extract_dates, extract_numbers, find_banned_wording,
    find_horizon_violations, has_table, mask_protected, normalize_text, number_matches, parse_fact_date, prepare_text,
)

HARD_CODES = ("number_not_in_facts", "date_not_in_facts", "banned_wording", "horizon_out_of_range", "input_too_long")
SOFT_CODES = ("too_long", "missing_as_of", "repeated_sentence", "advice_phrasing", "table_in_answer")
TOO_LONG_WORDS = 150   # D7: the short answer shape is 60-120 words; a longer draft only logs a soft warning

_BAND_NUMBERS = {40.0, 41.0, 65.0, 66.0, 100.0}
_BAND_WORDS_RE = re.compile(r"\b(?:red|amber|green|band|scale|range|out of|bands)\b", re.IGNORECASE)
_HORIZON_NUMBERS = {1.0, 4.0, 7.0, 12.0, 30.0}
_HORIZON_UNIT_AFTER_RE = re.compile(r"^\s*(?:[-–]|to)?\s*\d*\s*(?:day|days|week|weeks|month|months|year|years)\b", re.IGNORECASE)
_HISTORY_DAYS_AFTER_RE = re.compile(r"^\s*[- ]?days?\b", re.IGNORECASE)
_ADVICE_RE = re.compile(r"\b(?:you\s+should|i\s+recommend|we\s+recommend|my\s+advice|you\s+must|consider\s+(?:adding|reducing|trimming|exiting|holding))\b", re.IGNORECASE)
_SENTENCE_RE = re.compile(r".*?(?:[.!?]+(?=\s|$)|\n|$)\s*", re.DOTALL)
_LABEL_WORD_RE = re.compile(r"[a-z0-9]+")
_LABEL_STOP = {"the", "of", "a", "an", "and", "for", "in", "on", "to"}
_CURRENCY_PREFIX_RE = re.compile(r"(?:rs\.?|inr|₹)\s?$", re.IGNORECASE)
_PCT_SUFFIX_RE = re.compile(r"^\s?(?:%|per\s?cent\b|percent\b|pct\b)", re.IGNORECASE)
_SCALE_FACTORS = {"crore": 1e7, "lakh": 1e5}

# Numbers that sit inside explainer cards are NOT reference numbers for facts (a card saying "above 70" must not let
# "RSI is 70" through). A card number counts only as a threshold/definition number (the number is within 3 words after a
# threshold word, or is one end of a range such as "41 to 65"), and a draft may use it only in that same kind of context.
_THRESHOLD_BEFORE_RE = re.compile(
    r"\b(?:above|below|under|over|between|from|to|beyond|at\s+least|at\s+most|less\s+than|more\s+than)\b"
    r"(?:[\s,]+[\w.%+\-]+){0,2}[\s,]*[\-+\u2212\u2013]?\s*(?:rs\.?\s*|inr\s*|\u20b9\s*)?$", re.IGNORECASE)
_RANGE_AFTER_RE = re.compile(r"^\s*(?:to|and|[-\u2013])\s*[\-+\u2212\u2013]?\s*\d", re.IGNORECASE)
_SENTENCE_BREAK_RE = re.compile(r"[.!?]\s|\n")
_SENTIMENT_WORDS_RE = re.compile(r"\b(?:news|sentiment|headlines?|articles?)\b", re.IGNORECASE)
_SCORE_RANGE_RE = re.compile(r"-\s?100\s*(?:to|and)\s*\+?\s?100\b", re.IGNORECASE)


def _is_year_like(tok: NumberToken) -> bool:
    return tok.decimals == 0 and tok.scale == 1.0 and not tok.pct and 1900 <= abs(tok.value) <= 2100


def threshold_context(text: str, tok: NumberToken) -> bool:
    """True when `tok` (a token of `text`) is stated as a threshold: up to 3 words after above/below/under/over/between/
    from/to/at least/at most/less than/more than/beyond, or one end of a range ("41 to 65")."""
    before = text[max(0, tok.start - 60):tok.start]
    cut = list(_SENTENCE_BREAK_RE.finditer(before))
    if cut:
        before = before[cut[-1].end():]
    if _THRESHOLD_BEFORE_RE.search(before):
        return True
    return bool(_RANGE_AFTER_RE.match(text[tok.end:tok.end + 12]))


def card_threshold_numbers(card_text: str) -> List[float]:
    """The absolute values of the genuine threshold/definition numbers stated in one card's text: never dates or years,
    and only numbers in a threshold context (so a bare Rs / % / crore / lakh figure never qualifies)."""
    text = normalize_text(card_text)
    spans = [(d.start, d.end) for d in extract_dates(text)]
    return [abs(t.value) for t in extract_numbers(text, spans) if not _is_year_like(t) and threshold_context(text, t)]


@dataclass
class Issue:
    code: str
    severity: str
    detail: str = ""
    start: int = -1
    end: int = -1

    def to_dict(self) -> Dict[str, Any]:
        return {"code": self.code, "severity": self.severity, "detail": self.detail}


@dataclass
class VerifierContext:
    facts: List[Fact]
    user_message: str = ""
    protected_phrases: List[str] = field(default_factory=list)
    card_texts: List[str] = field(default_factory=list)
    _built: bool = field(default=False, repr=False)
    _candidates: List[float] = field(default_factory=list, repr=False)
    _fact_dates: List[Tuple[int, int, int]] = field(default_factory=list, repr=False)
    _fact_years: Set[int] = field(default_factory=set, repr=False)
    _has_history: bool = field(default=False, repr=False)
    _card_thresholds: Set[float] = field(default_factory=set, repr=False)

    def build(self) -> "VerifierContext":
        if self._built:
            return self
        cands: List[float] = []
        dates: List[Tuple[int, int, int]] = []

        def add_text_numbers(text: str) -> None:
            text = normalize_text(text)
            for d in extract_dates(text):
                if d.day is not None and d.year is not None:
                    dates.append((d.year, d.month, d.day))
            for t in extract_numbers(text):
                cands.append(t.value)

        for f in self.facts:
            if f.as_of:
                d = parse_fact_date(f.as_of)
                if d:
                    dates.append(d)
            d = parse_fact_date(f.value)
            if d:
                dates.append(d)
            v = f.value
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                cands.append(float(v))
                if f.unit in _SCALE_FACTORS:
                    cands.append(float(v) * _SCALE_FACTORS[f.unit])
            elif isinstance(v, str):
                try:
                    cands.append(float(normalize_text(v).replace(",", "")))
                except ValueError:
                    pass
                add_text_numbers(v)
            if "_on_" in f.id:
                self._has_history = True
        add_text_numbers(self.user_message)
        for text in self.card_texts:
            self._card_thresholds.update(card_threshold_numbers(text))
        for ph in self.protected_phrases:
            for t in extract_numbers(normalize_text(ph)):
                cands.append(t.value)
        self._candidates = cands
        self._fact_dates = dates
        self._fact_years = {y for y, _, _ in dates}
        self._built = True
        return self


@dataclass
class VerifierResult:
    passed: bool
    text: str
    hard: List[Issue] = field(default_factory=list)
    soft: List[Issue] = field(default_factory=list)
    repairs: List[Dict[str, Any]] = field(default_factory=list)
    repaired: bool = False
    needs_regeneration: bool = False
    ms: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed, "repaired": self.repaired, "needs_regeneration": self.needs_regeneration,
            "hard_codes": [i.code for i in self.hard], "soft_codes": [i.code for i in self.soft],
            "repairs": self.repairs, "ms": round(self.ms, 3),
        }


# ------------------------------------------------------------------------------------ checking
def _number_allowed(tok: NumberToken, ctx: VerifierContext, text: str = "") -> bool:
    if number_matches(tok, ctx._candidates, config.HEDGED_SIGNIFICANT_FIGURES, config.HEDGED_RELATIVE_TOLERANCE):
        return True
    v = abs(tok.value)
    if tok.decimals == 0 and not tok.pct and tok.scale == 1.0 and 1900 <= v <= 2100 and int(v) in ctx._fact_years:
        return True
    if v in _BAND_NUMBERS and _BAND_WORDS_RE.search(tok.sentence_context):
        return True
    if v in _HORIZON_NUMBERS and _HORIZON_UNIT_AFTER_RE.match(tok.after):
        return True
    if v in (3.0, 15.0) and _HISTORY_DAYS_AFTER_RE.match(tok.after) and _SENTIMENT_WORDS_RE.search(tok.sentence_context):
        return True      # the sentiment windows the product states: about the last 3, 15 and 30 days of news
    if v == 100.0 and text and _SCORE_RANGE_RE.search(text[max(0, tok.start - 6):tok.end + 12]):
        return True      # the score range as the product states it: -100 to +100
    if (v in ctx._card_thresholds and text and not tok.currency and not tok.pct and tok.scale == 1.0 and not _is_year_like(tok)
            and threshold_context(text, tok)):
        return True      # a threshold number a reviewed card states, used by the draft in a threshold context
    if v == 10.0 and ctx._has_history and _HISTORY_DAYS_AFTER_RE.match(tok.after):
        return True
    return False


def check_text(text: str, ctx: VerifierContext) -> Tuple[List[Issue], List[Issue]]:
    """(hard, soft) issues of `text`, with character spans for the hard ones (spans index the
    normalised, table-flattened text, which is what `verify` returns and repairs)."""
    raw_has_table = has_table(text)
    text = prepare_text(text)
    if len(text) > config.VERIFIER_MAX_CHARS:
        # The number/date scanners are not linear on pathological input (long digit or comma runs);
        # an answer this long is never a valid one, so reject it without scanning (hard failure).
        return [Issue("input_too_long", "hard", f"{len(text)} characters")], []
    ctx.build()
    hard: List[Issue] = []
    soft: List[Issue] = []
    masked = mask_protected(text, [normalize_text(p) for p in ctx.protected_phrases])   # company names may hold digits or banned stems
    dates: List[DateToken] = extract_dates(masked)
    for d in dates:
        if not date_matches(d, ctx._fact_dates):
            hard.append(Issue("date_not_in_facts", "hard", d.raw, d.start, d.end))
    for tok in extract_numbers(masked, [(d.start, d.end) for d in dates]):
        if not _number_allowed(tok, ctx, masked):
            hard.append(Issue("number_not_in_facts", "hard", tok.raw.strip(), tok.start, tok.end))
    for hit in find_banned_wording(text, [normalize_text(p) for p in ctx.protected_phrases], normalize_text(ctx.user_message)):
        hard.append(Issue("banned_wording", "hard", hit.word, hit.start, hit.end))
    for word in find_horizon_violations(masked):
        i = masked.lower().find(word)
        hard.append(Issue("horizon_out_of_range", "hard", word, i, i + len(word)))

    words = len(text.split())
    if words > TOO_LONG_WORDS:
        soft.append(Issue("too_long", "soft", f"{words} words"))
    if ctx.facts and any(f.as_of for f in ctx.facts) and not dates and not re.search(r"\bas of\b", text, re.IGNORECASE):
        soft.append(Issue("missing_as_of", "soft"))
    seen: Set[str] = set()
    for seg in _SENTENCE_RE.findall(text):
        key = re.sub(r"\W+", " ", seg.lower()).strip()
        if len(key) > 25 and key in seen:
            soft.append(Issue("repeated_sentence", "soft", key[:40]))
            break
        seen.add(key)
    if _ADVICE_RE.search(text):
        soft.append(Issue("advice_phrasing", "soft"))
    if raw_has_table:
        soft.append(Issue("table_in_answer", "soft", "flattened"))
    return hard, soft


# ------------------------------------------------------------------------------------ repairing
def _segments(text: str) -> List[Tuple[int, int]]:
    spans = [(m.start(), m.end()) for m in _SENTENCE_RE.finditer(text) if m.end() > m.start()]
    return spans


def _label_words(fact: Fact) -> Set[str]:
    return {w for w in _LABEL_WORD_RE.findall(fact.label.lower()) if w not in _LABEL_STOP}


def _fact_for_sentence(sentence: str, tok: NumberToken, facts: Sequence[Fact]) -> Optional[Fact]:
    """The one fact this sentence is clearly about: all words of its label appear, its unit fits the
    wrong figure, and no other fact fits equally well."""
    low = sentence.lower()
    words = set(_LABEL_WORD_RE.findall(low))
    best: List[Tuple[int, Fact]] = []
    for f in facts:
        if not isinstance(f.value, (int, float)) or isinstance(f.value, bool):
            continue
        lw = _label_words(f)
        if not lw or not lw <= words:
            continue
        if f.symbol and f.symbol.lower() not in low:
            continue
        if tok.pct != (f.unit == "%"):
            continue
        if tok.currency and f.unit != "Rs":
            continue
        best.append((len(lw), f))
    if not best:
        return None
    best.sort(key=lambda p: -p[0])
    top = [f for n, f in best if n == best[0][0]]
    return top[0] if len(top) == 1 else None


def _extended_span(text: str, tok: NumberToken) -> Tuple[int, int]:
    s, e = tok.start, tok.end
    m = _CURRENCY_PREFIX_RE.search(text[max(0, s - 6):s])
    if m:
        s = max(0, s - 6) + m.start()
    pm = _PCT_SUFFIX_RE.match(text[e:e + 12])
    if pm:
        e += pm.end()
    return s, e


def _clean_boundaries(text: str, s: int, e: int) -> bool:
    """A substitution must replace a whole standalone number: never one glued to a neighbouring
    digit through '-' or '/' (a range or a date), which would leave a broken token."""
    before = text[max(0, s - 2):s]
    after = text[e:e + 2]
    if re.search(r"\d[-/]$", before) or re.match(r"^[-/]\d", after):
        return False
    return True


def _tidy(text: str) -> str:
    """Remove lines left holding only table or list punctuation; collapse blank runs."""
    lines = [ln for ln in text.split("\n") if not (ln.strip() and re.fullmatch(r"[\s|:\-*#>]+", ln))]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines))


def _repair_once(text: str, hard: Sequence[Issue], ctx: VerifierContext) -> Tuple[str, List[Dict[str, Any]], bool]:
    segs = _segments(text)
    if not segs:
        return text, [], False
    by_seg: Dict[int, List[Issue]] = {}
    for iss in hard:
        for idx, (s, e) in enumerate(segs):
            if s <= max(iss.start, 0) < e:
                by_seg.setdefault(idx, []).append(iss)
                if iss.code == "banned_wording":
                    # a split-letter spelling ("b. u. y.") can run over several segments: all of them go
                    for idx2 in range(idx + 1, len(segs)):
                        if segs[idx2][0] < iss.end:
                            by_seg.setdefault(idx2, []).append(iss)
                break
    repairs: List[Dict[str, Any]] = []
    dropped: Set[int] = set()
    edits: List[Tuple[int, int, str]] = []
    toks_all = extract_numbers(mask_protected(text, [normalize_text(p) for p in ctx.protected_phrases]))
    for idx, issues in by_seg.items():
        s, e = segs[idx]
        sentence = text[s:e]
        codes = {i.code for i in issues}
        number_issues = [i for i in issues if i.code == "number_not_in_facts"]
        only_numbers = codes == {"number_not_in_facts"}
        if only_numbers and len(number_issues) == 1:
            tok = next((t for t in toks_all if t.start == number_issues[0].start), None)
            fact = _fact_for_sentence(sentence, tok, ctx.facts) if tok else None
            if fact is not None and fact.display and _clean_boundaries(text, *_extended_span(text, tok)):
                es, ee = _extended_span(text, tok)
                edits.append((es, ee, fact.display))
                repairs.append({"type": "substitute", "from": text[es:ee], "to": fact.display, "fact_id": fact.id})
                continue
        if codes == {"date_not_in_facts"} and len(issues) == 1:
            as_ofs = {str(f.as_of)[:10] for f in ctx.facts if f.as_of}
            if len(as_ofs) == 1:
                iss = issues[0]
                new = next(iter(as_ofs))
                edits.append((iss.start, iss.end, new))
                repairs.append({"type": "substitute", "from": text[iss.start:iss.end], "to": new, "fact_id": None})
                continue
        dropped.add(idx)
        repairs.append({"type": "drop_sentence", "codes": sorted(codes), "text": sentence.strip()[:80]})

    first_content = next((i for i, (s, e) in enumerate(segs) if text[s:e].strip() and not text[s:e].lstrip().startswith("#")), 0)
    ok = (first_content not in dropped
          and len(dropped) <= config.MAX_REPAIR_DROPPED_SHARE * len(segs)
          and len(dropped) < len(segs))
    pieces: List[str] = []
    cursor = 0
    edit_map = sorted(edits)
    for idx, (s, e) in enumerate(segs):
        pieces.append(text[cursor:s])
        cursor = e
        if idx in dropped:
            continue
        seg_text = text[s:e]
        for es, ee, rep in reversed([x for x in edit_map if s <= x[0] < e]):
            seg_text = seg_text[:es - s] + rep + seg_text[ee - s:]
        pieces.append(seg_text)
    pieces.append(text[cursor:])
    return _tidy("".join(pieces)), repairs, ok


def verify(draft: str, ctx: VerifierContext, repair: bool = True) -> VerifierResult:
    """Check `draft`; on a hard failure repair in code and re-check. `needs_regeneration` is set
    only when repair could not produce a clean text."""
    t0 = time.perf_counter()
    hard, soft = check_text(draft, ctx)
    draft = prepare_text(draft)   # D6a: the text is normalised and tables flattened before checks and repair
    if not hard:
        return VerifierResult(True, draft, [], soft, [], False, False, (time.perf_counter() - t0) * 1000)
    if not repair or len(draft) > config.VERIFIER_MAX_CHARS:   # too long: nothing to repair in code, regenerate
        return VerifierResult(False, draft, hard, soft, [], False, True, (time.perf_counter() - t0) * 1000)
    text = draft
    all_repairs: List[Dict[str, Any]] = []
    for _ in range(3):
        text2, repairs, ok = _repair_once(text, hard, ctx)
        all_repairs.extend(repairs)
        if not ok or not text2.strip():
            return VerifierResult(False, draft, hard, soft, all_repairs, False, True, (time.perf_counter() - t0) * 1000)
        text = text2
        hard, soft2 = check_text(text, ctx)
        if not hard:
            return VerifierResult(True, text.strip(), [], soft2, all_repairs, True, False, (time.perf_counter() - t0) * 1000)
    return VerifierResult(False, draft, hard, soft, all_repairs, False, True, (time.perf_counter() - t0) * 1000)


def issue_codes(result: VerifierResult) -> List[str]:
    return sorted({i.code for i in result.hard} | {i.code for i in result.soft})
