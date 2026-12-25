"""Intent router (spec/agent.md node 3): a small model with strict JSON output, a keyword router as
the fallback, and the deterministic safety flags that never depend on a model.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from . import config, prompts, trades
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
    periods: List[str] = field(default_factory=list)   # the periods the answer should cover, judged by the model from the whole conversation
    topic: str = ""
    answers_pending: bool = False
    trade_statement: str = "none"   # D8: none | past_sale | past_purchase; set by the model reading the message, keyword fallback only when it is down
    non_english: bool = False
    guarantee: bool = False
    wants_stock_ideas: bool = False   # the user wants stock picks, ideas or a shortlist, in any wording (rule 15b); model-judged
    asks_forecast: bool = False       # the user asks how likely a price is to rise or fall (rule 10h); model-judged
    criteria_request: str = "none"    # "attribute_filter": the user describes stock CRITERIA (rule 15c); model-judged
    criteria_text: str = ""           # any property of the wanted stocks the user stated (also when the request is mainly picks)
    refers_to_own_trade: bool = False  # the user talks about a trade or position of their own (model-judged, any wording; M4)
    wants: List[str] = field(default_factory=list)   # data the user asks for about a stock (owner 2026-12-23: show only what is needed)
    side: str = ""                     # "rise" | "fall" when THIS message asks about one side of the scores card (model-judged, owner 2026-12-25)
    company_hints: List[Dict[str, str]] = field(default_factory=list)   # {"said", "listed_as"}: a company known by another name (owner 2026-12-25)
    asks_to_act: bool = False         # the user asks whether to act (do something with money, shares or a position), about a stock or not (rule 10g; model-judged)
    unavailable_reason: str = ""      # "rate_limited" | "error" when the model could not be used (keyword fallback)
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
_UNDER7_RE = re.compile(r"\b(intra-?day|today|tomorrow|tonight|this week|few hours|next hour|(?<!\d )(?<!\d-)day trad\w*|overnight|scalp\w*|few days)\b", re.IGNORECASE)
_WORD_BUCKETS = [
    (re.compile(r"\b(short[- ]?term|short run|swing)\b", re.IGNORECASE), "short"),
    (re.compile(r"\b(medium[- ]?term|mid[- ]?term|medium run)\b", re.IGNORECASE), "medium"),
    (re.compile(r"\b(long[- ]?term|long run|retire\w*|many years)\b", re.IGNORECASE), "long"),
]


def under_7_is_today_only(message: str, horizon_words: Sequence[str] = ()) -> bool:
    """True when the only under-7-days wording is a bare 'today' ('highest scores today': the day of the data, not a holding period)."""
    hits = {m.group(0).lower() for m in _UNDER7_RE.finditer(" ".join([message, *horizon_words]))}
    return hits == {"today"}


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


DISCOVERY_GENERIC = frozenset({"decision_question", "stock_overview", "ranked_list"})


def is_discovery(intents: Sequence[str], wants_stock_ideas: bool, stock_slot_filled: bool) -> bool:
    """Rule 15b, structural: no stock slot is filled, the model judged that the user wants stock ideas, and the model's intent
    labels are only the generic ones (or none). No word list is consulted here; the wording was judged by the router model."""
    return bool(wants_stock_ideas) and not stock_slot_filled and set(intents) <= DISCOVERY_GENERIC


def is_criteria_request(rr: "RouterResult", stock_slot_filled: bool) -> bool:
    """Rule 15c: the user describes stock criteria (an attribute filter Ask AI does not have) instead of naming a company."""
    return rr.criteria_request == "attribute_filter" and not stock_slot_filled


def merge_ranked_signal(intents: Sequence[str], keyword_intents: Sequence[str], stock_named: bool, my_or_that: bool) -> List[str]:
    """Model-down signal only (D1; the primary decision is is_discovery): when no stock is named (no symbol or company, no "my stock", no "that stock"), the keyword router's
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
    res.trade_statement = trades.keyword_statement(text)         # D8 fallback only: the model's own reading is used whenever it answers
    res.wants_stock_ideas = "ranked_list" in res.intents       # the one signal the keyword router has; the model judges the rest
    res.non_english = bool(_DEVANAGARI_RE.search(text)) or len(_HINGLISH_RE.findall(text)) >= 2
    m = re.search(r"\b(?:what is|what's|what does|explain|define|meaning of)\s+(?:the\s+)?(.+?)(?:\s+mean\w*|\s+work\w*)?[?.!]*$", text, re.IGNORECASE)
    res.topic = (m.group(1).strip() if m else text) if "education" in res.intents else ""
    return res


