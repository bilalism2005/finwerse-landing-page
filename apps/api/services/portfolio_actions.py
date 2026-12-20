"""Portfolio and alert write functions shared by the REST routers and the Ask AI action branch.

Before Stage 3a this logic lived inline in `routers/portfolio.py` and `routers/alerts.py`. It is moved here
unchanged (same checks, same messages, same status codes) so the chat's confirmed actions run EXACTLY the same
code path as a tap in the app (spec/capabilities/ask-ai-chatbot.md rule 22). In particular a recorded sale is stored
by `sell_holding` exactly as the app stores it, so the Impulse Analyzer sees the sold trade the same way.

Rules for every function here:
* The caller owns the transaction: nothing here commits or rolls back. A router commits after success; the chat's
  `ActionService` runs the call inside a savepoint of the transaction that also records the action row.
* `user_id` is always the verified login's; every query filters on it, so another user's record is "not found".
* Failures raise `ServiceError(status_code, detail, code)`. Routers turn it into the same HTTPException as before.
"""
from __future__ import annotations

import datetime
import math
import uuid
from typing import Any, Dict, List, Optional

VALID_HOLDING_PERIODS = {"short", "medium", "long"}
VALID_ALERT_TYPES = {"universe_wide", "specific_stock", "portfolio_only"}
VALID_SCORE_TYPES = {"overall", "technical", "safety", "sentiment"}
VALID_TIMEFRAMES = {"short", "medium", "long"}
VALID_DIRECTIONS = {"above", "below"}
EDITABLE_ALERT_FIELDS = ("threshold_value", "direction", "timeframe", "score_type")


class ServiceError(Exception):
    """A refused write. `detail` is the REST message (unchanged); `code` is a stable machine code the chat maps to its own words."""

    def __init__(self, status_code: int, detail: str, code: str = "invalid"):
        super().__init__(detail)
        self.status_code, self.detail, self.code = status_code, detail, code


def _uuid(value: Any) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _models():
    import models
    return models


# ============================================================================================ holdings
def check_new_holding(quantity: Any, avg_price: Any, period: Any) -> None:
    if quantity <= 0:
        raise ServiceError(400, "Quantity must be greater than 0", "quantity_invalid")
    if avg_price <= 0:
        raise ServiceError(400, "Average buy price must be greater than 0", "price_invalid")
    if period not in VALID_HOLDING_PERIODS:
        raise ServiceError(400, "Invalid intended_holding_period", "period_invalid")


def create_holding(db, user_id: str, stock_symbol: str, quantity: int, avg_price: float, purchase_date: datetime.date,
                   intended_holding_period: str):
    check_new_holding(quantity, avg_price, intended_holding_period)
    models = _models()
    # Normalize case before lookup/storage -- SymbolMapping.stock_symbol is stored uppercase, and every other query
    # in this API matches on the uppercase form (see stocks.py's symbol.upper()).
    symbol = stock_symbol.strip().upper()
    mapping = db.query(models.SymbolMapping).filter(models.SymbolMapping.stock_symbol == symbol).first()
    if not mapping:
        raise ServiceError(400, "Invalid stock symbol", "symbol_unknown")
    row = models.PortfolioHolding(stock_symbol=symbol, quantity=quantity, avg_price=avg_price, purchase_date=purchase_date,
                                  intended_holding_period=intended_holding_period, user_id=user_id, status="held")
    db.add(row)
    db.flush()
    return row


def get_holding(db, user_id: str, holding_id: Any, held_only: bool = False, lock: bool = False):
    models = _models()
    P = models.PortfolioHolding
    conds = [P.id == _uuid(holding_id), P.user_id == user_id]
    if held_only:
        conds.append(P.status == "held")
    q = db.query(P).filter(*conds)
    return (q.with_for_update() if lock else q).first()


