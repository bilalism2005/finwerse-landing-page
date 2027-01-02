"""Answer blocks (spec/agent.md 15.3, ask-ai-chatbot.md rules 10l and 10m, owner decision D16).

Every number a user sees in an Ask AI answer lives in a block, and a block is built HERE, in code, from the facts fetched this
turn: the model never writes a block, a number or a label that appears in one, so a number in a block cannot be hallucinated.
The set of block types is closed (BLOCK_TYPES); a new type needs a spec change.

A block is `{id, type, v, title, caption, as_of, status, data, text, a11y}`:
  * `caption`  says in plain words what the block shows and how to read it (this is where "every real number comes with its plain
                language meaning" is met for the block as a whole; rows add a one-line meaning where a reviewed card exists);
  * `text`     is the plain-text fallback (old app versions, copy and share, history in clients that do not know blocks);
  * `a11y`     is the screen-reader label: title, as-of date, then row by row in the displayed order.
Every value inside `data` that comes from a fact is recorded in the block's TRACE `[{path, fact_id, kind, dec}]`: where it sits in
`data`, which fact it came from, and how it was formatted. `trace_mismatches` recomputes each displayed value from its fact; a block
that does not match is dropped by the verifier (spec 15.2, item 4). The trace is kept beside the blocks (graph state), not sent.

Band colour and the text band label always travel together (Red = Weak, Amber = Okayish, Green = Strong), taken from the shared
band function `facts.score_band`, never re-typed here.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import importance
from .facts import indian_group, score_band
from .text_rules import find_banned_wording

BLOCK_V = 1
BLOCK_TYPES = ("score_strip", "driver_list", "price_card", "ranked_list", "compare_grid", "holdings_list", "trade_card", "news_list", "fact_list")
RESERVED_BLOCK_TYPES = ("spark_line",)          # needs adjusted price history (price-adjustment.md): never sent until it exists

BLOCKS_MAX = 4
BLOCKS_MAX_DEEP = 8
COMPARE_MAX_STOCKS = 4
NEWS_ITEMS_MAX = 5
RANKED_ROWS = 5
RANKED_ROWS_DEEP = 10

BAND_LABEL = {"Red": "Weak", "Amber": "Okayish", "Green": "Strong"}
BAND_COLOUR_WORD = {"Red": "red band", "Amber": "amber band", "Green": "green band"}
NO_SCORE_LABEL = "No score yet"
NOT_AVAILABLE_LABEL = "Not available"
UNDER_REVIEW_LABEL = "Under review"
PERIOD_NAME = {"short": "Short", "medium": "Medium", "long": "Long"}
PERIODS = ("short", "medium", "long")
FIXED_NUMBERS = {"-100", "100", "40", "65", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10"}   # the score scale and the band edges in the captions; list positions
RUPEE = "\u20b9"

RANKED_HEADING = "Highest Finwerse scores, not recommendations"
RANKED_FILTER_NOTE = "Only stocks that trade a lot and have a score today."

PILLAR_LABEL = {"overall": "Overall score", "technical": "Technical score", "safety": "Safety score", "sentiment": "Sentiment score"}
PILLAR_CARD = {"overall": "score.overall", "technical": "score.technical", "safety": "score.safety", "sentiment": "score.sentiment"}
PILLAR_WORD = {"overall": "overall", "technical": "technical", "safety": "safety", "sentiment": "sentiment"}
TONE_WORD = {"Positive": "positive", "Neutral": "neutral", "Negative": "negative"}


# ------------------------------------------------------------------------------------ formatting (done once, here)
_TAG_RE = re.compile(r"<[^>]*>")
_SPLIT_AT = (": ", "; ", ", when ", ", but ", ", so ", ", which ", ", and ")


def shorten(text: str, max_words: int = 18) -> str:
    """Split any sentence of more than `max_words` words into shorter ones, at a colon, a semicolon or a joining word, so long fixed or
    analyzer sentences read in short pieces. Text that is already short is returned unchanged."""
    out = []
    for sent in re.split(r"(?<=[.!?])\s+", (text or "").strip()):
        parts = [sent]
        for sep in _SPLIT_AT:
            nxt = []
            for p in parts:
                if len(p.split()) > max_words and sep in p:
                    a, b = p.split(sep, 1)
                    a = a.rstrip(".,;:")
                    nxt += [a + ".", (b[:1].upper() + b[1:]) if b else b]
                else:
                    nxt.append(p)
            parts = nxt
        out += parts
    return " ".join(x for x in out if x)


def clean_headline(raw: Any) -> str:
    """A third-party headline as text: HTML tags are removed and entities decoded ('<span class="webrupee">&#8377;</span>10' becomes '\u20b910');
    everything else stays as the source wrote it."""
    t = html.unescape(_TAG_RE.sub("", str(raw)))
    return re.sub(r"\s+", " ", t).strip()


def fmt_score(value: float) -> str:
    """A score as shown: one decimal, never '-0.0'."""
    s = f"{float(value):.1f}"
    return "0.0" if s == "-0.0" else s


def fmt_price(value: float) -> str:
    return f"{RUPEE}{indian_group(float(value), 2)}"


def fmt_date(iso: Optional[str]) -> str:
    if not iso:
        return ""
    try:
        d = date.fromisoformat(str(iso)[:10])
    except ValueError:
        return str(iso)[:10]
    return f"{d.day} {d.strftime('%b')} {d.year}"


def band_of(value: Any) -> Optional[str]:
    return score_band(value)


def is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# ------------------------------------------------------------------------------------ the fact index
class FactIndex:
    """Facts of one turn, looked up the way the builders need them. Plain dicts in, plain dicts out."""

    def __init__(self, facts: Sequence[Dict[str, Any]]):
        self.facts = list(facts)
        self.by_id = {f["id"]: f for f in self.facts}

    def get(self, tool: str, field_: str, symbol: Optional[str] = None, qualifier: Optional[str] = None) -> Optional[Dict[str, Any]]:
        for f in self.facts:
            if f["tool"] == tool and f["field"] == field_ and (symbol is None or f.get("symbol") == symbol) and (qualifier is None or f.get("qualifier") == qualifier):
                return f
        return None

    def many(self, tool: str, prefix: str) -> List[Dict[str, Any]]:
        return [f for f in self.facts if f["tool"] == tool and f["field"].startswith(prefix)]


@dataclass
class Trace:
    """Collects the trace entries of one block while it is built."""
    entries: List[Dict[str, Any]] = field(default_factory=list)

    def add(self, path: Sequence[Any], fact: Optional[Dict[str, Any]], kind: str, dec: int = 1) -> None:
        if fact is not None:
            self.entries.append({"path": list(path), "fact_id": fact["id"], "kind": kind, "dec": dec})


def _walk(data: Any, path: Sequence[Any]) -> Any:
    """Follow `path` into `data`. A step "__len__" gives the length of the list reached so far; a first step starting with "@" reads a field
    of the block envelope (the caller passes the whole block then)."""
    cur = data
    for step in path:
        if step == "__len__":
            return len(cur) if isinstance(cur, (list, dict)) else None
        if step == "__keys__":
            return sorted(cur) if isinstance(cur, dict) else None
        try:
            cur = cur[step]
        except (KeyError, IndexError, TypeError):
            return None
    return cur


def _expected(entry: Dict[str, Any], fact: Dict[str, Any]) -> Any:
    kind, v = entry["kind"], fact.get("value")
    if kind == "score_text":
        return fmt_score(v) if is_num(v) else None
    if kind == "num":
        return round(float(v), entry.get("dec", 1)) if is_num(v) else None
    if kind == "price_text":
        return fmt_price(v) if is_num(v) else None
    if kind == "date_as_of":
        return str(fact.get("as_of") or "")[:10] or None
    if kind == "date_value":
        return str(v)[:10] if v else None
    if kind == "text":
        return str(v) if v is not None else None
    if kind == "headline":
        return clean_headline(v) if v is not None else None
    if kind == "display":
        return fact.get("display")
    return None


_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _leaf_numbers(v: Any, out: set) -> None:
    if isinstance(v, dict):
        for x in v.values():
            _leaf_numbers(x, out)
    elif isinstance(v, list):
        for x in v:
            _leaf_numbers(x, out)
    elif isinstance(v, bool):
        return
    elif isinstance(v, (int, float)):
        out.add(f"{v:g}")
        out.add(f"{float(v):.1f}")
        out.add(f"{float(v):,.2f}")
        out.add(f"{abs(float(v)):.1f}")
        out.add(f"{abs(float(v)):,.2f}")
        out.add(indian_group(abs(float(v)), 2))
        out.add(indian_group(abs(float(v)), 0))
    elif isinstance(v, str):
        for m in _NUM_RE.findall(v):
            out.add(m)
            out.add(m.replace(",", ""))
        d = re.match(r"^(\d{4})-(\d{2})-(\d{2})$", v)
        if d:
            out.update({str(int(d.group(3))), d.group(1)})


def _cell_problems(node: Any, where: str, bad: List[str]) -> None:
    """Every score cell must show a band and a band label that are the shared band function of the SHOWN score (one decimal)."""
    if isinstance(node, dict):
        if "band_label" in node and "band" in node and "score" in node:
            sc = node["score"]
            if sc is None:
                if node["band"] is not None:
                    bad.append(f"{where}: a cell with no score shows a band")
            elif not is_num(sc):
                bad.append(f"{where}: the score {sc!r} is not a number")
            else:
                b = score_band(sc)
                if node["band"] != b or node["band_label"] != BAND_LABEL[b]:
                    bad.append(f"{where}: band {node['band']!r}/{node['band_label']!r} is not the band of the shown score {sc}")
                if "score_text" in node and node["score_text"] != fmt_score(sc):
                    bad.append(f"{where}: score_text {node['score_text']!r} is not the score {sc}")
        for k, v in node.items():
            _cell_problems(v, f"{where}/{k}", bad)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _cell_problems(v, f"{where}/{i}", bad)


def trace_mismatches(block: Dict[str, Any], trace: Sequence[Dict[str, Any]], facts_by_id: Dict[str, Dict[str, Any]]) -> List[str]:
    """Everything a block shows is checked against what the builder recorded and against the facts:
      * `fact` entries: the shown value is recomputed from its fact (and `diff` entries from their two facts);
      * `const` entries: every other leaf of `data` and the envelope (title, caption, status, as_of, text, a11y), every list length, rank,
        weight, highlight and period order, exactly as built (the trace is kept apart from the block, so a later change is caught);
      * every score cell's band and band label must be those of the shown score; and every number in `text` and `a11y` must be one the
        block's own data shows.
    Returns the problems (empty = the block is what the builder made from the facts)."""
    bad: List[str] = []
    for e in trace:
        path = e["path"]
        shown = _walk(block, [path[0][1:]] + list(path[1:])) if path and isinstance(path[0], str) and path[0].startswith("@") else _walk(block.get("data"), path)
        if e["kind"] == "envelope":
            if sorted(block) != e["expect"]:
                bad.append(f"envelope keys {sorted(block)} are not the built {e['expect']}")
            continue
        if e["kind"] == "const":
            if shown != e["expect"]:
                bad.append(f"{'/'.join(str(p) for p in path)}: shown {shown!r}, built {e['expect']!r}")
            continue
        fact = facts_by_id.get(e["fact_id"])
        if fact is None:
            bad.append(f"{e['fact_id']}: no such fact")
            continue
        if e["kind"] == "diff":
            f2 = facts_by_id.get(e.get("fact_id2"))
            want = round(float(fact["value"]) - float(f2["value"]), 2) if f2 and is_num(fact.get("value")) and is_num(f2.get("value")) else None
            if not (is_num(shown) and want is not None and abs(float(shown) - want) < 1e-9):
                bad.append(f"{'/'.join(str(p) for p in path)}: shown {shown!r}, facts give {want!r}")
            continue
        want = _expected(e, fact)
        same = abs(float(shown) - float(want)) < 1e-9 if (e["kind"] == "num" and want is not None and is_num(shown)) else shown == want
        if not same:
            bad.append(f"{'/'.join(str(p) for p in path)}: shown {shown!r}, fact {want!r}")
    _cell_problems(block.get("data"), "data", bad)
    vocab: set = set()
    _leaf_numbers(block.get("data"), vocab)
    _leaf_numbers([block.get("title"), block.get("as_of")], vocab)
    for key in ("text", "a11y"):
        txt = block.get(key) or ""
        txt = re.sub(r"\b\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d{4}\b", lambda m: " ".join(str(x) for x in (m.group(0).split()[0], m.group(0).split()[2])) if (m.group(0).split()[0] in vocab and m.group(0).split()[2] in vocab) else m.group(0), txt)
        for n in _NUM_RE.findall(txt):
            n2 = n.rstrip(",")
            if n2 not in vocab and n2.replace(",", "") not in vocab and n2 not in FIXED_NUMBERS:
                bad.append(f"{key}: the number {n2} is not shown by the block's data")
    return bad


def seal(block: Dict[str, Any], trace: "Trace") -> None:
    """Record, apart from the block, everything it shows that is not a fact value: every leaf of `data`, every list length and the
    envelope fields. `trace_mismatches` compares the block with this record."""
    traced = {tuple(e["path"]) for e in trace.entries}

    def walk(v: Any, path: List[Any]) -> None:
        if isinstance(v, dict):
            trace.entries.append({"path": path + ["__keys__"], "kind": "const", "expect": sorted(v)})
            for k, x in v.items():
                walk(x, path + [k])
        elif isinstance(v, list):
            trace.entries.append({"path": path + ["__len__"], "kind": "const", "expect": len(v)})
            for i, x in enumerate(v):
                walk(x, path + [i])
        elif tuple(path) not in traced:
            trace.entries.append({"path": path, "kind": "const", "expect": v})
    walk(block["data"], [])
    for k in ("title", "caption", "status", "as_of", "text", "a11y", "type"):
        trace.entries.append({"path": ["@" + k], "kind": "const", "expect": block[k]})
    trace.entries.append({"path": ["@__envelope__"], "kind": "envelope", "expect": sorted(block)})


# ------------------------------------------------------------------------------------ status helpers
def _block_status(facts: Sequence[Optional[Dict[str, Any]]]) -> str:
    real = [f for f in facts if f is not None]
    if not real:
        return "missing"
    if any(f["status"] == "under_review" for f in real):
        return "under_review"
    if all(f.get("value") is None or f["status"] == "missing" for f in real):
        return "missing"
    if any(f["status"] == "stale" for f in real):
        return "stale"
    return "fresh"


def _as_of(facts: Sequence[Optional[Dict[str, Any]]]) -> Optional[str]:
    dates = sorted(str(f["as_of"])[:10] for f in facts if f is not None and f.get("as_of") and f["status"] != "missing")
    return dates[0] if dates else None


def _envelope(btype: str, title: str, caption: str, facts: Sequence[Optional[Dict[str, Any]]], data: Dict[str, Any], text: str, a11y: str,
              status: Optional[str] = None, as_of: Optional[str] = None) -> Dict[str, Any]:
    return {"id": "", "type": btype, "v": BLOCK_V, "title": title, "caption": caption, "as_of": as_of if as_of is not None else _as_of(facts),
            "status": status or _block_status(facts), "data": data, "text": text, "a11y": a11y}


def _score_cell(f: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The shown form of one score fact: score, score text, colour band and its text label, status. Held-back (under review),
    missing and 'Not Available' scores carry no number and no band (a score of 0 is a real 0)."""
    if f is None or f["status"] == "missing":
        label = NOT_AVAILABLE_LABEL if (f is not None and isinstance(f.get("value"), str)) else NO_SCORE_LABEL
        return {"score": None, "score_text": None, "band": None, "band_label": label, "status": "missing"}
    if f["status"] == "under_review":
        return {"score": None, "score_text": None, "band": None, "band_label": UNDER_REVIEW_LABEL, "status": "under_review"}
    v = f.get("value")
    if not is_num(v):
        return {"score": None, "score_text": None, "band": None, "band_label": NOT_AVAILABLE_LABEL, "status": "missing"}
    b = band_of(v)
    return {"score": round(float(v), 1), "score_text": fmt_score(v), "band": b, "band_label": BAND_LABEL[b], "status": f["status"]}


