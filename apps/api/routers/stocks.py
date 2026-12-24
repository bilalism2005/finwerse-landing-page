import hashlib
import json
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import cast, Float, or_, case, func
from sqlalchemy.orm import Session
from database import get_db
import models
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
    rows = db.query(T).filter(T.stock_symbol == sym, T.score_date == latest).all()
    if len(_prob_cache) >= PROB_CACHE_MAX:
        _prob_cache.clear()
    if not rows:
        _prob_cache[sym] = (now + 60, None)       # a stock with no rows yet is asked again after a minute
        raise HTTPException(status_code=404, detail="No probability scores for this stock yet")
    order = {"short": 0, "medium": 1, "long": 2}
    body = {
        "symbol": sym,
        "score_date": rows[0].score_date.isoformat(),
        "timeframes": [{f: getattr(r, f) for f in PROB_FIELDS} for r in sorted(rows, key=lambda r: order.get(r.timeframe, 9))],
    }
    _prob_cache[sym] = (now + PROB_CACHE_SECONDS, body)
    return body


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