# Behaviour changes versus the inline REST code that this module replaced (not in spec/api.md; spec follow-up for the owner):
#   * PATCH /portfolio/holdings/{id} with an explicit null quantity or avg_price is now a 400 (it used to raise a TypeError, a 500).
#   * An alert with a non-finite threshold (NaN, infinity) is rejected with a 400.
#   * An alert with an invalid alert_type, score_type, timeframe or direction is a 400 (the table's CHECK used to make it a 500).
# The chat's extra rules (price above 0 and a sale date in range, symbol exists for alerts, threshold -100..100) apply only to the chat.
def update_holding(db, user_id: str, holding_id: Any, changes: Dict[str, Any]):
    row = get_holding(db, user_id, holding_id)
    if not row:
        raise ServiceError(404, "Holding not found", "holding_not_found")
    if "quantity" in changes and (changes["quantity"] is None or changes["quantity"] <= 0):
        raise ServiceError(400, "Quantity must be greater than 0", "quantity_invalid")
    if "avg_price" in changes and (changes["avg_price"] is None or changes["avg_price"] <= 0):
        raise ServiceError(400, "Average buy price must be greater than 0", "price_invalid")
    if "intended_holding_period" in changes and changes["intended_holding_period"] not in VALID_HOLDING_PERIODS:
        raise ServiceError(400, "Invalid intended_holding_period", "period_invalid")
    for key, value in changes.items():
        setattr(row, key, value)
    return row


def delete_holding(db, user_id: str, holding_id: Any) -> None:
    row = get_holding(db, user_id, holding_id)
    if not row:
        raise ServiceError(404, "Holding not found", "holding_not_found")
    db.delete(row)


def sell_holding(db, user_id: str, holding_id: Any, sold_quantity: int, sold_price: float, sold_date: datetime.date,
                 today: Optional[datetime.date] = None) -> List[Any]:
    """Record a full or partial sale of a HELD position (the same code path as POST /portfolio/holdings/{id}/sell).

    `today` is passed only by the chat's action branch: it adds the stricter rules of ask-ai-chatbot.md rule 21 (price
    above 0, date not in the future, date not before the purchase). The REST route leaves it None and keeps its
    original, looser checks (a price of 0 is accepted by the existing endpoint and by the table's CHECK)."""
    if sold_quantity <= 0:
        raise ServiceError(400, "Sell quantity must be greater than 0", "quantity_invalid")
    if sold_price < 0:
        raise ServiceError(400, "Selling price must be valid", "price_invalid")
    if today is not None and sold_price <= 0:
        raise ServiceError(400, "Selling price must be greater than 0", "price_invalid")
    if today is not None and sold_date > today:
        raise ServiceError(400, "Sale date cannot be in the future", "date_future")
    models = _models()
    # Row-level lock: without this, two concurrent sell requests for the same holding (e.g. a double-tap before the UI
    # disables the button) could both read the same pre-sale quantity, both pass the "not selling more than held"
    # check below, and both commit -- overselling the position or crashing on a second delete of an already-deleted
    # row. FOR UPDATE makes the second request block until the first commits, then re-read the row's post-sale state.
    row = get_holding(db, user_id, holding_id, held_only=True, lock=True)
    if not row:
        raise ServiceError(404, "Held position not found", "holding_not_found")
    if today is not None and sold_date < row.purchase_date:
        raise ServiceError(400, "Sale date cannot be before the purchase date", "date_before_purchase")
    if sold_quantity > row.quantity:
        raise ServiceError(400, "Cannot sell more than held quantity", "quantity_exceeds_held")

    if sold_quantity == row.quantity:
        row.status = "sold"
        row.sold_quantity = sold_quantity
        row.sold_price = sold_price
        row.sold_date = sold_date
        return [row]
    # Partial sell: close original row and create two new ones
    row_a = models.PortfolioHolding(user_id=user_id, stock_symbol=row.stock_symbol, quantity=sold_quantity, avg_price=row.avg_price,
                                    purchase_date=row.purchase_date, intended_holding_period=row.intended_holding_period,
                                    status="sold", sold_quantity=sold_quantity, sold_price=sold_price, sold_date=sold_date)
    row_b = models.PortfolioHolding(user_id=user_id, stock_symbol=row.stock_symbol, quantity=row.quantity - sold_quantity, avg_price=row.avg_price,
                                    purchase_date=row.purchase_date, intended_holding_period=row.intended_holding_period, status="held")
    db.delete(row)
    db.add(row_a)
    db.add(row_b)
    return [row_a, row_b]


