"""The agent's tools (spec/agent.md section 9). Every tool returns a ToolResult
{data, status, as_of, source, cost}, takes the user id from the verified login (never from model
output), reads stored data only (no scoring logic here: scores come from the daily batch tables),
and runs its blocking reads in a worker thread so parallel tools truly overlap.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional

from . import calc, config
from .live import LiveQuoteClient, NullLiveQuote, NullTwitter, ProviderUnavailable, TwitterClient
from .repo import Repository, ist_date
from .schema import ToolResult

logger = logging.getLogger(__name__)

NEWS_POSITIVE = 0.15      # same cut-offs as services/tools.py tool_news_sentiment
NEWS_NEGATIVE = -0.15
NEWS_STALE_DAYS = 30
FILINGS_STALE_DAYS = 30
HORIZONS = ("short", "medium", "long")
SCORE_KINDS = ("overall", "technical", "safety", "sentiment")
INDICATOR_TIMEFRAMES = ("D", "W", "M")
PORTFOLIO_READ_CONCURRENCY = 8   # holdings read at the same time by tool_portfolio

UNAVAILABLE_REASONS = {
    "probability": "probability_scores_not_built",
    "patterns": "patterns_not_built",
    "sector": "sector_data_not_built",
    "base_rates": "base_rates_not_built",
}

TOOL_LABELS = {
    "price": "Checking the latest price...",
    "scores": "Reading the Finwerse scores...",
    "indicators": "Reading the technical indicators...",
    "fundamentals": "Reading the company numbers...",
    "news": "Reading recent news...",
    "twitter": "Checking recent chatter...",
    "filings": "Looking at recent filings...",
    "portfolio": "Reading your portfolio...",
    "portfolio_health": "Reading your portfolio health...",
    "market": "Checking the Nifty 50...",
    "ranked": "Reading today's highest scores...",
    "impulse": "Reviewing your trade...",
}


@dataclass
class ToolEnv:
    """Everything a tool needs, injected so tests can swap each piece."""
    repo: Repository
    clock: Callable[[], datetime]
    twitter: TwitterClient = field(default_factory=NullTwitter)
    live_quote: LiveQuoteClient = field(default_factory=NullLiveQuote)

    def today(self) -> date:
        return self.clock().date()


def age_days(env: ToolEnv, as_of: Optional[str]) -> Optional[int]:
    if not as_of:
        return None
    try:
        return (env.today() - date.fromisoformat(as_of[:10])).days
    except ValueError:
        return None


def freshness(env: ToolEnv, as_of: Optional[str], stale_after_days: float) -> str:
    age = age_days(env, as_of)
    return "stale" if age is not None and age > stale_after_days else "fresh"


async def _read(fn: Callable[..., Any], *args: Any, timeout: Optional[float] = None) -> Any:
    return await asyncio.wait_for(asyncio.to_thread(fn, *args), config.DB_TOOL_TIMEOUT_SECONDS if timeout is None else timeout)


def _result(tool: str, symbol: Optional[str], data: Dict[str, Any], status: str, as_of: Optional[str], source: str,
            t0: float, reads: int = 0, calls: int = 0, reason: Optional[str] = None) -> ToolResult:
    return ToolResult(tool, symbol, data, status, as_of, source,
                      {"db_reads": reads, "external_calls": calls, "ms": round((time.perf_counter() - t0) * 1000, 1)}, reason)


async def _review_status(env: ToolEnv, symbol: str) -> bool:
    flags = await _read(env.repo.review_flags, symbol)
    return bool(flags.get("quarantined") or flags.get("pending_rescore"))


# ------------------------------------------------------------------------------------ price
async def tool_price(env: ToolEnv, symbol: str, **_: Any) -> ToolResult:
    """Latest stored daily candle, with the previous close taken from the corporate-action adjusted
    series where an adjustment applies (price-adjustment.md)."""
    t0 = time.perf_counter()
    candles, under_review = await asyncio.gather(_read(env.repo.latest_candles, symbol, 6), _review_status(env, symbol))
    if under_review:
        # Rule 13 (owner, 2026-12-20): the stored candles ARE the price history of a stock under review, so no stored
        # close, previous close or change is returned. Only a live quote may answer (agent/fallbacks.py _live_price).
        return _result("price", symbol, {}, "under_review", None, "stock_candles", t0, 2, reason="under_review_live_only")
    if not candles:
        return _result("price", symbol, {}, "missing", None, "stock_candles", t0, 2, reason="no_candles")
    rows = list(reversed(candles))                       # oldest first
    groups = await _read(env.repo.applied_groups, symbol)
    adjusted_prev = False
    if groups:
        from services import price_adjustment as pa
        before = rows
        rows = list(pa.adjust_candle_rows(rows, groups))
        adjusted_prev = rows is not before and len(rows) > 1
    latest = rows[-1]
    prev = rows[-2] if len(rows) > 1 else None
    as_of = ist_date(latest[0])
    close = latest[4]
    prev_close = prev[4] if prev else None
    data = {"close": close, "prev_close": prev_close, "change_pct": calc.percent_change(close, prev_close),
            "date": as_of, "prev_date": ist_date(prev[0]) if prev else None, "adjusted": adjusted_prev,
            # Owner decision 2026-12-20: a stock held for split review is under review for everything
            # derived from its price history (previous close, change); today's quote stays readable.
            "history_under_review": False}
    status = freshness(env, as_of, config.STALE_PRICE_DAYS)
    return _result("price", symbol, data, status, as_of, "stock_candles", t0, 3)


# ------------------------------------------------------------------------------------ scores
async def tool_scores(env: ToolEnv, symbol: str, **_: Any) -> ToolResult:
    t0 = time.perf_counter()
    row, hist, under_review = await asyncio.gather(
        _read(env.repo.stock_score, symbol), _read(env.repo.hist_scores, symbol, 10), _review_status(env, symbol))
    if row is None:
        return _result("scores", symbol, {}, "missing", None, "stock_scores", t0, 3, reason="not_scored_yet")
    scores = {f"{k}_score_{h}": row.get(f"{k}_score_{h}") for k in SCORE_KINDS for h in HORIZONS}
    as_of = ist_date(row.get("computed_at"))
    data = {"scores": scores, "sector": row.get("sector"), "data_status": row.get("data_status"), "computed_at": as_of,
            "history": [{"date": ist_date(h["date"]), **{k: h.get(k) for k in ("technical_score_short", "technical_score_medium", "technical_score_long")}} for h in hist]}
    status = freshness(env, as_of, config.STALE_SCORES_DAYS)
    if row.get("data_status") not in (None, "SUCCESS"):
        status = "stale"
    if under_review:
        status = "under_review"
    return _result("scores", symbol, data, status, as_of, "stock_scores", t0, 3)


# ------------------------------------------------------------------------------------ indicators
async def tool_indicators(env: ToolEnv, symbol: str, **_: Any) -> ToolResult:
    t0 = time.perf_counter()
    rows = await asyncio.gather(*(_read(env.repo.indicators, symbol, tf) for tf in INDICATOR_TIMEFRAMES),
                                _review_status(env, symbol))
    under_review = rows[-1]
    by_tf = {tf: r for tf, r in zip(INDICATOR_TIMEFRAMES, rows[:-1]) if r}
    if not by_tf:
        return _result("indicators", symbol, {}, "missing", None, "stock_indicator_values", t0, 4, reason="no_indicator_values")
    data = {"timeframes": {tf: {**{k: v for k, v in r.items() if k != "date"}, "date": ist_date(r["date"])} for tf, r in by_tf.items()}}
    as_of = (data["timeframes"].get("D") or next(iter(data["timeframes"].values())))["date"]
    status = "under_review" if under_review else freshness(env, as_of, config.STALE_INDICATORS_DAYS)
    return _result("indicators", symbol, data, status, as_of, "stock_indicator_values", t0, 4)


# ------------------------------------------------------------------------------------ fundamentals
async def tool_fundamentals(env: ToolEnv, symbol: str, **_: Any) -> ToolResult:
    t0 = time.perf_counter()
    row = await _read(env.repo.fundamentals, symbol)
    if row is None:
        return _result("fundamentals", symbol, {}, "missing", None, "stock_fundamentals", t0, 1, reason="no_fundamentals")
    as_of = ist_date(row.get("updated_at"))
    data = {k: row.get(k) for k in ("period", "pe_ratio", "market_cap", "sales", "eps", "opm", "roce", "roe", "debt_to_equity", "fii_holding_pct")}
    return _result("fundamentals", symbol, data, freshness(env, as_of, config.STALE_FUNDAMENTALS_DAYS), as_of, "stock_fundamentals", t0, 1)


# ------------------------------------------------------------------------------------ news
def polarity_label(p: Optional[float]) -> str:
    if p is None:
        return "Unscored"
    return "Positive" if p > NEWS_POSITIVE else "Negative" if p < NEWS_NEGATIVE else "Neutral"


async def tool_news(env: ToolEnv, symbol: str, **_: Any) -> ToolResult:
    """Stored news with a coverage note: 'no news stored for this stock' is not 'none exists'."""
    t0 = time.perf_counter()
    rows, tier = await asyncio.gather(_read(env.repo.news, symbol, 3), _read(env.repo.news_tier, symbol))
    if not rows:
        coverage = "not_collected_for_this_stock" if tier == 3 else "none_stored_for_this_stock"
        return _result("news", symbol, {"coverage": coverage}, "missing", None, "stock_news", t0, 2, reason=coverage)
    articles = [{"date": ist_date(r["date"]), "headline": r["headline"], "sentiment": polarity_label(r.get("polarity")), "url": r.get("url")} for r in rows]
    as_of = articles[0]["date"]
    data = {"articles": articles, "count": len(articles), "coverage": "stored"}
    return _result("news", symbol, data, freshness(env, as_of, NEWS_STALE_DAYS), as_of, "stock_news", t0, 2)


# ------------------------------------------------------------------------------------ twitter (live)
async def tool_twitter(env: ToolEnv, symbol: str, fast: bool = False, **_: Any) -> ToolResult:
    t0 = time.perf_counter()
    cap = config.TWITTER_TIMEOUT_FAST_SECONDS if fast else config.TWITTER_TIMEOUT_SECONDS
    try:
        tweets = await asyncio.wait_for(env.twitter.search(symbol), cap)
    except ProviderUnavailable as e:
        return _result("twitter", symbol, {}, "error", None, "twitterapi.io", t0, 0, 1, reason=e.code)
    except asyncio.TimeoutError:
        return _result("twitter", symbol, {}, "error", None, "twitterapi.io", t0, 0, 1, reason="timeout")
    now = env.clock().date().isoformat()
    if not tweets:
        return _result("twitter", symbol, {"tweets": [], "count": 0}, "missing", now, "twitterapi.io", t0, 0, 1, reason="no_recent_tweets")
    return _result("twitter", symbol, {"tweets": tweets[:3], "count": len(tweets)}, "fresh", now, "twitterapi.io", t0, 0, 1)


# ------------------------------------------------------------------------------------ filings
async def tool_filings(env: ToolEnv, symbol: str, **_: Any) -> ToolResult:
    """Latest stored filings. Semantic search over filing text is a later stage."""
    t0 = time.perf_counter()
    rows = await _read(env.repo.filings, symbol, 2)
    if not rows:
        return _result("filings", symbol, {}, "missing", None, "corporate_filings", t0, 1, reason="no_filings_stored")
    items = [{"type": r["type"], "date": ist_date(r["date"]), "summary": r["summary"]} for r in rows]
    as_of = items[0]["date"]
    return _result("filings", symbol, {"filings": items}, freshness(env, as_of, FILINGS_STALE_DAYS), as_of, "corporate_filings", t0, 1)


# ------------------------------------------------------------------------------------ portfolio
async def tool_portfolio(env: ToolEnv, symbol: Optional[str] = None, user_id: str = "", **_: Any) -> ToolResult:
    """The caller's held positions (user id from the verified login). With `symbol`, only that holding."""
    t0 = time.perf_counter()
    if not user_id:
        return _result("portfolio", symbol, {}, "error", None, "portfolio_holdings", t0, reason="no_user")
    held = await _read(env.repo.holdings, user_id, "held")
    if symbol:
        held = [h for h in held if h["symbol"] == symbol]
    if not held:
        return _result("portfolio", symbol, {"count": 0, "holdings": []}, "missing", None, "portfolio_holdings", t0, 1,
                       reason="no_such_holding" if symbol else "empty_portfolio")
    # One concurrent read per holding, at most PORTFOLIO_READ_CONCURRENCY at a time: a large portfolio
    # fits the step timeout instead of costing (holdings x read time) one after another, and the
    # bound keeps it from queueing behind itself in the worker-thread pool.
    gate = asyncio.Semaphore(PORTFOLIO_READ_CONCURRENCY)

    async def one_holding(h: Dict[str, Any]):
        async with gate:
            candles, score, review = await asyncio.gather(
                _read(env.repo.latest_candles, h["symbol"], 1), _read(env.repo.stock_score, h["symbol"]), _review_status(env, h["symbol"]))
        return h, candles, score, review

    rows = await asyncio.gather(*(one_holding(h) for h in held))
    enriched: List[Dict[str, Any]] = []
    price_dates: List[str] = []
    for h, candles, score, review in rows:
        price = candles[0][4] if candles else None
        if candles:
            price_dates.append(ist_date(candles[0][0]))
        period = h["period"]
        overall = score.get(f"overall_score_{period}") if score else None
        enriched.append({
            "symbol": h["symbol"], "quantity": h["quantity"], "avg_price": h["avg_price"], "period": period,
            "current_price": price, "gain_loss_pct": calc.percent_change(price, h["avg_price"]),
            "overall_score": overall, "under_review": review,
        })
    as_of = max(price_dates) if price_dates else None
    return _result("portfolio", symbol, {"count": len(enriched), "holdings": enriched}, freshness(env, as_of, config.STALE_PRICE_DAYS) if as_of else "stale",
                   as_of, "portfolio_holdings", t0, 1 + 3 * len(held))


