import asyncio
import hashlib
import json
import logging
import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import cast, Float, or_, case, func
from sqlalchemy.orm import Session
from database import get_db
import auth
import models
from services import probability_levels
from services.liquidity import liquid_symbols
from services.stock_aliases import load_curated_file

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/stocks", tags=["stocks"])

@router.get("/top")
def get_top_stocks(
    score_type: str = Query(..., regex="^(overall|technical|safety|sentiment)$"),
    timeframe: str = Query(..., regex="^(short|medium|long)$"),
    limit: int = 10,
    liquid: bool = False,
    db: Session = Depends(get_db)
):
    column_name = f"{score_type}_score_{timeframe}"
    if not hasattr(models.StockScore, column_name):
        raise HTTPException(status_code=400, detail="Invalid combination of score_type and timeframe")
        
    order_col = getattr(models.StockScore, column_name)

    # Only select the columns actually used by the response instead of the
    # full ORM object.
    query = db.query(models.StockScore.stock_symbol, order_col, models.StockScore.sector)

    # Exclude "Not Available" for sentiment sorting
    if score_type == "sentiment":
        query = query.filter(order_col != "Not Available")

    # Postgres defaults to NULLS FIRST on DESC, which would float stocks with
    # a missing/unscored value (RATE_LIMITED/FAILED for the day) to the very
    # top of the ranked list -- the opposite of the intended behavior.
    wanted = limit
    if liquid:
        # a shown list (home screen): leave out thinly traded stocks; search's full score map does not ask for this
        wanted = min(limit, 50)          # the route needs no login: a shown list is never long
        limit = max(wanted * 20, 200)
        query = query.filter(models.StockScore.data_status != "FAILED")     # no current score, as in the chat's list

    if score_type == "sentiment":
        # sentiment_score_* is a String column (to also hold "Not Available"),
        # so a plain ORDER BY sorts the remaining numeric strings lexically
        # (e.g. "95" > "100"). Cast to Integer for correct numeric ordering.
        stocks = query.order_by(cast(order_col, Float).desc().nullslast()).limit(limit).all()
    else:
        stocks = query.order_by(order_col.desc().nullslast()).limit(limit).all()

    if liquid:
        listed = liquid_symbols(db, [row[0] for row in stocks])
        # The home list shows company stocks only (owner 2026-12-22): ETFs such as LIQUIDBEES are left out.
        etfs = {r[0] for r in db.query(models.SymbolMapping.stock_symbol).filter(
            models.SymbolMapping.stock_symbol.in_([row[0] for row in stocks]),
            models.SymbolMapping.instrument_type == "etf").all()}
        stocks = [row for row in stocks if row[0] in listed and row[0] not in etfs][:wanted]

    return [{
        "symbol": row[0],
        "score": row[1],
        "sector": row[2]
    } for row in stocks]


# ------------------------------------------------------------------ the Home top 10 by rank (probability-scores.md rule 73)
# A one-segment path: it cannot collide with the two-segment /{symbol}/... routes below.
TOP_RANKED_SIZE = 10
TOP_RANKED_CANDIDATES = 50          # the bounded candidate set the liquidity check runs over (spec/api.md)
TOP_RANKED_CACHE_SECONDS = 600
TOP_RANKED_EMPTY_CACHE_SECONDS = 60
_top_ranked_cache: dict = {}


def top_ranked_statement(timeframe: str):
    """The ONE SQL statement of GET /stocks/top-ranked: a header row (latest score_date, horizon_days, MAX(rank_total)) LEFT JOINed
    to the 50 best-ranked limited_history = false candidates of that date, each with its liquidity flag (services/liquidity.py rule),
    its base close (probability_levels.base_close_column) and its company name. With no rows at all it gives one row of nulls."""
    from sqlalchemy import false, select, true
    from services.liquidity import liquid_flag_columns

    T, SM = models.StockProbabilityDaily, models.SymbolMapping
    latest = select(func.max(T.score_date)).where(T.timeframe == timeframe).scalar_subquery()
    on_latest = (T.timeframe == timeframe, T.score_date == latest)
    hdr = select(latest.label("score_date"),
                 select(func.max(T.horizon_days)).where(*on_latest).scalar_subquery().label("horizon_days"),
                 select(func.max(T.rank_total)).where(*on_latest).scalar_subquery().label("rank_total")).subquery("hdr")
    cand = (select(T.stock_symbol, T.score_rank, T.mv_up_pct, T.mv_conf, T.limited_history,
                   probability_levels.base_close_column(T).label("base_close"))
            .where(*on_latest, T.limited_history == false())
            .order_by(T.score_rank.asc().nullslast(), T.stock_symbol)
            .limit(TOP_RANKED_CANDIDATES)
            .cte("cand"))
    liq, liquid = liquid_flag_columns(cand)
    return (select(hdr.c.score_date, hdr.c.horizon_days, hdr.c.rank_total, cand.c.stock_symbol, cand.c.score_rank,
                   cand.c.mv_up_pct, cand.c.mv_conf, cand.c.limited_history, cand.c.base_close, SM.company_name,
                   liquid.label("liquid"))
            .select_from(hdr.outerjoin(cand, true())
                         .outerjoin(liq, liq.c.sym == cand.c.stock_symbol)
                         .outerjoin(SM, SM.stock_symbol == cand.c.stock_symbol))
            .order_by(cand.c.score_rank.asc().nullslast(), cand.c.stock_symbol))


