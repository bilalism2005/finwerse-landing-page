from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from sqlalchemy import or_, and_, desc
from datetime import date, timedelta
import uuid
import models
from database import get_db
import auth
from services import portfolio_actions as actions

router = APIRouter(prefix="", tags=["alerts"])

class AlertCreate(BaseModel):
    alert_type: str = Field(..., description="'universe_wide', 'specific_stock', 'portfolio_only'")
    stock_symbol: str = None
    score_type: str = Field(..., description="'overall', 'technical', 'safety', 'sentiment'")
    timeframe: str = Field(..., description="'short', 'medium', 'long'")
    threshold_value: float
    direction: str = Field(..., description="'above', 'below'")

class PushTokenCreate(BaseModel):
    expo_push_token: str

@router.post("/alerts")
def create_alert(
    alert_data: AlertCreate,
    current_user_id: str = Depends(auth.get_current_user),
    db: Session = Depends(get_db)
):
    # The checks and the write live in services/portfolio_actions.py so the Ask AI chat's confirmed actions run the
    # same code (spec/capabilities/ask-ai-chatbot.md rule 22).
    try:
        db_alert = actions.create_alert(db, current_user_id, alert_data.alert_type, alert_data.stock_symbol, alert_data.score_type,
                                        alert_data.timeframe, alert_data.threshold_value, alert_data.direction)
    except actions.ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    db.commit()
    db.refresh(db_alert)
    return db_alert

@router.get("/alerts")
def get_alerts(
    current_user_id: str = Depends(auth.get_current_user),
    db: Session = Depends(get_db)
):
    """
    Returns active alerts AND triggered alerts from the last 5 days.
    """
    five_days_ago = date.today() - timedelta(days=5)
    
    alerts = db.query(models.Alert).filter(
        models.Alert.user_id == current_user_id,
        or_(
            models.Alert.status == 'active',
            and_(
                models.Alert.status == 'triggered',
                models.Alert.triggered_date >= five_days_ago
            )
        )
    ).order_by(
        models.Alert.status.asc(), # 'active' comes before 'triggered'
        desc(models.Alert.created_at)
    ).all()
    
    return alerts

@router.delete("/alerts/{alert_id}")
def delete_alert(
    alert_id: uuid.UUID,
    current_user_id: str = Depends(auth.get_current_user),
    db: Session = Depends(get_db)
):
    try:
        actions.delete_alert(db, current_user_id, alert_id)
    except actions.ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    db.commit()
    return {"message": "Alert deleted successfully"}

@router.post("/users/push-token")
def register_push_token(
    token_data: PushTokenCreate,
    current_user_id: str = Depends(auth.get_current_user),
    db: Session = Depends(get_db)
):
    # Check if user already has this token registered
    existing = db.query(models.UserDevice).filter(
        models.UserDevice.user_id == current_user_id,
        models.UserDevice.expo_push_token == token_data.expo_push_token
    ).first()
    
    if existing:
        return {"message": "Token already registered"}
        
    new_device = models.UserDevice(
        user_id=current_user_id,
        expo_push_token=token_data.expo_push_token
    )
    db.add(new_device)
    db.commit()
    return {"message": "Token registered successfully"}
