"""Ask AI D8/D9: reading a trade the user describes, matching it against the user's saved closed trades, and the wording of the
two-button questions (spec/capabilities/ask-ai-chatbot.md rules 21e, 21f, 26; spec/agent.md edges table).

Who decides what:
  * The ROUTER MODEL decides whether a message is a past-tense trade statement (`trade_statement`: none | past_sale |
    past_purchase), in any wording or language it understands. That is a judgement about meaning, so it is never made by word lists.
  * This module's CODE reads the details the message gives (quantity, price or a closing-price phrase, date) and decides what
    happens next from the saved data: one two-button question, the trade review of a saved closed trade, or the offer to add the
    trade. The few keyword patterns here (`keyword_statement`) are only the fallback when the router model is unavailable.

Pure code: no database, no model, no clock (the caller passes `today`). Everything is a plain JSON-friendly dict, so it can sit in
graph state and in a checkpoint.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import actions as A
from .resolver import normalize

# ---------------------------------------------------------------------------------------------- fixed texts (no buy or sell wording)
CHOICE_QUESTION = "What would you like to do with this trade?"
LABEL_RECORD = "Record it in my portfolio"
LABEL_ANALYSE = "Analyse this trade"
LABEL_ADD_THIS = "Add this trade"
LABEL_ADD_A = "Add a trade"
LABEL_RECORD_SALE = "Record the sale"
LABEL_NEVER_MIND = "Never mind"

NO_SOLD_TRADES = ("You have no closed trades saved yet, so I have nothing to analyse. "
                  "I can analyse only trades that are saved in your portfolio.")
TRADE_NOT_FOUND = ("I do not have a closed trade like that saved in your portfolio, so I cannot analyse it. "
                   "I can analyse only trades that are saved in your portfolio.")
PURCHASE_ONLY = ("A trade can be analysed once it has been closed with a sale, and what you described is a purchase only. "
                 "I can record the purchase in your portfolio instead.")
ALREADY_SAVED = A.ALREADY_SAVED_TEXT

STATEMENT_VALUES = ("none", "past_sale", "past_purchase")

# What a typed reply may say instead of tapping a button (compared after normalisation): the option's id, its label and these.
ALIASES: Dict[str, Tuple[str, ...]] = {
    "record": ("record", "record it", "record this", "record this trade"),
    "analyse": ("analyse", "analyze", "analyse it", "analyze it", "analyse this", "analyze this", "analyse this trade", "analyze this trade", "analysis"),
    "add_trade": ("add", "add trade", "add a trade", "add this trade", "add it"),
    "record_sale": ("record the sale", "record sale", "record a sale"),
    "never_mind": ("never mind", "nevermind", "no", "nope", "cancel", "stop", "forget it"),
}


def options(*ids: str, add_label: str = LABEL_ADD_THIS) -> List[Dict[str, str]]:
    labels = {"record": LABEL_RECORD, "analyse": LABEL_ANALYSE, "add_trade": add_label, "record_sale": LABEL_RECORD_SALE, "never_mind": LABEL_NEVER_MIND}
    return [{"id": i, "label": labels[i]} for i in ids]


def match_option(text: str, option_id: Optional[str], opts: Sequence[Dict[str, str]]) -> Optional[str]:
    """The option a reply picks: a tapped option id, or typed text naming its id, label, an alias or its ordinal. None otherwise."""
    ids = [o["id"] for o in opts]
    if option_id is not None:
        return option_id if option_id in ids else None
    n = normalize(text or "")
    if not n:
        return None
    for i, o in enumerate(opts):
        phrases = {normalize(o["id"]), normalize(o.get("label", ""))} | {normalize(a) for a in ALIASES.get(o["id"], ())}
        if n in phrases - {""}:
            return o["id"]
        if n in (str(i + 1), ("first", "second", "third")[i] if i < 3 else None):
            return o["id"]
    return None


# ---------------------------------------------------------------------------------------------- reading the details
# Verbs that say which side of a trade a clause describes. Used only to put each quantity, price and date on the right side when one
# message gives both sides; the side of a single-sided statement comes from the router model. Not a statement detector.
_PURCHASE_VERB = re.compile(r"\b(?:bought|purchased|buy|buying|acquired|bagged|picked up|kharida|kharide|kharid(?:\s+liya)?)\b", re.IGNORECASE)
_SALE_VERB = re.compile(r"\b(?:sold|sell|selling|sale|exited|exit|booked|dumped|offloaded|becha|beche|bech(?:\s+diya|\s+di)?)\b", re.IGNORECASE)
_MON = "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"
_PARTIAL_DM = (re.compile(rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MON})[a-z]*\b", re.IGNORECASE),
               re.compile(rf"\b({_MON})[a-z]*\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", re.IGNORECASE))


def _partial_dm(seg: str) -> Optional[str]:
    """'18 dec' -> '12-18' (month-day) for a date written without a year, used only to compare against saved dates."""
    m = _PARTIAL_DM[0].search(seg)
    if m:
        return f"{A._MONTH_NUM[m.group(2).lower()[:3]]:02d}-{int(m.group(1)):02d}"
    m = _PARTIAL_DM[1].search(seg)
    if m:
        return f"{A._MONTH_NUM[m.group(1).lower()[:3]]:02d}-{int(m.group(2)):02d}"
    return None


def _read_segment(seg: str, today: date, lone_qty: bool = True) -> Dict[str, Any]:
    df = A.find_date(seg, today)
    work = A._blank(seg, df.spans)
    pm = A._PRICE_RE.search(work)
    price = A.to_number(pm.group(1)) if pm else None
    no_price = A._blank(work, [pm.span(1)] if pm else [])
    qty: Optional[float] = None
    for rx in A._QTY_RES:
        m = rx.search(no_price)
        if m:
            qty = A.to_number(m.group(1))
            no_price = A._blank(no_price, [m.span(1)])
            break
    if qty is None and lone_qty:
        rest = A._NUM_RE.findall(A._blank(no_price, [m.span() for m in A._SPAN_WORDS_RE.finditer(no_price)]))
        qty = A.to_number(rest[0]) if rest else None
    return {"qty": int(qty) if qty is not None and float(qty).is_integer() and qty > 0 else None,
            "price": price, "close": bool(price is None and A._CLOSE_RE.search(work)),
            "date": df.value.isoformat() if df.value else None,
            "partial": _partial_dm(seg) if (df.value is None and df.problem == "partial") else None}


def _empty() -> Dict[str, Any]:
    return {"side": "unknown", "quantity": None, "sale_quantity": None, "buy_price": None, "buy_close": False, "buy_date": None,
            "sale_price": None, "sale_close": False, "sale_date": None, "buy_partial": None, "sale_partial": None,
            "any_price": None, "any_date": None, "any_partial": None, "any_close": False}


def extract_details(message: str, today: date, model_side: str = "unknown", lone_qty: bool = True) -> Dict[str, Any]:
    """The quantity, price (or closing-price phrase) and date a message gives, each put on the purchase or the sale side.
    `model_side` is the router model's reading: past_sale | past_purchase | past_trade/none/unknown. Details that cannot be put on
    one side stay under `any_*` (used only to MATCH saved trades; never to fill a slot). `lone_qty=False` reads a quantity only when it is
    labelled ("3 shares", "qty 3"), so "my last 3 trades" is not a quantity."""
    text = (message or "")[:1000]
    d = _empty()
    marks = sorted([(m.start(), "purchase") for m in _PURCHASE_VERB.finditer(text)] + [(m.start(), "sale") for m in _SALE_VERB.finditer(text)])
    sides = {s for _, s in marks}
    default = {"past_sale": "sale", "past_purchase": "purchase"}.get(model_side)
    parts: List[Tuple[str, str]]
    if len(sides) <= 1:
        side = next(iter(sides), default)
        parts = [(side or "any", text)]
    else:
        parts = []
        # the text before the first verb has no side of its own
        if marks[0][0] > 0:
            parts.append(("any", text[:marks[0][0]]))
        for i, (pos, side) in enumerate(marks):
            end = marks[i + 1][0] if i + 1 < len(marks) else len(text)
            parts.append((side, text[pos:end]))
    seen_sides = set()
    for side, seg in parts:
        r = _read_segment(seg, today, lone_qty)
        if side == "purchase":
            if r["qty"] is not None and d["quantity"] is None:
                d["quantity"] = r["qty"]
            if r["price"] is not None and d["buy_price"] is None:
                d["buy_price"] = r["price"]
            d["buy_close"] = d["buy_close"] or r["close"]
            d["buy_date"] = d["buy_date"] or r["date"]
            d["buy_partial"] = d["buy_partial"] or r["partial"]
        elif side == "sale":
            if r["qty"] is not None and d["sale_quantity"] is None:
                d["sale_quantity"] = r["qty"]
            if r["price"] is not None and d["sale_price"] is None:
                d["sale_price"] = r["price"]
            d["sale_close"] = d["sale_close"] or r["close"]
            d["sale_date"] = d["sale_date"] or r["date"]
            d["sale_partial"] = d["sale_partial"] or r["partial"]
        else:
            if r["qty"] is not None and d["quantity"] is None:
                d["quantity"] = r["qty"]            # a bare quantity is the size of the trade: it is matched against saved trades only
            d["any_price"] = d["any_price"] if d["any_price"] is not None else r["price"]
            d["any_close"] = d["any_close"] or r["close"]
            d["any_date"] = d["any_date"] or r["date"]
            d["any_partial"] = d["any_partial"] or r["partial"]
        seen_sides.add(side)
    has_p = bool(d["buy_price"] or d["buy_close"] or d["buy_date"] or d["buy_partial"])
    has_s = bool(d["sale_price"] or d["sale_close"] or d["sale_date"] or d["sale_partial"] or d["sale_quantity"])
    d["side"] = "both" if (has_p and has_s) or sides == {"purchase", "sale"} else "sale" if (has_s or sides == {"sale"} or default == "sale") else \
        "purchase" if (has_p or sides == {"purchase"} or default == "purchase") else "unknown"
    return d


def has_details(d: Dict[str, Any]) -> bool:
    """At least one of a quantity, a price (a number or a closing-price phrase) or a date (rule 21e)."""
    return any(d.get(k) for k in ("quantity", "sale_quantity", "buy_price", "buy_close", "buy_date", "buy_partial", "sale_price", "sale_close",
                                  "sale_date", "sale_partial", "any_price", "any_close", "any_date", "any_partial"))


def has_sale_info(d: Dict[str, Any]) -> bool:
    return d.get("side") in ("sale", "both")


# ---------------------------------------------------------------------------------------------- matching saved closed trades (rule 21f)
def _d(value: Any) -> Optional[str]:
    return str(value)[:10] if value else None


def _price_eq(a: Optional[float], b: Optional[float]) -> bool:
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= max(0.01, 0.0005 * abs(float(b)))


def _trade_qty(t: Dict[str, Any]) -> Optional[int]:
    q = t.get("sold_quantity") or t.get("quantity")
    return int(q) if q is not None else None


def trade_matches(t: Dict[str, Any], d: Dict[str, Any]) -> bool:
    """A saved closed trade agrees with EVERY detail the user stated. A detail the user did not state is not checked."""
    bd, sd = _d(t.get("purchase_date")), _d(t.get("sold_date"))
    qty = _trade_qty(t)
    want_qty = d.get("sale_quantity") if d.get("sale_quantity") is not None else d.get("quantity")
    if want_qty is not None and qty != want_qty:
        return False
    if d.get("buy_price") is not None and not _price_eq(d["buy_price"], t.get("avg_price")):
        return False
    if d.get("sale_price") is not None and not _price_eq(d["sale_price"], t.get("sold_price")):
        return False
    if d.get("buy_date") and bd != d["buy_date"]:
        return False
    if d.get("sale_date") and sd != d["sale_date"]:
        return False
    if d.get("buy_partial") and (not bd or bd[5:] != d["buy_partial"]):
        return False
    if d.get("sale_partial") and (not sd or sd[5:] != d["sale_partial"]):
        return False
    if d.get("any_date") and d["any_date"] not in (bd, sd):
        return False
    if d.get("any_partial") and d["any_partial"] not in {(bd or "")[5:], (sd or "")[5:]}:
        return False
    if d.get("any_price") is not None and not (_price_eq(d["any_price"], t.get("avg_price")) or _price_eq(d["any_price"], t.get("sold_price"))):
        return False
    return True


def match_closed(sold: Sequence[Dict[str, Any]], symbol: Optional[str], d: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The saved closed trades of `symbol` (any stock when None) that agree with the stated details, newest sale first."""
    rows = [t for t in sold if symbol is None or t.get("symbol") == symbol]
    rows = [t for t in rows if trade_matches(t, d)]
    return sorted(rows, key=lambda t: str(t.get("sold_date") or ""), reverse=True)