async def tool_portfolio_health(env: ToolEnv, user_id: str = "", **_: Any) -> ToolResult:
    """Portfolio Health for the three holding periods, from the existing service (stored scores, read only).
    Holdings of a stock under review (a split or other corporate action not yet processed) make the portfolio-level
    scores derive from scores that are held back, so the result is labelled `under_review` and says which holdings
    are the cause (ask-ai-chatbot.md rule 13)."""
    t0 = time.perf_counter()
    if not user_id:
        return _result("portfolio_health", None, {}, "error", None, "portfolio_health", t0, reason="no_user")
    outs = await asyncio.gather(*(_read(env.repo.portfolio_health, user_id, h) for h in HORIZONS))
    as_ofs = [ist_date(o.get("as_of")) for o in outs if o.get("as_of")]
    as_of = min(as_ofs) if as_ofs else None
    data = {h: o["health"] for h, o in zip(HORIZONS, outs)}
    if not data["short"].get("holdings"):
        return _result("portfolio_health", None, {}, "missing", None, "portfolio_health", t0, 3, reason="empty_portfolio")
    symbols = sorted({h["stock_symbol"] for h in data["short"]["holdings"]})
    flags = await asyncio.gather(*(_review_status(env, sym) for sym in symbols))
    under_review = [sym for sym, f in zip(symbols, flags) if f]
    data["under_review_symbols"] = under_review
    status = freshness(env, as_of, config.STALE_SCORES_DAYS) if as_of else "stale"
    if under_review:
        status = "under_review"
    return _result("portfolio_health", None, data, status, as_of, "portfolio_health", t0, 3 + len(symbols))


