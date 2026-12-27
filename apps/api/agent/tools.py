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
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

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
    "patterns": "patterns_not_built",
    "sector": "sector_data_not_built",
    "base_rates": "base_rates_not_built",
}

TOOL_LABELS = {
    "price": "Checking the latest price...",
    "scores": "Reading the Finwerse scores...",
    "probability": "Reading the scores card...",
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
    "trade_facts": "Reviewing your trade...",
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


def weekday_age(env: ToolEnv, as_of: Optional[str]) -> Optional[int]:
    """Whole weekdays (Mon-Fri; no holiday calendar) after `as_of` up to and including today. The daily batch runs on weekdays,
    so Friday's data read on Saturday or Sunday is 0 weekdays old, and read on Monday is 1."""
    if not as_of:
        return None
    try:
        d0 = date.fromisoformat(as_of[:10])
    except ValueError:
        return None
    today = env.today()
    n = (today - d0).days
    if n <= 0:
        return 0
    full, extra = divmod(n, 7)
    count = full * 5
    for k in range(1, extra + 1):
        if (d0 + timedelta(days=full * 7 + k)).weekday() < 5:
            count += 1
    return count


def freshness_weekdays(env: ToolEnv, as_of: Optional[str], stale_after_weekdays: float) -> str:
    """Freshness of daily-batch data: weekends do not age it (spec/capabilities/ask-ai-chatbot.md rule 12)."""
    age = weekday_age(env, as_of)
    return "stale" if age is not None and age > stale_after_weekdays else "fresh"


async def _read(fn: Callable[..., Any], *args: Any, timeout: Optional[float] = None) -> Any:
    return await asyncio.wait_for(asyncio.to_thread(fn, *args), config.DB_TOOL_TIMEOUT_SECONDS if timeout is None else timeout)


def _plain(v: Any) -> Any:
    """Plain Python values only. The price adjustment (services/price_adjustment.py) returns numpy numbers for a stock with an applied
    split or bonus, and the graph's checkpointer cannot store them ("Type is not msgpack serializable: numpy.float64"), which failed the
    turn for stocks such as HAL and GLENMARK (found 2026-12-23)."""
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if v is None or type(v) in (bool, str, int, float):      # exact types: numpy.float64 IS a float subclass, so isinstance would let it through
        return v
    item = getattr(v, "item", None)          # numpy scalars (float64, int64, bool_)
    if callable(item):
        try:
            return item()
        except (TypeError, ValueError):
            pass
    return v


def _result(tool: str, symbol: Optional[str], data: Dict[str, Any], status: str, as_of: Optional[str], source: str,
            t0: float, reads: int = 0, calls: int = 0, reason: Optional[str] = None) -> ToolResult:
    data = _plain(data)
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
    status = freshness_weekdays(env, as_of, config.STALE_PRICE_DAYS)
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
    status = freshness_weekdays(env, as_of, config.STALE_SCORES_DAYS)
    # Only FAILED (no current score) is old. RATE_LIMITED means the news provider's quota ran out: the technical score is
    # today's, sentiment shows "Not available" and safety uses stored company numbers (dated on their own card), so the
    # scores are not "older than usual" (owner 2026-12-22; matches rule 19 for ranked lists).
    if row.get("data_status") == "FAILED":
        status = "stale"
    if under_review:
        status = "under_review"
    return _result("scores", symbol, data, status, as_of, "stock_scores", t0, 3)


# ------------------------------------------------------------------------------------ the scores card
# The stock page's scores card (spec/capabilities/probability-scores.md rule 71 and "Which move row is shown"): ONE move row,
# chosen by the day's rank (top half: the rise row; bottom half: the fall row), except that a bottom-half stock whose rise
# row came true at least PROFIT_OVERRIDE_PTS more often than its fall row shows the rise. Must match
# apps/mobile/src/probability/lines.ts (PROFIT_OVERRIDE_PTS) so the chat and the stock page show the same row.
PROFIT_OVERRIDE_PTS = 7


MEDIUM_ACCURACY_BAR = 60      # 1.5 months: either side 60%+ -> the side with the higher accuracy (owner 2026-12-25)
LONG_RISE_SHARE = 0.2         # 6 months: only the top fifth always shows the rise (owner 2026-12-25)
# why the page shows its side, in words for the chat (codes stored as facts page_side_why_<period>)
SIDE_WHY = {1: "it ranks in the top half of today's stocks",
            2: "its rise reading came true clearly more often than its fall reading",
            3: "it ranks in the bottom half of today's stocks",
            4: "its rise reading came true more often, at 60 in 100 or more",
            5: "its fall reading came true more often, at 60 in 100 or more",
            6: "it ranks in the top fifth of today's stocks",
            7: "its rise reading came true at least as often as its fall reading",
            8: "its fall reading came true more often"}


def move_side_why(row: Dict[str, Any]) -> Tuple[Optional[str], Optional[int]]:
    """Which stored move row the scores card shows and why (a SIDE_WHY code), per period (owner 2026-12-25,
    research/probability-p3/row-choice-by-period.md; must match apps/mobile/src/probability/lines.ts moveSide):
    2 weeks: top half rise; bottom half fall unless the rise accuracy is 7+ points higher.
    1.5 months: either accuracy 60%+ -> the higher one; otherwise the 2-week rule.
    6 months: top 20% rise; everyone else fall unless the rise accuracy is equal or higher."""
    if row.get("mv_up_pct") is None or row.get("mv_dn_pct") is None:
        return None, None
    rank, total = row.get("score_rank"), row.get("rank_total")
    has = rank is not None and total is not None and total > 0
    share = rank / total if has else 0.0
    up_c, dn_c = row.get("mv_up_came_true"), row.get("mv_dn_came_true")
    both = up_c is not None and dn_c is not None

    def half_rule() -> Tuple[str, int]:
        if not (has and share > 0.5):
            return "rise", 1
        return ("rise", 2) if both and up_c - dn_c >= PROFIT_OVERRIDE_PTS else ("fall", 3)

    tf = row.get("timeframe")
    if tf == "medium":
        if both and up_c != dn_c and max(up_c, dn_c) >= MEDIUM_ACCURACY_BAR:
            return ("fall", 5) if dn_c > up_c else ("rise", 4)
        return half_rule()
    if tf == "long":
        if not has or share <= LONG_RISE_SHARE:
            return "rise", 6
        return ("rise", 7) if both and up_c >= dn_c else ("fall", 8)
    return half_rule()


def move_side(row: Dict[str, Any]) -> Optional[str]:
    """'rise' or 'fall': which stored move row the scores card shows; None when the row has no move numbers."""
    return move_side_why(row)[0]


def card_row(row: Dict[str, Any], side: Optional[str] = None) -> Dict[str, Any]:
    """One stored timeframe row reduced to what the scores card shows (a selection of stored numbers, nothing computed). `side` ('rise' or
    'fall') is set when the user asked about only that side; otherwise the stock page's rule chooses (move_side)."""
    page, why = move_side_why(row)     # why: a SIDE_WHY code, said in the chat when the user asks for the other side
    if side not in ("rise", "fall") or row.get("mv_up_pct") is None or row.get("mv_dn_pct") is None:
        side = page
    pre = "mv_up" if side == "rise" else "mv_dn"
    rank, total = row.get("score_rank"), row.get("rank_total")
    out = {"rank": rank, "total": total, "side": side, "page_side": page, "page_why": why,
           "beat_most": row.get("beats_most"), "beat_most_avg": row.get("beats_most_avg"),
           "beat_nifty": row.get("beat_nifty"), "beat_nifty_avg": row.get("beat_nifty_avg")}
    if side:
        out.update({"move_pct": row.get(f"{pre}_pct"), "move_conf": row.get("mv_conf") or 60, "came_true": row.get(f"{pre}_came_true"),
                    "lowest_year": row.get(f"{pre}_lowest_year"), "highest_year": row.get(f"{pre}_highest_year")})
    return out


async def tool_probability(env: ToolEnv, symbol: str, side: Optional[str] = None, **_: Any) -> ToolResult:
    """The stock's latest scores-card rows from the daily probability stage (stock_probability_daily). Read only."""
    t0 = time.perf_counter()
    got, under_review = await asyncio.gather(_read(env.repo.probability_rows, symbol), _review_status(env, symbol))
    if not got or not got.get("rows"):
        return _result("probability", symbol, {}, "missing", None, "stock_probability_daily", t0, 2, reason="no_probability_rows")
    as_of = ist_date(got["score_date"])
    rows = {r["timeframe"]: card_row(r, side) for r in got["rows"] if r.get("timeframe") in HORIZONS}
    if under_review:
        return _result("probability", symbol, {}, "under_review", as_of, "stock_probability_daily", t0, 2, reason="under_review")
    status = freshness_weekdays(env, as_of, config.STALE_SCORES_DAYS)
    return _result("probability", symbol, {"score_date": as_of, "rows": rows}, status, as_of, "stock_probability_daily", t0, 2)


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
    status = "under_review" if under_review else freshness_weekdays(env, as_of, config.STALE_INDICATORS_DAYS)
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


_LABEL_WORDS = {"positive": "Positive", "neutral": "Neutral", "negative": "Negative"}


def sentiment_label_word(label: Optional[str]) -> str:
    """sentiment-feed.md N3: a stored row's tone is its AI sentiment_label; no label (not yet re-scored, or scoring
    failed) is "Unscored", which the news_list chip shows as "unknown". The old polarity is never read."""
    return _LABEL_WORDS.get((label or "").strip().lower(), "Unscored")


async def tool_news(env: ToolEnv, symbol: str, **_: Any) -> ToolResult:
    """Stored news with a coverage note: 'no news stored for this stock' is not 'none exists'."""
    t0 = time.perf_counter()
    rows, tier = await asyncio.gather(_read(env.repo.news, symbol, 3), _read(env.repo.news_tier, symbol))
    if not rows:
        coverage = "not_collected_for_this_stock" if tier == 3 else "none_stored_for_this_stock"
        return _result("news", symbol, {"coverage": coverage}, "missing", None, "stock_news", t0, 2, reason=coverage)
    articles = [{"date": ist_date(r["date"]), "headline": r["headline"], "sentiment": sentiment_label_word(r.get("label")), "url": r.get("url")} for r in rows]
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
    return _result("portfolio", symbol, {"count": len(enriched), "holdings": enriched}, freshness_weekdays(env, as_of, config.STALE_PRICE_DAYS) if as_of else "stale",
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
    status = freshness_weekdays(env, as_of, config.STALE_SCORES_DAYS) if as_of else "stale"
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
    return _result("market", None, data, freshness_weekdays(env, as_of, config.STALE_PRICE_DAYS), as_of, q.source, t0, 0, 1)


# ------------------------------------------------------------------------------------ highest scores
async def tool_ranked(env: ToolEnv, horizons: Optional[List[str]] = None, **_: Any) -> ToolResult:
    """Today's highest stored overall scores per holding period. Only thinly traded stocks are left out (and stocks
    with no current score); funds and under-review stocks are listed (owner, 2026-12-21). Reads the stored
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
    return _result("ranked", None, {"lists": lists, "horizons": wanted}, freshness_weekdays(env, as_of, config.STALE_SCORES_DAYS) if as_of else "stale",
                   as_of, "stock_scores", t0, len(wanted) * 2)


# ------------------------------------------------------------------------------------ trade review (Impulse Analyzer)
IMPULSE_RIGHT_BUY_LEVEL = 80       # routers/analyzer.py: a good purchase has a technical score at or above this
IMPULSE_RIGHT_SELL_LEVEL = -80     # ... and a good sale at or below this (fixed absolute bands, impulse-analyzer.md)


async def tool_impulse(env: ToolEnv, symbol: Optional[str] = None, trade_id: Optional[str] = None, user_id: str = "",
                       tag: Optional[str] = None, extra_only: bool = False, compact: bool = False, **_: Any) -> ToolResult:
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
    # `extra_only`: the trade's own dates, prices and result are already facts of `trade_facts` (a trade review), so only the
    # analyzer's own contribution becomes facts; `tag` tells the trades of one review apart in fact ids.
    info = {**info, "tag": tag or None, "extra_only": bool(extra_only), "compact": bool(compact)}
    return _result("impulse", info.get("symbol") or symbol, info, "fresh", None, "impulse_analyzer", t0, 4)


async def tool_trade_facts(env: ToolEnv, symbol: Optional[str] = None, trade_id: Optional[str] = None, user_id: str = "",
                           compact: bool = False, tag: Optional[str] = None, **_: Any) -> ToolResult:
    """Deterministic facts about ONE of the caller's closed trades, profit or loss (ask-ai-chatbot.md rule 26, D2): the user's own
    saved dates, quantity and prices; days held and the holding bucket by days held; gain or loss in rupees and percent; the
    technical score of that bucket on the purchase and the sale date (stock_historical_scores, the Impulse Analyzer's own lookup);
    and how the sale price and the purchase price sat in the range of daily closes between the two dates (split-adjusted, rule
    13 basis). Only dates, percents and ratios of that range leave the tool, never adjusted high or low prices. For a stock under
    review the price-history facts (scores on the dates, range) are withheld; dates, quantity and the gain or loss from the user's
    own prices are still given. Read only; the trade must belong to `user_id` (from the verified login)."""
    t0 = time.perf_counter()
    if not user_id or not trade_id:
        return _result("trade_facts", symbol, {}, "missing", None, "portfolio_holdings", t0, reason="no_trade_chosen")
    sold = await _read(env.repo.holdings, user_id, "sold")
    t = next((x for x in sold if str(x["id"]) == str(trade_id)), None)
    if t is None or t.get("sold_price") is None or t.get("sold_date") is None:
        return _result("trade_facts", symbol, {}, "missing", None, "portfolio_holdings", t0, 1, reason="trade_not_found")
    sym = t["symbol"]
    qty = t.get("sold_quantity") or t["quantity"]
    buy_d, sell_d = calc._as_date(t["purchase_date"]), calc._as_date(t["sold_date"])
    days = calc.days_held(buy_d, sell_d)
    bucket = calc.score_bucket(days)
    data: Dict[str, Any] = {
        "symbol": sym, "tag": tag or None, "compact": bool(compact), "quantity": qty,
        "buy_date": buy_d.isoformat() if buy_d else None, "sell_date": sell_d.isoformat() if sell_d else None,
        "buy_price": t["avg_price"], "sell_price": t["sold_price"], "days_held": days,
        "holding_bucket": calc.holding_bucket(days), "score_bucket": bucket,
        "gain_loss_rs": calc.gain_loss(t["sold_price"], t["avg_price"], qty), "gain_loss_pct": calc.percent_change(t["sold_price"], t["avg_price"]),
        "history": None, "gap_codes": [],
    }
    reads = 1
    if await _review_status(env, sym):
        data["under_review"] = True
        data["gap_codes"].append("trade_history_under_review")
        return _result("trade_facts", sym, data, "fresh", None, "portfolio_holdings", t0, 2)
    data["under_review"] = False
    buy_score, sell_score, rows, groups = await asyncio.gather(
        _read(env.repo.score_on_date, sym, buy_d, bucket, timeout=6.0), _read(env.repo.score_on_date, sym, sell_d, bucket, timeout=6.0),
        _read(env.repo.candle_range, sym, buy_d, sell_d, timeout=6.0), _read(env.repo.applied_groups, sym), return_exceptions=True)
    reads += 5
    hist: Dict[str, Any] = {"buy_score": None, "buy_score_date": None, "sell_score": None, "sell_score_date": None,
                            "range_capture_pct": None, "purchase_position_pct": None, "high_close_date": None, "low_close_date": None, "closes_read": 0}
    for key, res in (("buy", buy_score), ("sell", sell_score)):
        if isinstance(res, Exception):
            data["gap_codes"].append("trade_scores_unreadable")
        elif res is not None:
            hist[f"{key}_score"], hist[f"{key}_score_date"] = res["value"], res.get("date")
    if not isinstance(buy_score, Exception) and not isinstance(sell_score, Exception) and (buy_score is None or sell_score is None):
        data["gap_codes"].append("trade_scores_not_stored")
    if isinstance(rows, Exception) or isinstance(groups, Exception):
        data["gap_codes"].append("trade_price_range_unreadable")
    else:
        series = list(rows)
        if groups:
            from services import price_adjustment as pa
            series = list(pa.adjust_candle_rows(series, groups))     # prices on today's share basis, like all price history
        closes = [(calc._as_date(ist_date(r[0])), float(r[4])) for r in series if r[4] is not None]
        hist["closes_read"] = len(closes)
        if len(closes) >= 2:
            hi, lo = max(closes, key=lambda c: c[1]), min(closes, key=lambda c: c[1])
            # The user's own saved prices are on the basis of their own dates: bring each to the same share basis as the series.
            sale_adj = float(t["sold_price"]) * calc.cumulative_factor(sell_d, groups or [])
            buy_adj = float(t["avg_price"]) * calc.cumulative_factor(buy_d, groups or [])
            if calc.outside_range(sale_adj, lo[1], hi[1]) or calc.outside_range(buy_adj, lo[1], hi[1]):
                # A saved price outside the recorded range: no 0% / 100% clamp, no position figures (spec/agent.md trade review).
                hist["price_outside_range"] = True
                data["gap_codes"].append("trade_price_outside_range")
            else:
                hist["range_capture_pct"] = calc.position_in_range(sale_adj, lo[1], hi[1])
                hist["purchase_position_pct"] = calc.position_in_range(buy_adj, lo[1], hi[1])
                if hist["range_capture_pct"] is not None:
                    hist["high_close_date"], hist["low_close_date"] = hi[0].isoformat(), lo[0].isoformat()
        if hist["range_capture_pct"] is None and not hist.get("price_outside_range"):
            data["gap_codes"].append("trade_price_range_not_available")
    data["history"] = hist
    return _result("trade_facts", sym, data, "fresh", None, "portfolio_holdings", t0, reads)


# ------------------------------------------------------------------------------------ unavailable products
async def tool_unavailable(env: ToolEnv, kind: str, symbol: Optional[str] = None, **_: Any) -> ToolResult:
    t0 = time.perf_counter()
    return _result(kind, symbol, {}, "unavailable", None, "none", t0, reason=UNAVAILABLE_REASONS[kind])


ToolFn = Callable[..., Awaitable[ToolResult]]
TOOLS: Dict[str, ToolFn] = {
    "price": tool_price, "scores": tool_scores, "probability": tool_probability, "indicators": tool_indicators, "fundamentals": tool_fundamentals,
    "news": tool_news, "twitter": tool_twitter, "filings": tool_filings,
    "portfolio": tool_portfolio, "portfolio_health": tool_portfolio_health,
    "market": tool_market, "ranked": tool_ranked, "impulse": tool_impulse, "trade_facts": tool_trade_facts,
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
        return await TOOLS[tool](env, symbol=symbol, user_id=user_id, fast=fast, horizons=step.get("horizons"), trade_id=step.get("trade_id"),
                                    compact=step.get("compact"), tag=step.get("tag"), extra_only=step.get("extra_only"), side=step.get("side"))
    except asyncio.TimeoutError:
        return _result(tool, symbol, {}, "error", None, "database", t0, reason="timeout")
    except Exception as e:   # noqa: BLE001  -- degrade, log the type only
        logger.warning("tool %s failed: %s", tool, type(e).__name__)
        return _result(tool, symbol, {}, "error", None, "database", t0, reason=f"tool_failed:{type(e).__name__}")
