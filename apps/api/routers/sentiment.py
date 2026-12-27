import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import desc, func, or_
import models
from database import get_db
import auth
from services.tools import resolve_symbol_with_candidates
from services.news_sentiment import shown_label

router = APIRouter(prefix="/sentiment-feed", tags=["sentiment_feed"])

# sentiment-feed.md N18: rows shown in a feed. not_relevant rows appear nowhere; NULL = not yet re-scored.
_N = models.StockNews
MAIN_ROWS = or_(_N.relevance.is_(None), _N.relevance == "subject")
SHOWN_ROWS = or_(_N.relevance.is_(None), _N.relevance.in_(("subject", "mentioned")))
NOT_HIDDEN = or_(_N.relevance.is_(None), _N.relevance != "not_relevant")
FEED_LIMIT = 50
OTHER_SYMBOLS_MAX = 2
MARKET_SCAN = 200            # rows read to find FEED_LIMIT distinct stories


def _item(a, other_symbols=None):
    """Single place the list shape is defined. Explicitly excludes full_text/summary -- they must never leak into
    list responses even as null keys (spec/capabilities/sentiment-feed.md). `polarity` stays for old app builds."""
    out = {
        "id": a.id,
        "stock_symbol": a.stock_symbol,
        "article_date": a.article_date,
        "polarity": a.polarity,
        "source_url": a.source_url,
        "headline": a.headline,
        "sentiment_label": shown_label(a.relevance, a.sentiment_version, a.sentiment_label),
        "relevance": a.relevance,
    }
    if other_symbols is not None:
        out["other_symbols"] = other_symbols
    return out


def _project_lightweight(articles):
    return [_item(a) for a in articles]


def _dedupe(articles):
    seen, out = set(), []
    for a in articles:
        if a.source_url in seen:
            continue
        seen.add(a.source_url)
        out.append(a)
    return out


def _stock_feed(db: Session, symbols):
    """One-stock (or held-stocks) feed: the stock's subject and not-yet-scored rows plus its mentioned rows
    (relevance "mentioned"; the app shows those under "Also mentioned"). One row per (story, stock)."""
    rows = db.query(_N).filter(_N.stock_symbol.in_(list(symbols)), SHOWN_ROWS).order_by(
        desc(_N.article_date), _N.id).limit(FEED_LIMIT * 2).all()
    seen, out = set(), []
    for a in rows:
        key = (a.source_url, a.stock_symbol)
        if key in seen:
            continue
        seen.add(key)
        out.append(a)
    return out[:FEED_LIMIT]


@router.get("/market")
def get_market_sentiment(
    db: Session = Depends(get_db)
):
    """Latest 50 stories across all tracked stocks, each once (by source_url), from subject and not-yet-scored rows,
    with `other_symbols`: other stocks the same story is a subject for (at most 2)."""
    rows = db.query(_N).filter(MAIN_ROWS).order_by(desc(_N.article_date), _N.id).limit(MARKET_SCAN).all()
    stories = _dedupe(rows)[:FEED_LIMIT]
    others = {}
    urls = [a.source_url for a in stories]
    if urls:
        for url, sym in db.query(_N.source_url, _N.stock_symbol).filter(
                _N.source_url.in_(urls), _N.relevance == "subject").order_by(_N.stock_symbol).all():
            others.setdefault(url, []).append(sym)
    return [_item(a, [s for s in others.get(a.source_url, []) if s != a.stock_symbol][:OTHER_SYMBOLS_MAX])
            for a in stories]


@router.get("/portfolio")
def get_portfolio_sentiment(
    current_user_id: str = Depends(auth.get_current_user_optional),
    db: Session = Depends(get_db)
):
    """
    Default view: Articles for the user's held stocks.
    Falls back to market news if user has no held stocks or is anonymous.
    """
    if current_user_id and current_user_id != "anonymous":
        holdings = db.query(models.PortfolioHolding).filter(
            models.PortfolioHolding.user_id == current_user_id,
            models.PortfolioHolding.status == 'held'
        ).all()

        if holdings:
            symbols = {h.stock_symbol for h in holdings}
            articles = _stock_feed(db, symbols)
            if articles:
                return _project_lightweight(articles)

    # Fallback to market feed so screen is never blank
    return get_market_sentiment(db)


@router.get("/search")
def search_sentiment(
    q: str = Query(..., description="Stock symbol or company name to search"),
    db: Session = Depends(get_db)
):
    """
    Search view: a query that resolves to a symbol returns that stock's feed (subject and not-yet-scored rows, then
    its mentioned rows); a keyword that resolves to no symbol matches symbol/URL text as before, once per story.
    """
    clean_q = q.strip()
    res = resolve_symbol_with_candidates(db, clean_q)
    if res.get("status") == "EXACT":
        return _project_lightweight(_stock_feed(db, [res["symbol"]]))

    articles = db.query(_N).filter(
        NOT_HIDDEN,
        or_(
            _N.stock_symbol.ilike(f"%{clean_q}%"),
            _N.source_url.ilike(f"%{clean_q}%")
        )
    ).order_by(desc(_N.article_date), _N.id).limit(MARKET_SCAN).all()

    return _project_lightweight(_dedupe(articles)[:FEED_LIMIT])


# GET /sentiment-feed/freshness: one max(), kept in this process for 10 minutes (spec/api.md).
FRESHNESS_TTL_SECONDS = 600
_freshness_cache = {"at": None, "value": None}
_freshness_lock = threading.Lock()


@router.get("/freshness")
def get_freshness(db: Session = Depends(get_db)):
    """The newest story's date (subject or not-yet-scored rows), for "Newest story: <date>" (N19)."""
    now = time.monotonic()
    with _freshness_lock:
        at = _freshness_cache["at"]
        if at is not None and now - at < FRESHNESS_TTL_SECONDS:
            return {"newest_article_date": _freshness_cache["value"]}
    newest = db.query(func.max(_N.article_date)).filter(MAIN_ROWS).scalar()
    with _freshness_lock:
        _freshness_cache["at"], _freshness_cache["value"] = now, newest
    return {"newest_article_date": newest}


@router.get("/article/{id}")
def get_article_detail(
    id: int,
    db: Session = Depends(get_db)
):
    """
    Fetch-on-tap full detail for a single article -- backs the mobile
    in-app article reader. full_text/summary may both be null.
    A not_relevant row is 404 (hidden everywhere).
    """
    article = db.query(_N).filter(_N.id == id).first()
    if not article or article.relevance == "not_relevant":
        raise HTTPException(status_code=404, detail="Article not found")

    also_mentioned, other_symbols = [], []
    for sym, rel in db.query(_N.stock_symbol, _N.relevance).filter(
            _N.source_url == article.source_url, _N.id != article.id).order_by(_N.stock_symbol).all():
        if sym == article.stock_symbol:
            continue
        if rel == "mentioned" and sym not in also_mentioned:
            also_mentioned.append(sym)
        elif rel == "subject" and sym not in other_symbols:
            other_symbols.append(sym)

    return {
        "id": article.id,
        "stock_symbol": article.stock_symbol,
        "article_date": article.article_date,
        "polarity": article.polarity,
        "source_url": article.source_url,
        "headline": article.headline,
        "full_text": article.full_text,
        "summary": article.summary,
        "sentiment_label": shown_label(article.relevance, article.sentiment_version, article.sentiment_label),
        "relevance": article.relevance,
        "also_mentioned": also_mentioned,
        "other_symbols": other_symbols,
    }