def _cell_words(c: Dict[str, Any]) -> str:
    if c["score"] is None:
        return str(c["band_label"]).lower()
    return f"{c['score_text']} {str(c['band_label']).lower()} ({BAND_COLOUR_WORD[c['band']]})"


def _trace_cell(tr: Trace, base: Sequence[Any], f: Optional[Dict[str, Any]], c: Dict[str, Any]) -> None:
    if c["score"] is not None:
        tr.add(list(base) + ["score"], f, "num", 1)
        tr.add(list(base) + ["score_text"], f, "score_text")


# ------------------------------------------------------------------------------------ meaning from the reviewed cards
class CardMeanings:
    """The digit-free card fields (`short_meaning`, `plain_reading`) of the cards attached this turn (explainer-cards.md rule 13).
    A card without them gives no meaning, and the caller records `missing_card` with the reason `card_has_digits`."""

    def __init__(self, cards: Sequence[Dict[str, Any]]):
        self.cards = {c["card_id"]: c for c in cards}

    def short(self, card_id: str) -> Optional[str]:
        c = self.cards.get(card_id)
        return (c or {}).get("short_meaning") or None

    def plain(self, card_id: str, band: Optional[str]) -> Optional[str]:
        c = self.cards.get(card_id)
        if not c or not band:
            return None
        return (c.get("plain_readings") or {}).get(band.lower()) or None

    def name(self, card_id: str) -> Optional[str]:
        c = self.cards.get(card_id)
        return (c or {}).get("name")


