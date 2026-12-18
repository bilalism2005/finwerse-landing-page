from sqlalchemy import Column, Integer, SmallInteger, BigInteger, Boolean, String, Float, DateTime, Date, UniqueConstraint, CheckConstraint, Text
from sqlalchemy.sql import func, true
from sqlalchemy.dialects.postgresql import UUID
import uuid
from database import Base
from pgvector.sqlalchemy import Vector

class SymbolMapping(Base):
    __tablename__ = "symbol_mapping"
    stock_symbol = Column(String, primary_key=True)
    angel_token = Column(String, nullable=True)
    indianapi_id = Column(String, nullable=True)
    eodhd_symbol = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    # 1 = Nifty 100 (news daily), 2 = Nifty 101-500 (news every 4th trading day),
    # 3 = everything else (no news request). Written only by scripts/sync_news_tiers.py.
    news_tier = Column(SmallInteger, nullable=False, server_default="3")
    # Last successful IndianAPI /stock fetch whose recentNews was ingested. Written by the batch job.
    last_news_check = Column(DateTime(timezone=True), nullable=True)
    # Search metadata, written only by scripts/sync_company_names.py
    # (spec/capabilities/stock-search.md). aliases is a JSON array as text; NULL = none.
    company_name = Column(Text, nullable=True)
    aliases = Column(Text, nullable=True)
    # equity | etf | other; NULL = not yet classified (treated as eligible). Written only by
    # scripts/classify_instruments.py (spec/capabilities/price-adjustment.md rules 35-39).
    instrument_type = Column(Text, nullable=True)
    training_eligible = Column(Boolean, nullable=False, server_default=true())

class StockScore(Base):
    __tablename__ = "stock_scores"
    stock_symbol = Column(String, primary_key=True)
    # Means "the News+Safety job (Job B) finished this stock's full score refresh"
    # (spec/capabilities/batch-performance.md rule 28). Deliberately NO onupdate:
    # Job A's technical-only write must not bump it; Job B sets it explicitly.
    computed_at = Column(DateTime(timezone=True), server_default=func.now())
    data_status = Column(String, nullable=True, server_default="SUCCESS")  # SUCCESS, RATE_LIMITED, FAILED
    # Written only by Job A (Prices + Technical): when this stock's technical scores were
    # last written, and Job A's Angel One outcome (SUCCESS | RATE_LIMITED | FAILED).
    technical_computed_at = Column(DateTime(timezone=True), nullable=True)
    technical_status = Column(String, nullable=True)

    technical_score_short = Column(Float, nullable=True, index=True)
    technical_score_medium = Column(Float, nullable=True, index=True)
    technical_score_long = Column(Float, nullable=True, index=True)

    safety_score_short = Column(Float, nullable=True, index=True)
    safety_score_medium = Column(Float, nullable=True, index=True)
    safety_score_long = Column(Float, nullable=True, index=True)
    
    sentiment_score_short = Column(String, nullable=True) # Stored as string to handle "Not Available"
    sentiment_score_medium = Column(String, nullable=True)
    sentiment_score_long = Column(String, nullable=True)
    
    overall_score_short = Column(Float, nullable=True, index=True)
    overall_score_medium = Column(Float, nullable=True, index=True)
    overall_score_long = Column(Float, nullable=True, index=True)
    
    sector = Column(String, nullable=True)
    market_cap_category = Column(String, nullable=True)

    __table_args__ = (
        CheckConstraint('technical_score_short BETWEEN -100 AND 100', name='chk_technical_score_short'),
        CheckConstraint('technical_score_medium BETWEEN -100 AND 100', name='chk_technical_score_medium'),
        CheckConstraint('technical_score_long BETWEEN -100 AND 100', name='chk_technical_score_long'),
        CheckConstraint('overall_score_short BETWEEN -100 AND 100', name='chk_overall_score_short'),
        CheckConstraint('overall_score_medium BETWEEN -100 AND 100', name='chk_overall_score_medium'),
        CheckConstraint('overall_score_long BETWEEN -100 AND 100', name='chk_overall_score_long'),
    )

