"""Hand-written answers: fixed messages, the price fast path, the education answer from card text,
and the safe template (spec/agent.md sections 3 and 5). No model writes any of these, so the
banned-wording check is satisfied by construction (and still run by `verify`).
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import prompts
from .facts import score_band

STATUS_WORDS = {"fresh": "current", "stale": "older than usual", "missing": "not available", "under_review": "under review"}

UNAVAILABLE_SENTENCES = {
    "probability_scores_not_built": "Finwerse's probability scores are not available yet.",
    "patterns_not_built": "Pattern detection is not available yet.",
    "sector_data_not_built": "Sector strength is not available yet.",
    "nifty_not_stored": "A market view is not available yet.",
    "base_rates_not_built": "Past-performance statistics are not available yet.",
    "ranked_lists_not_built": "Ranked lists are not available yet.",
    "twitter_not_configured": "Recent social-media chatter is not available yet.",
}

# Labelled gaps that are not a missing data product but something that could not be done this turn. The answer states them
# in these words (compose adds the sentence itself when the writer left it out; the safe template prints them too).
GAP_SENTENCES = {
    "news_not_refreshed": "Live news could not be refreshed right now, so this may not include the latest articles.",
    "nifty_history_not_stored": "Finwerse does not store Nifty 50 history yet, so a trend or pattern is not available.",
}
TRADE_NOT_FOUND = "I could not find that closed trade in your records. Please pick one of your closed trades and ask again."
TRADE_REVIEW_FAILED = "The trade review could not be completed right now. Please try again in a moment."
MARKET_UNAVAILABLE = "The live Nifty 50 quote could not be fetched right now, so a market view is not available at the moment."
RANKED_NONE = "No stock could be listed right now: none passed the checks for liquid, eligible stocks with a current score."
RANKED_HEADING = "Highest Finwerse scores, not recommendations."
RANKED_FOOTER = ("These are the highest stored overall scores among liquid, eligible stocks, as of the dates shown. "
                 "A high score describes how the data reads today; it does not forecast a result.")

NEWS_REASON_WORDS = {
    "chat_lane_exhausted": "the news provider's allowance is used up",
    "indianapi_blocked": "the news provider's allowance is used up",
    "indianapi_http_429": "the news provider's allowance is used up",
    "indianapi_http_402": "the news provider's allowance is used up",
    "indianapi_http_401": "the news provider refused the request",
    "indianapi_http_403": "the news provider refused the request",
    "user_daily_cap": "the daily limit for live news fetches was reached",
    "hourly_cap": "the limit for live news fetches this hour was reached",
    "daily_allowance": "the limit for live news fetches today was reached",
    "circuit_open": "the news provider is paused for a short while after repeated failures",
    "timeout": "the news provider did not answer in time",
}


def news_reason_words(code: Optional[str]) -> str:
    return NEWS_REASON_WORDS.get(code or "", "the news provider could not be reached")

OUT_OF_SCOPE = ("That is outside what Finwerse covers. Finwerse reads Indian equity cash-market stocks only, "
                "so futures and options, crypto, other countries' stocks and other assets are not covered.")
TAX_LEGAL = ("Tax and legal questions are best answered by a qualified professional such as a chartered accountant or a lawyer. "
             "Finwerse does not give tax or legal advice.")
UNDER_7_DAYS = "Finwerse reads holding periods of 7 days or more, so a trade this short is outside what it covers."
BEYOND_12_MONTHS = "Twelve months is the longest holding period Finwerse covers, so this is read as Long."
GUARANTEE = "No one can know what a stock will do next, so nothing here is a guarantee either way. Here is what the data shows."
NON_ENGLISH = "I answer in English for now."
ACTION_NOT_YET = ("Changing holdings or alerts from this chat is not available yet. "
                  "You can make the change on the Portfolio and Alerts screens of the app.")
NO_HOLDINGS = ("You have no holdings saved in Finwerse yet, so there is nothing to review. "
               "Once you add holdings on the Portfolio screen, I can look at them with you.")
NO_SOLD_TRADES = "You have no closed trades recorded yet, so there is nothing to review."
CLARIFY = ("What would you like to know? You can ask things like: \"Tell me about Reliance\", \"What is the price of TCS?\", "
           "\"News on Infosys\", \"What does RSI mean?\" or \"Why is my portfolio weak?\"")
NOT_FOUND_STOCK = "I could not find a stock by that name. Please check the name or the ticker."
STOCK_QUESTION = "Which stock do you mean?"
TRADE_QUESTION = "Which closed trade would you like me to look at?"
WHICH_HOLDING_QUESTION = "Which of your holdings do you mean?"
NOTHING_STANDS_OUT = "None of your holdings stands out from the others. Which one would you like me to look at?"
EDU_NO_CARD = "I do not have an explanation for that term yet, so I would rather not guess."


def fixed_out_of_scope(message: str) -> str:
    return TAX_LEGAL if re.search(r"\b(tax(?:es)?|itr|capital gains|legal|lawyer)\b", message, re.IGNORECASE) else OUT_OF_SCOPE


def unavailable_sentence(reason: Optional[str]) -> str:
    return UNAVAILABLE_SENTENCES.get(reason or "", "That information is not available yet.")


def _fact_by(facts: Sequence[Dict[str, Any]], field: str, symbol: Optional[str] = None, tool: Optional[str] = None) -> Optional[Dict[str, Any]]:
    for f in facts:
        if f["field"] == field and (symbol is None or f.get("symbol") == symbol) and (tool is None or f["tool"] == tool):
            return f
    return None


def price_answer(symbol: str, name: str, facts: Sequence[Dict[str, Any]], gaps: Sequence[Dict[str, Any]], fallbacks: Sequence[Dict[str, Any]]) -> str:
    """Fast path, no AI call: price, change and as-of date, every number a fact."""
    close = _fact_by(facts, "close", symbol, "price")
    if not close or close["value"] is None:
        if any(g["code"] == "under_review_live_only" and g.get("symbol") == symbol for g in gaps):
            return f"The price of {name} is unavailable right now: the stock is under review, so only a live quote can be shown and it could not be fetched."
        return f"I could not find a price on record for {name}. Please try again after the next update."
    prev = _fact_by(facts, "prev_close", symbol, "price")
    chg = _fact_by(facts, "change_pct", symbol, "price")
    parts = [f"{name} ({symbol}) last closed at {close['display']} as of {str(close['as_of'])[:10]}."]
    if chg and chg["value"] is not None and prev and prev["value"] is not None:
        v = float(chg["value"])
        move = "unchanged" if v == 0 else f"{'up' if v > 0 else 'down'} {abs(v):g}%"
        parts.append(f"That is {move} from the previous close of {prev['display']} on {str(prev['as_of'])[:10]}.")
    if close["source"].startswith("live"):
        parts.append("This is a live quote.")
    elif any(e.get("tool") == "price" and e.get("final") != "recovered" for e in fallbacks):
        parts.append("A live quote did not arrive in time, so this is the last stored price; it is being refreshed for next time.")
    if close["status"] == "stale":
        parts.append("The stored price is older than usual.")
    return " ".join(parts)


DRAFT_CARD_NOTE = "This explanation is based on Finwerse's draft explainer text, which has not been fully reviewed yet."


def market_answer(facts: Sequence[Dict[str, Any]], gaps: Sequence[Dict[str, Any]]) -> str:
    """The Nifty 50 view from the live quote. No history is stored, so no trend and no pattern; a failed quote says so."""
    level = _fact_by(facts, "level", None, "market")
    history = GAP_SENTENCES["nifty_history_not_stored"]
    if not level or level["value"] is None:
        return f"{MARKET_UNAVAILABLE} {history}"
    prev = _fact_by(facts, "prev_close", None, "market")
    chg = _fact_by(facts, "change_pct", None, "market")
    parts = [f"The Nifty 50 last traded at {level['display']} as of {str(level['as_of'])[:10]}."]
    if chg and chg["value"] is not None and prev and prev["value"] is not None:
        v = float(chg["value"])
        move = "unchanged" if v == 0 else f"{'up' if v > 0 else 'down'} {abs(v):g}%"
        parts.append(f"That is {move} from the previous close of {prev['display']}.")
    if level["status"] == "stale":
        parts.append("This quote is older than usual.")
    parts.append(history)
    parts.append("This describes the index level only. It is not a view on any single stock.")
    return " ".join(parts)


def score_band_word(value: Any) -> str:
    """Platform rule 2 band in words (Red under 40, Amber 41-65, Green above 65; the unrounded score, same as facts.score_band)."""
    return score_band(value) or "Amber"


RANKED_FIRST_SENTENCE = "Ask AI cannot pick a single best stock; these are the highest Finwerse scores for {period}."
RANKED_SHORT_FOOTER = ("Highest Finwerse scores, not recommendations: a high score describes how the data reads today; it does not forecast a result. "
                       "Finwerse's probability scores are not available yet, so today's overall scores are used.")
BAND_MEANING = {
    "Red": "a weak reading",
    "Amber": "a mixed reading",
    "Green": "a strong reading",
}
_PERIOD_WORDS = {"short": "the Short holding period", "medium": "the Medium holding period", "long": "the Long holding period"}


def ranked_answer(facts: Sequence[Dict[str, Any]], horizons: Sequence[str], display) -> str:
    """Highest stored scores per holding period (ask-ai-chatbot.md rules 15a and 19). Always starts with the one fixed
    sentence that Ask AI cannot pick a single best stock. `display(symbol)` gives the company name. Every number is
    a fact; no model writes this. No table."""
    periods = [h for h in (horizons or ("short", "medium", "long"))]
    period_text = _PERIOD_WORDS[periods[0]] if len(periods) == 1 and periods[0] in _PERIOD_WORDS else "each holding period"
    first = RANKED_FIRST_SENTENCE.format(period=period_text)
    shown = [f for f in facts if f["tool"] == "ranked" and f["value"] is not None]
    if not shown:
        return f"{first} {RANKED_NONE} {RANKED_HEADING}"
    blocks = [first]
    for h in periods:
        rows = [f for f in shown if (f.get("qualifier") or "").lower() == h]
        if not rows:
            continue
        when = str(rows[0].get("as_of") or "")[:10]
        lines = [f"**{h.capitalize()} holding period** (scores as of {when}):"]
        for i, f in enumerate(rows, 1):
            band = score_band_word(f["value"])
            lines.append(f"{i}. {display(f['symbol'])} ({f['symbol']}): {f['display']}, {band} band, {BAND_MEANING[band]}")
        blocks.append("\n".join(lines))
    blocks.append(RANKED_SHORT_FOOTER)
    return "\n\n".join(blocks)


def education_answer(card: Dict[str, Any]) -> str:
    blocks = [f"**{card['name']}**: {card['what_it_is']}"]
    bands = [b for b in card.get("bands_full", []) if b.get("reading")]
    if bands:
        blocks.append("How to read it:\n" + "\n".join(f"- {b['range_text']}: {b['reading']}" for b in bands))
    blocks.append(card["usually_implies"])
    blocks.append(f"What would change it: {card['would_change_it']}")
    blocks.append(f"A common mistake: {card['common_mistake']}")
    blocks.append("This explains a term in general. It is not a view on any stock.")
    if card.get("status") != "reviewed":
        blocks.append(DRAFT_CARD_NOTE)
    return "\n\n".join(blocks)


SAFE_MAX_FACTS = 8
_SAFE_PRIORITY = (("price", "close"), ("scores", "overall_score_"), ("scores", "technical_score_"), ("scores", "safety_score_"),
                  ("scores", "sentiment_score_"), ("indicators", "rsi_value"), ("indicators", "macd_crossover"), ("fundamentals", "pe_ratio"))
DECISION_NOTE = "Ask AI cannot advise whether to act on a stock. Here {is_are} the {periods} for {name} and what {it_means}."
SAFE_NO_ADVICE_FOOTER = "Scores run from -100 to +100. This describes the data on record; it is not a recommendation or a forecast."
GENERIC_GAP_NOTES = {"tool_error": "Some data could not be read right now, so this picture may be incomplete."}


def _meaning(f: Dict[str, Any], readings: Dict[str, str]) -> str:
    """Plain-language meaning of one fact: the explainer card's reading when one was attached, else the score band in words."""
    if f.get("status") == "under_review":
        return "This is under review, so it is held back and not explained as reliable."
    r = readings.get(f["id"])
    if r:
        return r
    if f["field"].startswith(("overall_score_", "technical_score_", "safety_score_", "sentiment_score_")) and isinstance(f["value"], (int, float)):
        band = score_band_word(f["value"])
        return f"{band} band, {BAND_MEANING[band]}."
    return ""


