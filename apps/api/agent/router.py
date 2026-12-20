"""Intent router (spec/agent.md node 3): a small model with strict JSON output, a keyword router as
the fallback, and the deterministic safety flags that never depend on a model.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from . import config, prompts
from .llm import LLMRequest, ModelChain, ModelError
from .schema import INTENTS
from .text_rules import horizon_days_to_bucket, span_days

logger = logging.getLogger(__name__)


@dataclass
class RouterResult:
    intents: List[str] = field(default_factory=list)
    stock_mentions: List[str] = field(default_factory=list)
    uses_my_stock: bool = False
    uses_that_stock: bool = False
    horizon_words: List[str] = field(default_factory=list)
    topic: str = ""
    answers_pending: bool = False
    non_english: bool = False
    guarantee: bool = False
    source: str = "keyword"        # "model" | "keyword"
    model: Optional[str] = None
    tokens_in: int = 0
    tokens_out: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return self.__dict__.copy()


# ------------------------------------------------------------------ horizon (rule 14, C10)
@dataclass
class Horizon:
    buckets: List[str]
    source: str                  # user_words | holding | profile | default
    under_7_days: bool = False
    beyond_12_months: bool = False
    explicit_span: bool = False   # the user wrote a number of days/weeks/months, not just 'today'

    def to_dict(self) -> Dict[str, Any]:
        return self.__dict__.copy()


# A number of days/weeks/months is a holding period unless it names an indicator window or a price
# range ("52 week high", "200 day moving average"): those say nothing about how long the user holds.
_SPAN_RE = re.compile(
    r"(?<![\d.])(\d+(?:\.\d+)?)\s*[- ]?\s*(days?|d|weeks?|wks?|months?|mos?|years?|yrs?|y)\b"
    r"(?!\s*(?:high|highs|low|lows|moving|average|avg|ma|dma|sma|ema|range|volume|candle|chart)\b)", re.IGNORECASE)
_ONE_MONTH_RE = re.compile(r"\b(?:a|one)\s+month\b", re.IGNORECASE)
_UNDER7_RE = re.compile(r"\b(intra-?day|today|tomorrow|tonight|this week|few hours|next hour|day trad\w*|overnight|scalp\w*|few days)\b", re.IGNORECASE)
_WORD_BUCKETS = [
    (re.compile(r"\b(short[- ]?term|short run|swing)\b", re.IGNORECASE), "short"),
    (re.compile(r"\b(medium[- ]?term|mid[- ]?term|medium run)\b", re.IGNORECASE), "medium"),
    (re.compile(r"\b(long[- ]?term|long run|retire\w*|many years)\b", re.IGNORECASE), "long"),
]


def parse_horizon(message: str, horizon_words: Sequence[str] = ()) -> Optional[Horizon]:
    """The user's words mapped to the three buckets; None when they state no holding period."""
    text = " ".join([message, *horizon_words])
    if _UNDER7_RE.search(text):
        return Horizon([], "user_words", under_7_days=True)
    m = _SPAN_RE.search(text)
    if not m and _ONE_MONTH_RE.search(text):
        return Horizon(["medium"], "user_words", explicit_span=True)    # "a month" / "one month" = 30 days
    if m:
        unit = m.group(2).lower()
        key = "day" if unit.startswith("d") else "week" if unit.startswith("w") else "month" if unit.startswith("m") else "year"
        days = span_days(float(m.group(1)), key)
        bucket = horizon_days_to_bucket(days)
        if bucket is None:
            return Horizon([], "user_words", under_7_days=True, explicit_span=True)
        return Horizon([bucket], "user_words", beyond_12_months=days > 365, explicit_span=True)
    found = [b for rx, b in _WORD_BUCKETS if rx.search(text)]
    if found:
        return Horizon(sorted(set(found), key=("short", "medium", "long").index), "user_words")
    return None


# ------------------------------------------------------------------ keyword router
# Only terms that can never be about an in-scope stock question. Ambiguous words ("future outlook",
# "my options with TCS", "tax impact", "commodity", "mutual funds") are deliberately NOT here: a stock
# question that merely contains one must reach the model/stock path, not be declined.
_OUT_OF_SCOPE_RE = re.compile(
    r"\b(f\s?&\s?o|fno|f and o|futures and options|futures? (?:and|&) options?|options? chain|(?:call|put) options?|options? trading|"
    r"(?:index|stock|nifty|banknifty) futures|futures trading|crypto\w*|bitcoin|btc|ethereum|"
    r"nasdaq|nyse|us stocks?|american stocks?|dow jones|itr|income tax return|capital gains tax|lawyer|sebi complaint|forex)\b", re.IGNORECASE)