# ============================================================================================ alerts
def check_alert_values(score_type: Any, timeframe: Any, direction: Any, threshold_value: Any, alert_type: Any = None) -> None:
    """Enumerations and a finite threshold. The table's CHECK constraints reject the same values; checking here turns a
    database error into a clear 400. The -100..+100 range of a score is checked by the chat's planner only."""
    if alert_type is not None and alert_type not in VALID_ALERT_TYPES:
        raise ServiceError(400, "Invalid alert_type", "alert_type_invalid")
    if score_type not in VALID_SCORE_TYPES:
        raise ServiceError(400, "Invalid score_type", "score_type_invalid")
    if timeframe not in VALID_TIMEFRAMES:
        raise ServiceError(400, "Invalid timeframe", "timeframe_invalid")
    if direction not in VALID_DIRECTIONS:
        raise ServiceError(400, "Invalid direction", "direction_invalid")
    if threshold_value is None or isinstance(threshold_value, bool) or not math.isfinite(float(threshold_value)):
        raise ServiceError(400, "Invalid threshold_value", "threshold_invalid")


def create_alert(db, user_id: str, alert_type: str, stock_symbol: Optional[str], score_type: str, timeframe: str,
                 threshold_value: float, direction: str, check_symbol: bool = False):
    """`check_symbol` is True only for the chat (rule 22: "a symbol not in symbol_mapping" is refused); the REST route keeps
    its original behaviour of not looking the symbol up."""
    if alert_type == "specific_stock" and not stock_symbol:
        raise ServiceError(400, "stock_symbol is required for specific_stock alerts", "symbol_required")
    if alert_type != "specific_stock" and stock_symbol:
        stock_symbol = None
    if stock_symbol:
        stock_symbol = stock_symbol.upper()
    check_alert_values(score_type, timeframe, direction, threshold_value, alert_type)
    models = _models()
    if check_symbol and stock_symbol:
        if not db.query(models.SymbolMapping).filter(models.SymbolMapping.stock_symbol == stock_symbol).first():
            raise ServiceError(400, "Invalid stock symbol", "symbol_unknown")
    row = models.Alert(user_id=user_id, alert_type=alert_type, stock_symbol=stock_symbol, score_type=score_type, timeframe=timeframe,
                       threshold_value=threshold_value, direction=direction, status="active")
    db.add(row)
    db.flush()
    return row


def get_alert(db, user_id: str, alert_id: Any, lock: bool = False):
    models = _models()
    A = models.Alert
    q = db.query(A).filter(A.id == _uuid(alert_id), A.user_id == user_id)
    return (q.with_for_update() if lock else q).first()


def edit_alert(db, user_id: str, alert_id: Any, changes: Dict[str, Any]):
    """NEW (Stage 3a, ask-ai-chatbot.md C18): change the threshold, direction, timeframe or score type of the caller's own
    ACTIVE alert. The alert's type and stock never change (create a new alert for that). An alert that has already fired is
    refused: alerts.md says a fired alert is never re-evaluated, and watching the same condition again needs a new alert."""
    if not changes or set(changes) - set(EDITABLE_ALERT_FIELDS):
        raise ServiceError(400, "Nothing to change", "nothing_to_change")
    row = get_alert(db, user_id, alert_id, lock=True)
    if not row:
        raise ServiceError(404, "Alert not found", "alert_not_found")
    if row.status != "active":
        raise ServiceError(409, "Alert has already triggered; create a new alert instead", "alert_triggered")
    merged = {"score_type": row.score_type, "timeframe": row.timeframe, "direction": row.direction, "threshold_value": row.threshold_value, **changes}
    check_alert_values(merged["score_type"], merged["timeframe"], merged["direction"], merged["threshold_value"])
    for key, value in changes.items():
        setattr(row, key, value)
    return row


def delete_alert(db, user_id: str, alert_id: Any) -> None:
    row = get_alert(db, user_id, alert_id)
    if not row:
        raise ServiceError(404, "Alert not found", "alert_not_found")
    db.delete(row)
