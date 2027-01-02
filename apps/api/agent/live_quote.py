"""Live quote client for Angel One (spec/architecture.md "Request-time work policy"; ask-ai-chatbot.md C22).

Implements the `LiveQuoteClient` interface of agent/live.py. Bounds, all from the spec:
  * the CALLER enforces the time cap (2 s on the fast path, 4 s otherwise, agent/fallbacks.py); this client also
    uses short HTTP timeouts and never waits longer than ANGEL_SLOT_WAIT_SECONDS for a rate slot;
  * a quote is cached 60 s in market hours and 15 min when the market is closed, in Render Key Value when the limiter
    has one, else in this process;
  * a circuit breaker (5 consecutive failures, 120 s cool-down, one trial after it);
  * the chat lane has its OWN token bucket in Key Value (1 request per second across all API processes, 0.5 while a
    batch_runs row for today is `running`), separate from the batch's in-process AngelOneLimiter. The daily job has
    priority: while it runs the chat lane halves its rate, and a refusal (HTTP 403/429) pauses the chat lane for a few
    seconds;
  * any failure is a `ProviderUnavailable` with a stable code. The caller turns it into a labelled gap; a price is
    never guessed.

Credentials come from the app's own environment (names only here): ANGEL_ONE_CLIENT_ID, ANGEL_ONE_PIN (or
ANGEL_ONE_PASSWORD), ANGEL_ONE_API_KEY, ANGEL_ONE_TOTP_SECRET (or ANGEL_ONE_TOTP_KEY). Nothing sensitive is logged:
only reason codes. `pyotp` and `httpx` are imported on first use.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

from . import config
from .live import LiveQuote, ProviderUnavailable
from .live_support import CircuitBreaker, IST, ValueCache, quote_ttl_seconds

logger = logging.getLogger(__name__)

BASE_URL = "https://apiconnect.angelbroking.com"
LOGIN_PATH = "/rest/auth/angelbroking/user/v1/loginByPassword"
QUOTE_PATH = "/rest/secure/angelbroking/market/v1/quote/"
INDEX_TOKENS: Dict[str, Tuple[str, str]] = {config.NIFTY50_KEY: ("NSE", "99926000")}
TOKEN_CACHE_SECONDS = 3600.0
BATCH_CHECK_SECONDS = 30.0
REFUSAL_PAUSE_SECONDS = 5.0

HttpPost = Callable[[str, Dict[str, str], Dict[str, Any], float], Awaitable[Tuple[int, Any]]]


@dataclass
class AngelCredentials:
    client_id: str
    pin: str
    api_key: str
    totp_secret: str

    @classmethod
    def from_env(cls) -> Optional["AngelCredentials"]:
        client = os.getenv("ANGEL_ONE_CLIENT_ID")
        pin = os.getenv("ANGEL_ONE_PIN") or os.getenv("ANGEL_ONE_PASSWORD")
        key = os.getenv("ANGEL_ONE_API_KEY")
        totp = os.getenv("ANGEL_ONE_TOTP_SECRET") or os.getenv("ANGEL_ONE_TOTP_KEY")
        if not (client and pin and key and totp):
            return None
        return cls(client, pin, key, totp)


async def httpx_post(url: str, headers: Dict[str, str], body: Dict[str, Any], timeout: float) -> Tuple[int, Any]:
    import httpx          # lazy
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=min(timeout, 2.0))) as client:
        resp = await client.post(url, headers=headers, json=body)
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, None


def _parse_feed_time(raw: Any) -> Optional[str]:
    """Angel One's exchange timestamp (Indian time) as an ISO string, or None when it cannot be read."""
    if not raw or not isinstance(raw, str):
        return None
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d %b %Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(raw.strip(), fmt).replace(tzinfo=IST).isoformat()
        except ValueError:
            continue
    return None


def _number(raw: Any) -> Optional[float]:
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