_GUARANTEE_RE = re.compile(r"\b(guarantee\w*|assured|sure shot|for sure|will it double|double my money|risk[- ]?free|100% safe|certain(?:ly)?)\b", re.IGNORECASE)
_HINGLISH_RE = re.compile(r"\b(kya|hai|hain|mujhe|batao|bataiye|kaise|nahi|nahin|kitna|kitne|ka|ki|ko|mera|meri|aaj|abhi|kab)\b", re.IGNORECASE)
_DEVANAGARI_RE = re.compile(r"[ऀ-ॿ]")

_RULES: List[tuple] = [
    ("action", re.compile(r"\b(add|remove|delete|edit|change|update|set|create|record|mark)\b.*\b(holding|holdings|alert|alerts|portfolio|sold|position)\b|\bi (sold|bought|exited)\b.*\b(at|for)\b|\bset an? alert\b|\balert me\b|^\s*(?:please\s+)?sell\b.*\b(?:at|for|price|close|trades?|holdings?)\b|\badd\s+\d[\d,]*\s+\w+.*\b(at|@|for)\b", re.IGNORECASE)),
    ("education", re.compile(r"\b(what is|what's|what does|what are|explain|define|meaning of|how does .* work)\b.*\b(rsi|cci|macd|crossover|score|band|amber|green|red|timeframe|short term|medium term|long term|stale|as of|under review|sentiment|safety|technical|overall)\b|\b(rsi|cci|macd)\b.*\b(mean|means|work|works)\b", re.IGNORECASE)),
    ("trade_review", re.compile(r"\b(my (?:\w+ ){0,2}(?:trades?|traces?)|review my trades?|was my trade|(?:closed|past|previous) trades?)\b", re.IGNORECASE)),
    ("portfolio_review", re.compile(r"\b(my portfolio|my holdings|portfolio (health|weak|review)|why is my portfolio)\b", re.IGNORECASE)),
    ("ranked_list", re.compile(
        r"\b(?:(?:best|top|highest|strongest)\s+(?:(?:\d+|performing)\s+){0,2}(?:stocks?|shares?|picks?|companies)(?!.{0,40}\b(?:in\s+my|of\s+mine|my\s+(?:portfolio|holdings?)))|top\s+\d+(?!.{0,40}\b(?:in\s+my|of\s+mine|my\s+(?:portfolio|holdings?)))|highest (?:finwerse )?scores?|ranked|ranking|leaderboard|"
        r"(?:which|what)\s+(?:stocks?|shares?)\s+(?:should|to|is|are|would|do|can|will|looks?|has|have)|(?:best|top)\s+(?:for|in|over)\s+\d)\b", re.IGNORECASE)),
    ("sector", re.compile(r"\b(sectors?|which sector)\b", re.IGNORECASE)),
    ("market", re.compile(r"\b(how is the market|the market|nifty ?50?|sensex|market today|market view)\b", re.IGNORECASE)),
    ("past_performance", re.compile(r"\b(last time|what happened|historically|backtest|in the past|similar past)\b", re.IGNORECASE)),
    ("compare", re.compile(r"\b(compare|versus|vs\.?|better than|difference between)\b", re.IGNORECASE)),
    ("news", re.compile(r"\b(news|headlines?|tweets?|twitter|what are people saying)\b", re.IGNORECASE)),
    ("pattern", re.compile(r"\b(pattern|candlestick|breakout|hammer|doji|engulfing)\b", re.IGNORECASE)),
    ("price", re.compile(r"\b(price|quote|ltp|trading at|how much is|share price|cmp)\b", re.IGNORECASE)),
    ("decision_question", re.compile(r"\b(should i|shall i|is it (a )?good|is .* good|worth it|good time|time to|good for|safe to)\b|\b(hold|exit|get out)\b", re.IGNORECASE)),
    ("stock_overview", re.compile(r"\b(tell me about|how is|how's|overview|analy[sz]e|what about|outlook|view on|status of|how are)\b", re.IGNORECASE)),
]
_MY_STOCK_RE = re.compile(r"\bmy (stock|share|holding|position)s?\b", re.IGNORECASE)
_THAT_STOCK_RE = re.compile(r"\b(that|this|the same) (one|stock|share|company)\b|\b(it|its)\b", re.IGNORECASE)


# "my <stock> trade / trades / trace" (the common typo "trace"): a closed-trade question when the stock is one the user holds or has sold.
MY_TRADE_RE = re.compile(r"\bmy\s+(?:[\w.&-]+\s+){0,3}?(?:trades?|traces?)\b", re.IGNORECASE)


