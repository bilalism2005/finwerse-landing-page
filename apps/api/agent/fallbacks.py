"""Node 9 `fallbacks`: per data type, stored data (already tried by the tool), then a live fetch, then a
second source, then "missing" (spec/agent.md section 9). A live result that is worth keeping is only
APPENDED to the write-back queue; request code never writes market tables.

Stage 1 chains: price -> live quote; news -> live news (interface only, not built) -> Twitter as the
second source. Every attempt is recorded so the answer can say what was tried.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from . import calc, config
from .live import (LiveNewsClient, LiveQuoteClient, NoopWriteBackQueue, NullLiveNews, NullLiveQuote, ProviderUnavailable,
                   TwitterClient, WriteBackQueue)
from .repo import ist_date
from .schema import ToolResult
from .tools import ToolEnv, polarity_label, tool_twitter

logger = logging.getLogger(__name__)


@dataclass
class FallbackEnv:
    tools: ToolEnv
    live_quote: LiveQuoteClient = field(default_factory=NullLiveQuote)
    live_news: LiveNewsClient = field(default_factory=NullLiveNews)
    queue: WriteBackQueue = field(default_factory=NoopWriteBackQueue)


def needs_fallback(res: Dict[str, Any]) -> bool:
    tool, status = res["tool"], res["status"]
    if tool == "price":
        return status in ("missing", "stale", "error", "under_review")
    if tool == "news":
        return status in ("missing", "error")
    return False


def _cap(fast: bool) -> float:
    return config.LIVE_FALLBACK_CAP_FAST_SECONDS if fast else config.LIVE_FALLBACK_CAP_SECONDS


async def _live_price(env: FallbackEnv, res: Dict[str, Any], fast: bool) -> Tuple[Optional[ToolResult], Dict[str, Any]]:
    t0 = time.perf_counter()
    symbol = res["symbol"]
    try:
        q = await asyncio.wait_for(env.live_quote.quote(symbol), _cap(fast))
    except ProviderUnavailable as e:
        return None, {"source": "live_quote", "outcome": "failed", "reason": e.code}
    except asyncio.TimeoutError:
        return None, {"source": "live_quote", "outcome": "failed", "reason": "timeout"}
    except Exception as e:   # noqa: BLE001  -- any client bug is a labelled gap, never a crashed turn
        logger.warning("live quote fallback failed: %s", type(e).__name__)
        return None, {"source": "live_quote", "outcome": "failed", "reason": f"error:{type(e).__name__}"}
    if res["status"] == "under_review":      # live quote only: nothing is taken from the stored candles
        prev, prev_date = q.prev_close, None
    else:
        prev = q.prev_close if q.prev_close is not None else (res["data"].get("close") if res["data"] else None)
        prev_date = res["data"].get("date") if res["data"] and q.prev_close is None else None
    data = {"close": q.price, "prev_close": prev, "change_pct": calc.percent_change(q.price, prev),
            "date": q.as_of[:10], "prev_date": prev_date, "adjusted": False}
    out = ToolResult("price", symbol, data, "fresh", q.as_of[:10], q.source,
                     {"db_reads": 0, "external_calls": 1, "ms": round((time.perf_counter() - t0) * 1000, 1)})
    return out, {"source": "live_quote", "outcome": "ok"}


async def _live_news(env: FallbackEnv, res: Dict[str, Any], fast: bool) -> Tuple[Optional[ToolResult], Dict[str, Any]]:
    t0 = time.perf_counter()
    symbol = res["symbol"]
    try:
        items = await asyncio.wait_for(env.live_news.news(symbol), _cap(fast))
    except ProviderUnavailable as e:
        return None, {"source": "live_news", "outcome": "failed", "reason": e.code}
    except asyncio.TimeoutError:
        return None, {"source": "live_news", "outcome": "failed", "reason": "timeout"}
    except Exception as e:   # noqa: BLE001
        logger.warning("live news fallback failed: %s", type(e).__name__)
        return None, {"source": "live_news", "outcome": "failed", "reason": f"error:{type(e).__name__}"}
    if not items:
        return None, {"source": "live_news", "outcome": "empty"}
    for it in items:
        # Only appended to the write-back queue: the daily job validates, scores and stores it (never stock_news from here).
        env.queue.append("news", it.url, {"symbol": symbol, "date": it.date, "headline": it.headline, "url": it.url,
                                          "summary": it.summary, "company_name": it.company_name})
    articles = [{"date": it.date[:10], "headline": it.headline, "sentiment": polarity_label(it.polarity), "url": it.url} for it in items[:3]]
    out = ToolResult("news", symbol, {"articles": articles, "count": len(articles), "coverage": "live"}, "fresh", articles[0]["date"],
                     "live:indianapi", {"db_reads": 0, "external_calls": 1, "ms": round((time.perf_counter() - t0) * 1000, 1)})
    return out, {"source": "live_news", "outcome": "ok"}


async def run_fallbacks(env: FallbackEnv, results: List[Dict[str, Any]], all_results: List[Dict[str, Any]], fast: bool) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Returns (updated results of this step, fallbacks_used). `all_results` is every result so far, to
    avoid repeating a second source that already answered."""
    updated: List[Dict[str, Any]] = []
    used: List[Dict[str, Any]] = []
    twitter_ok = any(r["tool"] == "twitter" and r["status"] == "fresh" and r["symbol"] == x["symbol"] for x in results for r in all_results)
    for res in results:
        if not needs_fallback(res):
            updated.append(res)
            continue
        entry: Dict[str, Any] = {"tool": res["tool"], "symbol": res["symbol"], "tried": [], "final": "missing"}
        replacement: Optional[ToolResult] = None
        if res["tool"] == "price":
            replacement, attempt = await _live_price(env, res, fast)
            entry["tried"].append(attempt)
        elif res["tool"] == "news":
            replacement, attempt = await _live_news(env, res, fast)
            entry["tried"].append(attempt)
            if replacement is None and not twitter_ok:
                try:
                    tw = await tool_twitter(env.tools, res["symbol"], fast=fast)
                except Exception as e:   # noqa: BLE001  -- the second source failing is a labelled gap too
                    logger.warning("twitter fallback failed: %s", type(e).__name__)
                    tw = None
                    entry["tried"].append({"source": "twitter", "outcome": "failed", "reason": f"error:{type(e).__name__}"})
                if tw is not None:
                    entry["tried"].append({"source": "twitter", "outcome": "ok" if tw.status == "fresh" else "failed", "reason": tw.reason})
                if tw is not None and tw.status == "fresh":
                    updated.append(tw.to_dict())
                    entry["final"] = "second_source"
        if replacement is not None:
            updated.append(replacement.to_dict())
            entry["final"] = "recovered"
        elif res["tool"] == "price" and res["status"] == "stale":
            updated.append(res)            # keep the stored price, labelled stale
            entry["final"] = "stored_stale"
        else:
            updated.append(res)
        used.append(entry)
    return updated, used