class AngelQuoteClient:
    def __init__(self, token_lookup: Callable[[str], Optional[str]], cache: ValueCache, limiter: Any,
                 breaker: Optional[CircuitBreaker] = None, post: HttpPost = httpx_post,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 monotonic: Callable[[], float] = time.monotonic, sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 batch_running: Optional[Callable[[], bool]] = None, credentials: Optional[AngelCredentials] = None,
                 slot_wait_seconds: float = config.ANGEL_SLOT_WAIT_SECONDS, http_timeout: float = config.ANGEL_HTTP_TIMEOUT_SECONDS):
        self._lookup, self._cache, self._limiter = token_lookup, cache, limiter
        self.breaker = breaker or CircuitBreaker("angel_one", cache)
        self._post, self._clock, self._mono, self._sleep = post, clock, monotonic, sleeper
        self._batch_running, self._creds = batch_running, credentials
        self._slot_wait, self._http_timeout = slot_wait_seconds, http_timeout
        self._jwt: Optional[str] = None
        self._login_lock = asyncio.Lock()
        self._tokens: Dict[str, Tuple[float, Optional[str]]] = {}
        self._batch_seen: Tuple[float, bool] = (-1e9, False)
        self._paused_until = 0.0
        self.http_calls = 0              # requests actually issued (login and quote), for tests and the usage report

    # ------------------------------------------------------------------ public
    def configured(self) -> bool:
        """True when Angel One credentials are present (checked by name only; no value is read out or logged)."""
        return (self._creds or AngelCredentials.from_env()) is not None

    async def quote(self, symbol: str) -> LiveQuote:
        key = f"quote:{symbol}"
        cached = await self._cache.get(key)
        if isinstance(cached, dict) and cached.get("price") is not None:
            return LiveQuote(symbol, float(cached["price"]), cached.get("prev_close"), cached["as_of"], cached.get("source", "live:angel_one"))
        if not await self.breaker.allow():
            raise ProviderUnavailable("circuit_open")
        exchange, token = await self._instrument(symbol)
        creds = self._creds or AngelCredentials.from_env()
        if creds is None:
            raise ProviderUnavailable("angel_not_configured")
        try:
            result = await self._fetch(creds, exchange, token)
        except ProviderUnavailable as e:
            if e.code in ("angel_unreachable", "angel_http_error", "angel_login_failed", "angel_refused", "angel_bad_response"):
                await self.breaker.failure()
            raise
        await self.breaker.success()
        price, prev, as_of = result
        out = LiveQuote(symbol, price, prev, as_of)
        await self._cache.set(key, {"price": price, "prev_close": prev, "as_of": as_of, "source": out.source}, quote_ttl_seconds(self._clock()))
        return out

    # ------------------------------------------------------------------ instrument token
    async def _instrument(self, symbol: str) -> Tuple[str, str]:
        if symbol in INDEX_TOKENS:
            return INDEX_TOKENS[symbol]
        hit = self._tokens.get(symbol)
        now = self._mono()
        if hit and hit[0] > now:
            token = hit[1]
        else:
            try:
                token = await asyncio.to_thread(self._lookup, symbol)
            except Exception as e:   # noqa: BLE001
                logger.warning("quote token lookup failed: %s", type(e).__name__)
                raise ProviderUnavailable("token_lookup_failed") from e
            self._tokens[symbol] = (now + TOKEN_CACHE_SECONDS, token)
        if not token:
            raise ProviderUnavailable("no_instrument_token")
        return "NSE", str(token)

    # ------------------------------------------------------------------ chat-lane rate slot
    async def _batch_active(self) -> bool:
        if self._batch_running is None:
            return False
        now = self._mono()
        if now - self._batch_seen[0] < BATCH_CHECK_SECONDS:
            return self._batch_seen[1]
        try:
            active = bool(await asyncio.to_thread(self._batch_running))
        except Exception as e:   # noqa: BLE001  -- unknown: take the cautious (lower) rate
            logger.warning("batch status read failed: %s", type(e).__name__)
            active = True
        self._batch_seen = (now, active)
        return active

    async def _slot(self) -> None:
        """One request slot from the chat lane's token bucket (1 per window; the window is 1 s, or 2 s while the batch runs)."""
        deadline = self._mono() + self._slot_wait
        while True:
            if self._mono() < self._paused_until:
                raise ProviderUnavailable("rate_limited")
            rps = config.ANGEL_CHAT_RPS_BATCH_RUNNING if await self._batch_active() else config.ANGEL_CHAT_RPS
            window = 1.0 / rps
            now = self._clock().timestamp()
            bucket = int(now // window)
            try:
                count, _ = await self._limiter.hit(f"angel_chat:{window:g}:{bucket}", int(window) + 2)
            except Exception as e:   # noqa: BLE001
                logger.error("chat-lane limiter failed: %s", type(e).__name__)
                raise ProviderUnavailable("limiter_error") from e
            if count <= 1:
                return
            wait = (bucket + 1) * window - now
            if self._mono() + wait > deadline:
                raise ProviderUnavailable("rate_limited")
            await self._sleep(wait + 0.01)

    # ------------------------------------------------------------------ http
    def _headers(self, creds: AngelCredentials, jwt: Optional[str] = None) -> Dict[str, str]:
        h = {"Content-Type": "application/json", "Accept": "application/json", "X-UserType": "USER", "X-SourceID": "WEB",
             "X-ClientLocalIP": "127.0.0.1", "X-ClientPublicIP": "127.0.0.1", "X-MACAddress": "00-00-00-00-00-00", "X-PrivateKey": creds.api_key}
        if jwt:
            h["Authorization"] = f"Bearer {jwt}"
        return h

    async def _request(self, path: str, headers: Dict[str, str], body: Dict[str, Any]) -> Tuple[int, Any]:
        await self._slot()
        self.http_calls += 1
        try:
            return await self._post(BASE_URL + path, headers, body, self._http_timeout)
        except Exception as e:   # noqa: BLE001  -- no URL, header or body in the log
            logger.warning("Angel One request failed: %s", type(e).__name__)
            raise ProviderUnavailable("angel_unreachable") from e

    def _refused(self, status: int) -> bool:
        if status in (403, 429):
            self._paused_until = self._mono() + REFUSAL_PAUSE_SECONDS
            return True
        return False

    async def _login(self, creds: AngelCredentials) -> None:
        try:
            import pyotp         # lazy
            totp = pyotp.TOTP(creds.totp_secret).now()
        except Exception as e:   # noqa: BLE001
            raise ProviderUnavailable("angel_login_failed") from e
        status, body = await self._request(LOGIN_PATH, self._headers(creds), {"clientcode": creds.client_id, "password": creds.pin, "totp": totp})
        if self._refused(status):
            raise ProviderUnavailable("angel_refused")
        token = ((body or {}).get("data") or {}).get("jwtToken") if isinstance(body, dict) and body.get("status") else None
        if status != 200 or not token:
            raise ProviderUnavailable("angel_login_failed")
        self._jwt = token

    async def _fetch(self, creds: AngelCredentials, exchange: str, token: str) -> Tuple[float, Optional[float], str]:
        for attempt in (1, 2):
            if not self._jwt:
                async with self._login_lock:
                    if not self._jwt:
                        await self._login(creds)
            status, body = await self._request(QUOTE_PATH, self._headers(creds, self._jwt),
                                               {"mode": "FULL", "exchangeTokens": {exchange: [token]}})
            if self._refused(status):
                raise ProviderUnavailable("angel_refused")
            if status == 401 or (isinstance(body, dict) and body.get("errorcode") in ("AG8001", "AG8002", "AB8050", "AB8051")):
                self._jwt = None                      # the session expired: log in once more, then give up
                if attempt == 1:
                    continue
                raise ProviderUnavailable("angel_login_failed")
            break
        if status != 200 or not isinstance(body, dict) or not body.get("status"):
            raise ProviderUnavailable("angel_http_error" if status != 200 else "angel_bad_response")
        fetched = ((body.get("data") or {}).get("fetched")) or []
        if not fetched:
            raise ProviderUnavailable("no_quote")
        row = fetched[0]
        price = _number(row.get("ltp"))
        if price is None or price <= 0:
            raise ProviderUnavailable("angel_bad_response")
        prev = _number(row.get("close"))
        as_of = _parse_feed_time(row.get("exchFeedTime")) or _parse_feed_time(row.get("exchTradeTime")) or self._clock().astimezone(IST).isoformat()
        return price, (prev if prev and prev > 0 else None), as_of


# ====================================================================================== one client per process
@dataclass
class SharedLive:
    """The process's one Angel One live-quote client with its limiter (Key Value, else in-process) and value cache. The chat
    runtime (agent/chat_runtime.py) and the stock page's GET /stocks/{symbol}/live-price (routers/stocks.py; probability-scores.md
    rule 72e) both use this, so they share the quote cache key, the chat-lane rate slot, the circuit breaker and the login."""
    limiter: Any
    cache: Any
    quote: AngelQuoteClient


_shared: Optional[SharedLive] = None


def shared_live() -> SharedLive:
    """Built on first use, never at import; building opens no connection."""
    global _shared
    if _shared is None:
        from .limiter import build_limiter
        from .live_support import build_value_cache
        from .repo import SqlRepository
        repo = SqlRepository()
        limiter = build_limiter()
        cache = build_value_cache(limiter)
        _shared = SharedLive(limiter, cache, AngelQuoteClient(repo.angel_token, cache, limiter, CircuitBreaker("angel_one", cache),
                                                              batch_running=repo.batch_running_today))
    return _shared


def set_shared_live(value: Optional[SharedLive]) -> None:
    """Tests only: swap the process's shared client (None rebuilds it on next use)."""
    global _shared
    _shared = value