def _rank_key(r):
    return (r.score_rank is None, r.score_rank if r.score_rank is not None else 0, r.stock_symbol)


def build_top_ranked(timeframe: str, rows) -> dict:
    """Rule 73b-c, e, h from the statement's rows: keep liquid, not limited-history candidates; the 10 best score_rank (tie: symbol
    A-Z); then order by mv_up_pct highest first (tie: better rank; null mv_up_pct last). up_price from the shared level function."""
    rows = list(rows)
    head = rows[0] if rows else None
    score_date = getattr(head, "score_date", None)
    picked = sorted((r for r in rows if r.stock_symbol is not None and r.liquid and not r.limited_history), key=_rank_key)
    picked = picked[:TOP_RANKED_SIZE]
    picked.sort(key=lambda r: (r.mv_up_pct is None, -(r.mv_up_pct or 0.0), _rank_key(r)))
    items = []
    for r in picked:
        base = probability_levels.base_fields(r.base_close, score_date)["base_close"]
        items.append({
            "symbol": r.stock_symbol,
            "name": r.company_name,
            "score_rank": r.score_rank,
            "base_close": base,
            "up_pct": r.mv_up_pct,
            "up_price": probability_levels.levels(base, r.mv_up_pct, None)[0],   # rule 72c: the one shared level function
            "mv_conf": r.mv_conf,
        })
    confs = {i["mv_conf"] for i in items}
    return {
        "timeframe": timeframe,
        "horizon_days": getattr(head, "horizon_days", None),
        "score_date": score_date.isoformat() if score_date is not None else None,
        "mv_conf": next(iter(confs)) if len(confs) == 1 else None,      # rule 73e: the shared value, else null
        "rank_total": getattr(head, "rank_total", None),
        "items": items,
    }


@router.get("/top-ranked")
def get_top_ranked(timeframe: str = Query(..., regex="^(short|medium|long)$"), db: Session = Depends(get_db)):
    """The Home top 10 for one period (spec/api.md GET /stocks/top-ranked; probability-scores.md rule 73). No login. A plain read of
    batch-owned tables in one SQL statement; the only request-time work is the rule 72c level arithmetic and the liquidity filter.
    Writes nothing. Kept in memory for 10 minutes per timeframe (an empty answer for 1 minute)."""
    now = time.monotonic()
    hit = _top_ranked_cache.get(timeframe)
    if hit and hit[0] > now:
        return hit[1]
    body = build_top_ranked(timeframe, db.execute(top_ranked_statement(timeframe)).all())
    ttl = TOP_RANKED_CACHE_SECONDS if body["items"] else TOP_RANKED_EMPTY_CACHE_SECONDS
    _top_ranked_cache[timeframe] = (now + ttl, body)
    return body


@router.get("/search")
def search_stocks(
    q: str = Query(..., min_length=2),
    timeframe: str = Query(..., regex="^(short|medium|long)$"),
    db: Session = Depends(get_db)
):
    # Escape LIKE wildcards so the user's text is matched literally.
    escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    column_name = f"overall_score_{timeframe}"
    overall_col = getattr(models.StockScore, column_name)
    SM = models.SymbolMapping

    # Only select the columns actually used by the response. Left join so a
    # stock with no symbol_mapping row is still found by ticker.
    stocks = (
        db.query(models.StockScore.stock_symbol, overall_col, SM.company_name)
        .outerjoin(SM, SM.stock_symbol == models.StockScore.stock_symbol)
        .filter(or_(
            models.StockScore.stock_symbol.ilike(pattern, escape="\\"),
            SM.company_name.ilike(pattern, escape="\\"),
            SM.aliases.ilike(pattern, escape="\\"),
        ))
        .order_by(
            case((models.StockScore.stock_symbol.ilike(f"{escaped}%", escape="\\"), 0), else_=1),
            overall_col.desc().nullslast(),
            models.StockScore.stock_symbol,
        )
        .limit(10)
        .all()
    )

    return [{
        "symbol": row[0],
        "overall_score": row[1],
        "company_name": row[2]
    } for row in stocks]

