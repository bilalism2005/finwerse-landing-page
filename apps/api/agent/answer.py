"""The answer anatomy of Ask AI answers built from data (spec/agent.md 15.1, ask-ai-chatbot.md rules 10j to 10p, owner decision D15).

Five parts, in this order. The model writes ONLY part 1; everything else is built here, in code:
  1. summary          the writer (digit-free, at most 45 words) or the code-built verdict below when the writer is unavailable
  2. not-advice line  one fixed line, for decision-type workflows; it is the FINAL paragraph of the summary token part (client contract)
  3. blocks           numbers as structured blocks (agent/blocks.py), ordered by importance (agent/importance.py)
  4. what these mean  from the reviewed cards' digit-free fields, then the limits line as the LAST paragraph of the meaning token part
  5. chips            up to four stored intents the user can tap (the server maps a chip id to its stored intent, never client text)

Nothing in this module calls a model or the network. Every fixed sentence is authored here, contains no digit and none of the words the
platform forbids as a recommendation (verify_chat_blocks.py scans all of them).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import blocks as B
from . import importance
from .blocks import PERIOD_NAME, PERIODS, BlockContext
from .schema import INTENTS

INTENT_SET = frozenset(INTENTS)

SUMMARY_MAX_WORDS = 45
SUMMARY_MAX_WORDS_DEEP = 60
MEANING_ITEMS = 4
MEANING_ITEMS_DEEP = 10
CHAT_MAX_CHIPS = 4
PROSE_SOFT_WORDS = 200
PROSE_SOFT_WORDS_DEEP = 320

ADVICE_LINE = "This is analysis of Finwerse scores, not trade advice."
CHIPS_PREFIX = "You can also ask: "
MEANING_HEADING = "What these mean:"

LIMIT_SENTENCES = {
    "stale": "Some data is old. The date is on each block.",
    "under_review": "This stock is being checked, so its scores are held back.",
    "price_live_failed": "A live price did not come in time, so this is the last stored price. It will be updated soon.",
    "ranked_footer": "This list is ordered by today's overall scores.",
    "twitter": "Finwerse cannot show social media talk yet.",
    "products": "Chart patterns are not ready yet.",
    "block_dropped": "Some details could not be shown.",
    "step_limit_reached": "I stopped looking for more data. This picture may be missing some parts.",
    "tool_error": "Some data could not be read just now. This picture may be missing some parts.",
    "not_scored_yet": "No score is saved for this stock yet.",
    "trade_price_outside_range": "Your saved price is not in the range of prices on record for that time. Saved prices may differ from market prices.",
    "turn_deadline_reached": "The answer was cut short to stay quick. This picture may be missing some parts.",
    "fast_answer_degrade": "The answer was cut short to stay quick. This picture may be missing some parts.",
}
BUSY_LINE = "The helper is busy, so this is a short summary."

# Blocks in display order for the default and the deeper answer (E2 of ask-ai-chatbot.md). `advice` = the fixed not-advice line.
WORKFLOWS: Dict[str, Dict[str, Any]] = {
    # Owner 2026-12-24: the scores card ("how this stock did in times like now") comes first, then the overall score.
    "stock_overview":   {"advice": False, "blocks": ("probability_card", "score_strip", "driver_list", "price_card"),
                         "deep": ("probability_card", "score_strip", "driver_list_all", "price_card", "fact_list", "news_list")},
    "stock_decision":   {"advice": True, "blocks": ("probability_card", "score_strip"),
                         "deep": ("probability_card", "score_strip", "driver_list_all", "price_card", "fact_list", "news_list")},
    "my_stock":         {"advice": True, "blocks": ("holdings_list", "probability_card", "score_strip", "driver_list"),
                         "deep": ("holdings_list", "probability_card", "score_strip", "driver_list_all", "price_card", "fact_list", "news_list")},
    "price_check":      {"advice": False, "blocks": ("price_card",), "deep": ("price_card", "score_strip", "news_list")},
    "stock_news":       {"advice": False, "blocks": ("news_list",), "deep": ("news_list", "score_strip")},
    "market_view":      {"advice": False, "blocks": ("price_card",), "deep": ("price_card",)},
    "ranked_picks":     {"advice": True, "blocks": ("ranked_list",), "deep": ("ranked_list", "score_strip", "driver_list")},
    "compare_stocks":   {"advice": True, "blocks": ("compare_grid", "score_strip"), "deep": ("compare_grid_all", "score_strip")},
    "portfolio_review": {"advice": True, "blocks": ("portfolio_strip", "holdings_list"), "deep": ("portfolio_strip", "holdings_list")},
    "trade_review":     {"advice": False, "blocks": ("trade_card",), "deep": ("trade_card",)},
    # "Deeper analysis" on a highest-scores list (owner 2026-12-23): two stocks of the list in full, then "Next 2".
    "ranked_detail":    {"advice": False, "blocks": ("ranked_detail",), "deep": ("ranked_detail",)},
    "pattern_check":    {"advice": False, "blocks": (), "deep": ()},
}
DEEPABLE = {"stock_overview", "stock_decision", "my_stock", "price_check", "stock_news", "compare_stocks", "portfolio_review"}
DETAIL_PAGE = 2              # stocks per "in detail" page of a highest-scores list


def pick_workflow(intents: Sequence[str], asks_to_act: bool = False, uses_my_stock: bool = False) -> Optional[str]:
    """The workflow of a data answer, from the intents settled by the router and the structural rules. None = not a data answer
    (fixed messages, education and actions keep their existing path)."""
    s = set(intents)
    if not s:
        return None
    both = s & {"stock_overview", "decision_question"}
    if "ranked_list" in s:
        return "ranked_picks"
    if "compare" in s:
        return "compare_stocks"
    if "portfolio_review" in s:
        return "portfolio_review"
    if "trade_review" in s:
        return "trade_review"
    if "market" in s and not both:
        return "market_view"
    if "news" in s and not both:
        return "stock_news"
    if "pattern" in s and not both:
        return "pattern_check"
    if "price" in s and not both:
        return "price_check"
    if both:
        if uses_my_stock:
            return "my_stock"
        return "stock_decision" if ("decision_question" in s or asks_to_act) else "stock_overview"
    return None


# --------------------------------------------------------------------------------------------- the code-built verdict (spec 15.2)
_WORD = {"Red": "weak", "Amber": "okayish", "Green": "strong"}
_NUM_WORDS = ["none", "one", "two", "three", "four", "five", "six", "seven", "eight"]


def _reads(periods: Sequence[str]) -> str:
    names = [PERIOD_NAME[p] for p in periods]
    if len(names) == 1:
        return f"{names[0]} reads"
    return f"{' and '.join(names)} read"


def verdict_sentence(name: str, cells: Dict[str, Dict[str, Any]], periods: Sequence[str]) -> Optional[str]:
    """The one-line answer (owner 2026-12-23: readable in 3-5 seconds): the band of each period asked about, in words only (no digit).
    "Belrise: Okayish for all three periods." / "Belrise: Strong for Short; Okayish for Medium and Long." None when no period has a usable
    score and none is under review."""
    asked = [p for p in PERIODS if p in periods] or list(PERIODS)
    usable = [(p, cells[p]["band"]) for p in asked if p in cells and cells[p].get("score") is not None]
    if not usable:
        if any(cells.get(p, {}).get("status") == "under_review" for p in asked):
            return f"{name} is under review, so its scores are held back."
        return None
    bands: List[str] = []
    for _, b in usable:
        if b not in bands:
            bands.append(b)
    if len(usable) == 1:
        p, b = usable[0]
        return f"{name}: {_WORD[b].capitalize()} for the {PERIOD_NAME[p]} period."
    if len(bands) == 1:
        return f"{name}: {_WORD[bands[0]].capitalize()} for {'all three periods' if len(usable) == 3 else 'both periods'}."
    groups = [f"{_WORD[b].capitalize()} for {' and '.join(PERIOD_NAME[p] for p, bb in usable if bb == b)}" for b in bands]
    return f"{name}: " + "; ".join(groups) + "."


def _cells_for(ctx: BlockContext, symbol: str, kind: str = "overall") -> Dict[str, Dict[str, Any]]:
    return {p: B._score_cell(B._score_fact(ctx, kind, p, symbol)) for p in PERIODS}


FORECAST_SENTENCE = "Ask AI can't forecast prices. The scores card shows what happened in similar past cases."
DECISION_SENTENCE = "Ask AI can't advise what to do with a stock."
RANKED_FIRST_SENTENCE = "Ask AI cannot pick a single best stock. These are the highest Finwerse scores for {period}."
RANKED_NONE = " No stock could be listed right now. None passed the checks for stocks that trade a lot and have a current score."
_PERIOD_PHRASE = {"short": "the Short holding period", "medium": "the Medium holding period", "long": "the Long holding period"}
NO_PRICE = "I could not find a price on record for {name}. Please try again after the next update."
PRICE_UNDER_REVIEW = "{name} is being checked, so only a live price can be shown. The live price could not be fetched."
MARKET_UNAVAILABLE = "The live Nifty 50 price could not be fetched right now. So there is no market view."
PATTERN_NOT_AVAILABLE = "Chart patterns are not available yet."


def code_summary(workflow: str, ctx: BlockContext, stocks: Sequence[Dict[str, Any]], blocks: Sequence[Dict[str, Any]], gaps: Sequence[Dict[str, Any]],
                 periods_asked: Sequence[str], ranked_periods: Sequence[str]) -> str:
    """The summary built from facts only, in words, no digit: used when the writer is unavailable or rejected, and always for the
    workflows that need no model (price, market, ranked list, news, trade review, pattern)."""
    names = {s["symbol"]: s.get("name") or s["symbol"] for s in stocks}
    if workflow in ("stock_overview", "stock_decision", "my_stock"):
        out = []
        for s in (stocks[:3] if workflow == "my_stock" else stocks[:1]):
            out.append(verdict_sentence(names[s["symbol"]], _cells_for(ctx, s["symbol"]), periods_asked) or f"No score is stored for {names[s['symbol']]} yet.")
        return " ".join(out) or "No score could be read for this stock yet."
    if workflow == "compare_stocks":
        period = ([p for p in PERIODS if p in periods_asked] or ["medium"])[0]
        parts = []
        for s in stocks[:B.COMPARE_MAX_STOCKS]:
            c = _cells_for(ctx, s["symbol"])[period]
            parts.append(f"{names[s['symbol']]} reads {_WORD[c['band']]}." if c.get("score") is not None else f"{names[s['symbol']]} has no score yet.")
        return (" ".join(parts) + f" This is for the {PERIOD_NAME[period]} period.") if parts else "No stocks could be compared."
    if workflow == "ranked_detail":
        period = PERIOD_NAME[([p for p in PERIODS if p in periods_asked] or ["medium"])[0]]
        nm = " and ".join(names[s["symbol"]] for s in stocks[:DETAIL_PAGE])
        return f"{nm} in detail, from the highest {period} scores." if nm else "No stock could be shown in detail."
    if workflow == "ranked_picks":
        phrase = _PERIOD_PHRASE[ranked_periods[0]] if len(ranked_periods) == 1 else "each holding period"
        first = RANKED_FIRST_SENTENCE.format(period=phrase)
        listed = any(f["tool"] == "ranked" and f.get("value") is not None for f in ctx.facts)
        return first if listed else first + RANKED_NONE
    if workflow == "price_check":
        out = []
        for s in stocks:
            nm = names[s["symbol"]]
            f = ctx.ix.get("price", "close", s["symbol"])
            if f is None or f.get("value") is None or f["status"] in ("missing", "under_review"):
                out.append(PRICE_UNDER_REVIEW.format(name=nm) if any(g["code"] == "under_review_live_only" and g.get("symbol") == s["symbol"] for g in gaps) else NO_PRICE.format(name=nm))
                continue
            chg = ctx.ix.get("price", "change_pct", s["symbol"])
            verb = "last traded" if str(f.get("source", "")).startswith("live") else "last closed"
            if chg is not None and B.is_num(chg.get("value")) and chg["status"] not in ("missing", "under_review"):
                v = float(chg["value"])
                out.append(f"{nm} {verb} {'unchanged' if round(v, 1) == 0 else ('up' if v > 0 else 'down')} on the day.")
            else:
                out.append(f"{nm} {verb} at the price shown below.")
        return " ".join(out)
    if workflow == "market_view":
        f = ctx.ix.get("market", "level")
        if f is None or f.get("value") is None:
            return MARKET_UNAVAILABLE
        chg = ctx.ix.get("market", "change_pct")
        if chg is not None and B.is_num(chg.get("value")):
            v = float(chg["value"])
            return "The Nifty 50 is unchanged on the day." if round(v, 1) == 0 else f"The Nifty 50 is {'up' if v > 0 else 'down'} on the day."
        return "The Nifty 50 level is shown below."
    if workflow == "stock_news":
        out = []
        for s in stocks:
            sym = s["symbol"]
            if not any(f["tool"] == "news" and f.get("symbol") == sym and f["field"].startswith("headline_") for f in ctx.facts):
                out.append(f"No news is stored for {names[sym]}.")
                continue
            tones = [str(f["value"]) for f in ctx.facts if f["tool"] == "news" and f.get("symbol") == sym and f["field"].startswith("tone_") and f.get("value") is not None]
            pos, neg = tones.count("Positive"), tones.count("Negative")
            lean = "mostly positive" if pos > neg and pos >= len(tones) / 2 else "mostly negative" if neg > pos and neg >= len(tones) / 2 else "neutral or mixed"
            out.append(f"The latest headlines for {names[sym]} read {lean} in tone.")
        return " ".join(out) or "No news could be read."
    if workflow == "trade_review":
        cards = [b for b in blocks if b["type"] == "trade_card"]
        who = ", ".join(names.get(s["symbol"], s["symbol"]) for s in stocks) or "your stock"
        if not cards:
            return "No closed trade could be read right now."
        if len(cards) == 1:
            d = cards[0]["data"]
            end = {"gain": "ended in a gain", "loss": "ended in a loss", "flat": "ended with no gain or loss"}.get(d.get("direction"), "has no result to show")
            held = f" It was held for the {d['bucket']} period." if d.get("bucket") else ""
            return f"Closed trade review for {who}. It {end} on your own prices.{held}"
        gains = sum(1 for b in cards if b["data"].get("direction") == "gain")
        losses = sum(1 for b in cards if b["data"].get("direction") == "loss")
        w = lambda n: _NUM_WORDS[min(n, len(_NUM_WORDS) - 1)]       # noqa: E731
        listed = [names.get(x["symbol"], x["symbol"]) for x in stocks]
        first = ", ".join(listed[:2]) + (" and more" if len(listed) > 2 else "")        # the first line names the stocks (rule M4), kept short
        return (f"Closed trade review for {first}. These are your {w(len(cards))} most recent closed trades. {w(gains).capitalize()} ended in a gain. "
                f"{w(losses).capitalize()} ended in a loss.")
    if workflow == "portfolio_review":
        cells = {p: B._score_cell(ctx.ix.get("portfolio_health", "overall_score", None, PERIOD_NAME[p])) for p in PERIODS}
        return verdict_sentence("Your portfolio", cells, periods_asked) or "Your portfolio score could not be read right now."
    if workflow == "pattern_check":
        return PATTERN_NOT_AVAILABLE
    return "Here is what the data shows."


# --------------------------------------------------------------------------------------------- the writer's words-only view (spec 15.1)
def _cell_word(c: Dict[str, Any]) -> str:
    return str(c["band_label"]).lower() if c.get("score") is None else _WORD[c["band"]]


def words_view(workflow: str, ctx: BlockContext, stocks: Sequence[Dict[str, Any]], periods_asked: Sequence[str]) -> str:
    """What the summary writer is shown instead of the facts: band words and the importance order of the parts, never a number or a date,
    so it cannot copy a wrong figure."""
    lines: List[str] = []
    asked = [p for p in PERIODS if p in periods_asked] or list(PERIODS)
    if workflow == "portfolio_review":
        for p in asked:
            c = B._score_cell(ctx.ix.get("portfolio_health", "overall_score", None, PERIOD_NAME[p]))
            lines.append(f"- Your portfolio, {PERIOD_NAME[p]} period: overall reads {_cell_word(c)}.")
        for f in [f for f in ctx.facts if f["tool"] == "portfolio" and f["field"] == "overall_score"]:
            lines.append(f"- Holding {ctx.name(f['symbol'])}: reads {_cell_word(B._score_cell(f))}.")
        return "\n".join(lines)
    for s in stocks[:B.COMPARE_MAX_STOCKS]:
        nm = ctx.name(s["symbol"])
        for p in asked:
            sent_ok = B._sentiment_available(ctx, s["symbol"], p)
            pw = importance.pillar_weights(p, sent_ok)
            rows = []
            for pillar in importance.PILLARS:
                c = B._score_cell(B._score_fact(ctx, pillar, p, s["symbol"]))
                rows.append({"key": pillar, "weight_in_overall": pw[pillar] * 100.0 if (pillar != "sentiment" or sent_ok) else None, "score": c["score"],
                             "fixed": importance.pillar_fixed_rank(pillar), "word": _cell_word(c)})
            parts = [f"{r['key']} {r['word']}" for r in importance.order_rows(rows)]
            oc = B._score_cell(B._score_fact(ctx, "overall", p, s["symbol"]))
            lines.append(f"- {nm}, {PERIOD_NAME[p]} period: overall reads {_cell_word(oc)}; parts in order of how much they count: " + ", ".join(parts) + ".")
    return "\n".join(lines)


# --------------------------------------------------------------------------------------------- building the blocks of a workflow
@dataclass
class BuiltBlocks:
    blocks: List[Dict[str, Any]] = field(default_factory=list)
    traces: Dict[str, List[Dict[str, Any]]] = field(default_factory=dict)
    missing_cards: List[Dict[str, Any]] = field(default_factory=list)


def _all_missing(ctx: BlockContext, symbol: str, period: str) -> bool:
    cells = [B._score_cell(B._score_fact(ctx, k, period, symbol)) for k in ("technical", "safety", "sentiment")]
    return all(c["status"] == "missing" and c["band_label"] == B.NO_SCORE_LABEL for c in cells)


# Owner 2026-12-23 ("it should be smart enough that it's there where needed"): a stock answer shows the blocks for what the question asks
# (`wants`, read by the router model with a word fallback); a general question gets the workflow's default set.
WANT_BLOCKS = {"scores": "score_strip", "card": "probability_card", "parts": "driver_list", "price": "price_card", "news": "news_list",
               "fundamentals": "fact_list"}
WANT_ORDER = ("card", "scores", "parts", "fundamentals", "news", "price")   # owner 2026-12-24: the scores card first
FORECAST_BLOCKS = ("probability_card", "score_strip")      # "will it fall?", "fall scores": the scores card first, then the overall score


def stock_plan(workflow: str, depth: str, wants: Sequence[str] = (), forecast: bool = False) -> Tuple[str, ...]:
    """The blocks of a stock answer: the deeper answer shows everything; a question that asks for something specific shows only that
    (with the holdings list first for "my stock"); a rise / fall question shows the scores card first; otherwise the default set."""
    base = WORKFLOWS[workflow]["deep" if depth == "deep" else "blocks"]
    if depth == "deep" or workflow not in ("stock_overview", "stock_decision", "my_stock"):
        return tuple(base)
    lead = ("holdings_list",) if workflow == "my_stock" else ()
    picked = tuple(WANT_BLOCKS[w] for w in WANT_ORDER if w in wants)
    if picked == ("probability_card",):
        return lead + FORECAST_BLOCKS      # "will it fall?": the scores card, then the overall score (owner's table 2026-12-23)
    if picked:
        return lead + picked
    if forecast:
        return lead + FORECAST_BLOCKS
    return tuple(base)


def build_blocks(workflow: str, ctx: BlockContext, depth: str, ranked_periods: Sequence[str], wants: Sequence[str] = (),
                 forecast: bool = False) -> BuiltBlocks:
    """The ordered blocks of `workflow` at `depth`, built from facts only. A block with no data at all is left out (the limits line says
    what is missing) rather than shown as an empty frame."""
    plan = stock_plan(workflow, depth, wants, forecast)
    out = BuiltBlocks()
    first = ctx.stocks[0]["symbol"] if ctx.stocks else None
    stated = ctx.stated
    driver_period = stated[0] if stated else "medium"

    def add(pair: Tuple[Dict[str, Any], B.Trace]) -> None:
        blk, tr = pair
        blk["id"] = f"b{len(out.blocks) + 1}_{blk['type']}"
        out.blocks.append(blk)
        B.seal(blk, tr)
        out.traces[blk["id"]] = tr.entries

    for kind in plan:
        if kind == "score_strip":
            if workflow == "compare_stocks":
                if len(ctx.stocks) == 2:
                    for s in ctx.stocks:
                        add(B.score_strip(ctx, s["symbol"], lambda p, sym=s["symbol"]: B._score_fact(ctx, "overall", p, sym)))
            elif first:
                add(B.score_strip(ctx, first, lambda p: B._score_fact(ctx, "overall", p, first)))
        elif kind in ("driver_list", "driver_list_all") and first:
            for p in (list(PERIODS) if kind == "driver_list_all" else [driver_period]):
                if not _all_missing(ctx, first, p):
                    add(B.driver_list(ctx, first, p, labelled_default=(not stated and kind == "driver_list")))
        elif kind == "price_card":
            if workflow == "market_view":
                add(B.price_card(ctx, None, market=True))
            else:
                for s in ctx.stocks[:B.COMPARE_MAX_STOCKS if workflow == "price_check" else 1]:
                    add(B.price_card(ctx, s["symbol"]))
        elif kind == "ranked_list":
            add(B.ranked_list(ctx, ranked_periods, B.RANKED_ROWS_DEEP if depth == "deep" else B.RANKED_ROWS))
        elif kind in ("compare_grid", "compare_grid_all"):
            syms = [s["symbol"] for s in ctx.stocks]
            for p in (list(PERIODS) if kind == "compare_grid_all" else [driver_period]):
                add(B.compare_grid(ctx, syms, p, not stated and kind == "compare_grid"))
        elif kind == "holdings_list":
            if any(f["tool"] == "portfolio" and f["field"] == "overall_score" for f in ctx.facts):
                add(B.holdings_list(ctx))
        elif kind == "portfolio_strip":
            if ctx.ix.get("portfolio_health", "overall_score") is not None:
                add(B.score_strip(ctx, None, lambda p: ctx.ix.get("portfolio_health", "overall_score", None, PERIOD_NAME[p]), subject_name="Your portfolio"))
        elif kind == "trade_card":
            for pair in B.trade_cards(ctx):
                add(pair)
        elif kind == "news_list" and first:
            if any(f["tool"] == "news" and f["field"].startswith("headline_") and f.get("symbol") == first for f in ctx.facts):
                add(B.news_list(ctx, first))
        elif kind == "probability_card" and first:
            pc = B.probability_card(ctx, first, stated or PERIODS)
            if pc[0]["data"]["rows"]:
                add(pc)
        elif kind == "ranked_detail":
            # Each listed stock in full: its scores card (all three periods), the parts of the list's period, company numbers, price.
            # Titles carry the company name (two stocks share the answer).
            for s in ctx.stocks[:DETAIL_PAGE]:
                sym, nm = s["symbol"], ctx.name(s["symbol"])
                pieces = [B.probability_card(ctx, sym, PERIODS)]
                if not _all_missing(ctx, sym, driver_period):
                    pieces.append(B.driver_list(ctx, sym, driver_period))
                pieces += [B.fact_list_fundamentals(ctx, sym), B.price_card(ctx, sym)]
                for blk, tr in pieces:
                    if blk["type"] == "fact_list" and not blk["data"]["rows"]:
                        continue
                    if not blk["title"].startswith(nm):
                        blk["title"] = f"{nm} \u00b7 {blk['title']}"
                    add((blk, tr))
        elif kind == "fact_list" and first:
            fl = B.fact_list_fundamentals(ctx, first)
            if fl[0]["data"]["rows"]:
                add(fl)
    out.missing_cards = ctx.missing_cards
    return out


def limit_blocks(blocks: List[Dict[str, Any]], depth: str, workflow: str) -> List[Dict[str, Any]]:
    cap = B.BLOCKS_MAX_DEEP if depth == "deep" else B.BLOCKS_MAX
    if workflow == "trade_review":
        cap = max(cap, 5)
    if workflow == "ranked_detail":
        cap = B.BLOCKS_MAX_DEEP
    return blocks[:cap]


# --------------------------------------------------------------------------------------------- the "what these mean" section
def meaning_items(blocks: Sequence[Dict[str, Any]], ctx: BlockContext, depth: str) -> List[Dict[str, str]]:
    """For the top rows shown: the row's name, its influence word, the card's plain reading for the row's band and its short meaning.
    Only reviewed-card text is used; a row with no card text is not listed (its block caption still explains it)."""
    cap = MEANING_ITEMS_DEEP if depth == "deep" else MEANING_ITEMS
    items: List[Dict[str, str]] = []
    seen: set = set()

    def add(label: str, influence: Optional[str], card_id: str, band: Optional[str]) -> None:
        if len(items) >= cap or (label, band) in seen:
            return
        plain, short = ctx.meanings.plain(card_id, band), ctx.meanings.short(card_id)
        if not plain and not short:
            return
        seen.add((label, band))
        items.append({"label": label, "influence": influence or "", "plain": plain or "", "short": short or ""})

    for blk in blocks:
        d = blk["data"]
        if blk["type"] == "driver_list":
            for r in d["rows"]:
                band = (r["band"] or "").lower() or ("not_available" if r["key"] == "sentiment" and r["band_label"] == B.NOT_AVAILABLE_LABEL else None)
                add(r["label"], r["influence"], B.PILLAR_CARD[r["key"]], band)
        elif blk["type"] == "score_strip":
            hp = d.get("highlight_period")
            band = next((p["band"] for p in d["periods"] if p["period"] == hp), None) if hp else None
            add(B.PILLAR_LABEL.get(d["score_type"], "Overall score"), None, B.PILLAR_CARD.get(d["score_type"], "score.overall"), band.lower() if band else None)
        elif blk["type"] in ("ranked_list", "holdings_list"):
            add("Overall score", None, "score.overall", None)
        elif blk["type"] == "compare_grid":
            for r in d["rows"]:
                add(r["label"], None, B.PILLAR_CARD.get(r["key"], "score.overall"), None)
        elif blk["type"] == "trade_card":
            add("Technical score", None, "score.technical", None)
    return items


def meaning_text(items: Sequence[Dict[str, str]]) -> str:
    lines = []
    for it in items:
        head = f"**{it['label']}**" + (f" ({it['influence'].lower()} influence)" if it["influence"] else "")
        lines.append(f"- {head}: " + " ".join(x for x in (it["plain"], it["short"]) if x))
    return "\n".join(lines)


def limits_text(gaps: Sequence[Dict[str, Any]], blocks: Sequence[Dict[str, Any]], dropped: Sequence[str], busy: bool,
                unavailable: Callable[[str], str], gap_sentences: Dict[str, str]) -> str:
    """The limits line: what is missing, old or under review, from fixed sentences keyed by gap code and block status (no date, no number)."""
    out: List[str] = []
    # a workflow that is ABOUT a missing product says it plainly; elsewhere the optional products collapse into one sentence
    only_unavailable = len([g for g in gaps if g["code"].startswith("unavailable:") and not g["code"].split(":", 1)[1].startswith("twitter")]) == 1 and not blocks

    def add(s: str) -> None:
        if s and s not in out:
            out.append(s)
    if busy:
        add(BUSY_LINE)
    if any(b["status"] == "stale" for b in blocks):
        add(LIMIT_SENTENCES["stale"])
    if any(b["status"] == "under_review" for b in blocks):
        add(LIMIT_SENTENCES["under_review"])
    for g in gaps:
        code = g["code"]
        if code in gap_sentences:
            add(gap_sentences[code])
        elif code in LIMIT_SENTENCES and code != "stale":
            add(LIMIT_SENTENCES[code])
        elif code.startswith("unavailable:"):
            reason = code.split(":", 1)[1]
            # Owner 2026-12-23: only material limits. A product that does not exist yet (social media, chart patterns) is not mentioned
            # unless the question was about it (only_unavailable: the answer is ABOUT that missing product).
            if only_unavailable and not reason.startswith("twitter"):
                add(unavailable(reason))
        elif code.startswith("tool_error:"):
            add(LIMIT_SENTENCES["tool_error"])
        elif code.startswith("under_review"):
            add(LIMIT_SENTENCES["under_review"])
    if dropped:
        add(LIMIT_SENTENCES["block_dropped"])
    return " ".join(out)


# --------------------------------------------------------------------------------------------- chips (spec 15.5, E2)
def build_chips(workflow: str, ctx: BlockContext, blocks: Sequence[Dict[str, Any]], depth: str, intents: Sequence[str], ranked_periods: Sequence[str],
                explain_card: Optional[Tuple[str, str]] = None, can_alert: bool = True, ranked_ctx: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Up to CHAT_MAX_CHIPS chips `{id, label, kind, intent}`. The intent is stored with the message and never sent to a client; a tap sends
    only the id and the server runs the stored intent. No chip leads to a 'not available yet' answer."""
    first = ctx.stocks[0]["symbol"] if ctx.stocks else None
    base = {"workflow": workflow, "intents": list(intents), "symbols": [s["symbol"] for s in ctx.stocks], "periods": list(ctx.stated) or None,
            "uses_my_stock": workflow == "my_stock"}
    chips: List[Dict[str, Any]] = []

    def add(cid: str, label: str, kind: str, **intent: Any) -> None:
        if len(chips) < CHAT_MAX_CHIPS and not any(c["id"] == cid for c in chips):
            chips.append({"id": cid, "label": label, "kind": kind, "intent": {**base, "depth": "default", **intent}})

    if workflow == "pattern_check":
        return chips
    if workflow in DEEPABLE and depth != "deep":
        add("deeper", "Deeper analysis", "deeper", depth="deep")
    if workflow in ("stock_overview", "stock_decision", "my_stock", "compare_stocks") and explain_card:
        add("explain_term", f"What is {explain_card[1].lower()}?", "explain_term", workflow="education", intents=["education"], topic=explain_card[1], card_id=explain_card[0])
    if workflow in ("stock_overview", "stock_decision", "price_check") and first and can_alert:
        add("alert", "Set alert", "alert", action="create_alert", symbol=first)
    if workflow in ("stock_overview", "stock_decision") and first:
        add("compare", "Compare", "compare", workflow="compare_stocks", intents=["compare"], symbols=[first], periods=None)
    if workflow == "my_stock" and first:
        add("next_look", f"Look at {first}", "next", workflow="stock_overview", intents=["stock_overview"], symbols=[first], depth="deep")
    if workflow == "stock_news" and first:
        add("next_scores", f"Scores for {first}", "next", workflow="stock_overview", intents=["stock_overview"], symbols=[first], periods=None)
    if workflow == "market_view":
        add("next_top", "Top scored stocks", "next", workflow="ranked_picks", intents=["ranked_list"], symbols=[], periods=None)
    if workflow == "ranked_picks":
        rb = next((b for b in blocks if b["type"] == "ranked_list"), None)
        # Owner 2026-12-23: deeper = more detail per stock, not more stocks: the first two of the list's period in full, then "Next 2".
        dp = ([p for p in PERIODS if p in ranked_periods and len(ranked_periods) == 1] or ["medium"])[0]
        plist = next((pb["rows"] for pb in (rb["data"]["periods"] if rb else []) if pb["period"] == dp), [])
        order = [r["symbol"] for r in plist]
        if order:
            add("detail", f"Top two in detail ({PERIOD_NAME[dp]})", "deeper", workflow="ranked_detail", intents=["stock_overview"],
                symbols=order[:DETAIL_PAGE], periods=[dp], ranked_detail={"period": dp, "order": order, "page": 0})
        top = [r for pb in (rb["data"]["periods"] if rb else []) for r in pb["rows"]]
        if top:
            add("next_look", f"Look at {top[0]['symbol']}", "next", workflow="stock_overview", intents=["stock_overview"], symbols=[top[0]["symbol"]], depth="deep", periods=None)
        if len(ranked_periods) == 1:
            add("next_periods", "Show the other periods", "next", workflow="ranked_picks", intents=["ranked_list"], symbols=[], periods=[p for p in PERIODS if p not in ranked_periods])
        if len(top) >= 2:
            add("next_compare", "Compare the top two", "next", workflow="compare_stocks", intents=["compare"], symbols=[top[0]["symbol"], top[1]["symbol"]], periods=None)
    if workflow == "portfolio_review":
        w = _weakest_holding(blocks)
        if w:
            add("next_weakest", f"Look at {w}", "next", workflow="stock_overview", intents=["stock_overview"], symbols=[w], periods=None)
    if workflow == "ranked_detail" and ranked_ctx:
        order, page, dp = ranked_ctx.get("order") or [], int(ranked_ctx.get("page") or 0) + 1, ranked_ctx.get("period") or "medium"
        nxt = order[page * DETAIL_PAGE:(page + 1) * DETAIL_PAGE]
        if nxt:
            add("detail_next", "Next two", "next", workflow="ranked_detail", intents=["stock_overview"], symbols=nxt, periods=[dp],
                ranked_detail={"period": dp, "order": order, "page": page})
        shown = [s["symbol"] for s in ctx.stocks[:DETAIL_PAGE]]
        if len(shown) == 2:
            add("compare", "Compare these two", "compare", workflow="compare_stocks", intents=["compare"], symbols=shown, periods=None)
    if workflow == "trade_review":
        add("next_trade", "Analyse another trade", "next", workflow="trade_review", intents=["trade_review"], symbols=[], periods=None)
    return chips