# ------------------------------------------------------------------------------------ the build context
@dataclass
class BlockContext:
    facts: Sequence[Dict[str, Any]]
    stocks: Sequence[Dict[str, Any]]                  # [{symbol, name}] in the order they were asked about
    periods: Sequence[str]                            # the stated period(s); empty = none stated
    period_source: str = "default"                    # user_words | holding | profile | default
    cards: Sequence[Dict[str, Any]] = ()
    depth: str = "default"
    holdings: Sequence[Dict[str, Any]] = ()
    display: Callable[[str], str] = lambda s: s

    def __post_init__(self) -> None:
        self.ix = FactIndex(self.facts)
        self.meanings = CardMeanings(self.cards)
        self.missing_cards: List[Dict[str, Any]] = []

    @property
    def stated(self) -> List[str]:
        return [p for p in self.periods if p in PERIODS] if self.period_source in ("user_words", "holding", "profile") else []

    def name(self, symbol: str) -> str:
        for s in self.stocks:
            if s["symbol"] == symbol:
                return s.get("name") or symbol
        return self.display(symbol)


def _score_fact(ctx: BlockContext, kind: str, period: str, symbol: str) -> Optional[Dict[str, Any]]:
    return ctx.ix.get("scores", f"{kind}_score_{period}", symbol)


def _sentiment_available(ctx: BlockContext, symbol: str, period: str) -> bool:
    f = _score_fact(ctx, "sentiment", period, symbol)
    return bool(f is not None and is_num(f.get("value")) and f["status"] not in ("missing", "under_review"))


# ====================================================================================== score_strip
def score_strip(ctx: BlockContext, symbol: Optional[str], getter: Callable[[str], Optional[Dict[str, Any]]], score_type: str = "overall",
                subject_name: Optional[str] = None) -> Tuple[Dict[str, Any], Trace]:
    """Three pills, Short, Medium and Long, always all three periods; the stated period (when exactly one) is highlighted.
    `getter(period)` returns the score fact of that period (stock scores, or the portfolio's)."""
    tr = Trace()
    name = subject_name or ctx.name(symbol or "")
    used: List[Optional[Dict[str, Any]]] = []
    periods: List[Dict[str, Any]] = []
    for i, p in enumerate(PERIODS):
        f = getter(p)
        used.append(f)
        cell = _score_cell(f)
        _trace_cell(tr, ["periods", i], f, cell)
        periods.append({"period": p, **cell})
    highlight = ctx.stated[0] if len(ctx.stated) == 1 else None
    data = {"subject": {"symbol": symbol, "name": name}, "score_type": score_type, "periods": periods, "highlight_period": highlight}
    word = PILLAR_WORD.get(score_type, score_type)
    parts = " ".join(f"{PERIOD_NAME[p['period']]} {_cell_words(p)}." for p in periods)
    when = _as_of(used)
    sym = f" ({symbol})" if symbol else ""
    text = f"{name}{sym} {word} scores. {parts}" + (f" As of {fmt_date(when)}." if when else "")
    a11y = f"{name}, {word} score." + (f" As of {fmt_date(when)}." if when else "") + " " + " ".join(f"{PERIOD_NAME[p['period']]}: {_cell_words(p)}." for p in periods)
    title = f"{PILLAR_LABEL.get(score_type, 'Score')} (-100 to 100)"
    caption = ""          # owner 2026-12-23: the band word in each tile (Weak / Okayish / Strong) is the meaning; no paragraph
    blk = _envelope("score_strip", title, caption, used, data, text, a11y)
    return blk, tr


