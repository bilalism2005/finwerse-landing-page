"""Importance ordering of score rows (spec/agent.md 15.4, ask-ai-chatbot.md rule 10n, owner decision C32).

Rows are ordered from the part that counts most in the Finwerse score for the period shown to the part that counts least.
This is the order of CONTRIBUTION TO THE FINWERSE SCORE, never an effect on the share price: no function here, and no text built
from it, makes a causal claim about a price.

The weights are NEVER typed here. They are read from `services/scoring.py` (`OVERALL_WEIGHTS`, `TECHNICAL_CHART_WEIGHTS`,
`SAFETY_WEIGHTS`), the single source of truth; `verify_chat_blocks.py` recomputes stored scores from the same constants and fails
if the documented table in the spec and the code drift apart.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from services import scoring

PERIODS = ("short", "medium", "long")
PILLARS = ("technical", "sentiment", "safety")
INDICATOR_ORDER = ("RSI", "CCI", "MACD")           # fixed tie-break order (spec 15.4)
CHART_ORDER = {"short": ("D", "W", "M"), "medium": ("M", "W", "D"), "long": ("M", "W", "D")}
PILLAR_FIXED_ORDER = ("overall", "technical", "safety", "sentiment")
CHART_NAMES = {"D": "Daily", "W": "Weekly", "M": "Monthly"}

# Influence words (spec 15.10): set in code from the row's weight in the Overall score, in points.
INFLUENCE_LARGE_MIN = 10.0
INFLUENCE_MEDIUM_MIN = 4.0

ORDER_CAPTION_TAIL = ("This shows what makes up the score. It does not show what moves the share price.")


def pillar_weights(period: str, sentiment_available: bool = True) -> Dict[str, float]:
    """Technical / Sentiment / Safety weight inside the Overall score of `period`, as fractions that sum to 1. When sentiment is not
    available the Technical and Safety weights are re-scaled to sum to 1 exactly as `compute_overall_score` does, and sentiment is 0."""
    w = scoring.OVERALL_WEIGHTS[period]
    if sentiment_available:
        return {"technical": w["technical"], "sentiment": w["sentiment"], "safety": w["safety"]}
    total = w["technical"] + w["safety"]
    return {"technical": w["technical"] / total, "sentiment": 0.0, "safety": w["safety"] / total}


def technical_cell_weights(period: str) -> Dict[Tuple[str, str], float]:
    """Share of the technical score of each of the nine cells (indicator, chart), as fractions summing to 1: the three indicators count
    equally and inside an indicator each chart counts by its chart weight over the sum of chart weights."""
    cw = scoring.TECHNICAL_CHART_WEIGHTS[period]
    total = sum(cw.values())
    n = len(scoring.TECHNICAL_INDICATORS)
    return {(ind, chart): (1.0 / n) * (w / total) for ind in scoring.TECHNICAL_INDICATORS for chart, w in cw.items()}


def safety_component_weights(period: str, present: Optional[Iterable[str]] = None) -> Dict[str, float]:
    """Share of the Safety score of each component (fractions summing to 1), proportionally re-weighted over the components present,
    as `combine_safety_scores` does."""
    base = scoring.SAFETY_WEIGHTS[period]
    names = [n for n in base if present is None or n in set(present)]
    total = float(sum(base[n] for n in names))
    return {n: base[n] / total for n in names} if total > 0 else {}


def weight_in_overall_points(period: str, pillar: str, sentiment_available: bool = True) -> float:
    """A pillar's weight in the Overall score, in points (0 to 100)."""
    return pillar_weights(period, sentiment_available)[pillar] * 100.0


def influence_word(weight_points: Optional[float]) -> Optional[str]:
    """Large at or above INFLUENCE_LARGE_MIN points of the Overall score, Medium from INFLUENCE_MEDIUM_MIN, else Small; None without a weight."""
    if weight_points is None:
        return None
    if weight_points >= INFLUENCE_LARGE_MIN:
        return "Large"
    if weight_points >= INFLUENCE_MEDIUM_MIN:
        return "Medium"
    return "Small"


def pillar_fixed_rank(pillar: str) -> int:
    return PILLAR_FIXED_ORDER.index(pillar) if pillar in PILLAR_FIXED_ORDER else len(PILLAR_FIXED_ORDER)


def cell_fixed_rank(period: str, indicator: str, chart: str) -> int:
    return INDICATOR_ORDER.index(indicator) * 3 + CHART_ORDER[period].index(chart)


def order_key(row: Dict[str, Any]) -> Tuple[float, float, int]:
    """Sort key, ascending: (1) minus the weight in the Overall score (a row without a weight goes last); (2) minus the distance of the
    row's score from neutral, which is the absolute score (a row without a score counts as 0); (3) the fixed order. Pure and total, so the
    same rows always sort the same way whatever order they arrive in."""
    w = row.get("weight_in_overall")
    s = row.get("score")
    dist = abs(float(s)) if isinstance(s, (int, float)) and not isinstance(s, bool) else 0.0
    return (-(float(w)) if w is not None else float("inf"), -dist, int(row.get("fixed", 0)))


def order_rows(rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The rows in importance order; a stable, deterministic sort on `order_key` with the row's own `key` as the last resort."""
    return sorted(rows, key=lambda r: order_key(r) + (str(r.get("key", "")),))


def driver_caption(period_label: str) -> str:
    """The honest caption of a driver block (spec 15.4). It never says that anything drives, pushes or causes a price."""
    return (f"These are the parts of the Finwerse {period_label} score. The part that counts most is first. " + ORDER_CAPTION_TAIL)