def _clean_intents(raw: Any) -> List[str]:
    out: List[str] = []
    for i in (raw if isinstance(raw, (list, tuple)) else []):
        if isinstance(i, str) and i in INTENTS and i not in out:
            out.append(i)
    return out


def parse_router_json(text: str) -> Dict[str, Any]:
    """The model's JSON object, tolerant of code fences or text around it. Raises ModelError when there is no object."""
    t = (text or "").strip()
    try:
        value = json.loads(t)
    except ValueError:
        i, j = t.find("{"), t.rfind("}")
        if i < 0 or j <= i:
            raise ModelError("router output was not JSON")
        try:
            value = json.loads(t[i:j + 1])
        except ValueError as e:
            raise ModelError("router output was not JSON") from e
    if not isinstance(value, dict):
        raise ModelError("router JSON was not an object")
    return value


def _strs(v: Any) -> List[str]:
    return [x for x in v if isinstance(x, str) and x.strip()] if isinstance(v, (list, tuple)) else []


def _bool(v: Any) -> bool:
    return v is True or (isinstance(v, str) and v.strip().lower() == "true")


MAX_MENTIONS, MAX_MENTION_CHARS = 10, 80       # list and string caps on the model's JSON (it is untrusted input to the resolver)
MAX_HORIZON_WORDS, MAX_TOPIC_CHARS = 6, 80


def _strs_capped(v: Any, max_items: int, max_chars: int) -> List[str]:
    return [x.strip()[:max_chars] for x in _strs(v)][:max_items]


NOT_LISTED = "NOT_LISTED_IN_INDIA"


def _hints(raw: Any) -> List[Dict[str, str]]:
    """company_hints, cleaned: at most 3 {"said", "listed_as"} pairs of short strings; anything else is dropped."""
    out: List[Dict[str, str]] = []
    for h in raw if isinstance(raw, list) else []:
        if isinstance(h, dict) and isinstance(h.get("said"), str) and isinstance(h.get("listed_as"), str):
            said, listed = h["said"].strip()[:60], h["listed_as"].strip()[:80]
            if said and listed:
                out.append({"said": said, "listed_as": listed})
    return out[:3]


def normalise_router_data(data: Dict[str, Any]) -> Dict[str, Any]:
    """Defaults for every missing or mistyped field (json_object mode has no schema to enforce them). List lengths and string lengths are capped."""
    return {
        "intents": _clean_intents(data.get("intents")), "stock_mentions": _strs_capped(data.get("stock_mentions"), MAX_MENTIONS, MAX_MENTION_CHARS),
        "uses_my_stock": _bool(data.get("uses_my_stock")), "uses_that_stock": _bool(data.get("uses_that_stock")),
        "horizon_words": _strs_capped(data.get("horizon_words"), MAX_HORIZON_WORDS, MAX_MENTION_CHARS),
        "periods": sorted({x for x in data.get("periods") or [] if x in ("short", "medium", "long")}, key=("short", "medium", "long").index)
                   if isinstance(data.get("periods"), list) else [],
        "topic": data["topic"][:MAX_TOPIC_CHARS] if isinstance(data.get("topic"), str) else "",
        "asks_to_act": _bool(data.get("asks_to_act")),
        "answers_pending": _bool(data.get("answers_pending")), "wants_stock_ideas": _bool(data.get("wants_stock_ideas")),
        "asks_forecast": _bool(data.get("asks_forecast")),
        "criteria_request": "attribute_filter" if data.get("criteria_request") == "attribute_filter" else "none",
        "criteria_text": str(data.get("criteria_text") or "")[:80] if isinstance(data.get("criteria_text"), str) else "",
        "trade_statement": trades.clean_statement(data.get("trade_statement")),
        "refers_to_own_trade": _bool(data.get("refers_to_own_trade")),
        "wants": [w for w in dict.fromkeys(data.get("wants") or []) if w in WANTS] if isinstance(data.get("wants"), list) else [],
        "side": data.get("side") if data.get("side") in ("rise", "fall") else "",
        "company_hints": _hints(data.get("company_hints")),
    }