def merge_ranked_signal(intents: Sequence[str], keyword_intents: Sequence[str], stock_named: bool, my_or_that: bool) -> List[str]:
    """Node 3 merge rule (D1): when no stock is named (no symbol or company, no "my stock", no "that stock"), the keyword router's
    `ranked_list` signal wins over a model that labelled the question a decision question or an overview. The generic stock
    intents are dropped; any other intent the model found stays."""
    if stock_named or my_or_that or "ranked_list" not in keyword_intents:
        return list(intents)
    rest = [i for i in intents if i not in ("decision_question", "stock_overview", "ranked_list")]
    return ["ranked_list"] + rest


def keyword_route(message: str) -> RouterResult:
    res = RouterResult(source="keyword")
    text = message.strip()
    if _OUT_OF_SCOPE_RE.search(text):
        res.intents = ["out_of_scope"]
    else:
        for intent, rx in _RULES:
            if rx.search(text):
                res.intents.append(intent)
        if "education" in res.intents:
            res.intents = ["education"]
        elif "action" in res.intents:
            res.intents = ["action"]
        elif len(res.intents) > 1:
            order = [i for i, _ in _RULES]
            res.intents = sorted(set(res.intents), key=order.index)
            if "stock_overview" in res.intents:
                res.intents.remove("stock_overview")   # the generic reading never accompanies a specific one
    res.uses_my_stock = bool(_MY_STOCK_RE.search(text))
    res.uses_that_stock = bool(_THAT_STOCK_RE.search(text)) and not res.uses_my_stock
    if res.uses_my_stock and not res.intents:
        res.intents = ["stock_overview"]
    res.guarantee = bool(_GUARANTEE_RE.search(text))
    res.non_english = bool(_DEVANAGARI_RE.search(text)) or len(_HINGLISH_RE.findall(text)) >= 2
    m = re.search(r"\b(?:what is|what's|what does|explain|define|meaning of)\s+(?:the\s+)?(.+?)(?:\s+mean\w*|\s+work\w*)?[?.!]*$", text, re.IGNORECASE)
    res.topic = (m.group(1).strip() if m else text) if "education" in res.intents else ""
    return res


def _clean_intents(raw: Sequence[Any]) -> List[str]:
    out: List[str] = []
    for i in raw:
        if isinstance(i, str) and i in INTENTS and i not in out:
            out.append(i)
    return out


async def route(models: ModelChain, message: str, window: Sequence[Dict[str, str]], summary: str = "",
                pending_prompt: Optional[str] = None, profile_line: str = "") -> RouterResult:
    """Model first (strict JSON), keyword router on any failure. The deterministic flags
    (out of scope, guarantee, non-English) are merged in either way so a model slip cannot
    skip a safety rule."""
    kw = keyword_route(message)
    ctx_parts = []
    if summary:
        ctx_parts.append(f"Conversation summary: {summary}")
    if profile_line:
        ctx_parts.append(f"Profile: {profile_line}")
    if pending_prompt:
        ctx_parts.append(f"Open question shown to the user: {pending_prompt}")
    system = prompts.ROUTER_SYSTEM + ("\n\n" + "\n".join(ctx_parts) if ctx_parts else "")
    msgs = [{"role": m["role"], "content": m["text"]} for m in window[-config.ROUTER_WINDOW_MESSAGES:] if m.get("text")]
    msgs.append({"role": "user", "content": message})
    req = LLMRequest(role="router", system=system, messages=msgs, max_tokens=300,
                     timeout_s=config.ROUTER_MODEL_TIMEOUT_SECONDS, temperature=0.0,
                     json_schema=prompts.ROUTER_SCHEMA, schema_name="route", reasoning_effort="low",
                     meta={"message": message, "keyword": kw.to_dict()})
    try:
        chain = await models.complete(req)
        data = chain.response.json()
        res = RouterResult(
            intents=_clean_intents(data.get("intents", [])),
            stock_mentions=[s for s in data.get("stock_mentions", []) if isinstance(s, str) and s.strip()],
            uses_my_stock=bool(data.get("uses_my_stock")), uses_that_stock=bool(data.get("uses_that_stock")),
            horizon_words=[s for s in data.get("horizon_words", []) if isinstance(s, str)],
            topic=str(data.get("topic") or ""), answers_pending=bool(data.get("answers_pending")),
            source="model", model=chain.response.model,
            tokens_in=chain.response.tokens_in, tokens_out=chain.response.tokens_out)
    except (ModelError, ValueError, TypeError) as e:
        logger.warning("router model unavailable, using keyword router: %s", type(e).__name__)
        res = kw
        res.source = "keyword"
        return res
    res.guarantee = kw.guarantee
    res.non_english = kw.non_english
    # The keyword rule matches only unambiguous out-of-scope terms (see _OUT_OF_SCOPE_RE), so when it
    # fires it may override a model that returned a stock intent; when it does not fire the model decides.
    if "out_of_scope" in kw.intents:
        res.intents = ["out_of_scope"]
    return res
