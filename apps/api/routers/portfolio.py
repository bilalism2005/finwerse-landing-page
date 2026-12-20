import datetime
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, status, Query
from sqlalchemy.orm import Session
from pydantic import BaseModel, ConfigDict
import uuid

from database import get_db
import models
from auth import get_current_user
from services import portfolio_actions as actions

router = APIRouter(prefix="/portfolio", tags=["portfolio"])

VALID_HOLDING_PERIODS = actions.VALID_HOLDING_PERIODS

# Pydantic Schemas
class PortfolioHoldingBase(BaseModel):
    stock_symbol: str
    quantity: int
    avg_price: float
    purchase_date: datetime.date
    intended_holding_period: str

class PortfolioHoldingCreate(PortfolioHoldingBase):
    pass

class PortfolioHoldingUpdate(BaseModel):
    quantity: Optional[int] = None
    avg_price: Optional[float] = None
    purchase_date: Optional[datetime.date] = None
    intended_holding_period: Optional[str] = None

class PortfolioHoldingSell(BaseModel):
    sold_quantity: int
    sold_price: float
    sold_date: datetime.date

class PortfolioHoldingResponse(PortfolioHoldingBase):
    id: uuid.UUID
    user_id: str
    status: str
    sold_quantity: Optional[int] = None
    sold_date: Optional[datetime.date] = None
    sold_price: Optional[float] = None
    
    model_config = ConfigDict(from_attributes=True)

@router.post("/holdings", response_model=PortfolioHoldingResponse, status_code=status.HTTP_201_CREATED)
def create_holding(
    holding: PortfolioHoldingCreate, 
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user)
):
    # The checks and the write live in services/portfolio_actions.py so the Ask AI chat's confirmed actions run the
    # same code (spec/capabilities/ask-ai-chatbot.md rule 22). Messages and status codes are unchanged.
    try:
        db_holding = actions.create_holding(db, user_id, holding.stock_symbol, holding.quantity, holding.avg_price,
                                            holding.purchase_date, holding.intended_holding_period)
    except actions.ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    db.commit()
    db.refresh(db_holding)
    return db_holding

@router.get("/holdings", response_model=List[PortfolioHoldingResponse])
def get_holdings(
    status_filter: Optional[str] = Query(None, description="Filter by status (held or sold)"),
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user)
):
    query = db.query(models.PortfolioHolding).filter(models.PortfolioHolding.user_id == user_id)
    if status_filter:
        query = query.filter(models.PortfolioHolding.status == status_filter)
    
    return query.order_by(models.PortfolioHolding.created_at.desc()).all()

@router.patch("/holdings/{holding_id}", response_model=PortfolioHoldingResponse)
def update_holding(
    holding_id: uuid.UUID,
    holding_update: PortfolioHoldingUpdate,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user)
):
    try:
        db_holding = actions.update_holding(db, user_id, holding_id, holding_update.model_dump(exclude_unset=True))
    except actions.ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    db.commit()
    db.refresh(db_holding)
    return db_holding

@router.delete("/holdings/{holding_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_holding(
    holding_id: uuid.UUID,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user)
):
    try:
        actions.delete_holding(db, user_id, holding_id)
    except actions.ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    db.commit()
    return None

@router.post("/holdings/{holding_id}/sell", response_model=List[PortfolioHoldingResponse])
def sell_holding(
    holding_id: uuid.UUID,
    sell_data: PortfolioHoldingSell,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user)
):
    try:
        rows = actions.sell_holding(db, user_id, holding_id, sell_data.sold_quantity, sell_data.sold_price, sell_data.sold_date)
    except actions.ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    db.commit()
    for row in rows:
        db.refresh(row)
    return rows