# ---------------------------------------------------------------------------------------------- wording
def echo_line(name: str, symbol: str, d: Dict[str, Any]) -> str:
    """One line saying what was understood. Uses 'sale' and 'purchase', never the trading verbs (rule 5)."""
    who = f"{name} ({symbol})" if name and name != symbol else symbol

    def clause(kind: str, qty, price, close, dt, partial) -> str:
        s = f"a {kind} of " + (f"{A.fmt_shares(qty)} of " if qty else "") + who
        if price is not None:
            s += f" at {A.fmt_money(price)} a share"
        elif close:
            s += " at the closing price"
        if dt:
            s += f" on {A.fmt_date(date.fromisoformat(dt))}"
        elif partial:
            s += f" on {A.MONTHS[int(partial[:2]) - 1]} {int(partial[3:])}"
        return s

    side = d.get("side")
    purchase_qty = d.get("quantity") if side != "sale" else None
    sale_qty = d.get("sale_quantity") if d.get("sale_quantity") is not None else (d.get("quantity") if side == "sale" else None)
    parts = []
    if side in ("purchase", "both"):
        parts.append(clause("purchase", purchase_qty, d.get("buy_price") if d.get("buy_price") is not None else (d.get("any_price") if side == "purchase" else None),
                            d.get("buy_close") or (d.get("any_close") and side == "purchase"), d.get("buy_date") or (d.get("any_date") if side == "purchase" else None),
                            d.get("buy_partial") or (d.get("any_partial") if side == "purchase" else None)))
    if side in ("sale", "both", "unknown"):
        parts.append(clause("sale", sale_qty, d.get("sale_price") if d.get("sale_price") is not None else (d.get("any_price") if side != "both" else None),
                            d.get("sale_close") or (d.get("any_close") and side != "both"), d.get("sale_date") or (d.get("any_date") if side != "both" else None),
                            d.get("sale_partial") or (d.get("any_partial") if side != "both" else None)))
    return "I read this as " + " and ".join(parts) + "."


