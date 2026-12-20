"""Ask AI Stage 3a: the action branch's deterministic planner and its wording (spec/agent.md section 5, ask-ai-chatbot.md
rules 17, 21-25, C16, C18).

The model NEVER writes anything and never supplies a parameter: the intent router only says "this is an action"; every
parameter (stock, quantity, price, date, alert condition) is read from the user's own message (and from the user's own
answers to follow-up questions) by the plain code below, checked with the same validators the REST routes use
(`services/portfolio_actions.py`), and shown on a confirmation card. Text from news, tweets or filings never reaches this
module. Nothing is written until `ActionService.decide` runs after an explicit confirm.

Pure code: no database, no model, no clock (the caller passes `today`). Everything that crosses into graph state is a plain
JSON-friendly dict.
"""
from __future__ import annotations

import hashlib
import hmac
import math
import re
import secrets
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import config
from .text_rules import BANNED_ANY_RE, fold_for_wording, mask_protected

IST = timezone(timedelta(hours=5, minutes=30))
ACTION_TYPES = ("add_holding", "edit_holding", "remove_holding", "record_sale", "create_alert", "edit_alert", "delete_alert")
# D9 (rule 21f): "add a closed trade" is a planner draft type only. It is saved under the stored action type `record_sale` with
# `params["closed_trade"] = True`, so the `chat_actions_type_chk` constraint needs no change (spec/data.md: no migration).
CLOSED_TRADE = "add_closed_trade"
ALREADY_SAVED_TEXT = "That trade is already saved in your portfolio, so I have not added it again."
PERIODS = ("short", "medium", "long")
PERIOD_LABELS = {"short": "Short (7-30 days)", "medium": "Medium (1-4 months)", "long": "Long (4-12 months)"}
SCORE_TYPES = ("overall", "technical", "safety", "sentiment")
ALERT_TYPES = ("specific_stock", "universe_wide", "portfolio_only")
ALERT_TYPE_LABELS = {"specific_stock": "One stock", "universe_wide": "Any stock", "portfolio_only": "Only my portfolio"}
DIRECTIONS = ("above", "below")
ACTION_TITLES = {
    "add_holding": "Save a new holding", "edit_holding": "Edit a holding", "remove_holding": "Remove a holding",
    "record_sale": "Record a sale", CLOSED_TRADE: "Add a closed trade", "create_alert": "Create an alert", "edit_alert": "Edit an alert", "delete_alert": "Delete an alert",
}
MAX_QUANTITY = 100_000_000
MAX_PRICE = 10_000_000.0
EARLIEST_DATE = date(1990, 1, 1)
MAX_TRIES = 3                      # re-asks of one slot before the question is dropped
MAX_OFFERED = 10

