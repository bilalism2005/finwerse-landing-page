"""Interfaces for request-time live data and the write-back queue (spec/architecture.md "Request-time
work policy"). Stage 1 ships the interfaces, a real twitterapi.io client (key from the environment
only) and null implementations; no test ever calls a real provider.

Extension points for later stages: a real Angel One quote client (LiveQuoteClient), a live
IndianAPI news client (LiveNewsClient) with its chat-lane budget, and the Postgres ingest_queue
behind WriteBackQueue. Request code only ever appends to the queue.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol

logger = logging.getLogger(__name__)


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

    async def search(self, symbol: str) -> List[str]:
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
