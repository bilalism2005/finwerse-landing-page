"""Read-only data access for the agent's tools.

`Repository` is a synchronous interface: tools call it through asyncio.to_thread so the event loop
is never blocked and parallel tools really overlap (spec/architecture.md "Concurrency correctness").
Every method opens its own short-lived session (a SQLAlchemy Session is not thread-safe) and
never writes. `SqlRepository` reads the existing tables; tests use the in-memory fake in
agent_testing/fakes.py.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Protocol, Sequence, Tuple

from . import config

IST_OFFSET = timedelta(hours=5, minutes=30)


def ist_date(value: Any) -> Optional[str]:
    """IST calendar date (YYYY-MM-DD) of a stored timestamp. Candle timestamps are the UTC instant of
    IST midnight; naive values are taken as UTC (same convention as price_adjustment.py)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return (dt.astimezone(timezone.utc) + IST_OFFSET).date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


def ist_midnight_utc(d: date) -> datetime:
    """The stored candle timestamp of an IST trading date: the UTC instant of IST midnight."""
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc) - IST_OFFSET


def ist_today() -> date:
    return (datetime.now(timezone.utc) + IST_OFFSET).date()


def as_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def review_counts(rows: Sequence[Tuple[Any, Any, Any, Any]], today: date) -> Dict[str, int]:
    """Under review (ask-ai-chatbot.md rule 13 / C25, D4), from one stock's corporate_actions rows
    (status, action_type, ex_date, rescored_at):
      pending_rescore: status 'applied' with no re-score yet;
      quarantined: status 'quarantined' of a split or bonus whose ex-date is within the last
        config.UNDER_REVIEW_QUARANTINE_DAYS days.
    Quarantined 'other' / 'unexplained' rows and older quarantined rows do not count."""
    cutoff = today - timedelta(days=config.UNDER_REVIEW_QUARANTINE_DAYS)
    pending = quarantined = 0
    for status, action_type, ex_date, rescored_at in rows:
        if status == "applied" and rescored_at is None:
            pending += 1
        elif status == "quarantined" and action_type in config.UNDER_REVIEW_QUARANTINE_TYPES:
            ex = as_date(ex_date)
            if ex is not None and ex >= cutoff:
                quarantined += 1
    return {"quarantined": quarantined, "pending_rescore": pending}


class Repository(Protocol):
    def symbol_rows(self) -> List[Tuple[str, Optional[str], Optional[str], Optional[int]]]: ...
    def news_tier(self, symbol: str) -> Optional[int]: ...
    def latest_candles(self, symbol: str, n: int = 6) -> List[Tuple[Any, float, float, float, float, float]]: ...
    def applied_groups(self, symbol: str) -> list: ...
    def stock_score(self, symbol: str) -> Optional[Dict[str, Any]]: ...
    def hist_scores(self, symbol: str, n: int = 10) -> List[Dict[str, Any]]: ...
    def indicators(self, symbol: str, timeframe: str) -> Optional[Dict[str, Any]]: ...
    def fundamentals(self, symbol: str) -> Optional[Dict[str, Any]]: ...
    def news(self, symbol: str, n: int = 3) -> List[Dict[str, Any]]: ...
    def filings(self, symbol: str, n: int = 2) -> List[Dict[str, Any]]: ...
    def holdings(self, user_id: str, status: str = "held") -> List[Dict[str, Any]]: ...
    def alerts(self, user_id: str) -> List[Dict[str, Any]]: ...
    def review_flags(self, symbol: str) -> Dict[str, int]: ...
    def portfolio_health(self, user_id: str, timeframe: str) -> Dict[str, Any]: ...
    def top_scores(self, horizon: str, limit: int, pool: int) -> List[Dict[str, Any]]: ...
    def impulse_trade(self, user_id: str, trade_id: str) -> Optional[Dict[str, Any]]: ...
    def angel_token(self, symbol: str) -> Optional[str]: ...
    def batch_running_today(self) -> bool: ...
    def score_on_date(self, symbol: str, day: Any, bucket: str) -> Optional[Dict[str, Any]]: ...
    def candle_range(self, symbol: str, start: Any, end: Any) -> List[Tuple[Any, float, float, float, float, float]]: ...
    def close_on_or_before(self, symbol: str, day: Any, lookback_days: int = ...) -> Optional[Dict[str, Any]]: ...
    def probability_rows(self, symbol: str) -> Optional[Dict[str, Any]]: ...


