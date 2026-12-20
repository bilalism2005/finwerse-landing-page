"""Counters and per-thread locks behind one interface (spec/architecture.md "Rate limits", C5, C22).

`RedisLimiter` talks to Render Key Value (Redis-compatible) through an injected client with the small command
set used here (incr, expire, ttl, set nx ex, get, delete), so tests use a fake. `InProcessLimiter` is the
fallback when no Key Value URL is configured: it is SINGLE-INSTANCE ONLY (counters are per process, so with
several API instances the real limit is multiplied) and logs that fact once. `FallbackLimiter` wraps Redis and,
when it is unreachable, switches to in-process counters at half the normal caps (C22), logged at ERROR; it never
means "no limits".

Keys hold only hashed ids; no raw question text, no token, no IP address.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any, Callable, Dict, Optional, Protocol, Tuple

from . import chat_config

logger = logging.getLogger(__name__)

SINGLE_INSTANCE_LABEL = "SINGLE-INSTANCE in-process limiter (no Key Value configured): counters are per process"


class Limiter(Protocol):
    label: str

    def cap_factor(self) -> float: ...
    async def hit(self, key: str, ttl_seconds: int) -> Tuple[int, int]:
        """Count one event under `key` (the window starts at the first hit and lasts ttl_seconds).
        Returns (count_including_this_one, seconds_until_the_window_resets)."""
    async def peek(self, key: str) -> Tuple[int, int]: ...
    async def add(self, key: str, amount: int, ttl_seconds: int) -> int: ...
    async def lock(self, key: str, token: str, ttl_seconds: int) -> bool: ...
    async def unlock(self, key: str, token: str) -> None: ...


class InProcessLimiter:
    label = SINGLE_INSTANCE_LABEL

    def redis_client(self) -> Any:
        return None

    def __init__(self, clock: Callable[[], float] = time.monotonic, factor: float = 1.0):
        self._clock = clock
        self._factor = factor
        self._counters: Dict[str, Tuple[int, float]] = {}      # key -> (count, expires_at)
        self._locks: Dict[str, Tuple[str, float]] = {}         # key -> (token, expires_at)
        self._mutex = threading.Lock()
        self._warned = False

    def cap_factor(self) -> float:
        return self._factor

    def _warn_once(self) -> None:
        if not self._warned:
            self._warned = True
            logger.warning(SINGLE_INSTANCE_LABEL)

    def _live(self, key: str) -> Optional[Tuple[int, float]]:
        item = self._counters.get(key)
        if item and item[1] <= self._clock():
            del self._counters[key]
            return None
        return item

    async def hit(self, key: str, ttl_seconds: int) -> Tuple[int, int]:
        self._warn_once()
        with self._mutex:
            now = self._clock()
            item = self._live(key)
            if item is None:
                self._counters[key] = (1, now + ttl_seconds)
                return 1, ttl_seconds
            count = item[0] + 1
            self._counters[key] = (count, item[1])
            return count, max(1, int(item[1] - now + 0.999))

    async def peek(self, key: str) -> Tuple[int, int]:
        with self._mutex:
            item = self._live(key)
            if item is None:
                return 0, 0
            return item[0], max(1, int(item[1] - self._clock() + 0.999))

    async def add(self, key: str, amount: int, ttl_seconds: int) -> int:
        with self._mutex:
            now = self._clock()
            item = self._live(key)
            if item is None:
                self._counters[key] = (amount, now + ttl_seconds)
                return amount
            self._counters[key] = (item[0] + amount, item[1])
            return item[0] + amount

    async def lock(self, key: str, token: str, ttl_seconds: int) -> bool:
        with self._mutex:
            now = self._clock()
            held = self._locks.get(key)
            if held and held[1] > now:
                return False
            self._locks[key] = (token, now + ttl_seconds)
            return True

    async def unlock(self, key: str, token: str) -> None:
        with self._mutex:
            held = self._locks.get(key)
            if held and held[0] == token:
                del self._locks[key]


class RedisLimiter:
    """Key Value backed counters. `client` is a redis.asyncio.Redis-like object (awaitable commands)."""

    label = "redis"

    def __init__(self, client: Any):
        self._r = client

    def redis_client(self) -> Any:
        """The Key Value client, so the live-data caches and breaker state share the same instance (C5)."""
        return self._r

    def cap_factor(self) -> float:
        return 1.0

    async def hit(self, key: str, ttl_seconds: int) -> Tuple[int, int]:
        count = int(await self._r.incr(key))
        if count == 1:
            await self._r.expire(key, ttl_seconds)
            return count, ttl_seconds
        ttl = int(await self._r.ttl(key))
        if ttl < 0:                       # a key that lost its expiry (crash between incr and expire): repair it
            await self._r.expire(key, ttl_seconds)
            ttl = ttl_seconds
        return count, max(1, ttl)

    async def peek(self, key: str) -> Tuple[int, int]:
        raw = await self._r.get(key)
        if raw is None:
            return 0, 0
        ttl = int(await self._r.ttl(key))
        return int(raw), max(1, ttl)

    async def add(self, key: str, amount: int, ttl_seconds: int) -> int:
        total = int(await self._r.incrby(key, amount))
        if total == amount:
            await self._r.expire(key, ttl_seconds)
        return total

    async def lock(self, key: str, token: str, ttl_seconds: int) -> bool:
        return bool(await self._r.set(key, token, nx=True, ex=ttl_seconds))

    async def unlock(self, key: str, token: str) -> None:
        # compare-then-delete: not atomic, but the lock also expires by itself and the token check prevents
        # releasing someone else's lock in the normal case
        current = await self._r.get(key)
        if isinstance(current, bytes):
            current = current.decode()
        if current == token:
            await self._r.delete(key)


class FallbackLimiter:
    """Redis first; on any Redis error use in-process counters at half caps (C22) and log at ERROR."""

    def __init__(self, primary: Limiter, fallback: Optional[InProcessLimiter] = None):
        self._primary = primary
        self._fallback = fallback or InProcessLimiter(factor=0.5)
        self.degraded = False
        self.label = f"{primary.label} (degraded to in-process at half caps when unreachable)"

    def cap_factor(self) -> float:
        return self._fallback.cap_factor() if self.degraded else self._primary.cap_factor()

    def redis_client(self) -> Any:
        return self._primary.redis_client() if hasattr(self._primary, "redis_client") else None

    async def _call(self, name: str, *args):
        try:
            result = await getattr(self._primary, name)(*args)
            if self.degraded:
                logger.error("Key Value reachable again; leaving in-process fallback")
            self.degraded = False
            return result
        except Exception as e:   # noqa: BLE001  -- any Redis failure degrades, never opens the gate
            if not self.degraded:
                logger.error("Key Value unreachable (%s); using in-process counters at half caps", type(e).__name__)
            self.degraded = True
            return await getattr(self._fallback, name)(*args)

    async def hit(self, key, ttl_seconds):
        return await self._call("hit", key, ttl_seconds)

    async def peek(self, key):
        return await self._call("peek", key)

    async def add(self, key, amount, ttl_seconds):
        return await self._call("add", key, amount, ttl_seconds)

    async def lock(self, key, token, ttl_seconds):
        return await self._call("lock", key, token, ttl_seconds)

    async def unlock(self, key, token):
        return await self._call("unlock", key, token)


def build_limiter(url: Optional[str] = None, client_factory: Optional[Callable[[str], Any]] = None) -> Limiter:
    """Redis-backed (with degraded fallback) when a Key Value URL is configured, else the labelled single-instance
    in-process limiter. Building never opens a connection (redis-py connects lazily), so startup stays offline."""
    url = url if url is not None else chat_config.redis_url()
    if not url:
        return InProcessLimiter()
    try:
        if client_factory is not None:
            client = client_factory(url)
        else:
            import redis.asyncio as aioredis      # lazy: only when configured
            client = aioredis.from_url(url, socket_connect_timeout=2, socket_timeout=2)
    except Exception as e:   # noqa: BLE001
        logger.error("Key Value client could not be built (%s); using the in-process limiter", type(e).__name__)
        return InProcessLimiter(factor=0.5)
    return FallbackLimiter(RedisLimiter(client))