class StockCandle(Base):
    __tablename__ = "stock_candles"
    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_symbol = Column(String, index=True)
    timeframe = Column(String, index=True) # 'D', 'W', 'M'
    date = Column(DateTime(timezone=True), index=True)
    open = Column(Float)
    high = Column(Float)
    low = Column(Float)
    close = Column(Float)
    volume = Column(Float)

    __table_args__ = (
        CheckConstraint('open >= 0 AND close >= 0 AND high >= 0 AND low >= 0', name='chk_candle_positive'),
        CheckConstraint('high >= low', name='chk_candle_high_low'),
    )

class StockFundamental(Base):
    __tablename__ = "stock_fundamentals"
    stock_symbol = Column(String, primary_key=True)
    period = Column(String) # e.g. "Q1 2026", "FY2025"
    sales = Column(Float, nullable=True)
    eps = Column(Float, nullable=True)
    opm = Column(Float, nullable=True)
    roce = Column(Float, nullable=True)
    roe = Column(Float, nullable=True)
    debt_to_equity = Column(Float, nullable=True)
    pe_ratio = Column(Float, nullable=True)
    market_cap = Column(Float, nullable=True)
    fii_holding_pct = Column(Float, nullable=True)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    # Price at the last refresh; denominator for rescaling pe_ratio to the latest close.
    price_at_fetch = Column(Float, nullable=True)
    # JSON object of banded non-price Safety sub-scores. NULL = never refreshed under the 90-day scheme.
    safety_components = Column(Text, nullable=True)

class ApiUsage(Base):
    __tablename__ = "api_usage"
    provider = Column(String, primary_key=True)
    period = Column(String, primary_key=True)  # IST calendar month, 'YYYY-MM'
    calls = Column(Integer, nullable=False, default=0, server_default="0")

class BatchRun(Base):
    """Per-job, per-day run status of the split daily batch (spec/data.md -> BatchRun)."""
    __tablename__ = "batch_runs"
    run_date = Column(Date, primary_key=True)        # IST calendar date of the run
    job = Column(String, primary_key=True)           # 'prices_technical' | 'news_safety'
    status = Column(String, nullable=False)          # running | completed | time_budget_stopped | failed
    started_at = Column(DateTime(timezone=True), nullable=False)
    heartbeat_at = Column(DateTime(timezone=True), nullable=False)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    stocks_total = Column(Integer, nullable=True)
    stocks_ok = Column(Integer, nullable=True)
    stocks_failed = Column(Integer, nullable=True)
    stocks_skipped = Column(Integer, nullable=True)
    summary = Column(Text, nullable=True)            # BATCH_SUMMARY payload as JSON

class StockNews(Base):
    __tablename__ = "stock_news"
    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_symbol = Column(String, index=True)
    article_date = Column(DateTime(timezone=True), index=True)
    polarity = Column(Float)
    source_url = Column(String, unique=True, index=True) # Used for deduplication
    headline = Column(String, nullable=True) # For auditability -- spot-checking sentiment-service output against what the article actually said
    # Genuine trafilatura-extracted article body, persisted only when extraction
    # succeeded during batch scoring (mirrors the in-memory >50-char success
    # condition in batch_processor.py). NULL for pre-existing rows or failed
    # extractions. Must never appear in /sentiment-feed/market|portfolio|search.
    full_text = Column(Text, nullable=True)
    # IndianAPI's short recentNews[].summary, persisted independent of full_text
    # extraction success -- the mobile in-app reader's fallback when full_text
    # is NULL. Must never appear in /sentiment-feed/market|portfolio|search.
    summary = Column(Text, nullable=True)

