"""Interfaces for request-time live data and the write-back queue (spec/architecture.md "Request-time
work policy"): the live quote and live news client interfaces, a real twitterapi.io client (key from the
environment only), null implementations, and the write-back queue interface.

Stage 2b implementations of the two interfaces: agent/live_quote.py (Angel One quote client, cache,
circuit breaker, chat-lane limiter) and agent/live_news.py (IndianAPI news client with its own capped
api_usage counter). The Postgres ingest_queue sits behind WriteBackQueue (agent/pg_store.py). Request
code only ever appends to the queue; the daily job drains it (services/batch_processor.py).
"""
from __future__ import annotations

import contextvars
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol

logger = logging.getLogger(__name__)


# The verified user of the running turn. Live clients with a per-user cap (the IndianAPI chat lane: 3 live fetches a
# day per user, C2) read it here, so the LiveNewsClient interface stays `news(symbol)`. Set by the graph around the
# fallbacks node; never taken from a message or a model.
CURRENT_USER: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar("ask_ai_current_user", default=None)


class ProviderUnavailable(Exception):
    """A live provider cannot be used right now. `code` is a stable reason code; no secrets inside."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class LiveQuote:
    symbol: str
    price: float
    prev_close: Optional[float]
    as_of: str                     # ISO timestamp of the quote
    source: str = "live:angel_one"


class LiveQuoteClient(Protocol):
    async def quote(self, symbol: str) -> LiveQuote: ...


class NullLiveQuote:
    async def quote(self, symbol: str) -> LiveQuote:
        raise ProviderUnavailable("live_quote_not_configured")


@dataclass
class LiveNewsItem:
    date: str
    headline: str
    url: str
    polarity: Optional[float] = None
    summary: str = ""            # the provider's short text; used when the batch scores the article later
    company_name: str = ""       # the provider's company name for the stock (relevance check at drain time)


class LiveNewsClient(Protocol):
    async def news(self, symbol: str) -> List[LiveNewsItem]: ...


class NullLiveNews:
    async def news(self, symbol: str) -> List[LiveNewsItem]:
        raise ProviderUnavailable("live_news_not_built")


class TwitterClient(Protocol):
    async def search(self, symbol: str) -> List[str]: ...


class TwitterApiClient:
    """Live tweets from twitterapi.io. Text returned is untrusted data. The caller enforces the timeout."""

    URL = "https://api.twitterapi.io/twitter/tweet/advanced_search"
    # D13 (ask-ai-chatbot.md rule 8a): twitterapi.io answers HTTP 410 Gone. A 410 marks the lane permanently unavailable: every later call
    # is skipped with no network access until the (long) TTL ends, and the reason code is the "not available yet" gap, never a tool error.
    GONE_TTL_SECONDS = 6 * 3600.0
    _gone_until: float = 0.0

    async def search(self, symbol: str) -> List[str]:
        if time.monotonic() < TwitterApiClient._gone_until:
            raise ProviderUnavailable("twitter_unavailable")
        api_key = os.getenv("TWITTER_API_KEY")
        if not api_key:
            raise ProviderUnavailable("twitter_not_configured")
        import httpx
        clean = symbol.strip().upper()
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.get(self.URL, headers={"x-api-key": api_key},
                                        params={"query": f"${clean} OR {clean} stock", "queryType": "Latest"}, timeout=8.0)
        except Exception as e:
            raise ProviderUnavailable(f"twitter_unreachable:{type(e).__name__}") from e
        if resp.status_code == 410:
            TwitterApiClient._gone_until = time.monotonic() + self.GONE_TTL_SECONDS
            logger.warning("twitterapi.io answered 410 Gone: the Twitter lane is marked unavailable for %.0f hours", self.GONE_TTL_SECONDS / 3600)
            raise ProviderUnavailable("twitter_unavailable")
        if resp.status_code != 200:
            raise ProviderUnavailable(f"twitter_http_{resp.status_code}")
        tweets = resp.json().get("tweets", [])
        return [" ".join(t.get("text", "").split())[:160] for t in tweets[:4] if t.get("text")]


class NullTwitter:
    async def search(self, symbol: str) -> List[str]:
        raise ProviderUnavailable("twitter_not_configured")


class WriteBackQueue(Protocol):
    def append(self, kind: str, key: str, payload: Dict[str, Any]) -> None: ...


class NoopWriteBackQueue:
    """Stage 1: nothing is stored. The Postgres `ingest_queue` implementation is Stage 2."""

    def __init__(self) -> None:
        self.appended: List[Dict[str, Any]] = []

    def append(self, kind: str, key: str, payload: Dict[str, Any]) -> None:
        self.appended.append({"kind": kind, "key": key})
