"""The two price levels of the scores card (spec/capabilities/probability-scores.md rule 72b-c).

ONE function computes them, and both GET /stocks/{symbol}/probability (routers/stocks.py) and the Ask AI `probability` tool
(agent/tools.py, through agent/repo.py) use it, so the app and the chat always show the same levels.

    mv_up_price = tick(base_close x (1 + mv_up_pct / 100))
    mv_dn_price = tick(base_close x (1 - mv_dn_pct / 100))

`tick` rounds to the nearest Rs 0.05 (the NSE tick), half up, in decimal arithmetic (103.475 gives 103.50), 2 decimals.
`base_close` is the stored daily close (stock_candles, timeframe 'D', the raw stored close) on the row's own score_date.
This is arithmetic on stored numbers when a row is read: not a score, and nothing is written.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Dict, Optional, Tuple

TICK = Decimal("0.05")
CENT = Decimal("0.01")
IST_ZONE = "Asia/Kolkata"


def _dec(value: Any) -> Optional[Decimal]:
    if value is None or isinstance(value, bool):
        return None
    try:
        d = Decimal(str(value))          # str(): the shown value (1234.55), not the binary float's long tail
    except (InvalidOperation, ValueError, TypeError):
        return None
    return d if d.is_finite() else None


def tick(value: Any) -> Optional[Decimal]:
    """`value` rounded half up to the nearest 0.05, with 2 decimals; None for a missing or non-numeric value."""
    d = _dec(value)
    if d is None:
        return None
    return ((d / TICK).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * TICK).quantize(CENT)


def levels(base_close: Any, mv_up_pct: Any, mv_dn_pct: Any) -> Tuple[Optional[float], Optional[float]]:
    """(mv_up_price, mv_dn_price) as 2-decimal numbers. Both None without a base close; each None when its size is None."""
    base = _dec(base_close)
    if base is None or base <= 0:
        return None, None
    up, dn = _dec(mv_up_pct), _dec(mv_dn_pct)
    hundred = Decimal(100)
    up_price = tick(base * (1 + up / hundred)) if up is not None else None
    dn_price = tick(base * (1 - dn / hundred)) if dn is not None else None
    return (float(up_price) if up_price is not None else None, float(dn_price) if dn_price is not None else None)


def base_fields(base_close: Any, score_date: Any) -> Dict[str, Any]:
    """The top-level `base_close` / `base_date` of the probability answer: both None when there is no candle on score_date."""
    base = _dec(base_close)
    if base is None or base <= 0:
        return {"base_close": None, "base_date": None}
    iso = score_date.isoformat() if hasattr(score_date, "isoformat") else (str(score_date)[:10] if score_date else None)
    return {"base_close": float(base.quantize(CENT, rounding=ROUND_HALF_UP)), "base_date": iso}


def row_levels(base_close: Any, row: Dict[str, Any]) -> Dict[str, Optional[float]]:
    """{"mv_up_price", "mv_dn_price"} for one stored timeframe row."""
    up, dn = levels(base_close, row.get("mv_up_pct"), row.get("mv_dn_pct"))
    return {"mv_up_price": up, "mv_dn_price": dn}


def base_close_column(T: Any):
    """A correlated scalar sub-query giving the stored daily close on the row's own score_date, so the base price is read in the
    same query as the rows. Candle timestamps are the UTC instant of IST midnight, so the day runs from IST midnight of score_date
    to IST midnight of the next day (Postgres `timezone(zone, timestamp)` turns the IST wall time into that instant)."""
    import models
    from sqlalchemy import DateTime, cast, func, select

    C = models.StockCandle
    start = cast(T.score_date, DateTime)
    return (select(C.close)
            .where(C.stock_symbol == T.stock_symbol, C.timeframe == "D", C.close.isnot(None),
                   C.date >= func.timezone(IST_ZONE, start), C.date < func.timezone(IST_ZONE, start + timedelta(days=1)))
            .order_by(C.date.desc()).limit(1)
            .correlate(T).scalar_subquery())