def not_saved_text(name: Optional[str], none_saved: bool) -> str:
    """Rule 21f: say plainly that no such trade is saved (and that only saved trades can be analysed)."""
    if name is None:
        return NO_SOLD_TRADES
    return (f"You have no closed {name} trade saved yet, so I cannot analyse it. " if none_saved else
            f"I do not have a closed {name} trade like that saved in your portfolio, so I cannot analyse it. ") + \
        "I can analyse only trades that are saved in your portfolio."


def offer(name: Optional[str], symbol: Optional[str], held_symbols: Sequence[str], sold_symbols: Sequence[str]) -> Tuple[str, List[Dict[str, str]]]:
    """The D9 card: text plus buttons. 'Record the sale' for a stock the user still holds, 'Add this trade' for a described stock,
    'Add a trade' when nothing was described; always 'Never mind'."""
    if symbol is None:
        return NO_SOLD_TRADES if not sold_symbols else TRADE_NOT_FOUND, options("add_trade", "never_mind", add_label=LABEL_ADD_A)
    text = not_saved_text(name, symbol not in set(sold_symbols))
    if symbol in set(held_symbols):
        text = (f"You still hold {name} and I do not have a sale of it saved, so there is no closed trade to analyse. "
                "I can analyse only trades that are saved in your portfolio.")
        return text, options("record_sale", "never_mind")
    return text, options("add_trade", "never_mind")


