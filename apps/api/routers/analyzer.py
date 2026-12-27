from typing import Dict, List, Optional
import datetime
import threading
import time
from collections import deque
from pydantic import BaseModel, Field
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import select, desc, text, func
import math
from datetime import timedelta
import models
from database import get_db
import auth
from services.tools import resolve_symbol

router = APIRouter(prefix="/analyzer", tags=["analyzer"])

class CustomTradeItem(BaseModel):
    stock_symbol: str
    buy_price: float
    buy_date: datetime.date
    sell_price: float
    sell_date: datetime.date
    quantity: int
    intended_holding_period: Optional[str] = "short"

# Owner 2026-12-25: /custom-impulse needed no login (a tracked gap). It now needs a signed-in user, takes at most
# CUSTOM_MAX_TRADES trades a call (each trade runs several database reads) and at most CUSTOM_CALLS_PER_WINDOW calls per user
# in CUSTOM_WINDOW_SECONDS (kept in this process; enough for one server).
CUSTOM_MAX_TRADES = 100
CUSTOM_CALLS_PER_WINDOW = 20
CUSTOM_WINDOW_SECONDS = 600
_custom_calls: Dict[str, deque] = {}
_custom_lock = threading.Lock()


def custom_rate_ok(user_id: str, now: Optional[float] = None) -> bool:
    """True and counted when this user may call /custom-impulse now; False when the limit is reached."""
    now = time.monotonic() if now is None else now
    with _custom_lock:
        q = _custom_calls.setdefault(user_id, deque())
        while q and now - q[0] >= CUSTOM_WINDOW_SECONDS:
            q.popleft()
        if len(q) >= CUSTOM_CALLS_PER_WINDOW:
            return False
        q.append(now)
        if len(_custom_calls) > 10000:          # never grows without bound
            for k in [k for k, v in _custom_calls.items() if not v][:5000]:
                _custom_calls.pop(k, None)
        return True


class CustomImpulseRequest(BaseModel):
    trades: List[CustomTradeItem] = Field(..., max_length=CUSTOM_MAX_TRADES)

def get_historical_score(db: Session, symbol: str, date_val, timeframe: str):
    score_record = db.query(models.StockHistoricalScore).filter(
        models.StockHistoricalScore.stock_symbol == symbol,
        models.StockHistoricalScore.date <= date_val
    ).order_by(desc(models.StockHistoricalScore.date)).first()
    
    if not score_record:
        return None
        
    if timeframe == 'short':
        return score_record.technical_score_short
    elif timeframe == 'medium':
        return score_record.technical_score_medium
    else:
        return score_record.technical_score_long

def get_nearest_right_date(db: Session, symbol: str, actual_date, timeframe: str, is_buy: bool):
    col_name = f"technical_score_{timeframe}"
    condition = ">= 80" if is_buy else "<= -80"
    
    query = text(f"""
        SELECT date FROM stock_historical_scores
        WHERE stock_symbol = :symbol 
        AND {col_name} {condition}
        AND {col_name} IS NOT NULL
        ORDER BY ABS(EXTRACT(EPOCH FROM (date - :actual_date))) ASC
        LIMIT 1
    """)
    
    result = db.execute(query, {"symbol": symbol, "actual_date": actual_date}).first()
    if result:
        return result.date
    return None

def get_price_on_date(db: Session, symbol: str, target_date):
    candle = db.query(models.StockCandle).filter(
        models.StockCandle.stock_symbol == symbol,
        models.StockCandle.timeframe == 'D',
        models.StockCandle.date <= target_date
    ).order_by(desc(models.StockCandle.date)).first()
    
    if candle:
        return candle.close
    return None

# ------------------------------------------------------------------ I1: trading days only (custom trades)
IST = datetime.timezone(timedelta(hours=5, minutes=30))


def fmt_day(d: datetime.date) -> str:
    """12 Jan 2025 (spec/capabilities/impulse-analyzer.md I1)."""
    return f"{d.day} {d.strftime('%b %Y')}"


def _ist_day_start(d: datetime.date) -> datetime.datetime:
    return datetime.datetime(d.year, d.month, d.day, tzinfo=IST)


def _ist_date(ts) -> Optional[datetime.date]:
    if ts is None:
        return None
    if isinstance(ts, datetime.datetime):
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=datetime.timezone.utc)
        return ts.astimezone(IST).date()
    return ts


