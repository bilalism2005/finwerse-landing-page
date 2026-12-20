"""Hand-written answers: fixed messages, the price fast path, the education answer from card text,
and the safe template (spec/agent.md sections 3 and 5). No model writes any of these, so the
banned-wording check is satisfied by construction (and still run by `verify`).
"""
from __future__ import annotations

import math
import re
from typing import Any, Dict, List, Optional, Sequence

from . import prompts

STATUS_WORDS = {"fresh": "current", "stale": "older than usual", "missing": "not available", "under_review": "under review"}

UNAVAILABLE_SENTENCES = {
    "probability_scores_not_built": "Finwerse's probability scores are not available yet.",
    "patterns_not_built": "Pattern detection is not available yet.",
    "sector_data_not_built": "Sector strength is not available yet.",
    "nifty_not_stored": "A market view is not available yet.",
    "base_rates_not_built": "Past-performance statistics are not available yet.",
    "ranked_lists_not_built": "Ranked lists are not available yet.",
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
    """Platform rule 2 band in words (Red under 40, Amber 41-65, Green 66-100; the score is rounded first)."""
    v = math.floor(float(value) + 0.5)
    return "Red" if v < 40 else "Amber" if v <= 65 else "Green"


def ranked_answer(facts: Sequence[Dict[str, Any]], horizons: Sequence[str], display) -> str:
    """Highest stored scores per holding period, headed 'not recommendations' (ask-ai-chatbot.md rule 19).
    `display(symbol)` gives the company name. Every number is a fact; no model writes this."""
    shown = [f for f in facts if f["tool"] == "ranked" and f["value"] is not None]
    if not shown:
        return f"{RANKED_HEADING} {RANKED_NONE}"
    blocks = [RANKED_HEADING]
    for h in horizons or ("short", "medium", "long"):
        rows = [f for f in shown if (f.get("qualifier") or "").lower() == h]
        if not rows:
            continue
        when = str(rows[0].get("as_of") or "")[:10]
        lines = [f"**{h.capitalize()} holding period** (scores as of {when}):"]
        for i, f in enumerate(rows, 1):
            lines.append(f"{i}. {display(f['symbol'])} ({f['symbol']}): {f['display']} ({score_band_word(f['value'])} band)")
        blocks.append("\n".join(lines))
    blocks.append(RANKED_FOOTER)
    blocks.append(UNAVAILABLE_SENTENCES["probability_scores_not_built"] + " Today's overall scores are used instead.")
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


def safe_template(facts: Sequence[Dict[str, Any]], names: Dict[str, str], gaps: Sequence[Dict[str, Any]]) -> str:
    """Plain list of the facts fetched this turn: name, value, as-of, status. No generated prose and
    no outside text (headlines, tweets and filing text are left out by design)."""
    shown = [f for f in facts if not f.get("external")]
    gap_notes = sorted({GAP_SENTENCES[g["code"]] for g in gaps if g["code"] in GAP_SENTENCES})
    if not shown:
        return " ".join([prompts.SAFE_TEMPLATE_NO_FACTS] + gap_notes)
    lines = [prompts.SAFE_TEMPLATE_INTRO, ""]
    last_symbol: Any = object()
    for f in shown[:60]:
        sym = f.get("symbol")
        if sym != last_symbol:
            last_symbol = sym
            if sym:
                lines.append(f"**{names.get(sym, sym)}**")
        when = f", as of {str(f['as_of'])[:10]}" if f.get("as_of") else ""
        lines.append(f"- {f['label']}: {f['display']} ({STATUS_WORDS.get(f['status'], f['status'])}{when})")
    notes = sorted({unavailable_sentence(g["code"].split(":", 1)[1]) for g in gaps if g["code"].startswith("unavailable:")}
                   | {GAP_SENTENCES[g["code"]] for g in gaps if g["code"] in GAP_SENTENCES})
    if notes:
        lines.append("")
        lines += notes
    return "\n".join(lines)