class SqlRepository:
    """Production reads over the existing models. `session_factory` defaults to database.SessionLocal."""

    def __init__(self, session_factory: Optional[Callable[[], Any]] = None):
        self._factory = session_factory

    def _session(self):
        if self._factory is None:
            from database import SessionLocal   # lazy: needs DATABASE_URL
            self._factory = SessionLocal
        return self._factory()

    def _q(self, fn):
        db = self._session()
        try:
            return fn(db)
        finally:
            db.close()

    def symbol_rows(self):
        import models
        SM = models.SymbolMapping
        return self._q(lambda db: [tuple(r) for r in db.query(SM.stock_symbol, SM.company_name, SM.aliases, SM.news_tier).all()])

    def news_tier(self, symbol):
        import models
        SM = models.SymbolMapping
        return self._q(lambda db: (db.query(SM.news_tier).filter(SM.stock_symbol == symbol).scalar()))

    def latest_candles(self, symbol, n=6):
        import models
        C = models.StockCandle

        def run(db):
            rows = (db.query(C.date, C.open, C.high, C.low, C.close, C.volume)
                    .filter(C.stock_symbol == symbol, C.timeframe == "D")
                    .order_by(C.date.desc()).limit(n).all())
            return [tuple(r) for r in rows]
        return self._q(run)

    def applied_groups(self, symbol):
        """The applied corporate-action groups of this stock, as services/adjustment_stage.py reads
        them (NSE rows with status applied, a seam date and an applied factor)."""
        import models
        from services import price_adjustment as pa
        CA = models.CorporateAction

        def run(db):
            rows = (db.query(CA.ex_date, CA.seam_date, CA.applied_factor)
                    .filter(CA.stock_symbol == symbol, CA.status == pa.APPLIED, CA.source == "nse",
                            CA.seam_date.isnot(None), CA.applied_factor.isnot(None)).all())
            seen = {}
            for ex, seam, f in rows:
                seen[(ex, seam, f)] = pa.AppliedGroup(seam, f, ex)
            return sorted(seen.values(), key=lambda g: g.seam_date)
        return self._q(run)

    def stock_score(self, symbol):
        import models
        S = models.StockScore

        def run(db):
            r = db.query(S).filter(S.stock_symbol == symbol).first()
            if r is None:
                return None
            out = {"computed_at": r.computed_at, "data_status": r.data_status, "sector": r.sector}
            for kind in ("overall", "technical", "safety", "sentiment"):
                for h in ("short", "medium", "long"):
                    out[f"{kind}_score_{h}"] = getattr(r, f"{kind}_score_{h}")
            return out
        return self._q(run)

    def hist_scores(self, symbol, n=10):
        import models
        H = models.StockHistoricalScore

        def run(db):
            rows = (db.query(H.date, H.technical_score_short, H.technical_score_medium, H.technical_score_long)
                    .filter(H.stock_symbol == symbol).order_by(H.date.desc()).limit(n).all())
            return [{"date": r[0], "technical_score_short": r[1], "technical_score_medium": r[2], "technical_score_long": r[3]} for r in rows]
        return self._q(run)

    def indicators(self, symbol, timeframe):
        import models
        I = models.StockIndicatorValue

        def run(db):
            r = (db.query(I).filter(I.stock_symbol == symbol, I.timeframe == timeframe)
                 .order_by(I.date.desc()).first())
            if r is None:
                return None
            return {"date": r.date, **{k: getattr(r, k) for k in (
                "rsi_value", "rsi_sma", "rsi_crossover", "cci_value", "cci_sma", "cci_crossover",
                "macd_line", "macd_signal", "macd_crossover")}}
        return self._q(run)

    def fundamentals(self, symbol):
        import models
        F = models.StockFundamental

        def run(db):
            r = db.query(F).filter(F.stock_symbol == symbol).first()
            if r is None:
                return None
            return {"updated_at": r.updated_at, "period": r.period, "pe_ratio": r.pe_ratio, "market_cap": r.market_cap,
                    "sales": r.sales, "eps": r.eps, "opm": r.opm, "roce": r.roce, "roe": r.roe,
                    "debt_to_equity": r.debt_to_equity, "fii_holding_pct": r.fii_holding_pct}
        return self._q(run)

    def news(self, symbol, n=3):
        import models
        N = models.StockNews

        def run(db):
            # sentiment-feed.md N3/N18: the tone is sentiment_label (NULL = unknown); not_relevant rows are hidden.
            from sqlalchemy import or_
            # Option A: a label only on subject rows at the current version (shown_label).
            from services.news_sentiment import shown_label
            rows = (db.query(N.article_date, N.headline, N.sentiment_label, N.source_url, N.relevance, N.sentiment_version)
                    .filter(N.stock_symbol == symbol, or_(N.relevance.is_(None), N.relevance != "not_relevant"))
                    .order_by(N.article_date.desc()).limit(n).all())
            return [{"date": r[0], "headline": r[1], "label": shown_label(r[4], r[5], r[2]), "url": r[3]} for r in rows]
        return self._q(run)

    def filings(self, symbol, n=2):
        import models
        F = models.CorporateFiling

        def run(db):
            rows = (db.query(F.filing_type, F.filing_date, F.chunk_text, F.source_url)
                    .filter(F.stock_symbol == symbol).order_by(F.filing_date.desc()).limit(n).all())
            return [{"type": r[0], "date": r[1], "summary": " ".join((r[2] or "").split())[:180], "url": r[3]} for r in rows]
        return self._q(run)

    def holdings(self, user_id, status="held"):
        import models
        P = models.PortfolioHolding

        def run(db):
            rows = db.query(P).filter(P.user_id == user_id, P.status == status).all()
            return [{"id": str(r.id), "symbol": r.stock_symbol, "quantity": r.quantity, "avg_price": r.avg_price,
                     "purchase_date": r.purchase_date, "period": r.intended_holding_period, "status": r.status,
                     "sold_quantity": r.sold_quantity, "sold_date": r.sold_date, "sold_price": r.sold_price} for r in rows]
        return self._q(run)

    def alerts(self, user_id):
        """The caller's own alerts (active and triggered), for the action branch's "which alert?" list. Read only."""
        import models
        A = models.Alert

        def run(db):
            rows = db.query(A).filter(A.user_id == user_id).all()
            return [{"id": str(r.id), "alert_type": r.alert_type, "symbol": r.stock_symbol, "score_type": r.score_type, "timeframe": r.timeframe,
                     "threshold": r.threshold_value, "direction": r.direction, "status": r.status or "active"} for r in rows]
        return self._q(run)

    def review_flags(self, symbol):
        """Is the stock under review (ask-ai-chatbot.md rule 13 / C25, D4)? Counts per `review_counts`: an applied action
        not yet re-scored, or a quarantined split/bonus whose ex-date is within config.UNDER_REVIEW_QUARANTINE_DAYS days.
        Old and 'other' quarantines do not count. Read only."""
        import models
        CA = models.CorporateAction

        def run(db):
            rows = db.query(CA.status, CA.action_type, CA.ex_date, CA.rescored_at).filter(
                CA.stock_symbol == symbol, CA.status.in_(("applied", "quarantined"))).all()
            return review_counts([tuple(r) for r in rows], ist_today())
        return self._q(run)

    def portfolio_health(self, user_id, timeframe):
        """The existing /portfolio/health computation, reused as is (stored scores only)."""
        from routers.health import compute_portfolio_health
        import models
        S = models.StockScore

        def run(db):
            resp = compute_portfolio_health(db, user_id, timeframe)
            symbols = [h.stock_symbol for h in resp.holdings]
            as_of = None
            if symbols:
                as_of = db.query(S.computed_at).filter(S.stock_symbol.in_(symbols)).order_by(S.computed_at.asc()).limit(1).scalar()
            data = resp.model_dump() if hasattr(resp, "model_dump") else resp.dict()
            return {"health": data, "as_of": as_of}
        return self._q(run)

    # ------------------------------------------------------------------ Stage 2b reads
    def angel_token(self, symbol):
        import models
        SM = models.SymbolMapping
        return self._q(lambda db: db.query(SM.angel_token).filter(SM.stock_symbol == symbol).scalar())

    def batch_running_today(self):
        """True while a batch_runs row for today (IST) is `running`: the chat lane then halves its Angel One rate."""
        import models
        BR = models.BatchRun
        today = (datetime.now(timezone.utc) + IST_OFFSET).date()
        return self._q(lambda db: db.query(BR.job).filter(BR.run_date == today, BR.status == "running").first() is not None)

    def top_scores(self, horizon, limit, pool):
        """Highest stored overall scores for one holding period (read only). The `pool` highest current scores are read
        (data_status FAILED = today's score could not be made, left out; RATE_LIMITED = company data is older, kept),
        then thinly traded stocks are left out (services/liquidity.py, the same rule as the home screen). Nothing else
        is hidden (owner decision 2026-12-21). Nothing is computed into a table."""
        import models
        from services.liquidity import liquid_symbols
        S = models.StockScore
        col = getattr(S, f"overall_score_{horizon}")

        def run(db):
            cand = (db.query(S.stock_symbol, col, S.computed_at)
                    .filter(col.isnot(None), S.data_status != "FAILED")
                    .order_by(col.desc(), S.stock_symbol.asc()).limit(pool).all())
            liquid = liquid_symbols(db, [r[0] for r in cand])
            return [{"symbol": sym, "score": float(score), "computed_at": computed_at}
                    for sym, score, computed_at in cand if sym in liquid][:limit]
        return self._q(run)

    def impulse_trade(self, user_id, trade_id):
        """The Impulse Analyzer's own evaluation of one CLOSED trade of this user (routers/analyzer.py, unchanged,
        read only). Returns None when the id is not a closed trade of this user."""
        import uuid
        import models
        from routers import analyzer as an
        P = models.PortfolioHolding
        try:
            tid = str(uuid.UUID(str(trade_id)))
        except (ValueError, AttributeError):
            return None

        def run(db):
            t = db.query(P).filter(P.id == tid, P.user_id == user_id, P.status == "sold").first()
            if t is None or t.sold_price is None or t.sold_date is None:
                return None
            qty = t.sold_quantity or t.quantity
            buy_date, sell_date = t.purchase_date, t.sold_date
            profit = (t.sold_price - t.avg_price) * qty
            days = (sell_date - buy_date).days
            bucket = "short" if days < 30 else "medium" if days < 180 else "long"       # the analyzer's own rule
            base = {"symbol": t.stock_symbol, "quantity": qty, "buy_date": str(buy_date), "sell_date": str(sell_date),
                    "buy_price": t.avg_price, "sell_price": t.sold_price, "days_held": days, "holding_bucket": bucket,
                    "actual_profit": round(profit, 2), "right_buy_level": 80, "right_sell_level": -80}
            if profit >= 0:
                return {**base, "outcome": "profit_not_analyzed",
                        "verdict": "Not analysed: the trade made a profit, and the Impulse Analyzer only looks at losing trades"}
            canonical = an.resolve_symbol(db, t.stock_symbol)
            buy_score = an.get_historical_score(db, canonical, buy_date, bucket)
            sell_score = an.get_historical_score(db, canonical, sell_date, bucket)
            ev = an.evaluate_single_trade(db, str(t.id), t.stock_symbol, t.avg_price, buy_date, t.sold_price, sell_date, qty, bucket)
            if ev is None or buy_score is None or sell_score is None:
                return {**base, "outcome": "no_history",
                        "verdict": "Not analysed: Finwerse has no stored score history for this stock on the trade's dates"}
            out = {**base, "outcome": "analyzed", "buy_score": round(float(buy_score), 2), "sell_score": round(float(sell_score), 2),
                   "is_impulse": bool(ev.get("is_impulse")), "rupee_cost": ev.get("rupee_cost", 0.0), "counterfactual": ev.get("counterfactual"),
                   "verdict": ("Flagged as an impulse trade: other dates, when the technical score was at its fixed strong or weak level, would have done better"
                               if ev.get("is_impulse") else "Not flagged as an impulse trade: those better-timed dates would not have done better")}
            return out
        return self._q(run)

    # ------------------------------------------------------------------ trade review and sale price reads (D2, D5)
    def score_on_date(self, symbol, day, bucket):
        """The stored technical score of `bucket` on or before `day`, by the Impulse Analyzer's own lookup
        (routers.analyzer.get_historical_score), plus the IST date of the stored row. Read only; None when no history."""
        import models
        from sqlalchemy import desc
        from routers import analyzer as an
        H = models.StockHistoricalScore
        d = as_date(day)

        def run(db):
            canonical = an.resolve_symbol(db, symbol)
            value = an.get_historical_score(db, canonical, d, bucket)
            if value is None:
                return None
            row_date = db.query(H.date).filter(H.stock_symbol == canonical, H.date <= d).order_by(desc(H.date)).limit(1).scalar()
            return {"value": float(value), "date": ist_date(row_date)}
        return self._q(run)

    def candle_range(self, symbol, start, end):
        """Daily candles (date, open, high, low, close, volume) whose IST date lies in [start, end], oldest first, as stored
        (not adjusted; the caller adjusts). Read only."""
        import models
        C = models.StockCandle
        a, b = as_date(start), as_date(end)

        def run(db):
            rows = (db.query(C.date, C.open, C.high, C.low, C.close, C.volume)
                    .filter(C.stock_symbol == symbol, C.timeframe == "D", C.date >= ist_midnight_utc(a), C.date < ist_midnight_utc(b + timedelta(days=1)))
                    .order_by(C.date.asc()).all())
            return [tuple(r) for r in rows]
        return self._q(run)

    def close_on_or_before(self, symbol, day, lookback_days=config.CLOSE_LOOKBACK_DAYS):
        """The raw (as traded, not split-adjusted) daily close on `day` or the last trading day before it, with that day's
        IST date: {"close", "date"}; None when no daily candle exists within `lookback_days` days. Read only."""
        import models
        C = models.StockCandle
        d = as_date(day)

        def run(db):
            r = (db.query(C.date, C.close)
                 .filter(C.stock_symbol == symbol, C.timeframe == "D", C.close.isnot(None),
                         C.date < ist_midnight_utc(d + timedelta(days=1)), C.date >= ist_midnight_utc(d - timedelta(days=lookback_days)))
                 .order_by(C.date.desc()).limit(1).first())
            return None if r is None else {"close": float(r[1]), "date": ist_date(r[0])}
        return self._q(run)

    # ------------------------------------------------------------------ the scores card (probability-scores.md rule 62)
    PROBABILITY_FIELDS = ("timeframe", "horizon_days", "score_rank", "rank_total", "beats_most", "beats_most_avg", "beat_nifty",
                          "beat_nifty_avg", "mv_conf", "mv_up_pct", "mv_up_came_true", "mv_up_lowest_year", "mv_up_highest_year",
                          "mv_dn_pct", "mv_dn_came_true", "mv_dn_lowest_year", "mv_dn_highest_year")

    def probability_rows(self, symbol):
        """The stock's latest stored scores-card rows, one per timeframe, as GET /stocks/{symbol}/probability reads them:
        {"score_date": date, "base_close": float | None, "rows": [dict]}; None when the daily stage has written none. `base_close` is the
        stored daily close on score_date, read in the same query as the rows (probability-scores.md rule 72b). Read only."""
        import models
        from sqlalchemy import func
        from services.probability_levels import base_close_column
        T = models.StockProbabilityDaily

        def run(db):
            latest = db.query(func.max(T.score_date)).filter(T.stock_symbol == symbol).scalar()
            if latest is None:
                return None
            got = db.query(T, base_close_column(T).label("base_close")).filter(T.stock_symbol == symbol, T.score_date == latest).all()
            return {"score_date": latest, "base_close": (float(got[0][1]) if got and got[0][1] is not None else None),
                    "rows": [{f: getattr(g[0], f) for f in self.PROBABILITY_FIELDS} for g in got]}
        return self._q(run)