# ====================================================================================== driver_list
def driver_list(ctx: BlockContext, symbol: str, period: str, labelled_default: bool = False) -> Tuple[Dict[str, Any], Trace]:
    """The parts of the Overall score of `period`, ordered by how much each counts in that score (importance.py), with the plain
    meaning of each from its reviewed card. The order is contribution to the Finwerse score, never an effect on the price."""
    tr = Trace()
    sent_ok = _sentiment_available(ctx, symbol, period)
    pw = importance.pillar_weights(period, sent_ok)
    rows: List[Dict[str, Any]] = []
    facts_used: List[Optional[Dict[str, Any]]] = []
    for pillar in importance.PILLARS:
        f = _score_fact(ctx, pillar, period, symbol)
        facts_used.append(f)
        cell = _score_cell(f)
        weight_pts = pw[pillar] * 100.0 if (pillar != "sentiment" or sent_ok) else None
        card_id = PILLAR_CARD[pillar]
        meaning = ctx.meanings.short(card_id)
        if meaning is None:
            ctx.missing_cards.append({"tool": "scores", "field": f"{pillar}_score_{period}", "count": 1, "reason": "card_has_digits_or_missing"})
        value_text = cell["score_text"] if cell["score"] is not None else cell["band_label"]
        rows.append({"key": pillar, "label": PILLAR_LABEL[pillar], "fact_id": f["id"] if f else None, "value_text": value_text, **cell,
                     "weight_in_overall": weight_pts, "fixed": importance.pillar_fixed_rank(pillar), "meaning": meaning})
    ordered = importance.order_rows(rows)
    out_rows: List[Dict[str, Any]] = []
    for rank, r in enumerate(ordered, 1):
        i = rank - 1
        f = ctx.ix.by_id.get(r["fact_id"]) if r["fact_id"] else None
        wpts = r["weight_in_overall"]
        row = {"rank": rank, "key": r["key"], "label": r["label"], "fact_id": r["fact_id"], "value_text": r["value_text"], "score": r["score"], "band": r["band"],
               "band_label": r["band_label"], "weight_pct": round(wpts, 1) if wpts is not None else None, "influence": importance.influence_word(wpts),
               "bar": {"min": -100, "max": 100, "value": r["score"]}, "meaning": None}       # no per-row description (owner 2026-12-23)
        out_rows.append(row)
        if r["score"] is not None:
            tr.add(["rows", i, "score"], f, "num", 1)
            tr.add(["rows", i, "value_text"], f, "score_text")
            tr.add(["rows", i, "bar", "value"], f, "num", 1)
    label = PERIOD_NAME[period]
    data = {"period": period, "order_basis": "weight_in_overall", "rows": out_rows}
    lines = []
    for r in out_rows:
        infl = f", {r['influence'].lower()} influence" if r["influence"] else ""
        shown = f"{r['value_text']}, {str(r['band_label']).lower()} ({BAND_COLOUR_WORD[r['band']]})" if r["score"] is not None else str(r["band_label"]).lower()
        lines.append(f"{r['rank']}. {r['label'].replace(' score', '')}{infl}: {shown}." + (f" {r['meaning']}" if r["meaning"] else ""))
    when = _as_of(facts_used)
    note = f" You did not name a period, so this shows {label}." if labelled_default else ""
    caption = "Biggest part first."
    text = f"{ctx.name(symbol)}, parts of the {label} overall score, in order of how much each counts:\n" + "\n".join(lines) + (f"\nAs of {fmt_date(when)}." if when else "")
    a11y = f"{ctx.name(symbol)}, parts of the {label} overall score." + (f" As of {fmt_date(when)}." if when else "") + " " + " ".join(
        f"{r['rank']}. {r['label'].replace(' score', '')}, {(r['influence'] or 'no').lower()} influence, {r['value_text']}, {str(r['band_label']).lower()}." for r in out_rows)
    blk = _envelope("driver_list", f"{label} score parts", caption, facts_used, data, text, a11y)
    return blk, tr


# ====================================================================================== price_card
def price_card(ctx: BlockContext, symbol: Optional[str], market: bool = False) -> Tuple[Dict[str, Any], Trace]:
    tr = Trace()
    tool = "market" if market else "price"
    f_close = ctx.ix.get(tool, "level" if market else "close", symbol)
    f_prev = ctx.ix.get(tool, "prev_close", symbol)
    f_chg = ctx.ix.get(tool, "change_pct", symbol)
    name = "Nifty 50" if market else ctx.name(symbol or "")
    ok = f_close is not None and is_num(f_close.get("value")) and f_close["status"] not in ("missing", "under_review")
    chg_ok = ok and f_chg is not None and is_num(f_chg.get("value")) and f_chg["status"] not in ("missing", "under_review")
    price = round(float(f_close["value"]), 2) if ok else None
    chg = round(float(f_chg["value"]), 1) if chg_ok else None
    direction = None if chg is None else ("flat" if chg == 0 else "up" if chg > 0 else "down")
    live = bool(f_close and str(f_close.get("source", "")).startswith("live"))
    data = {"symbol": symbol, "name": name, "price": price, "price_text": None, "currency": None if market else "INR", "unit": "points" if market else None,
            "change_abs": None, "change_pct": chg, "direction": direction, "as_of": str(f_close["as_of"])[:10] if ok and f_close.get("as_of") else None,
            "source": "live" if live else "stored"}
    if ok:
        data["price_text"] = f"{indian_group(price, 2)} points" if market else fmt_price(price)
        tr.add(["price"], f_close, "num", 2)
        tr.add(["as_of"], f_close, "date_as_of")
        if not market:
            tr.add(["price_text"], f_close, "price_text")
        if chg is not None:
            tr.add(["change_pct"], f_chg, "num", 1)
        if f_prev is not None and is_num(f_prev.get("value")) and f_prev["status"] not in ("missing", "under_review") and not market:
            data["change_abs"] = round(float(f_close["value"]) - float(f_prev["value"]), 2)      # a code-derived difference of two facts, never a model's arithmetic
            tr.entries.append({"path": ["change_abs"], "fact_id": f_close["id"], "fact_id2": f_prev["id"], "kind": "diff"})
    when = data["as_of"]
    if ok:
        move = "" if chg is None else (" Unchanged on the day." if direction == "flat" else f" {direction.capitalize()} {abs(chg):.1f} percent on the day.")
        src = "live quote" if live else "last close"
        unit = " points" if market else " rupees"
        text = f"{name}: {data['price_text'].replace(RUPEE, '') if not market else indian_group(price, 2)}{unit}.{move} As of {fmt_date(when)} ({src})."
        a11y = f"{name}, {'index level' if market else 'price'}. {text}"
    else:
        text = f"{name}: the price is not available right now."
        a11y = text
    caption = ""
    blk = _envelope("price_card", "Nifty 50" if market else "Price", caption, [f_close, f_chg] if ok else [f_close], data, text, a11y)
    return blk, tr


# ====================================================================================== ranked_list
def _ranked_moves(ctx: "BlockContext", symbol: str, p: str) -> Dict[str, Tuple[Dict[str, Any], Dict[str, Any], Optional[Dict[str, Any]]]]:
    """{"up": (cell, move fact, came-true fact), "dn": (...)} for the sides the stock's stored row has, rise first."""
    out: Dict[str, Tuple[Dict[str, Any], Dict[str, Any], Optional[Dict[str, Any]]]] = {}
    for k in ("up", "dn"):
        mv = ctx.ix.get("probability", f"move_{k}_{p}", symbol)
        if mv is None or mv["status"] == "missing" or not is_num(mv.get("value")):
            continue
        ct = ctx.ix.get("probability", f"move_{k}_came_true_{p}", symbol)
        came = int(round(float(ct["value"]))) if ct is not None and is_num(ct.get("value")) else None
        out[k] = ({"dir": "up" if k == "up" else "down", "move_text": mv["display"], "came_true": came}, mv, ct if came is not None else None)
    return out