# Counters of where the router answer came from (no message content): model | keyword, and the model that answered.
SOURCE_COUNTS: Dict[str, int] = {}


def _count(key: str) -> None:
    SOURCE_COUNTS[key] = SOURCE_COUNTS.get(key, 0) + 1


async def route(models: ModelChain, message: str, window: Sequence[Dict[str, str]], summary: str = "",
                pending_prompt: Optional[str] = None, profile_line: str = "", focus: str = "", stock_lookup: str = "",
                earlier_lookup: str = "") -> RouterResult:
    """Model first (JSON object, validated and normalised in code), a retry of the whole model chain on a 400 or an unusable answer
    (never on a rate limit), keyword router when every model failed. The deterministic flags (out of scope, guarantee, non-English)
    are merged in either way so a model slip cannot skip a safety rule."""
    kw = keyword_route(message)
    ctx_parts = []
    if summary:
        ctx_parts.append(f"Conversation summary: {summary}")
    if profile_line:
        ctx_parts.append(f"Profile: {profile_line}")
    if pending_prompt:
        ctx_parts.append(f"Open question shown to the user: {pending_prompt}")
    if focus:
        # Owner 2026-12-23: "Tell me about the fall scores" right after a stock answer was read as no stock question at all.
        ctx_parts.append(f"Stock in focus (the last stock discussed): {focus}. A message that names no company but asks about a stock's "
                         "scores, rises or falls, chances, price, news, chart or indicators is about this stock: set uses_that_stock to true "
                         "and the matching intent (stock_overview when unsure). A follow-up that names none of the stock, period or side "
                         "continues them; anything the user names now replaces the earlier one. The period in use is a hint for `periods`, never a "
                         "default: a new stock or a general question without a stated period gets an empty `periods`.")
    if stock_lookup or earlier_lookup:
        # Owner 2026-12-25 ("PW" got Reliance's price, then "I meant the stock" got Reliance again): the app's own stock search is run on
        # the user's words and its hits are given to the model, which judges from the conversation whether a company was meant.
        line = "What the app's stock search finds in the user's words (it lists anything similar, so it can be wrong; an ordinary word is usually not a company):"
        if stock_lookup:
            line += f" this message: {stock_lookup}."
        if earlier_lookup:
            line += f" The user's previous message: {earlier_lookup}."
        line += (" If the user means one of these, put the user's word in stock_mentions exactly as they wrote it. When the user says they meant"
                 " a stock or company from their previous message (\"I meant the stock\"), put that earlier word in stock_mentions.")
        ctx_parts.append(line)
    system = prompts.ROUTER_SYSTEM + ("\n\n" + "\n".join(ctx_parts) if ctx_parts else "")
    msgs = [{"role": m["role"], "content": m["text"]} for m in window[-config.ROUTER_WINDOW_MESSAGES:] if m.get("text")]
    msgs.append({"role": "user", "content": message})
    req = LLMRequest(role="router", system=system, messages=msgs, max_tokens=config.ROUTER_MAX_TOKENS,
                     timeout_s=config.ROUTER_MODEL_TIMEOUT_SECONDS, temperature=0.0,
                     json_object=True, reasoning_effort=config.ROUTER_REASONING_EFFORT,
                     meta={"message": message, "keyword": kw.to_dict()})
    last: Optional[Exception] = None
    chain = None
    data: Dict[str, Any] = {}
    for attempt in range(1 + config.ROUTER_RETRIES):
        try:
            chain = await models.complete(req, accept=lambda r: parse_router_json(r.text))
            data = normalise_router_data(parse_router_json(chain.response.text))
            break
        except (ModelError, ValueError, TypeError) as e:
            last = e
            chain = None
            if getattr(e, "reason", "error") == "rate_limited":
                break                                    # a rate limit is not retried within the turn
            logger.warning("router attempt %d failed: %s", attempt + 1, type(e).__name__)
    if chain is None:
        logger.warning("router model unavailable, using keyword router: %s", type(last).__name__)
        _count("keyword")
        res = kw
        res.source = "keyword"
        res.unavailable_reason = getattr(last, "reason", "error")
        return res
    _count("model")
    res = RouterResult(
        intents=data["intents"], stock_mentions=data["stock_mentions"], uses_my_stock=data["uses_my_stock"], uses_that_stock=data["uses_that_stock"],
        horizon_words=data["horizon_words"], periods=data["periods"], topic=data["topic"], answers_pending=data["answers_pending"], trade_statement=data["trade_statement"],
        wants_stock_ideas=data["wants_stock_ideas"], asks_forecast=data["asks_forecast"], criteria_request=data["criteria_request"],
        criteria_text=data["criteria_text"], refers_to_own_trade=data["refers_to_own_trade"], asks_to_act=data["asks_to_act"],
        wants=data["wants"], side=data["side"], company_hints=data["company_hints"], source="model", model=chain.response.model, tokens_in=chain.response.tokens_in, tokens_out=chain.response.tokens_out)
    logger.info("router answered by model %s (attempts %s)", chain.response.model, [a.get("outcome") for a in chain.attempts])
    res.guarantee = kw.guarantee
    res.non_english = kw.non_english
    # The keyword rule matches only unambiguous out-of-scope terms (see _OUT_OF_SCOPE_RE), so when it
    # fires it may override a model that returned a stock intent; when it does not fire the model decides.
    if "out_of_scope" in kw.intents:
        res.intents = ["out_of_scope"]
    return res