class _CandleDays:
    """Stored NSE daily candles of one symbol, read per question (no score is computed)."""

    def __init__(self, db: Session, symbol: str):
        self.db, self.symbol = db, symbol
        C = models.StockCandle
        self._base = db.query(C).filter(C.stock_symbol == symbol, C.timeframe == 'D')
        newest = db.query(func.max(C.date)).filter(C.stock_symbol == symbol, C.timeframe == 'D').scalar()
        self.newest = _ist_date(newest)

    def has(self, d: datetime.date) -> bool:
        C = models.StockCandle
        start = _ist_day_start(d)
        return self._base.filter(C.date >= start, C.date < start + timedelta(days=1)).first() is not None

    def previous(self, d: datetime.date) -> Optional[datetime.date]:
        C = models.StockCandle
        r = self.db.query(func.max(C.date)).filter(C.stock_symbol == self.symbol, C.timeframe == 'D',
                                                   C.date < _ist_day_start(d)).scalar()
        return _ist_date(r)

    def next(self, d: datetime.date) -> Optional[datetime.date]:
        C = models.StockCandle
        r = self.db.query(func.min(C.date)).filter(C.stock_symbol == self.symbol, C.timeframe == 'D',
                                                   C.date >= _ist_day_start(d) + timedelta(days=1)).scalar()
        return _ist_date(r)


def _try_sentence(prev_day, next_day) -> str:
    days = [fmt_day(x) for x in (prev_day, next_day) if x is not None]
    return f" Try {' or '.join(days)}." if days else ""


def check_trade_date(days: _CandleDays, d: datetime.date) -> Optional[dict]:
    """None when `d` is a stored trading day; else the not_trading_day detail (without trade/field)."""
    if days.newest is not None and d > days.newest:
        return {"date": str(d), "previous_trading_day": str(days.newest), "next_trading_day": None,
                "message": f"We have no price for {fmt_day(d)} yet. The latest day we have is {fmt_day(days.newest)}."}
    weekend = d.weekday() >= 5
    if not weekend and (days.newest is None or days.has(d)):
        return None   # a weekday with a stored candle (or a symbol with no candles at all: evaluated as before)
    prev_day = days.previous(d) if days.newest is not None else None
    next_day = days.next(d) if days.newest is not None else None
    if weekend:
        msg = f"{fmt_day(d)} was a {d.strftime('%A')}, so the market was closed." + _try_sentence(prev_day, next_day)
    else:
        msg = (f"We have no NSE price for {days.symbol} on {fmt_day(d)}. The market may have been closed."
               + _try_sentence(prev_day, next_day))
    return {"date": str(d), "previous_trading_day": str(prev_day) if prev_day else None,
            "next_trading_day": str(next_day) if next_day else None, "message": msg}


def validate_custom_trades(db: Session, trades) -> Optional[dict]:
    """I1: the first problem among the custom trades as a 422 detail, or None. Runs before any trade is evaluated."""
    cache: Dict[str, _CandleDays] = {}
    for idx, t in enumerate(trades, start=1):
        if t.sell_date < t.buy_date:
            return {"code": "sell_before_buy", "trade": idx, "message": "The sale date is before the purchase date."}
        sym = resolve_symbol(db, t.stock_symbol)
        days = cache.get(sym)
        if days is None:
            days = cache[sym] = _CandleDays(db, sym)
        for field in ("buy_date", "sell_date"):
            problem = check_trade_date(days, getattr(t, field))
            if problem is not None:
                return {"code": "not_trading_day", "trade": idx, "field": field, **problem}
    return None


def evaluate_single_trade(db: Session, trade_id: str, symbol: str, buy_price: float, buy_date: datetime.date, sell_price: float, sell_date: datetime.date, quantity: int, timeframe: str):
    actual_profit = (sell_price - buy_price) * quantity
    if actual_profit >= 0:
        return None  # Only analyze losing trades

    input_symbol = symbol   # I4: as entered (custom) or stored (sold holdings)
    canonical_sym = resolve_symbol(db, symbol)
    
    # Calculate actual duration to determine timeframe bucket
    days_held = (sell_date - buy_date).days
    if days_held < 30:
        tf = "short"
    elif days_held < 180:
        tf = "medium"
    else:
        tf = "long"

    capital_deployed = buy_price * quantity
    if capital_deployed <= 0:
        return None

    buy_score = get_historical_score(db, canonical_sym, buy_date, tf)
    sell_score = get_historical_score(db, canonical_sym, sell_date, tf)

    if buy_score is None or sell_score is None:
        return None  # Missing historical data, reject trade analysis

    is_buy_right = buy_score >= 80
    is_sell_right = sell_score <= -80

    actual = {
        "buy_date": str(buy_date),
        "buy_price": buy_price,
        "sell_date": str(sell_date),
        "sell_price": sell_price,
        "profit": actual_profit
    }
    if is_buy_right and is_sell_right:
        # I2: one shape for every trade; the counterfactual equals the actual trade.
        return {
            "id": trade_id,
            "stock_symbol": canonical_sym,
            "input_symbol": input_symbol,
            "bucket": tf,
            "quantity": quantity,
            "is_impulse": False,
            "actual": actual,
            "counterfactual": dict(actual),
            "rupee_cost": 0.0,
            "zero_cost_reason": "matched_rule",
        }

    cf_buy_date = buy_date
    cf_buy_price = buy_price
    cf_sell_date = sell_date
    cf_sell_price = sell_price

    if not is_buy_right:
        nearest_buy = get_nearest_right_date(db, canonical_sym, buy_date, tf, True)
        if nearest_buy:
            p = get_price_on_date(db, canonical_sym, nearest_buy)
            if p and p > 0:
                cf_buy_date = nearest_buy
                cf_buy_price = p

    if not is_sell_right:
        nearest_sell = get_nearest_right_date(db, canonical_sym, sell_date, tf, False)
        if nearest_sell:
            p = get_price_on_date(db, canonical_sym, nearest_sell)
            if p and p > 0:
                cf_sell_date = nearest_sell
                cf_sell_price = p

    # Counterfactual with same capital deployed
    cf_quantity = capital_deployed / cf_buy_price if cf_buy_price > 0 else quantity
    cf_profit = (cf_sell_price - cf_buy_price) * cf_quantity

    rupee_diff = cf_profit - actual_profit
    # Treat as impulse if counterfactual was materially better or actual was a losing trade against data
    is_impulse = rupee_diff > 0
    rupee_cost = round(max(0.0, rupee_diff), 2)
    # I2: why the cost is 0. No date was replaced -> the rule found no usable day; else its days were not better.
    substituted = (cf_buy_date != buy_date) or (cf_sell_date != sell_date)
    if rupee_cost > 0:
        zero_cost_reason = None
    elif not substituted:
        zero_cost_reason = "no_rule_date"
    else:
        zero_cost_reason = "rule_dates_not_better"

    return {
        "id": trade_id,
        "stock_symbol": canonical_sym,
        "input_symbol": input_symbol,
        "bucket": tf,
        "quantity": quantity,
        "is_impulse": is_impulse,
        "actual": actual,
        "counterfactual": {
            "buy_date": str(cf_buy_date),
            "buy_price": round(cf_buy_price, 2),
            "sell_date": str(cf_sell_date),
            "sell_price": round(cf_sell_price, 2),
            "profit": round(cf_profit, 2)
        },
        "rupee_cost": rupee_cost,
        "zero_cost_reason": zero_cost_reason,
    }