# ------------------------------------------------------------------------------------ market (Nifty 50)
async def tool_market(env: ToolEnv, fast: bool = False, **_: Any) -> ToolResult:
    """The Nifty 50 level from a live Angel One quote (token 99926000, through the same bounded, cached,
    circuit-broken quote client as the price fallback). Nifty history is not stored, so there is no trend: the
    builder adds the labelled gap `nifty_history_not_stored`. A failed quote is a labelled gap, never a guess."""
    t0 = time.perf_counter()
    cap = config.LIVE_FALLBACK_CAP_FAST_SECONDS if fast else config.LIVE_FALLBACK_CAP_SECONDS
    try:
        q = await asyncio.wait_for(env.live_quote.quote(config.NIFTY50_KEY), cap)
    except ProviderUnavailable as e:
        return _result("market", None, {}, "error", None, "live:angel_one", t0, 0, 1, reason=e.code)
    except asyncio.TimeoutError:
        return _result("market", None, {}, "error", None, "live:angel_one", t0, 0, 1, reason="timeout")
    as_of = q.as_of[:10]
    data = {"index": "Nifty 50", "level": q.price, "prev_close": q.prev_close, "change_pct": calc.percent_change(q.price, q.prev_close), "date": as_of}
    return _result("market", None, data, freshness(env, as_of, config.STALE_PRICE_DAYS), as_of, q.source, t0, 0, 1)


