"""News sentiment fix (spec/capabilities/sentiment-feed.md -> "News sentiment, tagging and freshness fix", N1-N11).

One place decides:
  * which stock_news rows count toward a stock's Sentiment (N1): relevance = 'subject' at the current SENTIMENT_VERSION,
    fed as sentiment_score / 100 into the unchanged compute_timeframe_sentiment;
  * the AI scorer (N4-N8): Groq openai/gpt-oss-120b, falling back once to openai/gpt-oss-20b on an error, a timeout,
    a 429 or an invalid answer; reads only company name, symbol, headline and the first 1,200 body characters;
  * the list-headline rule (N7) and the answer check (N6);
  * the Groq limits (N11): one call per SENTIMENT_MIN_INTERVAL_S across all threads, and a stop once both models
    answered 429 within the same minute.

Standard library only at import time (groq is imported lazily), so verify scripts can load it on any machine.
Logs carry row ids and symbols only, never article text.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

# Bump when the prompt or models change (N13): rows at an older version stop counting until re-scored.
SENTIMENT_VERSION = "ai-1"

PRIMARY_MODEL = "openai/gpt-oss-120b"
FALLBACK_MODEL = "openai/gpt-oss-20b"
BODY_CHARS = 1200
RELEVANCE_VALUES = ("subject", "mentioned", "not_relevant")
LABEL_VALUES = ("positive", "neutral", "negative")
NEUTRAL_MAX_ABS = 30

# N7: a list-style story is never the subject, whatever the model says (case-insensitive, anywhere in the headline).
LIST_HEADLINE_PATTERNS = (
    "stocks to watch", "shares to watch", "stocks in focus", "stocks in news", "buzzing stocks",
    "top gainers", "top losers", "stocks to buy", "stocks to sell", "top picks", "stocks that will be in focus",
)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def ai_enabled() -> bool:
    """N9: SENTIMENT_AI_ENABLED, default off. Switched on only after the Part D validation passes."""
    return _env_bool("SENTIMENT_AI_ENABLED", False)


def retry_per_run() -> int:
    """N10: SENTIMENT_RETRY_PER_RUN, default 50."""
    return max(0, _env_int("SENTIMENT_RETRY_PER_RUN", 50))


def min_interval_s() -> float:
    """N11: SENTIMENT_MIN_INTERVAL_S, default 1.5."""
    return max(0.0, _env_float("SENTIMENT_MIN_INTERVAL_S", 1.5))


def row_per_stock() -> bool:
    """NEWS_ROW_PER_STOCK (default off). Production-safe staging of the spec's (source_url, stock_symbol) key:
    while the old unique index on source_url alone is still in place (production code on `main` targets it with
    ON CONFLICT (source_url)), the batch dedupes by source_url only, exactly as today. Turn this on only after the
    phase-2 DDL (migrations_manual/2026-12-27_news_sentiment_fix_phase2.sql) has swapped the index."""
    return _env_bool("NEWS_ROW_PER_STOCK", False)


# ============================================================================== N1: which rows count
def is_counted(relevance: Optional[str], version: Optional[str], score: Any) -> bool:
    return relevance == "subject" and version == SENTIMENT_VERSION and score is not None


def shown_label(relevance: Optional[str], version: Optional[str], label: Optional[str]) -> Optional[str]:
    """Option A (owner 2026-12-27): a tone label is shown only on a story mainly about the stock (relevance 'subject')
    scored at the current SENTIMENT_VERSION -- the same rows that count (N1). "Mentioned" rows and older-version
    rows carry no label anywhere (feed, article page, Ask AI)."""
    if relevance != "subject" or version != SENTIMENT_VERSION:
        return None
    return label if label in LABEL_VALUES else None


def counted_articles(rows) -> List[Dict[str, Any]]:
    """rows: objects or dicts with article_date, relevance, sentiment_version, sentiment_score. Returns the article
    dicts compute_timeframe_sentiment expects (polarity in -1..1 = sentiment_score / 100). The old `polarity` column
    is never read here."""
    out = []
    for r in rows:
        get = (lambda k: r.get(k)) if isinstance(r, dict) else (lambda k: getattr(r, k, None))
        if not is_counted(get("relevance"), get("sentiment_version"), get("sentiment_score")):
            continue
        d = get("article_date")
        if d is None:
            continue
        out.append({"title": "", "date": d.isoformat(), "sentiment": {"polarity": float(get("sentiment_score")) / 100.0}})
    return out


# ============================================================================== N6, N7: the answer check
def is_list_headline(headline: str) -> bool:
    h = (headline or "").lower()
    return any(p in h for p in LIST_HEADLINE_PATTERNS)


def validate_answer(raw: Any) -> Optional[Dict[str, Any]]:
    """The model's text -> {relevance, score, label}, or None when invalid (N6): not that JSON, a score that is not a
    whole number in -100..100, or a label that disagrees with the score."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    relevance, label, score = data.get("relevance"), data.get("label"), data.get("score")
    if relevance not in RELEVANCE_VALUES or label not in LABEL_VALUES:
        return None
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        return None
    if isinstance(score, float):
        if score != score or not score.is_integer():
            return None
        score = int(score)
    if not -100 <= score <= 100:
        return None
    if label == "positive" and score < 0:
        return None
    if label == "negative" and score > 0:
        return None
    if label == "neutral" and abs(score) > NEUTRAL_MAX_ABS:
        return None
    return {"relevance": relevance, "score": score, "label": label}