def ranked_list(ctx: BlockContext, periods: Sequence[str], rows_per_period: int) -> Tuple[Dict[str, Any], Trace]:
    tr = Trace()
    plist: List[Dict[str, Any]] = []
    used: List[Dict[str, Any]] = []
    for pi, p in enumerate(periods):
        rows = [f for f in ctx.ix.facts if f["tool"] == "ranked" and (f.get("qualifier") or "").lower() == p and f.get("value") is not None][:rows_per_period]
        out = []
        for ri, f in enumerate(rows):
            used.append(f)
            cell = _score_cell(f)
            # The listed stock's scores-card moves for this period (owner 2026-12-23; both sides since 2027-01-02, rule 72), when its
            # stored row exists. Percentages only, to keep the row short; `move` (the old one-side field) is no longer filled.
            moves = _ranked_moves(ctx, f["symbol"], p)
            out.append({"rank": ri + 1, "symbol": f["symbol"], "name": ctx.name(f["symbol"]), "score": cell["score"], "score_text": cell["score_text"], "band": cell["band"],
                        "band_label": cell["band_label"], "as_of": str(f.get("as_of") or "")[:10] or None, "move": None,
                        "moves": {k: v[0] for k, v in moves.items()} or None})
            _trace_cell(tr, ["periods", pi, "rows", ri], f, cell)
            tr.add(["periods", pi, "rows", ri, "as_of"], f, "date_as_of")
            for k, (m, mv, ct) in moves.items():
                tr.add(["periods", pi, "rows", ri, "moves", k, "move_text"], mv, "display")
                if m["came_true"] is not None:
                    tr.add(["periods", pi, "rows", ri, "moves", k, "came_true"], ct, "num", 0)
        plist.append({"period": p, "rows": out})
    data = {"heading": "", "periods": plist, "filter_note": RANKED_FILTER_NOTE}      # the title already says it (no duplicate heading line)
    lines = []

    def _mv(r: Dict[str, Any]) -> str:
        ms = r.get("moves") or {}
        bits = [f"{UP if k == 'up' else DOWN} {m['move_text']}" + (f" ({m['came_true']})" if m["came_true"] is not None else "")
                for k, m in ms.items()]
        return (" " + " \u00b7 ".join(bits)) if bits else ""
    for pb in plist:
        body = " ".join(f"{r['rank']}. {r['name']} ({r['symbol']}) {r['score_text']} {str(r['band_label']).lower()} ({BAND_COLOUR_WORD[r['band']]}){_mv(r)}." for r in pb["rows"]) or "none listed."
        lines.append(f"{PERIOD_NAME[pb['period']]}: {body}")
    when = _as_of(used)
    text = RANKED_HEADING + ". " + " ".join(lines) + (f" As of {fmt_date(when)}." if when else "")
    a11y = RANKED_HEADING + "." + (f" As of {fmt_date(when)}." if when else "") + " " + " ".join(lines)
    caption = (f"Highest overall scores today (-100 to 100). {UP} rise and {DOWN} fall seen in similar past cases, with times right out of 100."
               if any(r.get("moves") for pb in plist for r in pb["rows"]) else "Highest overall scores today (-100 to 100). Not a prediction.")
    blk = _envelope("ranked_list", RANKED_HEADING, caption, used, data, text, a11y, status=("missing" if not used else None))
    return blk, tr


# ====================================================================================== compare_grid
def compare_grid(ctx: BlockContext, symbols: Sequence[str], period: str, labelled_default: bool) -> Tuple[Dict[str, Any], Trace]:
    tr = Trace()
    syms = list(symbols)[:COMPARE_MAX_STOCKS]
    rows: List[Dict[str, Any]] = []
    used: List[Optional[Dict[str, Any]]] = []
    for ri, kind in enumerate(("overall", "technical", "safety", "sentiment")):
        cells = []
        for ci, s in enumerate(syms):
            f = _score_fact(ctx, kind, period, s)
            used.append(f)
            c = _score_cell(f)
            cells.append({"symbol": s, "value_text": c["score_text"] if c["score"] is not None else c["band_label"], **{k: c[k] for k in ("score", "band", "band_label")}})
            if c["score"] is not None:
                tr.add(["rows", ri, "cells", ci, "score"], f, "num", 1)
                tr.add(["rows", ri, "cells", ci, "value_text"], f, "score_text")
        rows.append({"key": kind, "label": PILLAR_LABEL[kind], "cells": cells})
    label = PERIOD_NAME[period]
    data = {"stocks": [{"symbol": s, "name": ctx.name(s)} for s in syms], "period": period, "rows": rows}
    lines = []
    for s in syms:
        parts = []
        for r in rows:
            c = next(x for x in r["cells"] if x["symbol"] == s)
            parts.append(f"{r['label'].replace(' score', '')} {c['value_text']}" + (f" {str(c['band_label']).lower()}" if c["score"] is not None else ""))
        lines.append(f"{ctx.name(s)}: " + ", ".join(parts) + ".")
    note = f" You did not name a period, so this shows {label}." if labelled_default else ""
    caption = ("Scores -100 to 100." + note).strip()
    when = _as_of(used)
    text = f"Comparison for the {label} period:\n" + "\n".join(lines) + (f"\nAs of {fmt_date(when)}." if when else "")
    a11y = f"Comparison of {', '.join(ctx.name(s) for s in syms)} for the {label} period." + (f" As of {fmt_date(when)}." if when else "") + " " + " ".join(lines)
    return _envelope("compare_grid", f"Scores side by side, {label} period", caption, used, data, text, a11y), tr


# ====================================================================================== holdings_list
def holdings_list(ctx: BlockContext) -> Tuple[Dict[str, Any], Trace]:
    """One row per holding the portfolio tools read: its share of the portfolio and its overall score for its own holding period."""
    tr = Trace()
    rows: List[Dict[str, Any]] = []
    used: List[Dict[str, Any]] = []
    held = [f for f in ctx.ix.facts if f["tool"] == "portfolio" and f["field"] == "overall_score"]
    for i, f in enumerate(held):
        s = f["symbol"]
        share = ctx.ix.get("portfolio_health", "holding_share", s)
        per = ctx.ix.get("portfolio", "period", s)
        cell = _score_cell(f)
        used.append(f)
        row = {"symbol": s, "name": ctx.name(s), "weight_pct": round(float(share["value"]), 1) if share and is_num(share.get("value")) else None, "score": cell["score"],
               "score_text": cell["score_text"], "band": cell["band"], "band_label": cell["band_label"], "period": str(per["value"]).lower() if per else None, "contribution": None}
        rows.append(row)
        _trace_cell(tr, ["rows", i], f, cell)
        if share and row["weight_pct"] is not None:
            tr.add(["rows", i, "weight_pct"], share, "num", 1)
    rows_sorted = sorted(rows, key=lambda r: (-(r["weight_pct"] or 0.0), r["symbol"]))
    # the trace paths follow the row positions, so rebuild them for the sorted order
    pos = {r["symbol"]: i for i, r in enumerate(rows_sorted)}
    old_pos = {r["symbol"]: i for i, r in enumerate(rows)}
    remap = {old_pos[s]: pos[s] for s in pos}
    for e in tr.entries:
        e["path"][1] = remap[e["path"][1]]
    data = {"rows": rows_sorted, "sort_basis": "weight"}
    lines = []
    for r in rows_sorted:
        w = f"{r['weight_pct']:.1f} percent of the portfolio" if r["weight_pct"] is not None else "share not available"
        sc = f"{r['score_text']} {str(r['band_label']).lower()} ({BAND_COLOUR_WORD[r['band']]})" if r["score"] is not None else str(r["band_label"]).lower()
        lines.append(f"{r['name']} ({r['symbol']}): {w}, {sc}, {PERIOD_NAME.get(r['period'] or '', 'no period')} period.")
    caption = "Biggest holding first. Overall score for each holding's own period."
    when = _as_of(used)
    text = "Your holdings:\n" + "\n".join(lines) + (f"\nAs of {fmt_date(when)}." if when else "")
    a11y = "Your holdings." + (f" As of {fmt_date(when)}." if when else "") + " " + " ".join(lines)
    return _envelope("holdings_list", "Your holdings", caption, used, data, text, a11y), tr