def _key_facts(facts: Sequence[Dict[str, Any]], periods: Sequence[str], decision: bool) -> List[Dict[str, Any]]:
    """At most SAFE_MAX_FACTS facts for the stated period(s), most useful first. A decision question gets the three overall scores."""
    usable = [f for f in facts if not f.get("external") and f.get("value") is not None and f.get("status") != "missing"]
    per = {p.lower() for p in periods}

    def in_period(f: Dict[str, Any]) -> bool:
        q = (f.get("qualifier") or "").lower()
        return not q or q not in ("short", "medium", "long") or q in per

    picked: List[Dict[str, Any]] = []
    if decision:
        order = ("overall_score_",)
    else:
        order = tuple(p[1] for p in _SAFE_PRIORITY)
    for prefix in order:
        for f in usable:
            if f["field"].startswith(prefix) and f not in picked and in_period(f):
                if f["tool"] == "indicators" and (f.get("qualifier") or "") != "D":
                    continue   # the daily chart only
                if "_on_" in f["field"]:
                    continue
                picked.append(f)
    return picked[:SAFE_MAX_FACTS]


def _periods_phrase(shown: Sequence[str]) -> Tuple[str, str, str]:
    """('the three period scores', 'are', 'they mean') worded for the periods actually shown."""
    names = []
    for q in shown:
        if q and q not in names:
            names.append(q)
    if len(names) >= 3:
        return "three period scores", "are", "they mean"
    if len(names) == 2:
        return f"{names[0]} and {names[1]} period scores", "are", "they mean"
    if len(names) == 1:
        return f"{names[0]} period score", "is", "it means"
    return "scores", "are", "they mean"