# ------------------------------------------------------------------------------------ highest scores
async def tool_ranked(env: ToolEnv, horizons: Optional[List[str]] = None, **_: Any) -> ToolResult:
    """Today's highest stored overall scores per holding period, for liquid, training-eligible stocks only (ETFs,
    stocks under a corporate-action review and stocks below the liquidity floor are left out). Reads the stored
    `stock_scores` of the daily job; nothing is computed here and no probability score is used (they do not exist yet,
    C3). The result is labelled `highest Finwerse scores, not recommendations` by the answer template."""
    t0 = time.perf_counter()
    wanted = [h for h in (horizons or HORIZONS) if h in HORIZONS] or list(HORIZONS)
    outs = await asyncio.gather(*(_read(env.repo.top_scores, h, config.RANKED_LIST_SIZE, config.RANKED_CANDIDATE_POOL, timeout=6.0) for h in wanted))
    lists: Dict[str, List[Dict[str, Any]]] = {}
    dates: List[str] = []
    for h, rows in zip(wanted, outs):
        lists[h] = [{"symbol": r["symbol"], "score": r["score"], "computed_at": ist_date(r.get("computed_at"))} for r in rows]
        dates += [d for d in (x["computed_at"] for x in lists[h]) if d]
    if not any(lists.values()):
        return _result("ranked", None, {"lists": lists}, "missing", None, "stock_scores", t0, len(wanted), reason="no_eligible_scores")
    as_of = min(dates) if dates else None
    return _result("ranked", None, {"lists": lists, "horizons": wanted}, freshness(env, as_of, config.STALE_SCORES_DAYS) if as_of else "stale",
                   as_of, "stock_scores", t0, len(wanted) * 2)