def apply_list_rule(answer: Dict[str, Any], headline: str) -> Dict[str, Any]:
    if answer["relevance"] == "subject" and is_list_headline(headline):
        return {**answer, "relevance": "mentioned"}
    return answer


# ============================================================================== N5: what the model reads
SYSTEM_PROMPT = """You read one news story for one company listed in India and say how it treats that company.

Answer with ONLY a JSON object with exactly these fields:
- "relevance": "subject" if the company is a main subject of the story (a story about a few named companies can have each as a subject); "mentioned" if the company is named but the story is about something else or about many companies; "not_relevant" if the story is not about this company at all.
- "score": a whole number from -100 to 100 for how good or bad the news is for that company as the story tells it. It is not a forecast of the share price. Near 0 means mixed or plain news.
- "label": "positive", "neutral" or "negative". It must agree with the score: "positive" never has a score below 0, "negative" never has a score above 0, "neutral" stays between -30 and 30.

Rules:
- A list of many stocks (for example "stocks to watch", "stocks in focus", "top gainers", "top picks") is never the subject; at most "mentioned".
- Bad events (strike, crash, fall, loss, fraud, probe, penalty, downgrade, plunge, slump, default, raid) are negative for the company they hit, even when the text is long or upbeat elsewhere.
- A question headline ("Did X shares crash?") is judged by what the story says happened.
- Judge only from the text given. No other text, no reasoning in the answer."""


def build_user_prompt(symbol: str, company_name: str, headline: str, body: Optional[str]) -> str:
    body = (body or "").strip()[:BODY_CHARS]
    parts = [f"Company: {(company_name or symbol or '').strip()}", f"Symbol: {(symbol or '').strip()}",
             f"Headline: {(headline or '').strip()}"]
    if body:
        parts.append(f"Story start: {body}")
    return "\n".join(parts)


def choose_body(full_text: Optional[str], summary: Optional[str]) -> str:
    """N5: the extracted full text when there is one, else IndianAPI's summary, else nothing (headline alone)."""
    for t in (full_text, summary):
        if t and t.strip():
            return t.strip()[:BODY_CHARS]
    return ""