def _weakest_holding(blocks: Sequence[Dict[str, Any]]) -> Optional[str]:
    blk = next((b for b in blocks if b["type"] == "holdings_list"), None)
    scored = [r for r in (blk["data"]["rows"] if blk else []) if r["score"] is not None]
    return min(scored, key=lambda r: (r["score"], r["symbol"]))["symbol"] if scored else None


def client_chips(chips: Sequence[Dict[str, Any]]) -> List[Dict[str, str]]:
    """What a client sees of a chip: id, label and kind. The stored intent never leaves the server."""
    return [{"id": c["id"], "label": c["label"], "kind": c["kind"]} for c in chips]


# The "Data as of" footer (owner 2026-12-22): the date of the answer's MAIN data (scores, prices, holdings, ranked
# lists), not the oldest card. A news card from August used to make a whole answer read "Data as of 24 Aug" though
# its scores were from that day. Other cards (news, company figures) keep their own date on the card.
MAIN_BLOCK_TYPES = ("score_strip", "driver_list", "ranked_list", "compare_grid", "holdings_list", "trade_card", "price_card")


def answer_as_of(blocks: List[Dict[str, Any]]) -> Optional[str]:
    main = sorted(b["as_of"] for b in blocks if b.get("as_of") and b.get("type") in MAIN_BLOCK_TYPES)
    if main:
        return main[0]
    rest = sorted(b["as_of"] for b in blocks if b.get("as_of"))
    return rest[-1] if rest else None