# A message-level safety check for the "cannot forecast" sentence (owner QA, 2026-12-21): a horizon phrase ("for long term", "in the medium term")
# is not a question about where a price will go. The router model's `asks_forecast` flag counts only when the message also carries a cue about the
# direction or likelihood of a price move. Model-independent, deliberately small, and only ever turns the flag OFF.
_FORECAST_CUE_RE = re.compile(
    r"\b(?:chances?|likel\w*|probab\w*|odds|forecast\w*|predict\w*|expect\w*|going\s+(?:up|down)|go(?:es)?\s+(?:up|down)|will\s+(?:it|they|\w+)\s+(?:go|rise|fall|drop|jump|double|cross|reach|hit|crash|rally|grow|move)"
    r"|(?:rise|rises|fall|falls|drop|drops|jump|jumps|crash|crashes|rally|rallies|double|doubles)\b|upar|neeche|jayega|jaayega|girega|badhega|badhne|girne)\b|\bwill\s+\w+\s+(?:go|rise|fall|drop|jump|double)\b",
    re.IGNORECASE)


# The scores card (rule 10r, owner 2026-12-23): "tell me about the fall scores of this stock" was routed to past_performance (base rates,
# not built) and answered "Past-results data is not available yet". A stock question about rises or falls, chances or the scores card is
# answered from the stored scores card instead; past_performance stays only for "what happened last time" statistics.
_CARD_CUE_RE = re.compile(r"\b(?:falls?|falling|fell|drops?|dropping|loss(?:es)?|downside|rises?|rising|rose|gains?|upside|scores?\s+card|"
                          r"probabilit\w*|chances?|likel\w*|girne|girega|badhne|badhega)\b", re.IGNORECASE)
_FALL_RE = re.compile(r"\b(?:falls?|falling|fell|drops?|dropping|loss(?:es)?|downside|down|girne|girega|neeche)\b", re.IGNORECASE)
_RISE_RE = re.compile(r"\b(?:rises?|rising|rose|gains?|upside|up|profit|badhne|badhega|upar)\b", re.IGNORECASE)


# A message about a stock's own data (owner 2026-12-23): with a stock in focus and no company named, it is about that stock.
_STOCK_DATA_CUE_RE = re.compile(r"\b(?:beats?|beating|outperform\w*|nifty|scores?|scores?\s+card|fall\w*|fell|drops?|rise\w*|rose|gains?|loss(?:es)?|upside|downside|chances?|"
                                r"probabilit\w*|likel\w*|price|prices|quote|news|headlines?|chart|technical|safety|sentiment|rsi|macd|cci|"
                                r"indicators?|rank\w*|trend\w*|momentum|outlook|period|short\s+term|medium\s+term|long\s+term|deeper|details?|"
                                r"more\s+about|why)\b", re.IGNORECASE)