def statement_context(message: str, statement: str, mentions: Sequence[Dict[str, Any]], unresolved: Sequence[str], today: date) -> Optional[Dict[str, Any]]:
    """D8: what the trade question needs to know, or None when the message is not ambiguous in the sense of rule 21e.
    `statement` is the router model's reading (past_sale | past_purchase | past_trade). Needs a named stock (resolved, a close tie to
    ask about, or a phrase to ask about) AND at least one of a quantity, a price or a date; otherwise the normal path handles it."""
    if statement not in ("past_sale", "past_purchase", "past_trade"):
        return None
    details = extract_details(message, today, statement)
    if not has_details(details):
        return None
    clear = [m for m in mentions if m.get("kind") == "clear" and m.get("chosen")]
    close_tie = [m for m in mentions if m.get("kind") in ("choices", "confirm")]       # a close tie, or a typo too loose to use silently: ask which
    ctx: Dict[str, Any] = {"origin": "statement", "statement": statement, "details": details, "symbol": None, "options": [], "ask_phrase": None}
    if clear:
        ctx["symbol"] = clear[0]["chosen"]
    elif close_tie:
        ctx["options"] = [c["symbol"] for c in close_tie[0]["candidates"]][:5]
        ctx["ask_phrase"] = close_tie[0]["phrase"]
    elif unresolved:
        ctx["ask_phrase"] = unresolved[0]
    else:
        return None
    return ctx


