"""The bounded calculator (spec/agent.md section 9, `calc`): a closed set of operations whose
outputs become facts. The model never does arithmetic that appears in an answer."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional, Sequence

from .text_rules import horizon_days_to_bucket


def percent_change(new: Optional[float], old: Optional[float], digits: int = 2) -> Optional[float]:
    if new is None or old is None or old == 0:
        return None
    return round((new - old) / old * 100.0, digits)


def distance_pct(value: Optional[float], reference: Optional[float], digits: int = 2) -> Optional[float]:
    if value is None or reference is None or reference == 0:
        return None
    return round((value - reference) / reference * 100.0, digits)


def total(values: Sequence[Optional[float]], digits: int = 2) -> Optional[float]:
    present = [v for v in values if v is not None]
    return round(sum(present), digits) if present else None


def ratio(numerator: Optional[float], denominator: Optional[float], digits: int = 4) -> Optional[float]:
    if numerator is None or denominator in (None, 0):
        return None
    return round(numerator / denominator, digits)


# ------------------------------------------------------------------------------------ trade review (rule 26)
def days_held(buy: Any, sell: Any) -> Optional[int]:
    """Whole calendar days between two dates (date objects or ISO strings)."""
    b, s = _as_date(buy), _as_date(sell)
    return (s - b).days if b and s else None


def _as_date(value: Any) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def holding_bucket(days: Optional[float]) -> Optional[str]:
    """The product bucket of a number of days held (C10): under 7 days has no bucket (None); 7-29 Short; 30 days to 4 months
    (120 days) Medium; longer Long."""
    if days is None:
        return None
    return horizon_days_to_bucket(days)


def score_bucket(days: Optional[float]) -> str:
    """The bucket whose technical score is read for a trade: a trade under 7 days is read on the Short score."""
    return holding_bucket(days) or "short"


def gain_loss(sold_price: Optional[float], avg_price: Optional[float], quantity: Optional[float]) -> Optional[float]:
    """Rupee gain or loss from the user's own saved prices."""
    if sold_price is None or avg_price is None or quantity is None:
        return None
    return round((float(sold_price) - float(avg_price)) * float(quantity), 2)


def position_in_range(price: Optional[float], low: Optional[float], high: Optional[float], digits: int = 0) -> Optional[float]:
    """Where `price` sits between `low` (0) and `high` (100), as a percent, held inside 0-100. None when the range has no width."""
    if price is None or low is None or high is None or high <= low:
        return None
    return round(min(100.0, max(0.0, (float(price) - low) / (high - low) * 100.0)), digits)


def outside_range(price: Optional[float], low: Optional[float], high: Optional[float]) -> bool:
    """True when `price` lies strictly outside the recorded low-high range (no clamping to 0% or 100%: the figure would mislead)."""
    if price is None or low is None or high is None:
        return False
    return float(price) < low or float(price) > high


def cumulative_factor(day: Any, groups: Sequence[Any]) -> float:
    """Split/bonus adjustment factor that applies to a price on `day` (product of the factors of the applied groups whose seam
    date is after it), the same rule as price_adjustment.cumulative_factors, for one date."""
    d = _as_date(day)
    f = 1.0
    for g in groups:
        if d is not None and g.seam_date > d:
            f *= g.factor
    return f