# ====================================================================================== trade_card
def trade_cards(ctx: BlockContext) -> List[Tuple[Dict[str, Any], Trace]]:
    out: List[Tuple[Dict[str, Any], Trace]] = []
    tags: List[Tuple[str, Optional[str]]] = []
    for f in ctx.ix.facts:
        if f["tool"] == "trade_facts" and f["field"] == "purchase_date":
            tags.append((f["symbol"], f.get("qualifier")))
    for sym, tag in tags:
        g = lambda fld: ctx.ix.get("trade_facts", fld, sym, tag)             # noqa: E731
        tr = Trace()
        fs = {k: g(k) for k in ("purchase_date", "sale_date", "days_held", "holding_bucket", "quantity", "purchase_price", "sale_price", "gain_loss_rs", "gain_loss_pct",
                                "technical_score_on_purchase", "technical_score_on_sale", "sale_capture_pct", "purchase_position_pct", "price_range_check", "price_history")}
        imp = ctx.ix.get("impulse", "verdict", sym, tag)
        review = fs["price_history"] is not None and fs["price_history"]["status"] == "under_review"
        outside = fs["price_range_check"] is not None
        gl = fs["gain_loss_pct"]["value"] if fs["gain_loss_pct"] and is_num(fs["gain_loss_pct"].get("value")) else None
        direction = None if gl is None else ("flat" if gl == 0 else "gain" if gl > 0 else "loss")

        def num(key: str, dec: int, path: Sequence[Any]) -> Optional[float]:
            f = fs[key]
            if f is None or not is_num(f.get("value")) or f["status"] in ("missing", "under_review"):
                return None
            tr.add(path, f, "num", dec)
            return round(float(f["value"]), dec)

        def dt(key: str, path: Sequence[Any]) -> Optional[str]:
            f = fs[key]
            if f is None or not f.get("value"):
                return None
            tr.add(path, f, "date_value")
            return str(f["value"])[:10]

        def score(key: str, path: Sequence[Any]) -> Optional[Dict[str, Any]]:
            f = fs[key]
            if review or f is None or not is_num(f.get("value")) or f["status"] == "missing":
                return None
            c = _score_cell(f)
            _trace_cell(tr, path, f, c)
            return {"score": c["score"], "score_text": c["score_text"], "band": c["band"], "band_label": c["band_label"]}

        days = fs["days_held"]["value"] if fs["days_held"] and is_num(fs["days_held"].get("value")) else None
        qty = fs["quantity"]["value"] if fs["quantity"] else None
        data = {"symbol": sym, "name": ctx.name(sym), "quantity": qty,
                "buy": {"date": dt("purchase_date", ["buy", "date"]), "price": num("purchase_price", 2, ["buy", "price"])},
                "sell": {"date": dt("sale_date", ["sell", "date"]), "price": num("sale_price", 2, ["sell", "price"])},
                "days_held": num("days_held", 1, ["days_held"]), "bucket": str(fs["holding_bucket"]["value"]) if fs["holding_bucket"] else None,
                "gain_abs": num("gain_loss_rs", 2, ["gain_abs"]), "gain_pct": num("gain_loss_pct", 1, ["gain_pct"]), "direction": direction,
                "scores": {"at_buy": score("technical_score_on_purchase", ["scores", "at_buy"]), "at_sale": score("technical_score_on_sale", ["scores", "at_sale"])},
                "range": None, "range_note": "under_review" if review else ("outside_range" if outside else None), "impulse": None}
        if qty is not None and is_num(qty):
            tr.add(["quantity"], fs["quantity"], "num", 0)
        if data["bucket"]:
            tr.add(["bucket"], fs["holding_bucket"], "text")
        if not review and not outside and (fs["sale_capture_pct"] is not None or fs["purchase_position_pct"] is not None):
            data["range"] = {"low": None, "high": None, "sale_capture_pct": num("sale_capture_pct", 1, ["range", "sale_capture_pct"]),
                             "buy_position_pct": num("purchase_position_pct", 1, ["range", "buy_position_pct"])}
        extras: List[Dict[str, Any]] = [imp] if imp is not None else []
        if imp is not None and imp.get("value") and imp["status"] != "missing":
            cost = ctx.ix.get("impulse", "avoidable_cost", sym, tag)
            data["impulse"] = {"text": str(imp["value"]), "avoidable_cost": None}
            tr.add(["impulse", "text"], imp, "text")
            if cost is not None and is_num(cost.get("value")) and cost["status"] != "missing":
                data["impulse"]["avoidable_cost"] = fmt_price(cost["value"])
                tr.add(["impulse", "avoidable_cost"], cost, "price_text")
                extras.append(cost)
        used = [f for f in fs.values() if f is not None] + extras
        bits = [f"{ctx.name(sym)}" + (f", {qty} shares" if qty is not None else "") + "."]
        if data["buy"]["date"]:
            bits.append(f"You bought on {fmt_date(data['buy']['date'])}" + (f" at {indian_group(data['buy']['price'], 2)} rupees" if data["buy"]["price"] is not None else "") + ".")
        if data["sell"]["date"]:
            bits.append(f"You sold on {fmt_date(data['sell']['date'])}" + (f" at {indian_group(data['sell']['price'], 2)} rupees" if data["sell"]["price"] is not None else "") + ".")
        if days is not None:
            bits.append(f"Held {days:g} days ({data['bucket'] or 'under the Short period'} period).")
        if direction and data["gain_abs"] is not None:
            word = "no gain or loss" if direction == "flat" else f"{direction} of {indian_group(abs(data['gain_abs']), 2)} rupees"
            pct = "" if direction == "flat" or data["gain_pct"] is None else f" ({abs(data['gain_pct']):.1f} percent)"
            bits.append(f"Result: {word}{pct}, from your own saved prices.")
        for k, lab in (("at_buy", "at purchase"), ("at_sale", "at sale")):
            if data["scores"][k]:
                bits.append(f"Technical score {lab}: {data['scores'][k]['score_text']}, {str(data['scores'][k]['band_label']).lower()}.")
        if data["range"] and data["range"]["sale_capture_pct"] is not None:
            bits.append(f"The sale price sat {data['range']['sale_capture_pct']:.1f} percent of the way up the end-of-day prices while you held.")
        if outside:
            bits.append("Your saved price is not in the range of prices on record. So no range position is shown.")
        if review:
            bits.append("Finwerse is checking this stock, so its price history is held back.")
        if data["impulse"]:
            bits.append("Impulse Analyzer result. " + shorten(data["impulse"]["text"]).rstrip(".") + "."
                        + (f" The avoidable cost of the timing is {data['impulse']['avoidable_cost'].replace(RUPEE, '')} rupees." if data["impulse"]["avoidable_cost"] else ""))
        text = " ".join(bits)
        a11y = "Closed trade. " + text
        caption = "From your own saved prices. The bar shows where your sale price sat in the price range while you held."
        out.append((_envelope("trade_card", f"{ctx.name(sym)} closed trade", caption, used, data, text, a11y, as_of=data["sell"]["date"]), tr))
    return out