# ---------------------------------------------------------------------------------------------- fallback when the router model is down
_STATEMENT_FALLBACK = re.compile(
    r"^\s*(?:sold|bought|purchased|exited|booked|dumped|picked up|acquired)\b"
    r"|\b(?:i|we|maine|humne|mene|hamne)\b[^?]{0,40}?\b(?:sold|bought|purchased|exited|booked|dumped|picked up|acquired|becha|beche|bech\s+diya|bech\s+di|kharida|kharide|kharid\s+liya)\b",
    re.IGNORECASE)


def clean_statement(value: Any) -> str:
    """The router model's `trade_statement` value, kept only if it is one of the known values; `past_trade` (side not stated) is read
    as a statement whose side the details give."""
    v = str(value or "none").strip().lower()
    return "past_trade" if v == "past_trade" else (v if v in STATEMENT_VALUES else "none")


def keyword_statement(message: str) -> str:
    """FALLBACK ONLY (the router model is down): a first-person past-tense trade verb in a message that is not a question.
    Returns one of STATEMENT_VALUES. When the model is up its own reading is used and this is never consulted."""
    text = (message or "").strip()
    if not text or "?" in text or not _STATEMENT_FALLBACK.search(text):
        return "none"
    sale, purchase = _SALE_VERB.search(text), _PURCHASE_VERB.search(text)
    if sale and (not purchase or sale.start() < purchase.start()):
        return "past_sale"
    return "past_purchase" if purchase else "none"