@router.get("/impulse")
def analyze_impulse(
    current_user_id: str = Depends(auth.get_current_user),
    db: Session = Depends(get_db)
):
    sold_trades = db.query(models.PortfolioHolding).filter(
        models.PortfolioHolding.user_id == current_user_id,
        models.PortfolioHolding.status == 'sold'
    ).all()
    
    impulse_trades = []
    total_cost = 0.0
    monthly_costs = {}
    
    for t in sold_trades:
        evaluated = evaluate_single_trade(
            db, str(t.id), t.stock_symbol, t.avg_price, t.purchase_date,
            t.sold_price, t.sold_date, t.sold_quantity or t.quantity,
            t.intended_holding_period
        )
        if evaluated and evaluated.get("is_impulse"):
            impulse_trades.append(evaluated)
            rc = evaluated["rupee_cost"]
            total_cost += rc
            
            # Aggregate monthly costs based on sell date
            month_key = t.sold_date.strftime("%Y-%m")
            monthly_costs[month_key] = monthly_costs.get(month_key, 0.0) + rc

    impulse_trades.sort(key=lambda x: x["rupee_cost"], reverse=True)
    return {
        "total_cost": round(total_cost, 2),
        "monthly_costs": {k: round(v, 2) for k, v in monthly_costs.items()},
        "trades": impulse_trades
    }

@router.post("/custom-impulse")
def analyze_custom_impulse(
    request: CustomImpulseRequest,
    current_user_id: str = Depends(auth.get_current_user),
    db: Session = Depends(get_db)
):
    """
    Analyzes user-submitted custom trades against historical technical indicators
    and calculates counterfactual timing and the timing cost by the score rule. Signed-in users only, rate limited.
    """
    if not custom_rate_ok(current_user_id):
        raise HTTPException(status_code=429, detail="Too many trade checks in a short time. Please try again in a few minutes.")
    problem = validate_custom_trades(db, request.trades)
    if problem is not None:
        raise HTTPException(status_code=422, detail=problem)
    impulse_trades = []
    total_cost = 0.0
    monthly_costs = {}

    for idx, t in enumerate(request.trades):
        trade_id = f"custom-{idx+1}"
        evaluated = evaluate_single_trade(
            db, trade_id, t.stock_symbol, t.buy_price, t.buy_date,
            t.sell_price, t.sell_date, t.quantity, t.intended_holding_period or "short"
        )
        if evaluated:
            impulse_trades.append(evaluated)
            if evaluated.get("is_impulse"):
                rc = evaluated["rupee_cost"]
                total_cost += rc
                
                # Aggregate monthly costs based on sell date
                month_key = t.sell_date.strftime("%Y-%m")
                monthly_costs[month_key] = monthly_costs.get(month_key, 0.0) + rc

    impulse_trades.sort(key=lambda x: x.get("rupee_cost", 0), reverse=True)
    return {
        "total_cost": round(total_cost, 2),
        "monthly_costs": {k: round(v, 2) for k, v in monthly_costs.items()},
        "trades": impulse_trades
    }
