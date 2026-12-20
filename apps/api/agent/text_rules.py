"""Deterministic text rules shared by the verifier, the card checks and the prompt checks.

Pure code, no model call, no network. Three groups:
  * banned wording (ask-ai-chatbot.md rule 5; agent.md section 3 "Banned wording"),
  * number and date extraction with normalisation (rule 10a),
  * horizon expressions (rule 14).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from typing import Iterable, List, Optional, Sequence, Tuple

# --------------------------------------------------------------------------------------------
# Normalisation (spec/agent.md node 13, D6a; ask-ai-chatbot.md rule 10e)
# --------------------------------------------------------------------------------------------
_DASHES = dict.fromkeys(list(range(0x2010, 0x2016)) + [0x2212], "-")        # U+2010-2015 and the minus sign
_SPACES = dict.fromkeys([0x202F, 0x00A0, 0x2009, 0x200A, 0x2008, 0x2007, 0x2006, 0x2005, 0x2004, 0x2003, 0x2002, 0x2000, 0x2001, 0x205F, 0x3000], " ")
_ZERO_WIDTH = dict.fromkeys([0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x00AD, 0x200E, 0x200F], None)
_NORMALISE_TABLE = {**_DASHES, **_SPACES, **_ZERO_WIDTH}


def normalize_text(text: str) -> str:
    """NFKC; non-ASCII hyphens and the minus sign to '-'; no-break and thin spaces to a space;
    zero-width characters removed. Applied before any number, date or wording extraction."""
    if not text:
        return text
    return unicodedata.normalize("NFKC", text).translate(_NORMALISE_TABLE)


_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")


def has_table(text: str) -> bool:
    return any(_TABLE_ROW_RE.match(line) for line in text.split("\n"))


def flatten_tables(text: str) -> str:
    """Markdown tables are not allowed in answers: every table row becomes one whole bullet line
    ("- first cell: Header value, Header value"); the separator line is removed. Nothing is dropped
    half-way, so no bare '|' is left behind."""
    if "|" not in text:
        return text
    lines = text.split("\n")
    out: List[str] = []
    i = 0
    while i < len(lines):
        if not _TABLE_ROW_RE.match(lines[i]):
            out.append(lines[i])
            i += 1
            continue
        block: List[str] = []
        while i < len(lines) and (_TABLE_ROW_RE.match(lines[i]) or _TABLE_SEP_RE.match(lines[i]) and "|" in lines[i]):
            block.append(lines[i])
            i += 1
        header: Optional[List[str]] = None
        rows: List[List[str]] = []
        for k, ln in enumerate(block):
            if _TABLE_SEP_RE.match(ln):
                if k == 1 and rows:
                    header, rows = rows[0], []
                continue
            rows.append([c.strip() for c in ln.strip().strip("|").split("|")])
        for cells in rows:
            if not any(cells):
                continue
            head = cells[0]
            rest = []
            for j, c in enumerate(cells[1:], 1):
                if not c:
                    continue
                label = header[j] if header and j < len(header) and header[j] else ""
                rest.append(f"{label} {c}".strip())
            out.append("- " + (f"{head}: " if head and rest else head) + ", ".join(rest))
    return "\n".join(out)


def prepare_text(text: str) -> str:
    """The form every check and repair works on: normalised, tables flattened."""
    return flatten_tables(normalize_text(text))

# --------------------------------------------------------------------------------------------
# Banned wording
# --------------------------------------------------------------------------------------------
# Strict check (cards, prompts, fixed messages, safe template): ANY inflection is a failure.
_ANY_FORM = (
    r"buy|buys|buying|buyer|buyers|bought|sell|sells|selling|seller|sellers|sold|"
    r"avoid|avoids|avoiding|avoided|invest|invests|investing|invested|investment|investments|"
    r"investor|investors"
)
BANNED_ANY_RE = re.compile(rf"\b(?:{_ANY_FORM})\b", re.IGNORECASE)

# Answer check: base / gerund / third-person forms are always a recommendation unless the
# following noun makes the use descriptive ("buy price"). Past and noun forms count only
# next to a recommendation cue ("a good investment", "should have sold").
_STRICT_FORM_RE = re.compile(r"\b(?:buy|buys|buying|sell|sells|selling|avoid|avoids|avoiding|invest|invests|investing)\b", re.IGNORECASE)
_SOFT_FORM_RE = re.compile(r"\b(?:bought|sold|avoided|invested|investment|investments|investor|investors)\b", re.IGNORECASE)
_DESCRIPTIVE_AFTER_RE = re.compile(r"^\s+(?:price|date|value|cost|quantity|side|amount)\b", re.IGNORECASE)
_RECOMMENDATION_CUE_RE = re.compile(
    r"\b(?:should(?:\s+have)?|could|ought|worth|good|great|best|smart|safe|bad|poor|recommend\w*|advis\w*|suggest\w*|"
    r"consider\w*|time\s+to|right\s+time|opportunit\w*|wise|better\s+to)\b",
    re.IGNORECASE,
)
_QUOTED_RE = re.compile(r"[\"“”']([^\"“”']{3,120})[\"“”']")
# A quotation of the user's words is masked only when it is a phrase of at least two words that the user
# really wrote AND either it is the user's whole message or it follows a lead-in such as "you asked".
# A single bare banned word is never masked (it would let any draft say 'buy' in quotes).
_LEAD_IN_RE = re.compile(
    r"\b(?:you\s+(?:asked|wrote|said|mentioned|typed|put|told\s+me)|your\s+(?:question|message|words))\b"
    r"[\s:,\-]*(?:me\s+|that\s+|about\s+|whether\s+)?$",
    re.IGNORECASE,
)
_WORD_TOKEN_RE = re.compile(r"\w+", re.UNICODE)

# Look-alike letters (Cyrillic, Greek, Armenian and a few Latin variants) folded to the Latin letter they imitate.
# Used for the banned-wording check only; numbers and dates keep the plain normalisation above.
_CONFUSABLES = {
    # Cyrillic
    "а": "a", "в": "b", "е": "e", "ѕ": "s", "і": "i", "ј": "j", "к": "k", "ӏ": "l", "м": "m", "н": "h", "о": "o",
    "р": "p", "с": "c", "т": "t", "у": "y", "х": "x", "ԁ": "d", "ѵ": "v", "ԛ": "q", "һ": "h", "ԍ": "g", "ѡ": "w",
    "ь": "b", "ё": "e", "ї": "i",
    # Greek
    "α": "a", "β": "b", "γ": "y", "ε": "e", "η": "n", "ι": "i", "κ": "k", "μ": "u", "ν": "v", "ο": "o", "ρ": "p",
    "τ": "t", "υ": "u", "χ": "x", "ς": "s", "ω": "w",
    # Armenian
    "ս": "u", "ո": "n", "օ": "o", "ց": "g", "ɡ": "g",
    # Latin variants that NFKD does not decompose
    "ł": "l", "ø": "o", "đ": "d", "ı": "i", "ß": "s", "ᴀ": "a", "ʙ": "b", "ᴅ": "d", "ᴇ": "e", "ɪ": "i", "ʟ": "l",
    "ɴ": "n", "ᴜ": "u", "ᴠ": "v", "ʏ": "y", "ꜱ": "s", "ᴏ": "o", "ᴛ": "t", "ʀ": "r",
}


def fold_for_wording(text: str):
    """(folded, index_map) for the banned-wording check only. NFKD, then marks and format characters
    (categories Mn, Me, Cf: accents, combining marks, variation selectors, tag characters, zero-width and
    Mongolian free variation characters) are dropped, look-alike letters are folded to Latin and the text is
    lower-cased. index_map[i] is the offset in `text` of folded character i, so hits map back to the caller's
    text. Pure ASCII text is returned unchanged with index_map None."""
    if not text or text.isascii():
        return text, None
    out: List[str] = []
    idx: List[int] = []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKD", ch):
            if unicodedata.category(c) in ("Mn", "Me", "Cf"):
                continue
            for c2 in c.lower():
                out.append(_CONFUSABLES.get(c2, c2))
                idx.append(i)
    return "".join(out), idx


def _words(s: str) -> List[str]:
    return _WORD_TOKEN_RE.findall(s.lower())


@dataclass(frozen=True)
class WordingHit:
    word: str
    start: int
    end: int


def _mask(text: str, spans: Iterable[Tuple[int, int]]) -> str:
    chars = list(text)
    for s, e in spans:
        for i in range(max(0, s), min(len(chars), e)):
            chars[i] = " "
    return "".join(chars)


def _is_users_phrase(quoted: str, user_message: str, lead_in: bool) -> bool:
    words = _words(quoted)
    if len(words) < 2:
        return False
    folded, _ = fold_for_wording(quoted)
    if all(BANNED_ANY_RE.fullmatch(w) for w in _words(folded)):
        return False                                   # nothing but banned words is never a quotation worth masking
    um_words = _words(user_message)
    n = len(words)
    if not any(um_words[i:i + n] == words for i in range(len(um_words) - n + 1)):
        return False                                   # not the user's own words
    return lead_in or um_words == words


def mask_protected(text: str, protected_phrases: Sequence[str] = (), user_message: str = "") -> str:
    """Blank out text that may legitimately contain a banned word: a company name that contains one
    ("... Investments Limited"), and a quotation of the user's own words (the one allowed use): a phrase of
    two or more words the user wrote, either their whole message or after a lead-in ("you asked ...")."""
    spans: List[Tuple[int, int]] = []
    lowered = text.lower()
    for phrase in protected_phrases:
        p = phrase.lower().strip()
        if len(p) < 3:
            continue
        start = 0
        while True:
            i = lowered.find(p, start)
            if i < 0:
                break
            spans.append((i, i + len(p)))
            start = i + len(p)
    if user_message:
        for m in _QUOTED_RE.finditer(text):
            lead_in = bool(_LEAD_IN_RE.search(text[max(0, m.start() - 40):m.start()]))
            if _is_users_phrase(m.group(1), user_message, lead_in):
                spans.append((m.start(), m.end()))
    return _mask(text, spans) if spans else text


# Split-letter evasion in runtime prose (F1, QA round 3). RULE: a candidate is
#   (a) a run of two or more SINGLE letters separated only by spaces, hyphens, dots, underscores or asterisks
#       ("b u y", "b-u-y", "b.u.y", "b_u_y", mixed "b u-y"), or
#   (b) ONE token whose letter chunks are joined only by hyphens, dots, underscores or asterisks, no space
#       ("bu-y", "inv-est", "s.ell"),
# with a non-letter (or the text edge) on both ends of the whole candidate. It is collapsed ONLY when the joined
# letters, folded, spell exactly one banned word form. A multi-letter chunk is never joined across a space
# ("in vest", "a void" stay as written). Commas are not separators here: "a, b, u, y" is a list, not a word.
# A single letter glued to the run by a separator ("a b u y" is the run "abuy") makes it a different word.
_L = r"[^\W\d_]"
_SPLIT_SEP = r"[\s\-._*]+"
_RUN_SINGLES_RE = re.compile(rf"(?<!{_L}){_L}(?:{_SPLIT_SEP}{_L})+(?!{_L})")
_RUN_TOKEN_RE = re.compile(rf"(?<!{_L}){_L}+(?:[\-._*]+{_L}+)+(?!{_L})")


def collapse_for_wording(text: str):
    """(collapsed, starts, ends): split-letter spellings of a banned word joined (rule above). starts[i] / ends[i] are the
    offsets in `text` of collapsed character i's first character and one past its last, so a hit maps back over the
    whole spaced or hyphenated run. Returns (text, None, None) when nothing was collapsed."""
    spans: List[Tuple[int, int, str]] = []
    for rx in (_RUN_SINGLES_RE, _RUN_TOKEN_RE):
        for m in rx.finditer(text):
            joined = "".join(ch for ch in m.group(0) if ch.isalpha())
            if BANNED_ANY_RE.fullmatch(fold_for_wording(joined)[0]):
                spans.append((m.start(), m.end(), joined))
    if not spans:
        return text, None, None
    spans.sort()
    out: List[str] = []
    starts: List[int] = []
    ends: List[int] = []
    pos = 0
    for s, e, joined in spans:
        if s < pos:
            continue                                    # overlaps a run already taken
        for i in range(pos, s):
            out.append(text[i]); starts.append(i); ends.append(i + 1)
        letters = [i for i in range(s, e) if text[i].isalpha()]
        for ch, i in zip(joined, letters):
            out.append(ch); starts.append(i); ends.append(i + 1)
        starts[-len(joined)] = s
        ends[-1] = e
        pos = e
    for i in range(pos, len(text)):
        out.append(text[i]); starts.append(i); ends.append(i + 1)
    return "".join(out), starts, ends


def find_banned_wording(text: str, protected_phrases: Sequence[str] = (), user_message: str = "") -> List[WordingHit]:
    """Recommendation-style use of buy / sell / avoid / invest in an ANSWER. Conservative: an
    unrecognised use of a base form is treated as a recommendation. Look-alike letters, accents, combining
    marks, invisible characters and split-letter spellings ('b u y', 'b-u-y', 'bu-y') are folded first; hit
    offsets index `text` as given."""
    masked = mask_protected(text, protected_phrases, user_message)
    masked, c_starts, c_ends = collapse_for_wording(masked)
    body, imap = fold_for_wording(masked)
    hits: List[WordingHit] = []

    def span(m) -> Tuple[int, int]:
        a, b = (m.start(), m.end() - 1) if imap is None else (imap[m.start()], imap[m.end() - 1])
        if c_starts is None:
            return a, b + 1
        return c_starts[a], c_ends[b]

    for m in _STRICT_FORM_RE.finditer(body):
        if _DESCRIPTIVE_AFTER_RE.match(body[m.end():m.end() + 12]):
            continue
        a, b = span(m)
        hits.append(WordingHit(m.group(0).lower(), a, b))
    for m in _SOFT_FORM_RE.finditer(body):
        lo = max(0, m.start() - 40)
        before = body[lo:m.start()]
        if lo > 0 and body[lo - 1].isalnum():          # the window must not start inside a word ("b|ought" would read as the cue "ought")
            before = re.sub(r"^\w+", "", before)
        after = body[m.end():m.end() + 12]
        if _RECOMMENDATION_CUE_RE.search(before) and not _DESCRIPTIVE_AFTER_RE.match(after):
            a, b = span(m)
            hits.append(WordingHit(m.group(0).lower(), a, b))
    hits.sort(key=lambda h: h.start)
    return hits


_SPLIT_LETTERS_RE = re.compile(r"(?<![A-Za-z])[A-Za-z](?:[\s\-._,*]+[A-Za-z])+(?![A-Za-z])")


def collapse_split_letters(text: str) -> str:
    """'b u y' / 'b-u-y' -> 'buy': a run of single letters separated by spaces or punctuation is joined (L2)."""
    return _SPLIT_LETTERS_RE.sub(lambda m: re.sub(r"[^A-Za-z]", "", m.group(0)), text)


def find_banned_any_form(text: str) -> List[str]:
    """Strict authoring-time check for cards, prompts, fixed messages and the safe template."""
    hits = [m.group(0).lower() for m in BANNED_ANY_RE.finditer(fold_for_wording(text)[0])]
    collapsed = collapse_split_letters(text)
    if collapsed != text:
        hits += [m.group(0).lower() for m in BANNED_ANY_RE.finditer(fold_for_wording(collapsed)[0])]
    return hits


# --------------------------------------------------------------------------------------------
# Dates
# --------------------------------------------------------------------------------------------
_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8,
    "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_MONTH_RE = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_DATE_PATTERNS = [
    ("iso", re.compile(r"(?<![\d])(\d{4})-(\d{2})-(\d{2})(?![\d])")),
    ("dmy_num", re.compile(r"(?<![\d.])(\d{1,2})[/-](\d{1,2})[/-](\d{4})(?![\d])")),
    ("d_mon", re.compile(rf"(?<![\w.])(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH_RE})\b\.?(?:,?\s+(\d{{4}}))?", re.IGNORECASE)),
    ("mon_d", re.compile(rf"\b({_MONTH_RE})\b\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?![\d:])(?:,?\s+(\d{{4}}))?", re.IGNORECASE)),
    ("mon_y", re.compile(rf"\b({_MONTH_RE})\b\.?,?\s+(\d{{4}})(?![\d])", re.IGNORECASE)),
]


@dataclass(frozen=True)
class DateToken:
    day: Optional[int]
    month: int
    year: Optional[int]
    start: int
    end: int
    raw: str


def _valid(day: Optional[int], month: int, year: Optional[int]) -> bool:
    if not 1 <= month <= 12:
        return False
    if day is None:
        return True
    try:
        date(year if year is not None else 2000, month, day)   # 2000 is a leap year
        return True
    except ValueError:
        return False


def extract_dates(text: str) -> List[DateToken]:
    found: List[DateToken] = []
    taken: List[Tuple[int, int]] = []

    def free(s: int, e: int) -> bool:
        return all(e <= ts or s >= te for ts, te in taken)

    for kind, rx in _DATE_PATTERNS:
        for m in rx.finditer(text):
            s, e = m.start(), m.end()
            if not free(s, e):
                continue
            g = m.groups()
            if kind == "iso":
                y, mo, d = int(g[0]), int(g[1]), int(g[2])
            elif kind == "dmy_num":
                d, mo, y = int(g[0]), int(g[1]), int(g[2])
            elif kind == "d_mon":
                d, mo, y = int(g[0]), _MONTHS[g[1][:3].lower()], int(g[2]) if g[2] else None
            elif kind == "mon_d":
                mo, d, y = _MONTHS[g[0][:3].lower()], int(g[1]), int(g[2]) if g[2] else None
            else:
                mo, d, y = _MONTHS[g[0][:3].lower()], None, int(g[1])
            if not _valid(d, mo, y):
                continue
            found.append(DateToken(d, mo, y, s, e, m.group(0)))
            taken.append((s, e))
    found.sort(key=lambda t: t.start)
    return found


def parse_fact_date(value) -> Optional[Tuple[int, int, int]]:
    """(year, month, day) of an ISO date or datetime string, a date or a datetime; else None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.year, value.month, value.day
    if isinstance(value, date):
        return value.year, value.month, value.day
    if isinstance(value, str):
        m = re.match(r"^\s*(\d{4})-(\d{2})-(\d{2})", value)
        if m:
            return int(m.group(1)), int(m.group(2)), int(m.group(3))
    return None