# Static name index for on-device search (spec/capabilities/stock-search.md).
# Must be registered before "/{symbol}/score" -- different segment count, so no
# collision either way, but kept adjacent to /search for clarity.
SEARCH_INDEX_SCHEMA = 1
SEARCH_INDEX_CACHE_SECONDS = 300
_search_index_cache = {"at": 0.0, "body": None, "etag": None}


def _parse_aliases(raw, symbol):
    if not raw:
        return []
    try:
        val = json.loads(raw)
        if isinstance(val, list):
            return [str(a) for a in val]
    except ValueError:
        pass
    logger.warning(f"search-index: malformed aliases for {symbol}; treating as empty")
    return []


def _curated_priorities() -> dict:
    """{SYMBOL: priority} from the checked-in curated file (static config, not a
    computation). A missing/malformed file means no priorities, logged."""
    try:
        return load_curated_file()[1]
    except Exception as e:
        logger.warning(f"search-index: curated priorities unavailable ({e}); using 0")
        return {}


def build_search_index_body(rows, priorities=None) -> bytes:
    """rows: iterable of (symbol, company_name, aliases_text, news_tier).
    Tuple: [symbol, name|null, aliases[], tier, priority]; priority (int, default
    0, higher ranks first among equal match tiers) is per symbol. Clients must
    accept 4-element tuples as priority 0."""
    priorities = priorities if priorities is not None else {}
    items = [
        [sym, name, _parse_aliases(aliases, sym), tier, priorities.get(sym, 0)]
        for sym, name, aliases, tier in sorted(rows, key=lambda r: r[0])
    ]
    return json.dumps(
        {"schema": SEARCH_INDEX_SCHEMA, "items": items}, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")


def search_index_etag(body: bytes) -> str:
    return '"' + hashlib.sha1(body).hexdigest() + '"'


def _etag_matches(header: str, etag: str) -> bool:
    if not header:
        return False
    tags = [t.strip() for t in header.split(",")]
    return "*" in tags or any(t == etag or t == "W/" + etag for t in tags)


@router.get("/search-index")
def get_search_index(request: Request, db: Session = Depends(get_db)):
    now = time.monotonic()
    cache = _search_index_cache
    if cache["body"] is None or now - cache["at"] > SEARCH_INDEX_CACHE_SECONDS:
        SM = models.SymbolMapping
        # Static read of symbol_mapping only: no stock_scores, no computation.
        rows = db.query(SM.stock_symbol, SM.company_name, SM.aliases, SM.news_tier).all()
        body = build_search_index_body(rows, _curated_priorities())
        cache.update(at=now, body=body, etag=search_index_etag(body))

    headers = {
        "ETag": cache["etag"],
        "Cache-Control": "public, max-age=3600, stale-while-revalidate=86400",
    }
    if _etag_matches(request.headers.get("if-none-match", ""), cache["etag"]):
        return Response(status_code=304, headers=headers)
    return Response(content=cache["body"], media_type="application/json", headers=headers)

PROB_FIELDS = ("timeframe", "horizon_days", "model_score", "score_fifth", "beats_most", "nifty_fifth", "beat_nifty",
               "beat_nifty_avg", "went_up", "went_up_big", "fell_big", "usual_move_pct", "usual_loss_pct", "confidence",
               "shadow", "limited_history", "model_version", "score_rank", "rank_total", "score_group", "nifty_group",
               "beats_most_avg", "went_up_avg", "went_up_big_avg", "usual_loss_avg_pct", "groups_version", "up_model",
               "down_model", "dir_shown", "dir_n", "dir_came_true", "dir_cases", "dir_lowest_year", "dir_highest_year",
               "touch_pct", "tup_n", "tup_came_true", "tup_lowest_year", "tup_highest_year", "tdn_n", "tdn_came_true",
               "tdn_lowest_year", "tdn_highest_year", "mv_conf", "mv_up_pct", "mv_up_came_true", "mv_up_lowest_year",
               "mv_up_highest_year", "mv_dn_pct", "mv_dn_came_true", "mv_dn_lowest_year", "mv_dn_highest_year")


# The rows change once a day (the 3:45 PM IST batch), so each stock's answer is kept in memory for a few minutes: the stock
# screen opened again is answered without a database round trip (owner 2026-12-24: the card loaded slower than the scores).
PROB_CACHE_SECONDS = 600
PROB_CACHE_MAX = 5000
_prob_cache: dict = {}


@router.get("/{symbol}/probability")
def get_stock_probability(symbol: str, db: Session = Depends(get_db)):
    """The stock's latest stored probability rows, one per timeframe (spec/capabilities/probability-scores.md rule 62).
    A plain read of the daily batch's table; nothing is computed here. 404 when the stock has no rows yet. One query
    (the latest date as a sub-query), and a 10-minute in-memory copy per stock."""
    sym = symbol.upper()
    now = time.monotonic()
    hit = _prob_cache.get(sym)
    if hit and hit[0] > now:
        if hit[1] is None:
            raise HTTPException(status_code=404, detail="No probability scores for this stock yet")
        return hit[1]
    T = models.StockProbabilityDaily
    latest = db.query(func.max(T.score_date)).filter(T.stock_symbol == sym).scalar_subquery()
    # rule 72b: the stored daily close on the row's own score_date, read in the same query as the rows
    got = db.query(T, probability_levels.base_close_column(T).label("base_close")).filter(T.stock_symbol == sym, T.score_date == latest).all()
    if len(_prob_cache) >= PROB_CACHE_MAX:
        _prob_cache.clear()
    if not got:
        _prob_cache[sym] = (now + 60, None)       # a stock with no rows yet is asked again after a minute
        raise HTTPException(status_code=404, detail="No probability scores for this stock yet")
    rows = [g[0] for g in got]
    base = probability_levels.base_fields(got[0][1], rows[0].score_date)
    order = {"short": 0, "medium": 1, "long": 2}

    def one(r):
        out = {f: getattr(r, f) for f in PROB_FIELDS}
        out.update(probability_levels.row_levels(base["base_close"], out))   # rule 72c: the one shared level function
        return out

    body = {
        "symbol": sym,
        "score_date": rows[0].score_date.isoformat(),
        **base,
        "timeframes": [one(r) for r in sorted(rows, key=lambda r: order.get(r.timeframe, 9))],
    }
    _prob_cache[sym] = (now + PROB_CACHE_SECONDS, body)
    return body


# ---------------------------------------------------------------------------------- the on-tap live price (rule 72e)
LIVE_PRICE_UNAVAILABLE = "Live price is not available right now."
LIVE_PRICE_NO_STORE = {"Cache-Control": "private, no-store"}
_LIVE_NOT_CONFIGURED_CODES = {"angel_not_configured"}


def _live_error(status: int, code: str, message: str, headers: Optional[dict] = None) -> JSONResponse:
    return JSONResponse(status_code=status, content={"code": code, "message": message}, headers={**LIVE_PRICE_NO_STORE, **(headers or {})})


def _live_log(sym: str, outcome: str, t0: float, cache_hit: Optional[bool] = None) -> None:
    # symbol, outcome code, latency, cache hit; never the user's token
    logger.info("live-price symbol=%s outcome=%s ms=%.0f cache_hit=%s", sym, outcome, (time.perf_counter() - t0) * 1000, cache_hit)


def _live_shared():
    from agent.live_quote import shared_live
    return shared_live()


@router.get("/{symbol}/live-price")
async def get_stock_live_price(symbol: str, db: Session = Depends(get_db), user_id: str = Depends(auth.get_current_user)):
    """ONE live price for the stock on the stock page, fetched only when the user taps "Check the live price" (spec/api.md,
    probability-scores.md rule 72e; the one request-time live fetch outside Ask AI, platform rule 5 as changed 2027-01-02).
    Reuses Ask AI's Angel One client (agent/live_quote.py: the same quote cache, chat-lane rate slot, circuit breaker and
    credentials) under a 4 s cap and a per-user limit. Writes nothing and recomputes nothing."""
    from agent import chat_config
    from agent.chat_gate import hash_key
    from agent.live import ProviderUnavailable
    from agent.live_support import IST, market_is_open

    t0 = time.perf_counter()
    sym = symbol.upper()
    if not chat_config.stock_live_price_enabled():
        _live_log(sym, "not_configured", t0)
        return _live_error(503, "not_configured", LIVE_PRICE_UNAVAILABLE)
    live = _live_shared()
    cap = max(1, int(chat_config.STOCK_LIVE_PRICE_PER_MINUTE * live.limiter.cap_factor()))
    try:
        count, reset = await live.limiter.hit(f"stock:live:{hash_key(user_id)}", 60)
    except Exception as e:  # noqa: BLE001  -- the limiter itself failed: no provider call without a counted limit
        logger.error("live-price limiter failed: %s", type(e).__name__)
        _live_log(sym, "live_price_unavailable", t0)
        return _live_error(503, "live_price_unavailable", LIVE_PRICE_UNAVAILABLE)
    if count > cap:
        _live_log(sym, "rate_limited", t0)
        return _live_error(429, "rate_limited", "Too many checks. Please try again in a minute.", {"Retry-After": str(max(1, int(reset)))})
    SM = models.SymbolMapping
    try:
        known = await asyncio.to_thread(lambda: db.query(SM.stock_symbol).filter(SM.stock_symbol == sym).first() is not None)
    except Exception as e:  # noqa: BLE001
        logger.error("live-price symbol lookup failed: %s", type(e).__name__)
        _live_log(sym, "live_price_unavailable", t0)
        return _live_error(503, "live_price_unavailable", LIVE_PRICE_UNAVAILABLE)
    if not known:
        _live_log(sym, "not_found", t0)
        return _live_error(404, "not_found", "Stock not found.")
    client = live.quote
    if not client.configured():
        _live_log(sym, "not_configured", t0)
        return _live_error(503, "not_configured", LIVE_PRICE_UNAVAILABLE)
    calls_before = getattr(client, "http_calls", 0)
    try:
        q = await asyncio.wait_for(client.quote(sym), chat_config.STOCK_LIVE_PRICE_TIMEOUT_SECONDS)
    except ProviderUnavailable as e:
        code = "not_configured" if e.code in _LIVE_NOT_CONFIGURED_CODES else "live_price_unavailable"
        _live_log(sym, f"{code}:{e.code}", t0)
        return _live_error(503, code, LIVE_PRICE_UNAVAILABLE)
    except asyncio.TimeoutError:
        _live_log(sym, "live_price_unavailable:timeout", t0)
        return _live_error(503, "live_price_unavailable", LIVE_PRICE_UNAVAILABLE)
    except Exception as e:  # noqa: BLE001
        logger.error("live-price quote failed: %s", type(e).__name__)
        _live_log(sym, "live_price_unavailable:error", t0)
        return _live_error(503, "live_price_unavailable", LIVE_PRICE_UNAVAILABLE)
    now = datetime.now(timezone.utc)
    try:
        as_of = datetime.fromisoformat(str(q.as_of)).astimezone(IST).isoformat()
    except (TypeError, ValueError):
        as_of = now.astimezone(IST).isoformat()
    _live_log(sym, "ok", t0, cache_hit=getattr(client, "http_calls", 0) == calls_before)
    body = {"symbol": sym, "price": float(q.price), "as_of": as_of, "market_open": market_is_open(now), "source": "live:angel_one"}
    return JSONResponse(status_code=200, content=body, headers=LIVE_PRICE_NO_STORE)


@router.get("/{symbol}/score")
def get_stock_score(
    symbol: str,
    timeframe: str = Query(..., regex="^(short|medium|long)$"),
    db: Session = Depends(get_db)
):
    stock = db.query(models.StockScore).filter(models.StockScore.stock_symbol == symbol.upper()).first()
    if not stock:
        raise HTTPException(status_code=404, detail="Stock not found")
        
    sentiment = getattr(stock, f"sentiment_score_{timeframe}")

    # Plain read of stored values (no request-time computation): when the
    # fundamentals behind Safety were last genuinely refreshed. NULL when the
    # stock has no fundamentals row or no safety_components yet.
    fund = db.query(models.StockFundamental.updated_at, models.StockFundamental.safety_components).filter(
        models.StockFundamental.stock_symbol == stock.stock_symbol
    ).first()
    safety_as_of = fund.updated_at if fund is not None and fund.safety_components is not None else None

    return {
        "symbol": stock.stock_symbol,
        "timeframe": timeframe,
        "overall": getattr(stock, f"overall_score_{timeframe}"),
        "technical": getattr(stock, f"technical_score_{timeframe}"),
        "safety": getattr(stock, f"safety_score_{timeframe}"),
        "sentiment": sentiment,
        "last_updated": stock.computed_at,
        "safety_as_of": safety_as_of,
        "sentiment_available": sentiment is not None and sentiment != "Not Available"
    }
