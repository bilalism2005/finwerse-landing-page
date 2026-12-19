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
    def review_flags(self, symbol: str) -> Dict[str, int]: ...
    def portfolio_health(self, user_id: str, timeframe: str) -> Dict[str, Any]: ...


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
            rows = (db.query(N.article_date, N.headline, N.polarity, N.source_url)
                    .filter(N.stock_symbol == symbol).order_by(N.article_date.desc()).limit(n).all())
            return [{"date": r[0], "headline": r[1], "polarity": r[2], "url": r[3]} for r in rows]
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

    def review_flags(self, symbol):
        """Stocks under a split review: corporate_actions quarantined, or applied but not yet re-scored
        (ask-ai-chatbot.md rule 13)."""
        import models
        CA = models.CorporateAction

        def run(db):
            quarantined = db.query(CA.id).filter(CA.stock_symbol == symbol, CA.status == "quarantined").count()
            pending = db.query(CA.id).filter(CA.stock_symbol == symbol, CA.status == "applied", CA.rescored_at.is_(None)).count()
            return {"quarantined": quarantined, "pending_rescore": pending}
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