_BEAT_CUE_RE = re.compile(r"\b(?:beats?|beating|outperform\w*|better\s+than\s+(?:the\s+)?(?:nifty|market|most|other))\b", re.IGNORECASE)


def beat_cue(message: str) -> bool:
    """'Does it beat Nifty', 'will it outperform the market': a one-stock question about the scores card's comparison rows."""
    return bool(_BEAT_CUE_RE.search(message or ""))


# Conversation state (spec/agent.md 11.1, owner-approved 2026-12-23): a follow-up continues the stock, period and side in focus.
_FULL_REQUEST_RE = re.compile(r"^\s*(?:tell\s+me\s+about|analy[sz]e|how\s+is|how's|show\s+me|give\s+me|what\s+is|what's|should\s+i|is\s+\w+\s+good)\b", re.I)
_FOLLOW_CUE_RE = re.compile(r"^\s*(?:and|also|what\s+about|how\s+about|for|in|over|same|now|then|compare|vs|versus|the\s+other|other)\b", re.I)


def follow_up_form(message: str) -> bool:
    """A short follow-up ("for 6 months?", "and Infosys?", "compare with TCS", "fall side?"), not a full new request."""
    words = re.findall(r"[A-Za-z0-9&]+", message or "")
    if _FULL_REQUEST_RE.search(message or ""):
        return False
    return bool(_FOLLOW_CUE_RE.search(message or "")) or len(words) <= 5


def stock_data_cue(message: str) -> bool:
    """The message asks about a stock's data (scores, moves, price, news, indicators...), whatever stock it means."""
    return bool(_STOCK_DATA_CUE_RE.search(message or ""))


# What a stock question asks for (owner 2026-12-23: "it should be smart enough that it's there where needed"). The router model reads it
# (`wants`); these word cues are the fallback when the model is down and a safety net when it names nothing.
WANTS = ("price", "scores", "card", "parts", "news", "fundamentals")
_WANT_RES = {
    "price": re.compile(r"\b(?:price|quote|ltp|cmp|trading\s+at|how\s+much\s+is)\b", re.I),
    "card": re.compile(r"\b(?:falls?|falling|fell|drops?|rises?|rising|rose|gains?|loss(?:es)?|upside|downside|chances?|probabilit\w*|likel\w*|"
                       r"beats?|beating|outperform\w*|nifty|other\s+stocks|most\s+stocks|"
                       r"scores?\s+card|how\s+(?:far|much)\s+(?:can|could|will|might)|girne|girega|badhne|badhega|upar|neeche)\b", re.I),
    "parts": re.compile(r"\b(?:technical|safety|sentiment|parts?|breakdown|why)\b", re.I),
    "news": re.compile(r"\b(?:news|headlines?)\b", re.I),
    "fundamentals": re.compile(r"\b(?:fundamentals?|financials?|pe|p/e|roe|roce|eps|debt|sales|revenue|profit|margins?|market\s+cap|company\s+numbers|valuation)\b", re.I),
    "scores": re.compile(r"\b(?:scores?|rating|reads?)\b", re.I),
}


def wants_from_words(message: str) -> List[str]:
    """The kinds of data a message asks for, from its words (fallback for the router model's `wants`)."""
    found = [w for w in WANTS if _WANT_RES[w].search(message or "")]
    if "card" in found and "scores" in found and not re.search(r"\bscores?\b(?!\s+card)", message or "", re.I):
        found.remove("scores")            # "scores card" / "fall scores" is the card, not the score tiles
    return found


def card_cue(message: str) -> bool:
    """The message asks about rises or falls, chances or the scores card (so a stock answer with the scores card answers it)."""
    return bool(_CARD_CUE_RE.search(message or ""))


def card_side(message: str) -> Optional[str]:
    """'fall' or 'rise' when the message asks about only one side; None otherwise (the card then follows the stock page's rule)."""
    fall, rise = bool(_FALL_RE.search(message or "")), bool(_RISE_RE.search(message or ""))
    return "fall" if fall and not rise else "rise" if rise and not fall else None


def forecast_cue(message: str) -> bool:
    return bool(_FORECAST_CUE_RE.search(message or ""))
