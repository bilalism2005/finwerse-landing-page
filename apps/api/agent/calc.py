"""The bounded calculator (spec/agent.md section 9, `calc`): a closed set of operations whose
outputs become facts. The model never does arithmetic that appears in an answer."""
from __future__ import annotations

from typing import Optional, Sequence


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