# ---------------------------------------------------------------------------------------------- tokens
def new_token() -> str:
    """The confirmation token: shown to the app once, in the `confirm` event. Only its hash is ever stored."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def token_matches(stored_hash: Optional[str], token: Optional[str]) -> bool:
    """Constant-time comparison of the stored hash with the hash of the presented token."""
    if not stored_hash or not token or not isinstance(token, str):
        return False
    return hmac.compare_digest(str(stored_hash).encode("utf-8"), hash_token(token).encode("utf-8"))


_TYPED_CONFIRM_RE = re.compile(r"^\s*(?:yes|confirm)\s*[.!]*\s*$", re.IGNORECASE)
_CANCEL_RE = re.compile(r"^\s*(?:cancel|never\s*mind|stop|forget it|no|nope|don'?t|do not)\b", re.IGNORECASE)


def is_typed_confirm(text: str) -> bool:
    """ask-ai-chatbot.md rule 21a: exactly "yes" or "confirm", any case, optional trailing . or !; nothing longer counts."""
    return bool(_TYPED_CONFIRM_RE.match(text or ""))


_CANCEL_REPLY_RE = re.compile(r"^\s*(?:no|nope|cancel|never\s*mind|nevermind)\s*[.!]*\s*$", re.IGNORECASE)
CANCEL_TYPED_SENTENCE = "OK, nothing was changed."


def is_cancel_reply(text: str) -> bool:
    """A typed 'no', 'cancel' or 'never mind' (the whole message) while a confirmation card is open cancels it."""
    return bool(_CANCEL_REPLY_RE.match(text or ""))


def is_cancel_word(text: str) -> bool:
    return bool(_CANCEL_RE.match(text or ""))


def ist_today(now: datetime) -> date:
    return (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).astimezone(IST).date()


# ---------------------------------------------------------------------------------------------- planner results
@dataclass
class Ask:
    slot: str
    prompt: str
    kind: str = "option"                   # stock | holding | trade | option (spec/api.md `choices`)
    options: List[Dict[str, str]] = field(default_factory=list)
    allow_free_text: bool = True


@dataclass
class Reply:
    text: str
    outcome: str = "declined"              # declined | cancelled | answered
    code: str = ""


@dataclass
class Offer:
    """A question with buttons that is not a slot (D8/D9): the trade is already saved, so the only next step is the review."""
    text: str
    options: List[Dict[str, str]]
    code: str = ""
    ctx: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Ready:
    action_type: str                       # the STORED type (`chat_actions.action_type`)
    params: Dict[str, Any]                 # JSON-safe; what `ActionService` executes
    summary: str
    fields: List[Dict[str, str]]
    then_analyse: bool = False             # the user asked to analyse: the review runs after the confirmed save (typed confirm path)


# ---------------------------------------------------------------------------------------------- formatting
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MONTH_NUM = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12,
              "january": 1, "february": 2, "march": 3, "april": 4, "june": 6, "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12}


def fmt_date(d: date) -> str:
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def fmt_money(x: float) -> str:
    s = f"{float(x):,.2f}".rstrip("0").rstrip(".")
    return f"Rs {s}"


def fmt_num(x: float) -> str:
    return f"{float(x):g}"


def fmt_shares(n: int) -> str:
    return f"{int(n):,} share" + ("" if int(n) == 1 else "s")


def describe_alert(a: Dict[str, Any], name_of=lambda s: s) -> str:
    scope = {"specific_stock": name_of(a.get("symbol") or a.get("stock_symbol") or ""), "universe_wide": "any stock", "portfolio_only": "any stock in your portfolio"}.get(a.get("alert_type"), "")
    thr = a.get("threshold") if a.get("threshold") is not None else a.get("threshold_value")
    return (f"{scope}: when the {a.get('score_type')} score for the {str(a.get('timeframe')).capitalize()} period goes {a.get('direction')} "
            f"{fmt_num(thr) if thr is not None else '?'}")


def _period_word(p: str) -> str:
    return PERIOD_LABELS.get(p, p)


# ---------------------------------------------------------------------------------------------- number and date parsing
NUM = r"(?<![A-Za-z0-9_.])(-?\d[\d,]*(?:\.\d+)?)(?![A-Za-z0-9_])"
_NUM_RE = re.compile(NUM)
_TAIL = r"(?!\s*(?:days?|weeks?|months?|years?|shares?|qty|units?|stocks?|%))"
_PRICE_RE = re.compile(
    r"(?:(?<![A-Za-z])at\b|@|\bfor\b|\bprice\b(?:\s+(?:of|is|to|as|at))?|\bavg\b\.?(?:\s+price)?(?:\s+(?:of|is|to|as))?|"
    r"\baverage\b(?:\s+price)?(?:\s+(?:of|is|to|as))?|\brs\b\.?|₹|\binr\b)\s*(?:rs\b\.?|₹|inr\b)?\s*" + NUM + _TAIL, re.IGNORECASE)
_QTY_RES = (
    re.compile(NUM + r"\s*(?:shares?|qty|units?|stocks?)\b", re.IGNORECASE),
    re.compile(r"\b(?:qty|quantity|shares?|units?)\s*(?:of|is|to|as|=|:)?\s*" + NUM, re.IGNORECASE),
)
# A closing-price phrase given instead of a number (rule 21d): "at the day close", "closing price", "closed at", "end of day price",
# "whatever it closed at", "day end price".
_CLOSE_RE = re.compile(r"\b(?:day[- ]?(?:close|end)|(?:closing|close|day[- ]end|eod)\s+price|closing|closed|end[- ]of[- ]day|eod|at\s+(?:the\s+)?close|market\s+close)\b", re.IGNORECASE)
_ISO_RE = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_DMY_RE = re.compile(r"(?<!\d)(\d{1,2})[/-](\d{1,2})[/-](\d{4})(?!\d)")
_D_MON_Y_RE = re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec)[a-z]*\.?,?\s+(\d{4})(?!\d)", re.IGNORECASE)
_MON_D_Y_RE = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})(?!\d)", re.IGNORECASE)
_PARTIAL_RES = (
    re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec)[a-z]*\b", re.IGNORECASE),
    re.compile(r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?!\s*,?\s*\d{4})", re.IGNORECASE),
)
_WORD_DATE_RE = re.compile(r"\b(today|yesterday)\b", re.IGNORECASE)
_SPAN_WORDS_RE = re.compile(r"\b\d+(?:\.\d+)?\s*[- ]?\s*(?:days?|weeks?|wks?|months?|years?|yrs?)\b", re.IGNORECASE)


def to_number(raw: Any) -> Optional[float]:
    try:
        v = float(str(raw).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


@dataclass
class DateFind:
    value: Optional[date] = None
    problem: Optional[str] = None           # None | "invalid" | "partial"
    spans: List[Tuple[int, int]] = field(default_factory=list)


def find_date(text: str, today: date) -> DateFind:
    """First date in `text`: ISO, day/month/year (day first, the Indian way), "18 Dec 2026", "Dec 18 2026", today, yesterday.
    A date with no year is "partial" (asked again, never guessed); an impossible date is "invalid"."""
    found = DateFind()

    def take(m, y, mo, d):
        found.spans.append(m.span())
        if found.value is None and found.problem is None:
            try:
                found.value = date(int(y), int(mo), int(d))
            except ValueError:
                found.problem = "invalid"

    for rx, order in ((_ISO_RE, "ymd"), (_DMY_RE, "dmy")):
        for m in rx.finditer(text):
            y, mo, d = (m.group(1), m.group(2), m.group(3)) if order == "ymd" else (m.group(3), m.group(2), m.group(1))
            take(m, y, mo, d)
    for m in _D_MON_Y_RE.finditer(text):
        take(m, m.group(3), _MONTH_NUM[m.group(2).lower()[:4] if m.group(2).lower() == "sept" else m.group(2).lower()[:3]], m.group(1))
    for m in _MON_D_Y_RE.finditer(text):
        take(m, m.group(3), _MONTH_NUM[m.group(1).lower()[:4] if m.group(1).lower() == "sept" else m.group(1).lower()[:3]], m.group(2))
    for m in _WORD_DATE_RE.finditer(text):
        found.spans.append(m.span())
        if found.value is None and found.problem is None:
            found.value = today if m.group(1).lower() == "today" else today - timedelta(days=1)
    if found.value is None and found.problem is None:
        for rx in _PARTIAL_RES:
            m = rx.search(text)
            if m and not any(s <= m.start() < e for s, e in found.spans):
                found.spans.append(m.span())
                found.problem = "partial"
                break
    return found


def _blank(text: str, spans: Sequence[Tuple[int, int]]) -> str:
    chars = list(text)
    for s, e in spans:
        for i in range(s, e):
            chars[i] = " "
    return "".join(chars)


def first_number(text: str) -> Optional[float]:
    m = _NUM_RE.search(text or "")
    return to_number(m.group(1)) if m else None


def _match_choice(text: str, options: Sequence[Dict[str, str]]) -> Optional[str]:
    """The option a typed answer names: its id, its label, an ordinal ("2", "second") or exactly one option id as a word."""
    from .resolver import normalize
    n = normalize(text or "")
    if not n:
        return None
    ordinals = {"1": 0, "one": 0, "first": 0, "2": 1, "two": 1, "second": 1, "3": 2, "three": 2, "third": 2, "4": 3, "four": 3, "fourth": 3, "5": 4, "five": 4, "fifth": 4,
                "6": 5, "7": 6, "8": 7, "9": 8, "10": 9}
    if n in ordinals and ordinals[n] < len(options):
        return options[ordinals[n]]["id"]
    for o in options:
        if n in {normalize(o["id"]), normalize(o.get("label", "")), normalize(o.get("sublabel") or "")} - {""}:
            return o["id"]
    words = set(n.split())
    hits = [o["id"] for o in options if normalize(o["id"]) in words]
    return hits[0] if len(hits) == 1 else None


# ---------------------------------------------------------------------------------------------- type detection
def detect_type(message: str) -> Optional[str]:
    m = (message or "").lower()
    if re.search(r"\balerts?\b", m):
        if re.search(r"\b(delete|remove|cancel|drop|stop)\b", m):
            return "delete_alert"
        if re.search(r"\b(change|edit|update|modify|adjust|move|raise|lower)\b", m):
            return "edit_alert"
        return "create_alert"
    if re.search(r"\b(sold|record (?:a |the )?sale|sale of)\b|^\s*(?:please\s+)?sell\b", m):
        return "record_sale"
    if re.search(r"\b(remove|delete|drop)\b", m):
        return "remove_holding"
    if re.search(r"\b(edit|change|update|modify|correct|fix)\b", m):
        return "edit_holding"
    if re.search(r"\b(add|bought|purchased|save|record)\b", m):
        return "add_holding"
    return None


_NOISE_RE = re.compile(
    r"\b(add|remove|delete|edit|change|update|set|create|record|mark|save|modify|alert|alerts|me|my|holding|holdings|position|sale|sold|bought|purchased|"
    r"quantity|qty|shares?|price|avg|average|at|for|on|to|of|when|goes|go|above|below|over|under|crosses?|rises?|falls?|drops?|score|overall|technical|safety|"
    r"sentiment|short|medium|long|term|threshold|stock|stocks|the|a|an|i|please|can|you|could|new|portfolio|today|yesterday|it|that|this|from|and|is|as|was|"
    r"rs|inr|units?|my|cancel|stop|any|all|every|market|wide|day|close|closing|closed|end|eod|trades?|whatever|sell)\b", re.IGNORECASE)


def _stock_text(message: str, extra_spans: Sequence[Tuple[int, int]] = ()) -> str:
    text = _NUM_RE.sub(" ", _blank(message, extra_spans))
    return _NOISE_RE.sub(" ", text)


# ---------------------------------------------------------------------------------------------- the planner
class ActionPlanner:
    """One instance per call; all memory lives in the `draft` dict the graph keeps in its state."""

    def __init__(self, resolver: Any, held: Sequence[Dict[str, Any]], alerts: Sequence[Dict[str, Any]], today: date, review_check: Any = None,
                 close_lookup: Any = None, sold: Sequence[Dict[str, Any]] = ()):
        self.resolver, self.today = resolver, today
        # the user's saved CLOSED trades (read only): the duplicate check of "add this trade" (rule 21f)
        self.sold = [dict(s) for s in sold if s.get("status", "sold") == "sold"]
        # callable(symbol, date) -> {"close": raw close, "date": ISO date of that daily candle} or None: the raw close on the date or the
        # last trading day on or before it (rule 21d). Injected so this module stays free of the database; None = no lookup available.
        self._close_lookup = close_lookup
        self._review_check = review_check          # callable(symbol) -> bool: is the stock under review (rule 13)? None = never
        self.held = [self._norm_holding(h) for h in held if h.get("status", "held") == "held"]
        self.alerts = [dict(a) for a in alerts]

    # ----------------------------------------------------------------------------- inputs
    @staticmethod
    def _norm_holding(h: Dict[str, Any]) -> Dict[str, Any]:
        pd = h.get("purchase_date")
        return {"id": str(h["id"]), "symbol": h["symbol"], "quantity": int(h["quantity"]), "avg_price": float(h["avg_price"]),
                "purchase_date": pd.isoformat() if hasattr(pd, "isoformat") else str(pd)[:10], "period": h.get("period")}

    def name(self, symbol: str) -> str:
        return self.resolver.display(symbol) if self.resolver is not None else symbol

    def protected(self) -> List[str]:
        names = []
        for h in self.held:
            names += [self.name(h["symbol"]), (self.resolver.name_of(h["symbol"]) or "") if self.resolver else ""]
        return [n for n in names if n]

    # ----------------------------------------------------------------------------- entry points
    def start(self, message: str, forced_type: Optional[str] = None, prefill: Optional[Dict[str, Any]] = None) -> Tuple[Any, Dict[str, Any]]:
        """`prefill` comes from the trade question (D8/D9): {"symbol", "details", "closed", "closed_if_not_held", "analyse_after"}. The
        stock is the one the router and the resolver already settled; the details are what the user's own message said."""
        message = (message or "").strip()
        prefill = prefill or {}
        draft: Dict[str, Any] = {"v": 1, "type": forced_type or detect_type(message), "message": message[:500], "p": {}, "asked": None, "tries": 0, "offered": [], "note": "",
                                 "analyse_after": bool(prefill.get("analyse_after"))}
        if prefill.get("closed"):
            return self._start_closed(draft, prefill)
        if draft["type"] is None:
            return self._ask_type(draft), draft
        self._extract(draft, message, prefill.get("symbol"))
        sym = draft["p"].get("symbol")
        if prefill.get("closed_if_not_held") and draft["type"] == "record_sale" and sym and not any(h["symbol"] == sym for h in self.held):
            # D8: a sale of a stock the user has no position in: there is nothing to record a sale against, so the whole trade is added.
            nm = self.name(sym)
            return self._start_closed({**draft, "p": {}, "note": f"You have no {nm} position saved, so I will add the whole trade."}, {**prefill, "closed": True})
        return self._advance(draft), draft

    def answer(self, draft: Dict[str, Any], text: str, option_id: Optional[str]) -> Tuple[Any, Dict[str, Any]]:
        draft = {**draft, "p": dict(draft.get("p", {})), "note": ""}
        text = (text or "").strip()
        slot = draft.get("asked")
        if is_cancel_word(text) and option_id is None:
            return Reply("OK. I have not changed anything.", "cancelled", "cancelled_by_user"), draft
        err = self._set_from_answer(draft, slot, text, option_id)
        if err:
            draft["tries"] = int(draft.get("tries", 0)) + 1
            if draft["tries"] >= MAX_TRIES:
                return Reply("I could not read that, so I have not changed anything. You can start again whenever you like.", "declined", "too_many_tries"), draft
            draft["note"] = err
        else:
            draft["tries"] = 0
        return self._advance(draft), draft

    # ----------------------------------------------------------------------------- extraction from the first message
    def _extract(self, draft: Dict[str, Any], message: str, symbol_hint: Optional[str] = None) -> None:
        t = draft["type"]
        p = draft["p"]
        df = find_date(message, self.today)
        work = _blank(message, df.spans)
        price_m = _PRICE_RE.search(work)
        price = to_number(price_m.group(1)) if price_m else None
        work_np = _blank(work, [price_m.span(1)] if price_m else [])
        qty_raw = None
        for rx in _QTY_RES:
            m = rx.search(work_np)
            if m:
                qty_raw = m.group(1)
                work_np = _blank(work_np, [m.span(1)])
                break
        if qty_raw is None and t in ("add_holding", "record_sale"):
            rest = _NUM_RE.findall(_blank(work_np, [m.span() for m in _SPAN_WORDS_RE.finditer(work_np)]))
            qty_raw = rest[0] if rest else None
        stock_phrase_text = _stock_text(message, df.spans)
        mentions = self.resolver.scan_message(stock_phrase_text) if self.resolver is not None else []
        draft["mentions"] = [{"phrase": m.phrase, "kind": m.kind, "chosen": m.chosen.symbol if m.chosen else None,
                              "candidates": [c.symbol for c in m.candidates]} for m in mentions][:5]
        period = self._period_in(message)
        errors: List[str] = []

        def put(slot: str, value: Any) -> None:
            e = self._put(draft, slot, value)
            if e:
                errors.append(e)

        if t in ("add_holding", "edit_holding", "remove_holding", "record_sale"):
            self._resolve_symbol_from_mentions(draft)
            if symbol_hint:                                   # the stock the trade question already settled wins over a re-scan of the text
                p["symbol"], draft["offered_symbols"] = symbol_hint, []
        if t == "add_holding":
            if qty_raw is not None:
                put("quantity", to_number(qty_raw))
            if price is not None:
                put("avg_price", price)
            if df.value is not None:
                put("purchase_date", df.value)
            elif df.problem:
                draft["note"] = self._date_problem_text(df.problem)
            if period:
                put("intended_holding_period", period)
        elif t == "record_sale":
            self._pick_holding_if_clear(draft)
            if qty_raw is not None and "holding_id" in p:
                put("sold_quantity", to_number(qty_raw))
            elif qty_raw is not None:
                draft["pending_qty"] = to_number(qty_raw)
            if price is not None:
                put("sold_price", price)
            elif _CLOSE_RE.search(work):
                draft["use_close"] = True              # the price is filled from the day's close once the stock, quantity and date are known
            if df.value is not None:
                draft["pending_date"] = df.value.isoformat()
            elif df.problem:
                draft["note"] = self._date_problem_text(df.problem)
        elif t in ("edit_holding", "remove_holding"):
            self._pick_holding_if_clear(draft)
            if t == "edit_holding":
                ch: Dict[str, Any] = {}
                for rx in _QTY_RES:
                    m = rx.search(_blank(message, df.spans))
                    if m:
                        ch["quantity"] = to_number(m.group(1))
                        break
                if price_m is not None and price is not None and re.search(r"\b(price|avg|average|at|@|rs|inr)\b|₹", price_m.group(0), re.IGNORECASE):
                    ch["avg_price"] = price
                if df.value is not None:
                    ch["purchase_date"] = df.value
                if period:
                    ch["intended_holding_period"] = period
                for k, v in ch.items():
                    e = self._put_change(draft, k, v)
                    if e:
                        errors.append(e)
        elif t in ("create_alert", "edit_alert", "delete_alert"):
            self._extract_alert(draft, message, df, mentions, period)
        if errors and not draft.get("note"):
            draft["note"] = errors[0]

    def _period_in(self, message: str) -> Optional[str]:
        m = re.search(r"\b(short|medium|mid|long)[- ]?term\b|\b(short|medium|long)\s+(?:holding\s+)?(?:period|horizon)\b", message, re.IGNORECASE)
        if not m:
            return None
        w = (m.group(1) or m.group(2)).lower()
        return "medium" if w == "mid" else w

    def _extract_alert(self, draft: Dict[str, Any], message: str, df: DateFind, mentions: Sequence[Any], period: Optional[str]) -> None:
        t, p = draft["type"], draft["p"]
        self._resolve_symbol_from_mentions(draft)
        low = message.lower()
        direction = None
        thr = None
        m = re.search(r"\b(?:above|over|exceeds?|greater than|more than|higher than|crosses? above|rises? (?:above|to)|goes? (?:above|over|up to)|reaches?)\b\s*(?:rs\b\.?)?\s*" + NUM, message, re.IGNORECASE)
        if m:
            direction, thr = "above", to_number(m.group(1))
        else:
            m = re.search(r"\b(?:below|under|less than|lower than|crosses? below|falls? (?:below|to|under)|drops? (?:below|to|under)|goes? (?:below|under|down to))\b\s*(?:rs\b\.?)?\s*" + NUM, message, re.IGNORECASE)
            if m:
                direction, thr = "below", to_number(m.group(1))
        if direction is None:
            if re.search(r"\b(above|over|exceeds?|rises?|higher|greater|more than)\b", low):
                direction = "above"
            elif re.search(r"\b(below|under|falls?|drops?|lower|less than)\b", low):
                direction = "below"
        stext = _blank(_SPAN_WORDS_RE.sub(lambda mm: " " * len(mm.group(0)), message), df.spans)
        if thr is None:
            nums = _NUM_RE.findall(stext)
            if len(nums) == 1:
                thr = to_number(nums[0])
        score = next((s for s in SCORE_TYPES if re.search(rf"\b{s}\b", low)), None)
        from . import router as router_mod
        hz = router_mod.parse_horizon(message)
        tf = period or (hz.buckets[0] if hz and len(hz.buckets) == 1 else None)
        errors: List[str] = []
        if t == "create_alert":
            if p.get("symbol"):
                p["alert_type"] = "specific_stock"
            elif re.search(r"\b(my portfolio|my holdings|portfolio)\b", low):
                p["alert_type"] = "portfolio_only"
            elif re.search(r"\b(any|all|every) stocks?\b|\bmarket[- ]?wide\b|\buniverse\b|\bany of\b", low):
                p["alert_type"] = "universe_wide"
            for slot, val in (("score_type", score), ("timeframe", tf), ("direction", direction), ("threshold_value", thr)):
                if val is not None:
                    e = self._put(draft, slot, val)
                    if e:
                        errors.append(e)
        else:
            self._pick_alert_if_clear(draft)
            if t == "edit_alert":
                for slot, val in (("threshold_value", thr), ("direction", direction), ("timeframe", tf), ("score_type", score)):
                    if val is not None:
                        e = self._put_change(draft, slot, val)
                        if e:
                            errors.append(e)
        if errors and not draft.get("note"):
            draft["note"] = errors[0]

    # ----------------------------------------------------------------------------- slot setters (validate as they set)
    def _date_problem_text(self, problem: str) -> str:
        if problem == "partial":
            return "I need the full date with the year, for example " + self.today.isoformat() + "."
        return "That date does not exist. Please give it like " + self.today.isoformat() + "."

    def _put(self, draft: Dict[str, Any], slot: str, value: Any) -> Optional[str]:
        p = draft["p"]
        if slot == "quantity":
            if value is None or not float(value).is_integer() or value <= 0 or value > MAX_QUANTITY:
                return "Please give the number of shares as a whole number above zero."
            if draft.get("type") == CLOSED_TRADE and p.get("sold_quantity") and int(value) < p["sold_quantity"]:
                return f"The purchase cannot be smaller than the sale of {fmt_shares(p['sold_quantity'])}. Please give the number of shares in the purchase."
            p["quantity"] = int(value)
        elif slot in ("avg_price", "sold_price"):
            if value is None or value <= 0 or value > MAX_PRICE:
                return "Please give a price per share above zero."
            p[slot] = round(float(value), 4)
        elif slot in ("purchase_date", "sold_date"):
            if not isinstance(value, date):
                return self._date_problem_text("invalid")
            if value > self.today:
                return "That date is in the future. Please give a date up to today."
            if value < EARLIEST_DATE:
                return "That date is too far back. Please check it."
            bought = p.get("purchase_date") or (self._holding(p.get("holding_id")) or {}).get("purchase_date")
            if slot == "sold_date" and bought and value.isoformat() < bought:
                return f"The sale date cannot be before the purchase date, {fmt_date(date.fromisoformat(bought))}."
            if slot == "purchase_date" and draft.get("type") == CLOSED_TRADE and p.get("sold_date") and value.isoformat() > p["sold_date"]:
                return f"The purchase date cannot be after the sale date, {fmt_date(date.fromisoformat(p['sold_date']))}."
            p[slot] = value.isoformat()
        elif slot == "intended_holding_period":
            if value not in PERIODS:
                return "Please choose Short, Medium or Long."
            p[slot] = value
        elif slot == "sold_quantity":
            held = self._holding(p.get("holding_id"))
            if value is None or not float(value).is_integer() or value <= 0:
                return "Please give the number of shares as a whole number above zero."
            if held and int(value) > held["quantity"]:
                return f"You have {fmt_shares(held['quantity'])} of {self.name(held['symbol'])} recorded, so a sale of {fmt_shares(int(value))} cannot be recorded."
            if draft.get("type") == CLOSED_TRADE and p.get("quantity") and int(value) > p["quantity"]:
                return (f"The sale cannot be larger than the purchase of {fmt_shares(p['quantity'])}. "
                        f"Please give a number of shares up to {p['quantity']:,}.")
            p[slot] = int(value)
        elif slot in ("score_type", "timeframe", "direction", "alert_type"):
            allowed = {"score_type": SCORE_TYPES, "timeframe": PERIODS, "direction": DIRECTIONS, "alert_type": ALERT_TYPES}[slot]
            if value not in allowed:
                return "Please choose one of the options."
            p[slot] = value
        elif slot == "threshold_value":
            if value is None or not math.isfinite(float(value)) or not -100 <= float(value) <= 100:
                return "Scores run from -100 to 100. Please give a number in that range."
            p[slot] = float(value)
        elif slot == "symbol":
            if not value or (self.resolver is not None and not self.resolver.knows(value)):
                return "I could not find that stock. Please check the name or the ticker."
            p["symbol"] = value
        else:
            return "I could not use that."
        return None

    def _put_change(self, draft: Dict[str, Any], key: str, value: Any) -> Optional[str]:
        """A field to change on an existing holding or alert; validated like a new value, stored under p['changes']."""
        scratch = {"p": {k: v for k, v in draft["p"].items() if k in ("holding_id", "purchase_date")}}
        slot = {"avg_price": "avg_price", "quantity": "quantity", "purchase_date": "purchase_date", "intended_holding_period": "intended_holding_period"}.get(key, key)
        e = self._put(scratch, slot, value)
        if e:
            return e
        val = scratch["p"][slot]
        draft["p"].setdefault("changes", {})[key] = val
        return None

    def _holding(self, holding_id: Optional[str]) -> Optional[Dict[str, Any]]:
        return next((h for h in self.held if h["id"] == holding_id), None)

    def _alert(self, alert_id: Optional[str]) -> Optional[Dict[str, Any]]:
        return next((a for a in self.alerts if str(a["id"]) == alert_id), None)

    # ----------------------------------------------------------------------------- stock, holding and alert picking
    def _resolve_symbol_from_mentions(self, draft: Dict[str, Any]) -> None:
        clear = [m for m in draft.get("mentions", []) if m["kind"] == "clear" and m["chosen"]]
        if clear:
            draft["p"]["symbol"] = clear[0]["chosen"]
            draft["offered_symbols"] = []
        else:
            amb = [m for m in draft.get("mentions", []) if m["kind"] == "choices"]
            if amb:
                draft["offered_symbols"] = amb[0]["candidates"]
                draft["ambiguous_phrase"] = amb[0]["phrase"]

    def _pick_holding_if_clear(self, draft: Dict[str, Any]) -> None:
        p = draft["p"]
        if p.get("holding_id"):
            return
        sym = p.get("symbol")
        rows = [h for h in self.held if sym is None or h["symbol"] == sym]
        if sym and not rows:
            draft["not_held"] = sym
            return
        if len(rows) == 1 and (sym or len(self.held) == 1):
            p["holding_id"], p["symbol"] = rows[0]["id"], rows[0]["symbol"]

    def _pick_alert_if_clear(self, draft: Dict[str, Any]) -> None:
        p = draft["p"]
        if p.get("alert_id"):
            return
        rows = self._alert_candidates(draft)
        if len(rows) == 1:
            p["alert_id"] = str(rows[0]["id"])

    def _alert_candidates(self, draft: Dict[str, Any]) -> List[Dict[str, Any]]:
        rows = list(self.alerts)       # fired alerts are listed too: choosing one gets a plain "already fired" reply
        sym = draft["p"].get("symbol")
        return [a for a in rows if a.get("symbol") == sym] if sym else rows

    # ----------------------------------------------------------------------------- answers to a question
    def _set_from_answer(self, draft: Dict[str, Any], slot: Optional[str], text: str, option_id: Optional[str]) -> Optional[str]:
        p = draft["p"]
        offered = draft.get("offered") or []
        if slot is None:
            return "I could not use that."
        choice = option_id if option_id is not None else None
        if not text and option_id:
            text = option_id
        if slot in ("type", "holding", "alert", "alert_type", "score_type", "timeframe", "direction", "intended_holding_period", "edit_field"):
            opts = draft.get("offered_opts") or [{"id": o, "label": o} for o in offered]
            if choice is None:
                choice = _match_choice(text, opts)
            if choice is None or choice not in [o["id"] for o in opts]:
                return "Please pick one of the options."
        if slot == "type":
            draft["type"] = choice
            self._extract(draft, draft.get("message", ""))
            return None
        if slot == "symbol":
            opts = draft.get("offered_opts") or []
            choice = option_id if option_id is not None else (_match_choice(text, opts) if opts else None)
            if choice is not None and choice in [o["id"] for o in opts]:
                return self._put(draft, "symbol", choice)
            found = self.resolver.scan_message(_stock_text(text)) if self.resolver is not None else []
            clear = [m for m in found if m.kind == "clear" and m.chosen]
            if clear:
                return self._put(draft, "symbol", clear[0].chosen.symbol)
            amb = [m for m in found if m.kind == "choices"]
            if amb:
                draft["offered_symbols"] = [c.symbol for c in amb[0].candidates]
                draft["ambiguous_phrase"] = amb[0].phrase
                return "That could be more than one stock. Please pick one."
            return "I could not find that stock. Please check the name or the ticker."
        if slot == "holding":
            h = self._holding(choice)
            if h is None:
                return "Please pick one of your holdings."
            p["holding_id"], p["symbol"] = h["id"], h["symbol"]
            return None
        if slot == "alert":
            a = self._alert(choice)
            if a is None:
                return "Please pick one of your alerts."
            p["alert_id"] = str(a["id"])
            return None
        if slot in ("alert_type", "score_type", "timeframe", "direction", "intended_holding_period"):
            return self._put(draft, slot, choice)
        if slot == "edit_field":
            draft["edit_field"] = choice
            return None
        if slot == "edit_value":
            return self._edit_value(draft, text, option_id)
        if slot == "sold_quantity" and draft.get("type") == CLOSED_TRADE and re.match(r"^\s*(?:all|everything|the whole (?:lot|position))\b", text, re.IGNORECASE) and p.get("quantity"):
            return self._put(draft, slot, p["quantity"])
        if slot in ("quantity", "sold_quantity"):
            return self._put(draft, slot, first_number(text))
        if slot == "avg_price" and draft.get("type") == CLOSED_TRADE:
            df = find_date(text, self.today)
            work = _blank(text, df.spans)
            pm = _PRICE_RE.search(work)
            typed = to_number(pm.group(1)) if pm else None
            if typed is None and _CLOSE_RE.search(work):
                draft["use_close_buy"] = True              # "the closing price": looked up from the purchase date, never guessed
                return None
            return self._put(draft, slot, typed if typed is not None else first_number(work))
        if slot == "sold_price":
            df = find_date(text, self.today)
            work = _blank(text, df.spans)
            pm = _PRICE_RE.search(work)
            typed = to_number(pm.group(1)) if pm else None
            if typed is None and _CLOSE_RE.search(work):
                if df.value is not None and "sold_date" not in p and not draft.get("pending_date"):
                    draft["pending_date"] = df.value.isoformat()
                elif df.problem and "sold_date" not in p:
                    draft["note"] = self._date_problem_text(df.problem)       # "18 December" with no year: asked again, never guessed
                draft["use_close"] = True              # "whatever it closed at": look the close up, never guess it
                return None
            return self._put(draft, slot, typed if typed is not None else first_number(work))
        if slot in ("avg_price", "threshold_value"):
            return self._put(draft, slot, first_number(text))
        if slot in ("purchase_date", "sold_date"):
            df = find_date(text, self.today)
            if df.value is None:
                return self._date_problem_text(df.problem or "invalid") if df.problem else "Please give the date like " + self.today.isoformat() + "."
            return self._put(draft, slot, df.value)
        return "I could not use that."

    def _edit_value(self, draft: Dict[str, Any], text: str, option_id: Optional[str]) -> Optional[str]:
        field_ = draft.get("edit_field")
        if field_ in ("direction", "timeframe", "score_type", "intended_holding_period"):
            opts = self._options_for(field_)
            choice = option_id or _match_choice(text, opts)
            if choice is None:
                return "Please pick one of the options."
            err = self._put_change(draft, field_, choice)
        elif field_ in ("purchase_date",):
            df = find_date(text, self.today)
            err = self._put_change(draft, field_, df.value) if df.value else (self._date_problem_text(df.problem) if df.problem else "Please give the date like " + self.today.isoformat() + ".")
        else:
            err = self._put_change(draft, field_, first_number(text))
        if not err:
            draft["edit_field"] = None
        return err

    # ----------------------------------------------------------------------------- what to ask next
    def _options_for(self, slot: str) -> List[Dict[str, str]]:
        if slot in ("intended_holding_period", "timeframe"):
            return [{"id": k, "label": PERIOD_LABELS[k]} for k in PERIODS]
        if slot == "alert_type":
            return [{"id": k, "label": ALERT_TYPE_LABELS[k]} for k in ALERT_TYPES]
        if slot == "score_type":
            return [{"id": k, "label": k.capitalize()} for k in SCORE_TYPES]
        if slot == "direction":
            return [{"id": "above", "label": "Goes above the threshold"}, {"id": "below", "label": "Goes below the threshold"}]
        return []

    def _ask_type(self, draft: Dict[str, Any]) -> Ask:
        opts = [{"id": k, "label": ACTION_TITLES[k]} for k in ACTION_TYPES]
        draft["asked"], draft["offered_opts"] = "type", opts
        draft["offered"] = [o["id"] for o in opts]
        return Ask("type", "What would you like to change? I can save, edit or remove a holding, record a sale, or create, edit or delete an alert.", "option", opts, False)

    def _ask(self, draft: Dict[str, Any], slot: str, prompt: str, kind: str = "option", options: Optional[List[Dict[str, str]]] = None, free: bool = True) -> Ask:
        note = draft.get("note") or ""
        draft["asked"] = slot
        draft["offered_opts"] = options or []
        draft["offered"] = [o["id"] for o in (options or [])]
        return Ask(slot, (note + " " + prompt).strip() if note else prompt, kind, options or [], free)

    def _holding_options(self, symbol: Optional[str]) -> List[Dict[str, str]]:
        rows = [h for h in self.held if symbol is None or h["symbol"] == symbol][:MAX_OFFERED]
        return [{"id": h["id"], "label": self.name(h["symbol"]),
                 "sublabel": f"{fmt_shares(h['quantity'])}, purchased {fmt_date(date.fromisoformat(h['purchase_date']))}"} for h in rows]

    def _alert_options(self, draft: Dict[str, Any]) -> List[Dict[str, str]]:
        rows = self._alert_candidates(draft)[:MAX_OFFERED]
        return [{"id": str(a["id"]), "label": describe_alert(a, self.name)} for a in rows]

    def _advance(self, draft: Dict[str, Any]) -> Any:
        t, p = draft["type"], draft["p"]
        if t == CLOSED_TRADE:
            return self._advance_closed(draft)
        pending_date = draft.get("pending_date")
        # ---- symbol (needed by add, and to narrow holdings and alerts)
        if t == "add_holding" and not p.get("symbol"):
            return self._ask_symbol(draft)
        if t in ("edit_holding", "remove_holding", "record_sale"):
            if not self.held:
                return Reply("You have no holdings saved in Finwerse yet, so there is nothing to change.", "declined", "no_holdings")
            if not p.get("holding_id"):
                self._pick_holding_if_clear(draft)
            if not p.get("holding_id"):
                if draft.get("not_held"):
                    return Reply(f"I could not find {self.name(draft['not_held'])} among your holdings, so I have not changed anything.", "declined", "not_held")
                if draft.get("offered_symbols") and not p.get("symbol"):
                    return self._ask_symbol(draft)
                if p.get("symbol"):
                    rows = [h for h in self.held if h["symbol"] == p["symbol"]]
                    if not rows:
                        return Reply(f"I could not find {self.name(p['symbol'])} among your holdings, so I have not changed anything.", "declined", "not_held")
                    opts = self._holding_options(p["symbol"])
                    return self._ask(draft, "holding", f"Which {self.name(p['symbol'])} holding do you mean?", "holding", opts, True)
                return self._ask(draft, "holding", "Which of your holdings do you mean?", "holding", self._holding_options(None), True)
        # ---- type specific slots
        if t == "add_holding":
            order = [("quantity", "How many shares?"), ("avg_price", "What was the average purchase price per share, in rupees?"),
                     ("purchase_date", f"What was the purchase date? For example {self.today.isoformat()}."), ("intended_holding_period", None)]
            for slot, prompt in order:
                if slot not in p:
                    if slot == "intended_holding_period":
                        return self._ask(draft, slot, "Which holding period did you intend: Short (7-30 days), Medium (1-4 months) or Long (4-12 months)?", "option", self._options_for(slot), True)
                    return self._ask(draft, slot, prompt, "option", [], True)
            return self._ready(draft)
        if t == "record_sale":
            h = self._holding(p["holding_id"])
            if "sold_quantity" not in p:
                if draft.get("pending_qty") is not None:
                    e = self._put(draft, "sold_quantity", draft.pop("pending_qty"))
                    if e:
                        draft["note"] = e
                if "sold_quantity" not in p:
                    opts = [{"id": str(h["quantity"]), "label": f"All {fmt_shares(h['quantity'])}"}] if h else []
                    return self._ask(draft, "sold_quantity", f"How many shares does this sale cover? You have {fmt_shares(h['quantity'])} of {self.name(h['symbol'])} recorded.", "option", opts, True)
            if "sold_price" not in p and draft.get("use_close"):
                asked = self._fill_close_price(draft)
                if asked is not None:
                    return asked
            if "sold_price" not in p:
                return self._ask(draft, "sold_price", "At what price per share was the sale, in rupees?", "option", [], True)
            if "sold_date" not in p:
                if pending_date:
                    e = self._put(draft, "sold_date", date.fromisoformat(pending_date))
                    draft.pop("pending_date", None)
                    if e:
                        draft["note"] = e
                if "sold_date" not in p:
                    return self._ask(draft, "sold_date", f"On what date was the sale? For example {self.today.isoformat()}.", "option", [], True)
            return self._ready(draft)
        if t == "remove_holding":
            return self._ready(draft)
        if t == "edit_holding":
            changes = p.get("changes") or {}
            if not changes:
                if not draft.get("edit_field"):
                    opts = [{"id": "quantity", "label": "Quantity"}, {"id": "avg_price", "label": "Purchase price"}, {"id": "purchase_date", "label": "Purchase date"},
                            {"id": "intended_holding_period", "label": "Holding period"}]
                    return self._ask(draft, "edit_field", "What would you like to change?", "option", opts, True)
                return self._ask_edit_value(draft)
            return self._ready(draft)
        if t == "create_alert":
            if "alert_type" not in p:
                return self._ask(draft, "alert_type", "Should the alert watch one stock, any stock, or only your portfolio?", "option", self._options_for("alert_type"), True)
            if p["alert_type"] == "specific_stock" and not p.get("symbol"):
                return self._ask_symbol(draft)
            if "score_type" not in p:
                return self._ask(draft, "score_type", "Which score should the alert watch?", "option", self._options_for("score_type"), True)
            if "timeframe" not in p:
                return self._ask(draft, "timeframe", "For which holding period: Short (7-30 days), Medium (1-4 months) or Long (4-12 months)?", "option", self._options_for("timeframe"), True)
            if "direction" not in p:
                return self._ask(draft, "direction", "Should it trigger when the score goes above or below the threshold?", "option", self._options_for("direction"), True)
            if "threshold_value" not in p:
                return self._ask(draft, "threshold_value", "At what score? Scores run from -100 to 100.", "option", [], True)
            return self._ready(draft)
        if t in ("edit_alert", "delete_alert"):
            if not p.get("alert_id"):
                rows = self._alert_candidates(draft)
                if not rows:
                    return Reply("I could not find a matching alert of yours, so I have not changed anything.", "declined", "no_alert")
                return self._ask(draft, "alert", "Which alert do you mean?", "option", self._alert_options(draft), True)
            if t == "edit_alert":
                a = self._alert(p["alert_id"])
                if a is not None and a.get("status", "active") != "active":
                    return Reply("That alert has already fired, and a fired alert is not changed. You can create a new alert instead.", "declined", "alert_triggered")
                if not p.get("changes"):
                    if not draft.get("edit_field"):
                        opts = [{"id": "threshold_value", "label": "Threshold"}, {"id": "direction", "label": "Direction"}, {"id": "timeframe", "label": "Holding period"}, {"id": "score_type", "label": "Score"}]
                        return self._ask(draft, "edit_field", "What would you like to change?", "option", opts, True)
                    return self._ask_edit_value(draft)
            return self._ready(draft)
        return Reply("I could not work out what to change, so I have not changed anything.", "declined", "unknown")

    def _fill_close_price(self, draft: Dict[str, Any]) -> Optional[Ask]:
        """Rule 21d (D5): fill `sold_price` from the raw daily close on the sale date, or the last trading day on or before it.
        Returns an Ask only when the sale date is still needed; otherwise None (the price is filled, or the lookup found nothing and
        the caller asks for a number). The price is never guessed and the user still confirms."""
        p = draft["p"]
        if "sold_date" not in p:
            if draft.get("pending_date"):
                e = self._put(draft, "sold_date", date.fromisoformat(draft["pending_date"]))
                draft.pop("pending_date", None)
                if e:
                    draft["note"] = e
            if "sold_date" not in p:
                return self._ask(draft, "sold_date", f"On what date was the sale? I need it to look up that day's closing price. For example {self.today.isoformat()}.", "option", [], True)
        draft["use_close"] = False
        h = self._holding(p.get("holding_id"))
        asked = date.fromisoformat(p["sold_date"])
        found = None
        if h is not None and self._close_lookup is not None:
            try:
                found = self._close_lookup(h["symbol"], asked)
            except Exception:   # noqa: BLE001  -- a failed read is "no price found": the user is asked for a number
                found = None
        close = to_number(found.get("close")) if isinstance(found, dict) else None
        used = str(found.get("date"))[:10] if isinstance(found, dict) and found.get("date") else None
        if close is None or used is None:
            draft["note"] = f"I could not find a closing price for {self.name(h['symbol']) if h else 'that stock'} on or before {fmt_date(asked)}, so I have not filled one in."
            return None
        e = self._put(draft, "sold_price", close)
        if e:
            draft["note"] = e
            return None
        p["price_source"] = {"kind": "close", "date": used, "asked_date": asked.isoformat()}
        return None

    # ----------------------------------------------------------------------------- add a closed trade (D9, rule 21f)
    def _start_closed(self, draft: Dict[str, Any], prefill: Dict[str, Any]) -> Tuple[Any, Dict[str, Any]]:
        """Begin the add-this-trade flow, prefilling every detail the user already gave (stated on the right side: purchase or sale).
        A value that fails the chat's checks is not stored; the question for it is asked in its turn with the reason."""
        draft = {**draft, "type": CLOSED_TRADE, "p": {}, "analyse_after": bool(prefill.get("analyse_after", draft.get("analyse_after")))}
        p, d = draft["p"], prefill.get("details") or {}
        if prefill.get("symbol"):
            p["symbol"] = prefill["symbol"]
        errors: List[str] = []

        def put(slot: str, value: Any) -> None:
            e = self._put(draft, slot, value)
            if e:
                errors.append(e)

        def day(v: Optional[str]) -> Optional[date]:
            try:
                return date.fromisoformat(v) if v else None
            except ValueError:
                return None
        if d.get("quantity"):
            put("quantity", d["quantity"])
        if day(d.get("buy_date")):
            put("purchase_date", day(d["buy_date"]))
        if d.get("buy_price") is not None:
            put("avg_price", d["buy_price"])
        elif d.get("buy_close"):
            draft["use_close_buy"] = True
        if d.get("sale_quantity"):
            put("sold_quantity", d["sale_quantity"])
        if day(d.get("sale_date")):
            put("sold_date", day(d["sale_date"]))
        if d.get("sale_price") is not None:
            put("sold_price", d["sale_price"])
        elif d.get("sale_close"):
            draft["use_close"] = True
        draft["note"] = draft.get("note") or (errors[0] if errors else "")
        return self._advance(draft), draft

    def _advance_closed(self, draft: Dict[str, Any]) -> Any:
        """One question at a time, in this order: stock, shares in the purchase, purchase date, purchase price, sale date, sale price,
        shares in the sale. A closing-price phrase is looked up once its date is known (rule 21d)."""
        p = draft["p"]
        if not p.get("symbol"):
            return self._ask_symbol(draft)
        nm = self.name(p["symbol"])
        if "quantity" not in p:
            sq = p.get("sold_quantity")
            opts = [{"id": str(sq), "label": f"{fmt_shares(sq)} (the same as the sale)"}] if sq else []
            return self._ask(draft, "quantity", f"How many shares of {nm} were in the purchase?", "option", opts, True)
        if "purchase_date" not in p:
            return self._ask(draft, "purchase_date", f"On what date was the purchase of {nm}? For example {self.today.isoformat()}.", "option", [], True)
        if "avg_price" not in p and draft.get("use_close_buy"):
            self._fill_close(draft, "buy")
        if "avg_price" not in p:
            return self._ask(draft, "avg_price", "At what price per share was the purchase, in rupees? You can also say the closing price to use that day's close.", "option", [], True)
        if "sold_date" not in p:
            return self._ask(draft, "sold_date", f"On what date was the sale? For example {self.today.isoformat()}.", "option", [], True)
        if "sold_price" not in p and draft.get("use_close"):
            self._fill_close(draft, "sale")
        if "sold_price" not in p:
            return self._ask(draft, "sold_price", "At what price per share was the sale, in rupees? You can also say the closing price to use that day's close.", "option", [], True)
        if "sold_quantity" not in p:
            q = p["quantity"]
            return self._ask(draft, "sold_quantity", f"How many of the {fmt_shares(q)} were in the sale? Say all, or give a smaller number for a partial sale.", "option",
                             [{"id": str(q), "label": f"All {fmt_shares(q)}"}], True)
        return self._ready(draft)

    def _fill_close(self, draft: Dict[str, Any], which: str) -> None:
        """Rule 21d for either price of a closed trade: the raw daily close on that side's date, or the last trading day on or before it.
        Fills the price and records where it came from; when nothing is found it leaves a note and the price is asked as a number."""
        p = draft["p"]
        buy = which == "buy"
        slot, date_key, flag, src_key = ("avg_price", "purchase_date", "use_close_buy", "buy_price_source") if buy else ("sold_price", "sold_date", "use_close", "price_source")
        draft[flag] = False
        asked = date.fromisoformat(p[date_key])
        found = None
        if self._close_lookup is not None:
            try:
                found = self._close_lookup(p["symbol"], asked)
            except Exception:   # noqa: BLE001  -- a failed read is "no price found": the user is asked for a number
                found = None
        close = to_number(found.get("close")) if isinstance(found, dict) else None
        used = str(found.get("date"))[:10] if isinstance(found, dict) and found.get("date") else None
        if close is None or used is None:
            draft["note"] = f"I could not find a closing price for {self.name(p['symbol'])} on or before {fmt_date(asked)}, so I have not filled one in."
            return
        e = self._put(draft, slot, close)
        if e:
            draft["note"] = e
            return
        p[src_key] = {"kind": "close", "date": used, "asked_date": asked.isoformat()}

    def _duplicate_of(self, p: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Saved closed trades that are the same trade: stock, shares sold, purchase date and price, sale date and price."""
        out = []
        for t in self.sold:
            try:
                same = (t["symbol"] == p["symbol"] and int(t.get("sold_quantity") or t["quantity"]) == p["sold_quantity"]
                        and str(t["purchase_date"])[:10] == p["purchase_date"] and str(t["sold_date"])[:10] == p["sold_date"]
                        and abs(float(t["avg_price"]) - p["avg_price"]) < 0.005 and abs(float(t["sold_price"]) - p["sold_price"]) < 0.005)
            except (KeyError, TypeError, ValueError):
                same = False
            if same:
                out.append(t)
        return out

    def _ready_closed(self, draft: Dict[str, Any]) -> Any:
        p = draft["p"]
        sym = p["symbol"]
        nm = self.name(sym)
        dup = self._duplicate_of(p)
        if dup:
            return Offer(ALREADY_SAVED_TEXT, [{"id": "analyse", "label": "Analyse this trade"}, {"id": "never_mind", "label": "Never mind"}], "duplicate",
                         {"symbol": sym, "trade_ids": [str(t["id"]) for t in dup], "details": {}})
        bought, sold = date.fromisoformat(p["purchase_date"]), date.fromisoformat(p["sold_date"])
        days = (sold - bought).days
        from . import calc
        period = calc.holding_bucket(days) or "short"          # under 7 days is stored as Short (rule 21f)
        q, sq = p["quantity"], p["sold_quantity"]
        rest = q - sq
        gain = round((p["sold_price"] - p["avg_price"]) * sq, 2)
        pct = round((p["sold_price"] - p["avg_price"]) / p["avg_price"] * 100.0, 2)
        sign = "gain" if gain > 0 else "loss" if gain < 0 else "no gain or loss"
        gain_text = "no gain or loss" if gain == 0 else f"a {sign} of {fmt_money(abs(gain))} ({abs(pct):g}%)"
        params = {"closed_trade": True, "stock_symbol": sym, "display_name": nm, "quantity": q, "avg_price": p["avg_price"], "purchase_date": p["purchase_date"],
                  "sold_quantity": sq, "sold_price": p["sold_price"], "sold_date": p["sold_date"], "intended_holding_period": period}
        buy_src, sale_src = p.get("buy_price_source"), p.get("price_source")
        fields: List[Dict[str, str]] = [
            {"label": "Change", "value": ACTION_TITLES[CLOSED_TRADE]}, {"label": "Stock", "value": f"{nm} ({sym})"},
            {"label": "Shares in the purchase", "value": fmt_shares(q)},
            {"label": "Purchase price per share", "value": fmt_money(p["avg_price"]) + (f" (Closing price on {fmt_date(date.fromisoformat(buy_src['date']))})" if buy_src else "")},
            {"label": "Purchase date", "value": fmt_date(bought)},
            {"label": "Shares in the sale", "value": fmt_shares(sq)},
            {"label": "Sale price per share", "value": fmt_money(p["sold_price"]) + (f" (Closing price on {fmt_date(date.fromisoformat(sale_src['date']))})" if sale_src else "")},
            {"label": "Sale date", "value": fmt_date(sold)},
            {"label": "Result of the sale", "value": gain_text},
            {"label": "Holding period", "value": f"{_period_word(period)}, {days:,} day{'' if days == 1 else 's'} held"},
        ]
        if rest > 0:
            fields.append({"label": "Shares staying in your holdings", "value": f"{fmt_shares(rest)}, saved as a held position"})
        body = (f"{fmt_shares(q)} of {nm}, purchased on {fmt_date(bought)} at {fmt_money(p['avg_price'])} each, and a sale of {fmt_shares(sq)} of them on {fmt_date(sold)} "
                f"at {fmt_money(p['sold_price'])} each, {gain_text}, {_period_word(period)} holding period"
                + (f"; the other {fmt_shares(rest)} stay in your holdings as a held position" if rest > 0 else ""))
        for label, src, what in (("Purchase price source", buy_src, "purchase price"), ("Sale price source", sale_src, "sale price")):
            if src:
                note = self._close_note(src, what)
                body += ". " + note.rstrip(".")
                fields.append({"label": label, "value": note})
        note_txt = ""
        if self._under_review(sym):
            note_txt = " This stock is currently under review, so Finwerse is holding back its scores and price history; this change only updates your own records."
        basis = "These are the details you gave."
        summary = f"{ACTION_TITLES[CLOSED_TRADE]}: {body}. {basis} Saving it adds the purchase and the sale together, or nothing at all. Nothing changes until you confirm." + note_txt
        fields.append({"label": "Note", "value": f"{basis} Nothing changes until you confirm."})
        protected = self.protected() + [nm]
        text = clean_text(summary, protected)
        if text is None or any(clean_text(f["value"], protected) is None for f in fields):
            return Reply("I could not prepare that change safely, so I have not changed anything.", "declined", "wording")
        return Ready("record_sale", params, text, fields, then_analyse=bool(draft.get("analyse_after")))

    def _ask_edit_value(self, draft: Dict[str, Any]) -> Ask:
        f = draft["edit_field"]
        prompts = {"quantity": "What is the new quantity?", "avg_price": "What is the new purchase price per share, in rupees?",
                   "purchase_date": f"What is the new purchase date? For example {self.today.isoformat()}.", "threshold_value": "What is the new threshold? Scores run from -100 to 100."}
        if f in ("direction", "timeframe", "score_type", "intended_holding_period"):
            return self._ask(draft, "edit_value", "Which one should it be?", "option", self._options_for(f), True)
        return self._ask(draft, "edit_value", prompts.get(f, "What is the new value?"), "option", [], True)

    def _ask_symbol(self, draft: Dict[str, Any]) -> Ask:
        sy = draft.get("offered_symbols") or []
        if sy:
            opts = [{"id": s, "label": self.name(s), "sublabel": s} for s in sy][:5]
            phrase = draft.get("ambiguous_phrase") or "that"
            return self._ask(draft, "symbol", f"Which one do you mean by \"{phrase}\"?", "stock", opts, True)
        return self._ask(draft, "symbol", ("I could not find a stock by that name. Please check the name or the ticker." if draft.get("mentions") or draft.get("tries") else "Which stock do you mean?"), "stock", [], True)

    # ----------------------------------------------------------------------------- the confirmation card
    def _ready(self, draft: Dict[str, Any]) -> Any:
        t, p = draft["type"], draft["p"]
        if t == CLOSED_TRADE:
            return self._ready_closed(draft)
        params: Dict[str, Any] = {}
        fields: List[Dict[str, str]] = [{"label": "Change", "value": ACTION_TITLES[t]}]
        sym = p.get("symbol")
        nm = self.name(sym) if sym else ""
        if t == "add_holding":
            params = {"stock_symbol": sym, "display_name": nm, "quantity": p["quantity"], "avg_price": p["avg_price"], "purchase_date": p["purchase_date"],
                      "intended_holding_period": p["intended_holding_period"]}
            body = (f"{fmt_shares(p['quantity'])} of {nm} at {fmt_money(p['avg_price'])} each, purchased on {fmt_date(date.fromisoformat(p['purchase_date']))}, "
                    f"{_period_word(p['intended_holding_period'])} holding period")
            fields += [{"label": "Stock", "value": f"{nm} ({sym})"}, {"label": "Quantity", "value": fmt_shares(p["quantity"])},
                       {"label": "Purchase price per share", "value": fmt_money(p["avg_price"])},
                       {"label": "Purchase date", "value": fmt_date(date.fromisoformat(p["purchase_date"]))},
                       {"label": "Holding period", "value": _period_word(p["intended_holding_period"])}]
        elif t == "remove_holding":
            h = self._holding(p["holding_id"])
            params = {"holding_id": p["holding_id"], "stock_symbol": h["symbol"], "display_name": nm}
            body = f"your holding of {fmt_shares(h['quantity'])} of {nm}, purchased on {fmt_date(date.fromisoformat(h['purchase_date']))}"
            fields += [{"label": "Stock", "value": f"{nm} ({h['symbol']})"}, {"label": "Quantity", "value": fmt_shares(h["quantity"])},
                       {"label": "Purchase date", "value": fmt_date(date.fromisoformat(h["purchase_date"]))}]
        elif t == "record_sale":
            h = self._holding(p["holding_id"])
            src = p.get("price_source")
            params = {"holding_id": p["holding_id"], "stock_symbol": h["symbol"], "display_name": nm, "sold_quantity": p["sold_quantity"],
                      "sold_price": p["sold_price"], "sold_date": p["sold_date"]}
            rest = h["quantity"] - p["sold_quantity"]
            body = (f"a sale of {fmt_shares(p['sold_quantity'])} of {nm} at {fmt_money(p['sold_price'])} each on {fmt_date(date.fromisoformat(p['sold_date']))}"
                    + (f"; the other {fmt_shares(rest)} stay in your holdings" if rest > 0 else "; this closes the holding"))
            fields += [{"label": "Stock", "value": f"{nm} ({h['symbol']})"}, {"label": "Shares in the sale", "value": fmt_shares(p["sold_quantity"])},
                       {"label": "Sale price per share", "value": fmt_money(p["sold_price"]) + (f" (Closing price on {fmt_date(date.fromisoformat(src['date']))})" if src else "")},
                       {"label": "Sale date", "value": fmt_date(date.fromisoformat(p["sold_date"]))},
                       {"label": "Shares left in the holding", "value": fmt_shares(rest) if rest > 0 else "None"}]
            if src:
                body += ". " + self._close_note(src).rstrip(".")
                fields.append({"label": "Price source", "value": self._close_note(src)})
        elif t == "edit_holding":
            h = self._holding(p["holding_id"])
            ch = dict(p["changes"])
            params = {"holding_id": p["holding_id"], "stock_symbol": h["symbol"], "display_name": nm, "changes": {k: (v if not isinstance(v, date) else v.isoformat()) for k, v in ch.items()}}
            parts = []
            for k, v in ch.items():
                if k == "quantity":
                    label, text = "New quantity", fmt_shares(v)
                elif k == "avg_price":
                    label, text = "New purchase price per share", fmt_money(v)
                elif k == "purchase_date":
                    label, text = "New purchase date", fmt_date(date.fromisoformat(v))
                else:
                    label, text = "New holding period", _period_word(v)
                parts.append(f"{label[4:]} {text}")
                fields.append({"label": label, "value": text})
            fields.insert(1, {"label": "Stock", "value": f"{nm} ({h['symbol']})"})
            body = f"your holding in {nm}: " + ", ".join(parts)
        elif t == "create_alert":
            params = {"alert_type": p["alert_type"], "stock_symbol": sym if p["alert_type"] == "specific_stock" else None, "display_name": nm, "score_type": p["score_type"],
                      "timeframe": p["timeframe"], "threshold_value": p["threshold_value"], "direction": p["direction"]}
            who = nm if p["alert_type"] == "specific_stock" else ("any stock" if p["alert_type"] == "universe_wide" else "any stock in your portfolio")
            body = f"an alert for {who} when the {p['score_type']} score for the {p['timeframe'].capitalize()} period goes {p['direction']} {fmt_num(p['threshold_value'])}"
            fields += [{"label": "Watches", "value": who}, {"label": "Score", "value": p["score_type"].capitalize()}, {"label": "Holding period", "value": _period_word(p["timeframe"])},
                       {"label": "Triggers when", "value": f"the score goes {p['direction']} {fmt_num(p['threshold_value'])}"}]
        elif t == "edit_alert":
            a = self._alert(p["alert_id"])
            ch = dict(p["changes"])
            params = {"alert_id": p["alert_id"], "display_name": self.name(a["symbol"]) if a and a.get("symbol") else "", "changes": ch}
            parts = []
            for k, v in ch.items():
                if k == "threshold_value":
                    label, text = "New threshold", fmt_num(v)
                elif k == "direction":
                    label, text = "New direction", f"goes {v} the threshold"
                elif k == "timeframe":
                    label, text = "New holding period", _period_word(v)
                else:
                    label, text = "New score", str(v).capitalize()
                parts.append(f"{label[4:]} {text}")
                fields.append({"label": label, "value": text})
            fields.insert(1, {"label": "Alert", "value": describe_alert(a, self.name) if a else "your alert"})
            body = "your alert (" + (describe_alert(a, self.name) if a else "") + "): " + ", ".join(parts)
        elif t == "delete_alert":
            a = self._alert(p["alert_id"])
            params = {"alert_id": p["alert_id"], "display_name": self.name(a["symbol"]) if a and a.get("symbol") else ""}
            body = "your alert (" + (describe_alert(a, self.name) if a else "") + ")"
            fields += [{"label": "Alert", "value": describe_alert(a, self.name) if a else "your alert"}]
        else:
            return Reply("I could not work out what to change, so I have not changed anything.", "declined", "unknown")
        # A card that shows what is saved in Finwerse (a stored holding) says "Your record"; one made only of the user's own
        # words says "the details you gave".
        stored = t in ("remove_holding", "record_sale")
        basis = ("Your record: the holding shown is as saved in Finwerse" + ("; the sale details are as you gave them" if t == "record_sale" else "") + "."
                 if stored else "These are the details you gave.")
        note = ""
        if sym and self._under_review(sym):
            note = (" This stock is currently under review, so Finwerse is holding back its scores and price history; this change only updates your own records.")
        summary = (f"{ACTION_TITLES[t]}: {body}. {basis} Nothing changes until you confirm." + note)
        fields.append({"label": "Note", "value": f"{basis} Nothing changes until you confirm."})
        text = clean_text(summary, self.protected() + ([nm] if nm else []))
        if text is None:
            return Reply("I could not prepare that change safely, so I have not changed anything.", "declined", "wording")
        for f in fields:
            if clean_text(f["value"], self.protected() + ([nm] if nm else [])) is None:
                return Reply("I could not prepare that change safely, so I have not changed anything.", "declined", "wording")
        return Ready(t, params, text, fields, then_analyse=bool(draft.get("analyse_after")) and t == "record_sale")

    def _close_note(self, src: Dict[str, Any], what: str = "price") -> str:
        used, asked = date.fromisoformat(src["date"]), date.fromisoformat(src["asked_date"])
        note = f"The {what} is the closing price on {fmt_date(used)}, as the market traded, not adjusted for splits."
        if used != asked:
            note += (f" There is no closing price stored for {fmt_date(asked)} (a weekend, a market holiday or a missing day), "
                     f"so this is the last trading day before it, {fmt_date(used)}.")
        return note

    def _under_review(self, symbol: str) -> bool:
        try:
            return bool(self._review_check(symbol)) if self._review_check else False
        except Exception:   # noqa: BLE001  -- a failed read must not block the card; the note is simply left out
            return False


# ---------------------------------------------------------------------------------------------- wording
def clean_text(text: str, protected: Sequence[str] = ()) -> Optional[str]:
    """None when the text contains buy, sell, avoid or invest in ANY form (the strict authoring check), apart from a company
    name that contains one. The card, questions and results are written by this module, so a hit means a template mistake or a
    company name used as text; the caller then replaces the whole text with a safe one."""
    masked = mask_protected(text, [p for p in protected if p])
    return None if BANNED_ANY_RE.search(fold_for_wording(masked)[0]) else text


def result_sentence(action_type: str, params: Dict[str, Any], result: Dict[str, Any]) -> str:
    nm = params.get("display_name") or params.get("stock_symbol") or "your stock"
    if action_type == "record_sale" and params.get("closed_trade"):
        s = (f"Done. I saved your closed trade in {nm}: {fmt_shares(params['sold_quantity'])} from the purchase on {fmt_date(date.fromisoformat(params['purchase_date']))} "
             f"at {fmt_money(params['avg_price'])}, closed with a sale on {fmt_date(date.fromisoformat(params['sold_date']))} at {fmt_money(params['sold_price'])}.")
        if result.get("remaining_quantity"):
            s += f" The other {fmt_shares(result['remaining_quantity'])} stay in your holdings."
        return s
    if action_type == "add_holding":
        return f"Done. I saved your holding of {fmt_shares(params['quantity'])} of {nm}."
    if action_type == "edit_holding":
        return f"Done. I updated your holding in {nm}."
    if action_type == "remove_holding":
        return f"Done. I removed your holding in {nm}."
    if action_type == "record_sale":
        s = f"Done. I recorded a sale of {fmt_shares(params['sold_quantity'])} of {nm} at {fmt_money(params['sold_price'])} on {fmt_date(date.fromisoformat(params['sold_date']))}."
        if result.get("remaining_quantity"):
            s += f" The other {fmt_shares(result['remaining_quantity'])} stay in your holdings."
        return s
    if action_type == "create_alert":
        who = nm if params.get("alert_type") == "specific_stock" else ("any stock" if params.get("alert_type") == "universe_wide" else "any stock in your portfolio")
        return f"Done. I created the alert for {who}: when the {params['score_type']} score for the {params['timeframe'].capitalize()} period goes {params['direction']} {fmt_num(params['threshold_value'])}."
    if action_type == "edit_alert":
        return "Done. I updated your alert."
    if action_type == "delete_alert":
        return "Done. I deleted your alert."
    return "Done."


FAILURE_WORDS = {
    "quantity_exceeds_held": "the sale is larger than the quantity you have recorded",
    "holding_not_found": "that holding was not found",
    "alert_not_found": "that alert was not found",
    "alert_triggered": "that alert has already fired",
    "symbol_unknown": "that stock is not one Finwerse covers",
    "date_future": "that date is in the future",
    "date_before_purchase": "the date is before the purchase date",
    "quantity_invalid": "the quantity is not valid",
    "price_invalid": "the price is not valid",
    "period_invalid": "the holding period is not valid",
    "duplicate_trade": "that trade is already saved",
}


def failure_sentence(error_code: Optional[str]) -> str:
    why = FAILURE_WORDS.get(error_code or "")
    return (f"I could not make that change because {why}. Nothing was changed." if why else "I could not make that change. Nothing was changed.")


CANCELLED_SENTENCE = "OK. I have not changed anything."