class StockHistoricalScore(Base):
    __tablename__ = "stock_historical_scores"
    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_symbol = Column(String, index=True)
    date = Column(DateTime(timezone=True), index=True)
    technical_score_short = Column(Float, nullable=True)
    technical_score_medium = Column(Float, nullable=True)
    technical_score_long = Column(Float, nullable=True)
    
    __table_args__ = (
        UniqueConstraint('stock_symbol', 'date', name='uq_stock_symbol_date'),
        CheckConstraint('technical_score_short BETWEEN -100 AND 100', name='chk_hist_technical_score_short'),
        CheckConstraint('technical_score_medium BETWEEN -100 AND 100', name='chk_hist_technical_score_medium'),
        CheckConstraint('technical_score_long BETWEEN -100 AND 100', name='chk_hist_technical_score_long'),
    )

class StockIndicatorValue(Base):
    __tablename__ = "stock_indicator_values"
    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_symbol = Column(String, index=True)
    date = Column(DateTime(timezone=True), index=True)
    timeframe = Column(String, index=True) # 'D', 'W', 'M'
    
    cci_value = Column(Float, nullable=True)
    cci_sma = Column(Float, nullable=True)
    cci_crossover = Column(Float, nullable=True)
    
    rsi_value = Column(Float, nullable=True)
    rsi_sma = Column(Float, nullable=True)
    rsi_crossover = Column(Float, nullable=True)
    
    macd_line = Column(Float, nullable=True)
    macd_signal = Column(Float, nullable=True)
    macd_crossover = Column(Float, nullable=True)
    
    __table_args__ = (
        UniqueConstraint('stock_symbol', 'date', 'timeframe', name='uq_stock_indicator_value'),
    )

from sqlalchemy import Index

class CorporateAction(Base):
    """NSE splits/bonuses/face-value changes plus quarantined other actions and detector rows,
    with the batch's own evaluation (spec/data.md -> CorporateAction). Never edited by a human."""
    __tablename__ = "corporate_actions"
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    stock_symbol = Column(Text, nullable=False)
    ex_date = Column(Date, nullable=False)
    action_type = Column(Text, nullable=False)   # split | bonus | other | unexplained
    subject = Column(Text, nullable=False)
    expected_factor = Column(Float, nullable=True)
    status = Column(Text, nullable=False)        # applied | no_seam | quarantined | ignored
    reason = Column(Text, nullable=True)
    source = Column(Text, nullable=False)        # nse | detected
    isin = Column(Text, nullable=True)
    seam_date = Column(Date, nullable=True)
    observed_price_ratio = Column(Float, nullable=True)
    observed_volume_ratio = Column(Float, nullable=True)
    applied_factor = Column(Float, nullable=True)
    evaluated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    status_changed_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    rescored_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint('stock_symbol', 'ex_date', 'action_type', 'subject', name='corporate_actions_uq'),
        CheckConstraint('(expected_factor IS NULL OR expected_factor > 0) AND (applied_factor IS NULL OR applied_factor > 0)',
                        name='corporate_actions_factor_chk'),
        CheckConstraint("action_type IN ('split','bonus','other','unexplained')", name='corporate_actions_type_chk'),
        CheckConstraint("status IN ('applied','no_seam','quarantined','ignored')", name='corporate_actions_status_chk'),
        CheckConstraint("source IN ('nse','detected')", name='corporate_actions_source_chk'),
        Index('corporate_actions_status_idx', 'status'),
    )

class HistoricalScoreRestatement(Base):
    """Pre-restatement copy of a stock_historical_scores row (spec/data.md -> HistoricalScoreRestatement)."""
    __tablename__ = "historical_score_restatements"
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    stock_symbol = Column(Text, nullable=False)
    date = Column(DateTime(timezone=True), nullable=False)   # timestamptz, as stock_historical_scores.date
    technical_score_short = Column(Float, nullable=True)
    technical_score_medium = Column(Float, nullable=True)
    technical_score_long = Column(Float, nullable=True)
    corporate_action_id = Column(BigInteger, nullable=True)   # no FK
    restated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        Index('historical_score_restatements_sym_date_idx', 'stock_symbol', 'date'),
    )