# --------------------------------------------------------------------------------------------- assembling
@dataclass
class Answer:
    summary: str
    advice: str
    blocks: List[Dict[str, Any]]
    meaning: str
    limits: str
    chips: List[Dict[str, Any]]
    workflow: str
    depth: str
    data_as_of: Optional[str] = None

    def summary_part(self) -> str:
        """First token part: the summary, then the fixed not-advice line as its FINAL paragraph (the client splits it off the end)."""
        return self.summary + (("\n\n" + self.advice) if self.advice else "")

    def meaning_part(self) -> str:
        """Second token part: the 'what these mean' list, then the limits line as the LAST paragraph (the client splits it off the end)."""
        return "\n\n".join(x for x in (self.meaning, self.limits) if x)

    def plain(self) -> str:
        """The complete plain version, stored as `chat_messages.content`: summary, advice, each block's `text`, the meaning list, the limits."""
        segs = [self.summary_part()] + [b["text"] for b in self.blocks]
        if self.meaning:
            segs.append(MEANING_HEADING + "\n" + self.meaning)
        if self.limits:
            segs.append(self.limits)
        return "\n\n".join(s for s in segs if s)

    def chips_line(self) -> str:
        return (CHIPS_PREFIX + "; ".join(c["label"] for c in self.chips) + ".") if self.chips else ""

    def legacy_text(self) -> str:
        """What a client without `blocks_v` receives in the token stream: the plain version, then the chips as one plain line."""
        return "\n\n".join(x for x in (self.plain(), self.chips_line()) if x)

    def prose(self) -> str:
        """The parts that are sentences (not blocks): checked for digits and banned wording."""
        return "\n".join(x for x in (self.summary, self.advice, self.meaning, self.limits) if x)

    def payload(self) -> Dict[str, Any]:
        """The stored message payload. Stored chip intents ride along in `chip_intents`, stripped before any client sees the payload."""
        return {"v": 3, "prose": {"summary": self.summary, "advice": self.advice, "meaning": self.meaning, "limits": self.limits},
                "blocks": self.blocks, "chips": client_chips(self.chips), "chip_intents": {c["id"]: c["intent"] for c in self.chips},
                "workflow": self.workflow, "depth": self.depth, "data_as_of": self.data_as_of}