def _fact_line(f: Dict[str, Any], readings: Dict[str, str]) -> str:
    when = f", as of {str(f['as_of'])[:10]}" if f.get("as_of") else ""
    if f.get("status") == "under_review":
        head = f"{f['label']}: under review{when}."
    else:
        tail = f" ({STATUS_WORDS[f['status']]})" if f.get("status") == "stale" else ""
        head = f"{f['label']}: {f['display']}{when}{tail}."
    meaning = _meaning(f, readings)
    return head + (f" {meaning}" if meaning else "")


def safe_template(facts: Sequence[Dict[str, Any]], names: Dict[str, str], gaps: Sequence[Dict[str, Any]],
                  cards: Optional[Sequence[Dict[str, Any]]] = None, horizon: Optional[Dict[str, Any]] = None,
                  intents: Optional[Sequence[str]] = None) -> str:
    """Compact safe answer (spec/agent.md D6e, ask-ai-chatbot.md rule 10g: the first line is the direct answer).
    A decision question opens with the decision note (worded for the periods shown), then a short line saying a written
    summary was not available, then the scores. Any other question opens with its first key fact as the one-line answer
    (for scores: the period score with its band), then at most 8 key facts in all each with a plain-language meaning, then the
    short 'written summary was not available' line and the gaps. No generated prose and no outside text; no table."""
    gap_notes = sorted({GAP_SENTENCES[g["code"]] for g in gaps if g["code"] in GAP_SENTENCES})
    if not [f for f in facts if not f.get("external")]:
        return " ".join([prompts.SAFE_TEMPLATE_NO_FACTS] + gap_notes)
    hz = horizon or {}
    stated = [b for b in (hz.get("buckets") or []) if hz.get("source") == "user_words"]
    periods = stated or ["short", "medium", "long"]
    decision = "decision_question" in (intents or ())
    readings = {r["fact_id"]: r["reading"] for c in (cards or []) for r in c.get("fact_readings", []) if r.get("reading")}
    symbols: List[str] = []
    for f in facts:
        if f.get("symbol") and f["symbol"] not in symbols and not f.get("external"):
            symbols.append(f["symbol"])
    decision = decision and bool(symbols)
    if decision:
        symbols = symbols[:1]
    blocks: List[Tuple[Optional[str], List[Dict[str, Any]]]] = []
    for sym in (symbols or [None]):
        sub = [f for f in facts if f.get("symbol") == sym] if sym else [f for f in facts if not f.get("symbol")]
        key = _key_facts(sub, periods, decision)
        if key:
            blocks.append((sym, key))
    lines: List[str] = []
    if decision and blocks:
        sym, key = blocks[0]
        p, is_are, it_means = _periods_phrase([f.get("qualifier") or "" for f in key])
        lines.append(DECISION_NOTE.format(name=names.get(sym, sym), periods=p, is_are=is_are, it_means=it_means))
        lines.append(prompts.SAFE_TEMPLATE_INTRO)
    elif blocks:
        sym, key = blocks[0]
        lead = _fact_line(key[0], readings)
        lines.append(f"{names.get(sym, sym)}: {lead}" if sym else lead)
        blocks[0] = (sym, key[1:])           # the first key fact is the answer line, not repeated as a bullet
    for sym, key in blocks:
        if not key:
            continue
        lines.append("")
        if sym and len(symbols) > 1:
            lines.append(f"**{names.get(sym, sym)}**")
        lines += [f"- {_fact_line(f, readings)}" for f in key]
    if not blocks:
        lines.append(prompts.SAFE_TEMPLATE_NO_FACTS)
    elif not decision:
        lines.append("")
        lines.append(prompts.SAFE_TEMPLATE_INTRO)
    notes = sorted({unavailable_sentence(g["code"].split(":", 1)[1]) for g in gaps if g["code"].startswith("unavailable:")}
                   | {GAP_SENTENCES[g["code"]] for g in gaps if g["code"] in GAP_SENTENCES}
                   | {GENERIC_GAP_NOTES["tool_error"] for g in gaps if g["code"].startswith("tool_error:")})
    if notes:
        lines.append("")
        lines += notes
    lines.append("")
    lines.append(SAFE_NO_ADVICE_FOOTER)
    return "\n".join(lines)