# ------------------------------------------------------------------------------------ trade review (Impulse Analyzer)
IMPULSE_RIGHT_BUY_LEVEL = 80       # routers/analyzer.py: a good purchase has a technical score at or above this
IMPULSE_RIGHT_SELL_LEVEL = -80     # ... and a good sale at or below this (fixed absolute bands, impulse-analyzer.md)


async def tool_impulse(env: ToolEnv, symbol: Optional[str] = None, trade_id: Optional[str] = None, user_id: str = "", **_: Any) -> ToolResult:
    """The Impulse Analyzer's existing evaluation of ONE of the caller's closed trades (read only, stored scores and
    candles, `routers.analyzer.evaluate_single_trade`). The trade must belong to `user_id` (from the verified login):
    another user's trade id finds nothing."""
    t0 = time.perf_counter()
    if not user_id or not trade_id:
        return _result("impulse", symbol, {}, "missing", None, "impulse_analyzer", t0, reason="no_trade_chosen")
    info = await _read(env.repo.impulse_trade, user_id, trade_id, timeout=6.0)
    if not info:
        return _result("impulse", symbol, {}, "missing", None, "impulse_analyzer", t0, 2, reason="trade_not_found")
    # No tool-level as-of date: the trade's own dates are facts, and the two score facts carry the date of the stored score.
    return _result("impulse", info.get("symbol") or symbol, info, "fresh", None, "impulse_analyzer", t0, 4)


# ------------------------------------------------------------------------------------ unavailable products
async def tool_unavailable(env: ToolEnv, kind: str, symbol: Optional[str] = None, **_: Any) -> ToolResult:
    t0 = time.perf_counter()
    return _result(kind, symbol, {}, "unavailable", None, "none", t0, reason=UNAVAILABLE_REASONS[kind])


ToolFn = Callable[..., Awaitable[ToolResult]]
TOOLS: Dict[str, ToolFn] = {
    "price": tool_price, "scores": tool_scores, "indicators": tool_indicators, "fundamentals": tool_fundamentals,
    "news": tool_news, "twitter": tool_twitter, "filings": tool_filings,
    "portfolio": tool_portfolio, "portfolio_health": tool_portfolio_health,
    "market": tool_market, "ranked": tool_ranked, "impulse": tool_impulse,
}


async def run_step(env: ToolEnv, step: Dict[str, Any], user_id: str, fast: bool) -> ToolResult:
    """One planned tool call; a failure becomes an error result, never an exception (rule: a tool
    error is a labelled gap)."""
    tool = step["tool"]
    symbol = step.get("symbol")
    t0 = time.perf_counter()
    try:
        if tool in UNAVAILABLE_REASONS:
            return await tool_unavailable(env, tool, symbol)
        return await TOOLS[tool](env, symbol=symbol, user_id=user_id, fast=fast, horizons=step.get("horizons"), trade_id=step.get("trade_id"))
    except asyncio.TimeoutError:
        return _result(tool, symbol, {}, "error", None, "database", t0, reason="timeout")
    except Exception as e:   # noqa: BLE001  -- degrade, log the type only
        logger.warning("tool %s failed: %s", tool, type(e).__name__)
        return _result(tool, symbol, {}, "error", None, "database", t0, reason=f"tool_failed:{type(e).__name__}")