# ============================================================================== N11: the limiter
class SentimentLimiter:
    """At most one call per `interval` seconds across all threads; `stopped` once both models answered 429 within
    the same 60 seconds (the rows stay unscored and are retried next run)."""

    def __init__(self, interval: Optional[float] = None, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.interval = min_interval_s() if interval is None else interval
        self._clock, self._sleep = clock, sleep
        self._lock = threading.Lock()
        self._next_at = 0.0
        self._last_429: Dict[str, float] = {}
        self.stopped = False

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            delay = self._next_at - now
            self._next_at = max(now, self._next_at) + self.interval
        if delay > 0:
            self._sleep(delay)

    def note_429(self, model: str) -> None:
        with self._lock:
            now = self._clock()
            self._last_429[model] = now
            others = [t for m, t in self._last_429.items() if m != model]
            if any(now - t < 60.0 for t in others) and not self.stopped:
                self.stopped = True
                logger.warning("SENTIMENT_RATE_LIMITED both models answered 429 within a minute; no more sentiment calls this run")


def _is_429(e: Exception) -> bool:
    status = getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)
    return status == 429 or type(e).__name__ == "RateLimitError"


# ============================================================================== N4: the scorer
@dataclass
class ScoreResult:
    status: str                       # ok | invalid | failed | rate_limited
    relevance: Optional[str] = None
    score: Optional[int] = None
    label: Optional[str] = None
    model: Optional[str] = None


def _default_client():
    from groq import Groq
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("GROQ_API_KEY environment variable not set.")
    return Groq(api_key=api_key, timeout=30.0, max_retries=0)


class NewsSentimentScorer:
    """`client_factory()` returns an object with .chat.completions.create (the Groq client); injectable for tests."""

    def __init__(self, client_factory: Optional[Callable[[], Any]] = None, limiter: Optional[SentimentLimiter] = None,
                 models: tuple = (PRIMARY_MODEL, FALLBACK_MODEL)):
        self._factory = client_factory or _default_client
        self._client = None
        self._client_lock = threading.Lock()
        self.limiter = limiter or SentimentLimiter()
        self.models = models

    def _get_client(self):
        if self._client is None:
            with self._client_lock:
                if self._client is None:
                    self._client = self._factory()
        return self._client

    def _ask(self, model: str, user_prompt: str) -> str:
        self.limiter.wait()
        completion = self._get_client().chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user_prompt}],
            temperature=0,
            max_tokens=1000,
            response_format={"type": "json_object"},
            extra_body={"reasoning_effort": "low"},
        )
        return completion.choices[0].message.content or ""

    def score(self, symbol: str, company_name: str, headline: str, body: Optional[str], ref: str = "") -> ScoreResult:
        """`ref` (row id or 'new') is for the log only. Never raises."""
        if self.limiter.stopped:
            return ScoreResult("rate_limited")
        user_prompt = build_user_prompt(symbol, company_name, headline, body)
        saw_invalid = False
        for model in self.models:
            if self.limiter.stopped:
                return ScoreResult("rate_limited")
            try:
                raw = self._ask(model, user_prompt)
            except Exception as e:   # noqa: BLE001
                if _is_429(e):
                    self.limiter.note_429(model)
                logger.warning("sentiment model call failed symbol=%s ref=%s model=%s err=%s", symbol, ref, model, type(e).__name__)
                continue
            answer = validate_answer(raw)
            if answer is None:
                saw_invalid = True
                logger.warning("sentiment answer invalid symbol=%s ref=%s model=%s", symbol, ref, model)
                continue
            answer = apply_list_rule(answer, headline)
            return ScoreResult("ok", answer["relevance"], answer["score"], answer["label"], model)
        if self.limiter.stopped:
            return ScoreResult("rate_limited")
        return ScoreResult("invalid" if saw_invalid else "failed")


def columns_for(result: ScoreResult, now) -> Dict[str, Any]:
    """The five new columns for an `ok` answer (N8). not_relevant keeps score and label NULL (hidden, never counted)."""
    if result.relevance == "not_relevant":
        return {"relevance": "not_relevant", "sentiment_score": None, "sentiment_label": None,
                "sentiment_version": SENTIMENT_VERSION, "sentiment_scored_at": now}
    return {"relevance": result.relevance, "sentiment_score": result.score, "sentiment_label": result.label,
            "sentiment_version": SENTIMENT_VERSION, "sentiment_scored_at": now}


EMPTY_COLUMNS = {"relevance": None, "sentiment_score": None, "sentiment_label": None,
                 "sentiment_version": None, "sentiment_scored_at": None}
