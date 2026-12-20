"""Shared pieces of the live-provider clients (spec/architecture.md "Request-time work policy"): a small value
cache (Render Key Value when the limiter has one, else in-process), a per-provider circuit breaker whose open
state is shared through that cache, and the market-hours test that picks the quote cache lifetime.

Every Key Value failure degrades to in-process behaviour and is logged; none of it can raise into a turn.
Cached values are market data only (quotes, news lists): no user text, no personal data.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Any, Callable, Dict, Optional, Protocol, Tuple

from . import config

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
MARKET_OPEN = dtime(9, 15)
MARKET_CLOSE = dtime(15, 30)


def market_is_open(now: datetime) -> bool:
    """Regular session 09:15-15:30 IST on a trading day (weekday and not an NSE holiday in config/holidays.py)."""
    local = (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).astimezone(IST)
    if not (MARKET_OPEN <= local.time() <= MARKET_CLOSE):
        return False
    try:
        from config.holidays import is_market_open
        return bool(is_market_open(local.date()))
    except Exception:   # noqa: BLE001  -- if the holiday table cannot be read, a weekday counts as open
        return local.weekday() < 5


def quote_ttl_seconds(now: datetime) -> int:
    return config.QUOTE_CACHE_SECONDS_OPEN if market_is_open(now) else config.QUOTE_CACHE_SECONDS_CLOSED


# ====================================================================================== value cache
class ValueCache(Protocol):
    async def get(self, key: str) -> Optional[Any]: ...
    async def set(self, key: str, value: Any, ttl_seconds: int) -> None: ...


class InProcessValueCache:
    """Bounded in-process TTL cache (per process; the production wiring prefers Key Value when configured)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, max_items: int = 2048):
        self._clock, self._max = clock, max_items
        self._items: Dict[str, Tuple[float, Any]] = {}
        self._lock = threading.Lock()

    async def get(self, key: str) -> Optional[Any]:
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            if item[0] <= self._clock():
                del self._items[key]
                return None
            return item[1]

    async def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        with self._lock:
            if len(self._items) >= self._max:
                now = self._clock()
                for k in [k for k, (exp, _) in self._items.items() if exp <= now]:
                    del self._items[k]
                while len(self._items) >= self._max:        # still full: drop the oldest-expiring entry
                    self._items.pop(min(self._items, key=lambda k: self._items[k][0]))
            self._items[key] = (self._clock() + ttl_seconds, value)


class RedisValueCache:
    """JSON values in Render Key Value. A Redis error is logged once per outage and served from the in-process
    fallback cache (never raised)."""

    def __init__(self, client: Any, fallback: Optional[InProcessValueCache] = None, prefix: str = "askai:"):
        self._r = client
        self._fallback = fallback or InProcessValueCache()
        self._prefix = prefix
        self._down = False

    def _note(self, ok: bool, err: Optional[Exception] = None) -> None:
        if ok and self._down:
            logger.error("Key Value reachable again; live-data cache back on Key Value")
        if not ok and not self._down:
            logger.error("Key Value unreachable for the live-data cache (%s); using the in-process cache", type(err).__name__)
        self._down = not ok

    async def get(self, key: str) -> Optional[Any]:
        try:
            raw = await self._r.get(self._prefix + key)
            self._note(True)
        except Exception as e:   # noqa: BLE001
            self._note(False, e)
            return await self._fallback.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw.decode() if isinstance(raw, bytes) else raw)
        except ValueError:
            return None

    async def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        try:
            await self._r.set(self._prefix + key, json.dumps(value, default=str), ex=max(1, int(ttl_seconds)))
            self._note(True)
        except Exception as e:   # noqa: BLE001
            self._note(False, e)
            await self._fallback.set(key, value, ttl_seconds)


def build_value_cache(limiter: Any = None) -> ValueCache:
    """Key Value through the limiter's client when one is configured (C5), else the in-process cache."""
    client = getattr(limiter, "redis_client", lambda: None)() if limiter is not None else None
    return RedisValueCache(client) if client is not None else InProcessValueCache()


# ====================================================================================== circuit breaker
class CircuitBreaker:
    """After `threshold` consecutive failures the provider is skipped for `cooldown_seconds` (an immediate labelled
    gap, never a wait); when the cool-down ends one trial call decides (a failure re-opens at once, a success closes).
    The open state is also written to the shared cache so every API process agrees; the failure count is per process."""

    def __init__(self, name: str, cache: Optional[ValueCache] = None, threshold: int = config.BREAKER_THRESHOLD,
                 cooldown_seconds: float = config.BREAKER_COOLDOWN_SECONDS, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time):
        self.name, self._cache, self._threshold, self._cooldown = name, cache, threshold, cooldown_seconds
        self._clock, self._wall = clock, wall
        self._failures = 0
        self._open_until = 0.0
        self.opened_count = 0

    @property
    def is_open(self) -> bool:
        return self._clock() < self._open_until

    async def allow(self) -> bool:
        if self.is_open:
            return False
        if self._cache is not None:
            try:
                shared = await self._cache.get(f"breaker:{self.name}")
            except Exception:   # noqa: BLE001
                shared = None
            if shared and float(shared) > self._wall():
                return False
        return True

    async def success(self) -> None:
        self._failures = 0

    async def failure(self) -> None:
        self._failures += 1
        if self._failures >= self._threshold:
            self._open_until = self._clock() + self._cooldown
            self.opened_count += 1
            logger.warning("circuit breaker %s opened for %.0f s after %d consecutive failures", self.name, self._cooldown, self._failures)
            if self._cache is not None:
                try:
                    await self._cache.set(f"breaker:{self.name}", self._wall() + self._cooldown, int(self._cooldown) + 1)
                except Exception:   # noqa: BLE001
                    pass