# ====================================================================================== news_list
def news_list(ctx: BlockContext, symbol: str) -> Tuple[Dict[str, Any], Trace]:
    tr = Trace()
    items: List[Dict[str, Any]] = []
    used: List[Dict[str, Any]] = []
    for i in range(1, NEWS_ITEMS_MAX + 1):
        h = ctx.ix.get("news", f"headline_{i}", symbol)
        if h is None or not h.get("value"):
            continue
        t = ctx.ix.get("news", f"tone_{i}", symbol)
        tone_raw = str(t["value"]) if t and t.get("value") is not None else "Unscored"
        tone = TONE_WORD.get(tone_raw, "unknown")
        k = len(items)
        items.append({"headline": clean_headline(h["value"]), "date": str(h.get("as_of") or "")[:10] or None, "source": "live news" if str(h.get("source", "")).startswith("live") else "stored news",
                      "tone": tone, "tone_label": tone.capitalize() if tone != "unknown" else "Tone unknown", "url": None})
        used.append(h)
        tr.add(["items", k, "headline"], h, "headline")
        tr.add(["items", k, "date"], h, "date_as_of")
    data = {"items": items}
    lines = [f"{fmt_date(it['date'])}, {it['source']}: {it['headline']} (tone: {it['tone']})" for it in items]
    caption = "Latest headlines and their tone. From other sources."
    text = f"News for {ctx.name(symbol)}:\n" + "\n".join(lines) if items else f"No news is stored for {ctx.name(symbol)}."
    a11y = f"News for {ctx.name(symbol)}. " + " ".join(lines)
    return _envelope("news_list", f"{ctx.name(symbol)} news", caption, used, data, text, a11y, status=("fresh" if items and all(u["status"] == "fresh" for u in used) else None)), tr


# ====================================================================================== fact_list (company numbers, deep answers)
FUNDAMENTAL_ROWS = (("pe_ratio", "PE ratio"), ("market_cap", "Market cap"), ("sales", "Sales"), ("eps", "EPS"), ("opm", "Operating profit margin"),
                    ("roce", "ROCE"), ("roe", "ROE"), ("debt_to_equity", "Debt to equity"), ("fii_holding_pct", "FII holding"))


def fact_list_fundamentals(ctx: BlockContext, symbol: str) -> Tuple[Dict[str, Any], Trace]:
    tr = Trace()
    rows: List[Dict[str, Any]] = []
    used: List[Dict[str, Any]] = []
    for fld, label in FUNDAMENTAL_ROWS:
        f = ctx.ix.get("fundamentals", fld, symbol)
        if f is None or f.get("value") is None or f["status"] == "missing":
            continue
        v = float(f["value"]) if is_num(f.get("value")) else None
        if v is not None and v == 0 and fld != "debt_to_equity":
            continue          # a stored 0 means "not reported" (PE 0 for 1,116 of 2,440 stocks, ROE 0 for 746): never shown as a figure
        if fld == "debt_to_equity" and v is not None and v >= 99:
            continue          # 99 is a placeholder (35 stocks, nothing real near it): not shown
        k = len(rows)
        rows.append({"label": label, "value_text": f["display"], "as_of": str(f.get("as_of") or "")[:10] or None, "meaning": None})
        used.append(f)
        tr.add(["rows", k, "value_text"], f, "display")
        tr.add(["rows", k, "as_of"], f, "date_as_of")
    # Design review 2026-12-23 (M1): the report date once, in the caption; a row shows its own date only when it differs.
    dates = [r["as_of"] for r in rows if r["as_of"]]
    common = max(set(dates), key=dates.count) if dates else None
    for k, r in enumerate(rows):
        if r["as_of"] == common:
            r["as_of"] = None
            tr.entries = [e for e in tr.entries if e["path"] != ["rows", k, "as_of"]]
    data = {"rows": rows}
    caption = f"From the last company report ({fmt_date(common)})." if common else "From the last company report."
    lines = [f"{r['label']}: {r['value_text']}" + (f" (as of {fmt_date(r['as_of'])})" if r["as_of"] else "") for r in rows]
    text = f"Company numbers for {ctx.name(symbol)}" + (f" (as of {fmt_date(common)})" if common else "") + ":\n" + "\n".join(lines)
    a11y = f"Company numbers for {ctx.name(symbol)}. " + " ".join(lines)
    return _envelope("fact_list", f"{ctx.name(symbol)} company numbers", caption, used, data, text, a11y), tr


# ====================================================================================== the scores card (fact_list form)
PROB_PERIOD = {"short": "2 weeks", "medium": "1.5 months", "long": "6 months"}   # owner 2026-12-24: as the stock screen says them
UP, DOWN = "\u25b2", "\u25bc"     # ▲ ▼


def _n(v: Any) -> str:
    """A whole count (rank, N in 100) as shown; ranks over a thousand get a comma."""
    return f"{int(round(float(v))):,}"


def _side_text(ctx: "BlockContext", symbol: str, key: str, p: str, better: str, worse: str) -> Tuple[Optional[str], Optional[Dict[str, Any]]]:
    """The comparison line from whichever side the facts carry (beat_* at or above the average stock, worse_* below it)."""
    for pre, words in (("beat", better), ("worse", worse)):
        f = ctx.ix.get("probability", f"{pre}_{key}_{p}", symbol)
        if f is not None and is_num(f.get("value")):
            a = ctx.ix.get("probability", f"{pre}_{key}_avg_{p}", symbol)
            avg = f" (average stock {_n(a['value'])})" if a is not None and is_num(a.get("value")) else ""
            return f"{words} {_n(f['value'])} in 100{avg}", f
    return None, None


def _side_cell(ctx: "BlockContext", symbol: str, key: str, p: str) -> Optional[Tuple[str, Dict[str, Any], Optional[Dict[str, Any]]]]:
    """("better" | "worse", the count fact, the average-stock fact) for one comparison, from whichever side the facts carry."""
    for pre, side in (("beat", "better"), ("worse", "worse")):
        f = ctx.ix.get("probability", f"{pre}_{key}_{p}", symbol)
        if f is not None and is_num(f.get("value")):
            a = ctx.ix.get("probability", f"{pre}_{key}_avg_{p}", symbol)
            return side, f, (a if a is not None and is_num(a.get("value")) else None)
    return None


def _card_side(ctx: "BlockContext", symbol: str, p: str, k: str) -> Optional[Dict[str, Any]]:
    """One move line of the scores card (k "up" or "dn"), from stored facts only, or None when the row has no such move."""
    g = lambda fld: ctx.ix.get("probability", fld, symbol)   # noqa: E731
    mv = g(f"move_{k}_{p}")
    if mv is None or mv["status"] == "missing" or not is_num(mv.get("value")):
        return None
    lv, ct = g(f"level_{k}_{p}"), g(f"move_{k}_came_true_{p}")
    lv = lv if lv is not None and lv["status"] != "missing" and is_num(lv.get("value")) else None
    ct = ct if ct is not None and is_num(ct.get("value")) else None
    return {"move": mv, "level": lv, "came": ct}


def _side_line(k: str, sd: Dict[str, Any]) -> str:
    """"▲ Rose to ₹1,286.40 (+4.2%) · right 58 of 100 times" (rule 72; without a level: "▲ Rose +4.2%")."""
    arrow, verb = (UP, "Rose") if k == "up" else (DOWN, "Fell")
    head = f"{arrow} {verb} to {fmt_price(sd['level']['value'])} ({sd['move']['display']})" if sd["level"] else f"{arrow} {verb} {sd['move']['display']}"
    return head + (f" \u00b7 right {_n(sd['came']['value'])} of 100 times" if sd["came"] else "")