class PortfolioHolding(Base):
    __tablename__ = "portfolio_holdings"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(String, index=True, nullable=False) # Supabase auth user UUID stored as string
    stock_symbol = Column(String, index=True, nullable=False)
    quantity = Column(Integer, nullable=False)
    avg_price = Column(Float, nullable=False)
    purchase_date = Column(Date, nullable=False)
    intended_holding_period = Column(String, nullable=False) # 'short', 'medium', 'long'
    status = Column(String, nullable=False, default='held', index=True) # 'held', 'sold'
    
    sold_quantity = Column(Integer, nullable=True)
    sold_date = Column(Date, nullable=True)
    sold_price = Column(Float, nullable=True)
    
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    
    __table_args__ = (
        CheckConstraint("status IN ('held', 'sold')", name='chk_holding_status'),
        CheckConstraint("intended_holding_period IN ('short', 'medium', 'long')", name='chk_holding_period'),
        # apps/mobile/src/store/portfolioStore.ts writes directly to Supabase
        # before falling back to the API, bypassing portfolio.py's
        # application-level validation entirely on that primary path. These
        # constraints are the backstop that holds regardless of which write
        # path (direct Supabase, the API, or any future one) is used.
        CheckConstraint("quantity > 0", name='chk_holding_quantity_positive'),
        CheckConstraint("avg_price > 0", name='chk_holding_avg_price_positive'),
        CheckConstraint("sold_quantity IS NULL OR sold_quantity > 0", name='chk_holding_sold_quantity_positive'),
        CheckConstraint("sold_price IS NULL OR sold_price >= 0", name='chk_holding_sold_price_non_negative'),
        Index('ix_portfolio_user_status', 'user_id', 'status'),
    )

class CorporateFiling(Base):
    __tablename__ = "corporate_filings"
    id = Column(Integer, primary_key=True, autoincrement=True)
    stock_symbol = Column(String, index=True, nullable=False)
    filing_type = Column(String, index=True, nullable=False)
    filing_date = Column(DateTime(timezone=True), index=True, nullable=False)
    source_url = Column(String, nullable=True)
    chunk_text = Column(Text, nullable=False)
    # sentence-transformers/all-MiniLM-L6-v2 produces 384-dimensional embeddings
    embedding_vector = Column(Vector(384), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

class Alert(Base):
    __tablename__ = "alerts"
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(String, index=True, nullable=False)
    alert_type = Column(String, nullable=False) # 'universe_wide', 'specific_stock', 'portfolio_only'
    stock_symbol = Column(String, nullable=True) # Only for specific_stock
    score_type = Column(String, nullable=False) # 'overall', 'technical', 'safety', 'sentiment'
    timeframe = Column(String, nullable=False) # 'short', 'medium', 'long'
    threshold_value = Column(Float, nullable=False)
    direction = Column(String, nullable=False) # 'above', 'below'
    status = Column(String, default='active', index=True) # 'active', 'triggered'
    triggered_date = Column(Date, nullable=True)
    triggered_symbol = Column(String, nullable=True) # Record which stock triggered it
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    __table_args__ = (
        CheckConstraint("alert_type IN ('universe_wide', 'specific_stock', 'portfolio_only')", name='chk_alert_type'),
        CheckConstraint("score_type IN ('overall', 'technical', 'safety', 'sentiment')", name='chk_score_type'),
        CheckConstraint("timeframe IN ('short', 'medium', 'long')", name='chk_alert_timeframe'),
        CheckConstraint("direction IN ('above', 'below')", name='chk_direction'),
        CheckConstraint("status IN ('active', 'triggered')", name='chk_status'),
    )

class UserDevice(Base):
    __tablename__ = "user_devices"
    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(String, index=True, nullable=False)
    expo_push_token = Column(String, unique=True, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