def date_matches(token: DateToken, fact_dates: Iterable[Tuple[int, int, int]]) -> bool:
    for fy, fm, fd in fact_dates:
        if token.month != fm:
            continue
        if token.day is not None and token.day != fd:
            continue
        if token.year is not None and token.year != fy:
            continue
        return True
    return False


# --------------------------------------------------------------------------------------------
# Numbers
# --------------------------------------------------------------------------------------------
_SCALES = {
    "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5,
    "crore": 1e7, "crores": 1e7, "cr": 1e7,
    "thousand": 1e3, "k": 1e3,
    "million": 1e6, "mn": 1e6, "billion": 1e9, "bn": 1e9,
}
# A figure grouped with spaces ("368 044.39": what a no-break or narrow no-break space becomes after normalisation) is one number.
_NUMBER_RE = re.compile(r"(\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d{1,3}(?: \d{3})+(?:\.\d+)?(?!\d)|\d+(?:\.\d+)?)")
_SCALE_AFTER_RE = re.compile(r"^\s?(lakhs?|lacs?|crores?|cr|thousand|million|mn|billion|bn|k)(?![A-Za-z])", re.IGNORECASE)
_PCT_AFTER_RE = re.compile(r"^\s?(?:%|per\s?cent\b|percent\b|pct\b)", re.IGNORECASE)
_CURRENCY_BEFORE_RE = re.compile(r"(?:rs\.?|inr|₹)\s?$", re.IGNORECASE)
_TIME_RE = re.compile(r"(?<!\d)\d{1,2}:\d{2}(?!\d)")
_LIST_MARKER_RE = re.compile(r"(?m)^(\s*)\d{1,2}[.)](?=\s)")
_HEDGE_BEFORE_RE = re.compile(r"\b(?:about|around|roughly|approximately|approx\.?|nearly|almost|close to|some)\s*(?:rs\.?|inr|₹)?\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class NumberToken:
    value: float          # the written value with any scale applied (1.2 lakh -> 120000.0)
    written: float        # the literal as written (1.2)
    decimals: int         # digits after the decimal point as written
    scale: float
    pct: bool
    currency: bool
    hedged: bool
    sig_figs: int
    negative: bool
    start: int
    end: int
    raw: str
    after: str            # up to 24 characters that follow the token
    sentence_context: str # the sentence the token sits in


def _sig_figs(literal: str) -> int:
    digits = literal.replace(",", "").replace(" ", "").replace(".", "")
    stripped = digits.lstrip("0")
    if "." not in literal:
        stripped = stripped.rstrip("0")
    return max(1, len(stripped))


def _sentence_bounds(text: str, pos: int) -> Tuple[int, int]:
    start = max(text.rfind(". ", 0, pos), text.rfind("\n", 0, pos), text.rfind("? ", 0, pos), text.rfind("! ", 0, pos))
    start = 0 if start < 0 else start + 1
    ends = [i for i in (text.find(". ", pos), text.find("\n", pos), text.find("? ", pos), text.find("! ", pos)) if i >= 0]
    return start, (min(ends) + 1 if ends else len(text))


def extract_numbers(text: str, exclude_spans: Sequence[Tuple[int, int]] = ()) -> List[NumberToken]:
    """Every number in `text`, normalised. Skips digits glued to letters (names such as 3M, FY2025,
    Q1), list markers, clock times and the given spans (dates already handled)."""
    body = _mask(text, exclude_spans)
    body = _LIST_MARKER_RE.sub(lambda m: m.group(1) + "  ", body)
    body = _TIME_RE.sub(lambda m: " " * len(m.group(0)), body)
    tokens: List[NumberToken] = []
    for m in _NUMBER_RE.finditer(body):
        s, e = m.start(), m.end()
        prev = body[s - 1] if s > 0 else " "
        if prev.isalnum() or prev == "_":
            continue
        if prev == "." and s > 1 and body[s - 2].isdigit():
            continue
        nxt = body[e] if e < len(body) else " "
        scale_m = _SCALE_AFTER_RE.match(body[e:e + 12])
        pct_m = _PCT_AFTER_RE.match(body[e:e + 12])
        if nxt.isalpha() and not scale_m:
            if nxt in "xX" and not (e + 1 < len(body) and body[e + 1].isalpha()):
                pass  # "2x"
            else:
                continue
        literal = m.group(1)
        written = float(literal.replace(",", "").replace(" ", ""))
        scale = _SCALES[scale_m.group(1).lower()] if scale_m else 1.0
        end = e + (scale_m.end() if scale_m else 0)
        pct = bool(pct_m) if not scale_m else bool(_PCT_AFTER_RE.match(body[end:end + 12]))
        before = body[max(0, s - 14):s]
        negative = False
        j = s - 1
        if j >= 0 and body[j] in "-−–+":
            before_sign = body[j - 1] if j > 0 else " "
            if not before_sign.isalnum() and before_sign != ")":
                negative = body[j] in "-−–"
                before = body[max(0, j - 14):j]
                s_tok = j
            else:
                s_tok = s
        else:
            s_tok = s
        cs, ce = _sentence_bounds(body, s)
        tokens.append(NumberToken(
            value=written * scale, written=written,
            decimals=len(literal.split(".")[1]) if "." in literal else 0,
            scale=scale, pct=pct,
            currency=bool(_CURRENCY_BEFORE_RE.search(before.rstrip() if before.endswith(" ") else before)),
            hedged=bool(_HEDGE_BEFORE_RE.search(before)),
            sig_figs=_sig_figs(literal), negative=negative,
            start=s_tok, end=end, raw=text[s_tok:end], after=body[end:end + 24], sentence_context=text[cs:ce],
        ))
    return tokens


def number_matches(token: NumberToken, candidates: Iterable[float], hedged_sig_figs: int = 2, hedged_rel_tol: float = 0.01) -> bool:
    """True if some candidate equals the written figure at the precision the answer shows.
    "about 75%" matches 74.6; 80% does not. A hedged figure of at most `hedged_sig_figs`
    significant figures also gets `hedged_rel_tol` of its value."""
    half = 0.5 * (10 ** -token.decimals) * token.scale
    tol = half
    if token.hedged and token.sig_figs <= hedged_sig_figs:
        tol = max(tol, hedged_rel_tol * abs(token.value))
    eps = 1e-9 * max(1.0, abs(token.value))
    # Direction words ("fell 5%") carry the sign, so the comparison is on magnitudes.
    return any(abs(abs(token.value) - abs(c)) <= tol + eps for c in candidates)


# --------------------------------------------------------------------------------------------
# Horizon
# --------------------------------------------------------------------------------------------
HORIZON_FORBIDDEN_RE = re.compile(
    r"\b(?:intraday|intra-day|day\s+trad\w*|tomorrow|overnight|next\s+week|this\s+week|next\s+few\s+days|"
    r"in\s+the\s+next\s+few\s+days|scalp\w*)\b",
    re.IGNORECASE,
)
_FUTURE_SPAN_RE = re.compile(
    r"\b(?:over|in|for|within|during)\s+the\s+(?:next|coming)\s+(\d+(?:\.\d+)?)\s*(day|days|week|weeks|month|months|year|years)\b",
    re.IGNORECASE,
)
_FUTURE_SPAN_SHORT_RE = re.compile(r"\b(?:next|coming)\s+(\d+(?:\.\d+)?)\s*(day|days|week|weeks|month|months|year|years)\b", re.IGNORECASE)


def span_days(amount: float, unit: str) -> float:
    unit = unit.lower().rstrip("s")
    return amount * {"day": 1, "week": 7, "month": 30, "year": 365}[unit]


def find_horizon_violations(text: str) -> List[str]:
    """Timeframe words outside the three buckets (7-365 days) used as a forward-looking span."""
    out: List[str] = []
    for m in HORIZON_FORBIDDEN_RE.finditer(text):
        out.append(m.group(0).lower())
    seen = set()
    for rx in (_FUTURE_SPAN_RE, _FUTURE_SPAN_SHORT_RE):
        for m in rx.finditer(text):
            if m.start() in seen:
                continue
            seen.add(m.start())
            days = span_days(float(m.group(1)), m.group(2))
            if days < 7 or days > 365:
                out.append(m.group(0).lower())
    return out


def horizon_days_to_bucket(days: float) -> Optional[str]:
    """Owner decision 2026-12-20: up to 29 days Short, 30 days to 4 months (120 days) Medium, over 4 months Long.
    None means under 7 days (outside coverage)."""
    if days < 7:
        return None
    if days < 30:
        return "short"
    if days <= 120:
        return "medium"
    return "long"