def probability_card(ctx: BlockContext, symbol: str, periods: Sequence[str] = PERIODS) -> Tuple[Dict[str, Any], Trace]:
    """The stock page's scores card as a fact_list, one row per holding period. Since 2027-01-02 (probability-scores.md rule 72,
    ask-ai-chatbot.md 10r/10v) every period shows BOTH move lines, rise first: "▲ Rose to ₹1,286.40 (+4.2%) · right 58 of 100 times"
    and "▼ Fell to ₹1,188.85 (−3.7%) · right 57 of 100 times", with the levels from the same shared function as the stock page, then the
    day's rank and the beat-most / beat-Nifty counts. No single-year range. Every number is a stored fact of the `probability` tool."""
    tr = Trace()
    rows: List[Dict[str, Any]] = []
    used: List[Dict[str, Any]] = []
    conf: Optional[Dict[str, Any]] = None
    for p in periods:
        H = PERIOD_NAME[p]
        g = lambda fld: ctx.ix.get("probability", f"{fld}_{p}", symbol)   # noqa: E731
        rank, total = g("rank"), g("rank_total")
        sides = {k: sd for k in ("up", "dn") for sd in [_card_side(ctx, symbol, p, k)] if sd}
        if rank is None and not sides:
            continue
        k_row = len(rows)
        parts: List[str] = []
        ranked = rank is not None and total is not None and is_num(rank.get("value")) and is_num(total.get("value"))
        # The grid's tile. `up` / `dn` carry the two lines (rule 72); the old one-side fields (dir, move_text, came_true) stay null, so no
        # client shows a single side.
        tile: Dict[str, Any] = {"period": p, "dir": None, "move_text": None, "came_true": None, "up": None, "dn": None,
                                "rank": None, "total": None, "vs_most": None, "vs_nifty": None}
        if sides:
            label = f"{H} \u00b7 {PROB_PERIOD[p]}"
            value_text = " \u00b7 ".join(f"{UP if k == 'up' else DOWN} {sd['move']['display']}" for k, sd in sides.items())
            for k, sd in sides.items():
                cell = {"level_text": fmt_price(sd["level"]["value"]) if sd["level"] else None, "move_text": sd["move"]["display"],
                        "came_true": int(round(float(sd["came"]["value"]))) if sd["came"] else None, "line": _side_line(k, sd)}
                tile[k] = cell
                tr.add(["rows", k_row, "tile", k, "move_text"], sd["move"], "display")
                used.append(sd["move"])
                if sd["level"]:
                    tr.add(["rows", k_row, "tile", k, "level_text"], sd["level"], "price_text")
                    used.append(sd["level"])
                if sd["came"]:
                    tr.add(["rows", k_row, "tile", k, "came_true"], sd["came"], "num", 0)
                parts.append(cell["line"])
            conf = conf or g("move_cases")
            if ranked:
                parts.append(f"Rank {_n(rank['value'])} of {_n(total['value'])}")
        else:
            label = f"{H} \u00b7 {PROB_PERIOD[p]}: rank today"
            value_text = f"{_n(rank['value'])} of {_n(total['value'])}" if ranked else "Not available"
        if ranked:
            used += [rank, total]
            tile.update({"rank": int(round(float(rank["value"]))), "total": int(round(float(total["value"])))})
            tr.add(["rows", k_row, "tile", "rank"], rank, "num", 0)
            tr.add(["rows", k_row, "tile", "total"], total, "num", 0)
        for key, better, worse in (("most", "Better than most stocks", "Worse than most stocks"),
                                   ("nifty", "Beat the Nifty 50", "Worse than the Nifty 50")):
            sc = _side_cell(ctx, symbol, key, p)
            if not sc:
                tile[f"vs_{key}"] = None
                continue
            side, f, a = sc
            tile[f"vs_{key}"] = {"side": side, "n": int(round(float(f["value"]))), "avg": int(round(float(a["value"]))) if a else None}
            tr.add(["rows", k_row, "tile", f"vs_{key}", "n"], f, "num", 0)
            if a:
                tr.add(["rows", k_row, "tile", f"vs_{key}", "avg"], a, "num", 0)
            used.append(f)
            parts.append(f"{better if side == 'better' else worse} {_n(f['value'])} in 100")
        # separate short sentences (plain-language gate: at most 18 words a sentence)
        rows.append({"label": label, "value_text": value_text, "as_of": None, "meaning": ". ".join(parts) or None, "tile": tile})
    base, bdate = ctx.ix.get("probability", "base_close", symbol), ctx.ix.get("probability", "base_date", symbol)
    base = base if base is not None and base["status"] != "missing" and is_num(base.get("value")) else None
    has_moves = any(r["tile"]["up"] or r["tile"]["dn"] for r in rows)
    data = {"rows": rows, "layout": "grid", "base_close": None, "base_text": None, "base_date": None}
    # Rule 72d: one "both can happen" line under the two lines; "From ₹X (close on D)." first when the base price is known.
    cap: List[str] = []
    if has_moves and base:
        data.update({"base_close": round(float(base["value"]), 2), "base_text": fmt_price(base["value"]),
                     "base_date": str(bdate["value"])[:10] if bdate is not None and bdate.get("value") else None})
        tr.add(["base_text"], base, "price_text")
        used.append(base)
        cap.append(f"From {fmt_price(base['value'])}" + (f" (close on {fmt_date(data['base_date'])})." if data["base_date"] else "."))
    if has_moves:
        n = _n(conf["value"]) if conf is not None and is_num(conf.get("value")) else "60"
        cap.append(f"In {n} of 100 similar past cases the price reached at least this level at some point. Both can happen.")
    caption = " ".join(cap) or "From similar past cases. Not a forecast."
    name = ctx.name(symbol)
    lines = [f"{r['label']}: {r['value_text']}." + (f" {r['meaning']}." if r["meaning"] else "") for r in rows]
    text = f"Scores card for {name}:\n" + "\n".join(lines)
    a11y = f"Scores card for {name}. " + " ".join(lines)
    return _envelope("fact_list", "Scores card", caption, used, data, text, a11y), tr


# ====================================================================================== fixed-text wording scan
def block_strings(block: Dict[str, Any]) -> List[str]:
    """Every authored string of a block (title, caption, text, a11y and every label inside data), for the banned-wording scan. Quoted news
    headlines are external data (spec 15.2, item 5): the headline strings, and the `text` and `a11y` of a news block that carry them, are excluded."""
    out = [block.get("title", ""), block.get("caption", "")]
    news = block.get("type") == "news_list"
    if not news:
        out += [block.get("text", ""), block.get("a11y", "")]

    def walk(v: Any, key: str = "") -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif isinstance(v, str) and key != "headline":
            out.append(v)
    walk(block.get("data"))
    return [x for x in out if x]


def wording_hits(block: Dict[str, Any], protected: Sequence[str] = ()) -> List[str]:
    """Banned-wording hits in a block's authored strings (company names may contain a banned stem and are protected)."""
    hits: List[str] = []
    for s in block_strings(block):
        t = s
        for p in sorted(protected, key=len, reverse=True):
            if p:
                t = t.replace(p, " ")
        hits += [h.word for h in find_banned_wording(t, list(protected), "")]
    return hits


def digits_free(text: str) -> bool:
    return not any(ch.isdigit() for ch in text)
