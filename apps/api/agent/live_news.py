"""Live news client for IndianAPI (spec/architecture.md "Request-time work policy" and ask-ai-chatbot.md C1, C2).

Implements the `LiveNewsClient` interface of agent/live.py. The chat lane is a separate, capped slice of the plan:
  * 950 calls per 30-day billing cycle (10% of the 10,000-call plan), counted in its OWN api_usage row
    `indianapi_chat` (period = the batch's current cycle start), never added to the batch's `indianapi` row. The
    count is an atomic conditional upsert, so the cap can never be exceeded however many processes call;
  * per user 3 live fetches a day, a global 4 per hour and a daily allowance of (remaining lane / days left), counted
    in the limiter (Key Value when configured); the per-user key holds a hash, never a raw id;
  * a cycle whose key is marked blocked by the batch (`indianapi_blocked`) is skipped at once (no call is made);
    a cycle that is over by date but not yet renewed by the batch is skipped too (the chat lane never probes);
  * results are cached per stock for 6 hours (an empty result too, so a quiet stock is not asked again);
  * a circuit breaker: 5 consecutive failures pause the provider for 120 s;
  * HTTP 401, 402, 403 and 429 mean the key is refused or the quota is used up: a labelled gap
    (`ProviderUnavailable("indianapi_http_<code>")`), and the answer tells the user news could not be refreshed;
  * this module never writes `stock_news`: the caller appends the returned items to the write-back queue, and the
    daily job validates and stores them (services/batch_processor.py).

The key is read from INDIANAPI_KEY at call time and never logged. `httpx` is imported on first use.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Protocol, Tuple

from . import config
from .live import CURRENT_USER, LiveNewsItem, ProviderUnavailable
from .live_support import CircuitBreaker, IST, ValueCache

logger = logging.getLogger(__name__)

BASE_URL = "https://stock.indianapi.in"
MAX_ITEMS = 5
HttpGet = Callable[[str, Dict[str, str], Dict[str, str], float], Awaitable[Tuple[int, Any]]]
REFUSED_STATUSES = (401, 402, 403, 429)


@dataclass
class CycleInfo:
    period: Optional[str]      # cycle start date YYYY-MM-DD of the batch's current IndianAPI cycle (None: none recorded)
    blocked: bool              # the batch marked this cycle's key as refused
    used: int                  # calls already counted in the chat lane row for this period


class ChatLaneStore(Protocol):
    """Synchronous (run in a worker thread). Production: SqlChatLaneStore; tests use a fake."""
    def cycle(self) -> CycleInfo: ...
    def reserve(self, period: str, cap: int) -> Optional[int]:
        """Count one call in the chat lane row if it is below `cap`; the new count, or None when the cap is reached."""


class SqlChatLaneStore:
    def __init__(self, session_factory: Optional[Callable[[], Any]] = None):
        self._factory = session_factory

    def _session(self):
        if self._factory is None:
            from database import SessionLocal     # lazy: needs DATABASE_URL
            self._factory = SessionLocal
        return self._factory()

    def cycle(self) -> CycleInfo:
        import models
        U = models.ApiUsage
        db = self._session()
        try:
            row = (db.query(U.period).filter(U.provider == "indianapi", U.period.like("____-__-__"))
                   .order_by(U.period.desc()).first())
            period = row[0] if row else None
            if period is None:
                return CycleInfo(None, False, 0)
            blocked = db.query(U.provider).filter(U.provider == "indianapi_blocked", U.period == period).first() is not None
            used = db.query(U.calls).filter(U.provider == config.INDIANAPI_CHAT_LANE, U.period == period).scalar() or 0
            return CycleInfo(period, blocked, int(used))
        finally:
            db.close()

    def reserve(self, period: str, cap: int) -> Optional[int]:
        """INSERT ... ON CONFLICT DO UPDATE SET calls = calls + 1 WHERE calls < cap RETURNING calls (atomic, committed alone)."""
        import models
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        U = models.ApiUsage
        stmt = (pg_insert(U).values(provider=config.INDIANAPI_CHAT_LANE, period=period, calls=1)
                .on_conflict_do_update(index_elements=["provider", "period"], set_={"calls": U.calls + 1}, where=U.calls < cap)
                .returning(U.calls))
        db = self._session()
        try:
            with db.begin():
                value = db.execute(stmt).scalar_one_or_none()
            return int(value) if value is not None else None
        finally:
            db.close()


async def httpx_get(url: str, headers: Dict[str, str], params: Dict[str, str], timeout: float) -> Tuple[int, Any]:
    import httpx          # lazy
    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=min(timeout, 2.0))) as client:
        resp = await client.get(url, headers=headers, params=params)
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, None


def _user_key(user_id: str) -> str:
    return hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:16]


def _to_dicts(items: List[LiveNewsItem]) -> List[Dict[str, Any]]:
    return [{"date": i.date, "headline": i.headline, "url": i.url, "polarity": i.polarity, "summary": i.summary, "company_name": i.company_name} for i in items]


def _from_dicts(raw: Any) -> List[LiveNewsItem]:
    out: List[LiveNewsItem] = []
    for r in raw if isinstance(raw, list) else []:
        if isinstance(r, dict) and r.get("headline") and r.get("url"):
            out.append(LiveNewsItem(str(r.get("date") or ""), r["headline"], r["url"], r.get("polarity"), r.get("summary") or "", r.get("company_name") or ""))
    return out


class IndianApiNewsClient:
    def __init__(self, store: ChatLaneStore, cache: ValueCache, limiter: Any, breaker: Optional[CircuitBreaker] = None,
                 get: HttpGet = httpx_get, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 api_key: Optional[Callable[[], Optional[str]]] = None, cycle_cap: int = config.INDIANAPI_CHAT_CYCLE_CAP,
                 http_timeout: float = config.INDIANAPI_HTTP_TIMEOUT_SECONDS):
        self._store, self._cache, self._limiter = store, cache, limiter
        self.breaker = breaker or CircuitBreaker("indianapi", cache)
        self._get, self._clock, self._cap, self._timeout = get, clock, cycle_cap, http_timeout
        self._key = api_key or (lambda: os.getenv("INDIANAPI_KEY"))
        self.http_calls = 0            # requests actually issued (for tests and the usage report)

    async def news(self, symbol: str) -> List[LiveNewsItem]:
        cache_key = f"live_news:{symbol}"
        cached = await self._cache.get(cache_key)
        if cached is not None:
            return _from_dicts(cached)
        if not self._key():
            raise ProviderUnavailable("indianapi_not_configured")
        if not await self.breaker.allow():
            raise ProviderUnavailable("circuit_open")
        today = self._clock().astimezone(IST).date()
        info: CycleInfo = await asyncio.to_thread(self._store.cycle)
        if info.period is None:
            raise ProviderUnavailable("cycle_unknown")
        if info.blocked:
            raise ProviderUnavailable("indianapi_blocked")
        start = date.fromisoformat(info.period)
        if today >= start + timedelta(days=config.INDIANAPI_CYCLE_DAYS):
            raise ProviderUnavailable("cycle_unknown")          # over by date but not yet renewed by the batch
        if info.used >= self._cap:
            raise ProviderUnavailable("chat_lane_exhausted")
        gates = await self._soft_gates(today, info, start)
        reserved = await asyncio.to_thread(self._store.reserve, info.period, self._cap)
        if reserved is None:
            raise ProviderUnavailable("chat_lane_exhausted")
        for key, ttl in gates:                                   # count the call against the soft limits only now that it will be issued
            try:
                await self._limiter.hit(key, ttl)
            except Exception:   # noqa: BLE001
                pass
        items = await self._request(symbol)
        await self._cache.set(cache_key, _to_dicts(items), config.NEWS_CACHE_SECONDS)
        return items

    # ------------------------------------------------------------------ soft limits (per user, per hour, per day)
    async def _soft_gates(self, today: date, info: CycleInfo, start: date) -> List[Tuple[str, int]]:
        local = self._clock().astimezone(IST)
        days_left = max(1, (start + timedelta(days=config.INDIANAPI_CYCLE_DAYS) - today).days)
        allowance = max(1, (self._cap - info.used) // days_left)
        checks: List[Tuple[str, int, int, str]] = []
        user = CURRENT_USER.get()
        if user:
            checks.append((f"indianapi_chat:user:{_user_key(user)}:{today.isoformat()}", 90000, config.INDIANAPI_CHAT_PER_USER_PER_DAY, "user_daily_cap"))
        checks.append((f"indianapi_chat:hour:{local.strftime('%Y%m%d%H')}", 3700, config.INDIANAPI_CHAT_GLOBAL_PER_HOUR, "hourly_cap"))
        checks.append((f"indianapi_chat:day:{today.isoformat()}", 90000, allowance, "daily_allowance"))
        out: List[Tuple[str, int]] = []
        for key, ttl, limit, code in checks:
            try:
                count, _ = await self._limiter.peek(key)
            except Exception as e:   # noqa: BLE001  -- an unreadable counter must not open the gate
                logger.error("indianapi chat-lane counter unreadable: %s", type(e).__name__)
                raise ProviderUnavailable("limiter_error") from e
            if count >= limit:
                raise ProviderUnavailable(code)
            out.append((key, ttl))
        return out

    # ------------------------------------------------------------------ the request
    async def _request(self, symbol: str) -> List[LiveNewsItem]:
        self.http_calls += 1
        try:
            status, body = await self._get(f"{BASE_URL}/stock", {"x-api-key": self._key() or ""}, {"name": symbol}, self._timeout)
        except Exception as e:   # noqa: BLE001  -- no URL or header in the log
            logger.warning("IndianAPI request failed: %s", type(e).__name__)
            await self.breaker.failure()
            raise ProviderUnavailable("indianapi_unreachable") from e
        if status in REFUSED_STATUSES:
            await self.breaker.failure()
            raise ProviderUnavailable(f"indianapi_http_{status}")
        if status != 200 or not isinstance(body, dict):
            await self.breaker.failure()
            raise ProviderUnavailable(f"indianapi_http_{status}" if status != 200 else "indianapi_bad_response")
        await self.breaker.success()
        return self._parse(symbol, body)

    def _parse(self, symbol: str, body: Dict[str, Any]) -> List[LiveNewsItem]:
        try:
            from services.news_rules import is_generic_market_wrap, resolve_article_url
            from services.scoring import validate_article_for_stock
        except Exception as e:   # noqa: BLE001
            logger.error("news relevance rules unavailable: %s", type(e).__name__)
            raise ProviderUnavailable("news_rules_unavailable") from e
        company = (body.get("companyName") or "").strip()
        items: List[LiveNewsItem] = []
        for raw in (body.get("recentNews") or []):
            if not isinstance(raw, dict):
                continue
            headline = (raw.get("headline") or "").strip()
            rel = (raw.get("url") or "").strip()
            if not headline or not rel or is_generic_market_wrap(headline):
                continue
            summary = (raw.get("summary") or "").strip()
            if not validate_article_for_stock({"title": headline, "content": summary, "symbols": []}, symbol, company):
                continue
            when = str(raw.get("date") or "") or self._clock().astimezone(IST).isoformat()     # a missing date is the fetch time, as the batch does
            items.append(LiveNewsItem(when, headline, resolve_article_url(rel), None, summary, company))
        items.sort(key=lambda i: i.date, reverse=True)
        return items[:MAX_ITEMS]
