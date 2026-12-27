from sqlalchemy import Column, Integer, SmallInteger, BigInteger, Boolean, String, Float, DateTime, Date, UniqueConstraint, CheckConstraint, Text
from sqlalchemy.sql import func, true
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy import LargeBinary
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
    # News sentiment fix (2026-12-27, spec/capabilities/sentiment-feed.md N1-N10). Manual DDL:
    # migrations_manual/2026-12-27_news_sentiment_fix.sql (must be applied before this code is deployed).
    # Only rows with relevance='subject' at services.news_sentiment.SENTIMENT_VERSION count; `polarity` is
    # no longer read for meaning. source_url stays unique on its own until the phase-2 DDL (production code
    # on `main` still inserts with ON CONFLICT (source_url)).
    relevance = Column(Text, nullable=True)            # subject | mentioned | not_relevant | NULL (not re-scored)
    sentiment_score = Column(SmallInteger, nullable=True)   # -100..100
    sentiment_label = Column(Text, nullable=True)      # positive | neutral | negative
    sentiment_version = Column(Text, nullable=True)    # e.g. 'ai-1'
    sentiment_scored_at = Column(DateTime(timezone=True), nullable=True)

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


# ---------------------------------------------------------------------------------------------
# Data foundations for the probability models (spec/data.md -> "Data Foundations (2026-12-20)",
# spec/capabilities/data-foundations-for-models.md). The DDL is MANUAL (apps/api/migrations_manual/
# 2026-12-21_data_foundations.sql, with row-level security and the revokes create_all() never produces);
# these classes must declare exactly the same columns.
# ---------------------------------------------------------------------------------------------
class NiftyIndexCandle(Base):
    """Nifty 50 index daily history (price index), Angel One token 99926000. One row per IST trading date."""
    __tablename__ = "nifty_index_candles"
    date = Column(Date, primary_key=True)
    open = Column(Float, nullable=False)
    high = Column(Float, nullable=False)
    low = Column(Float, nullable=False)
    close = Column(Float, nullable=False)
    volume = Column(Float, nullable=True)       # NULL when the provider gives 0 or nothing (an index has no volume)
    source = Column(Text, nullable=False, server_default="angel_one")
    fetched_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        CheckConstraint('open > 0 AND low > 0 AND close > 0 AND high >= low', name='nifty_index_candles_chk'),
    )


class StockScoreDaily(Base):
    """Never-overwritten daily snapshot of all four scores for all three timeframes per stock (what was
    published after each batch run). Separate from stock_historical_scores (candle-keyed, technical only)."""
    __tablename__ = "stock_score_daily"
    stock_symbol = Column(Text, primary_key=True)
    score_date = Column(Date, primary_key=True)
    overall_score_short = Column(Float, nullable=True)
    overall_score_medium = Column(Float, nullable=True)
    overall_score_long = Column(Float, nullable=True)
    technical_score_short = Column(Float, nullable=True)
    technical_score_medium = Column(Float, nullable=True)
    technical_score_long = Column(Float, nullable=True)
    safety_score_short = Column(Float, nullable=True)
    safety_score_medium = Column(Float, nullable=True)
    safety_score_long = Column(Float, nullable=True)
    sentiment_score_short = Column(Float, nullable=True)    # NULL = "Not Available" (stock_scores holds text)
    sentiment_score_medium = Column(Float, nullable=True)
    sentiment_score_long = Column(Float, nullable=True)
    data_status = Column(Text, nullable=True)
    technical_status = Column(Text, nullable=True)
    scores_computed_at = Column(DateTime(timezone=True), nullable=True)
    technical_computed_at = Column(DateTime(timezone=True), nullable=True)
    safety_as_of = Column(Date, nullable=True)
    scoring_version = Column(Text, nullable=False)
    batch_run_id = Column(Text, nullable=False)
    code_commit = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        CheckConstraint(
            " AND ".join(f"COALESCE({s}_score_{tf}, 0) BETWEEN -100 AND 100"
                         for s in ("overall", "technical", "safety", "sentiment") for tf in ("short", "medium", "long")),
            name='stock_score_daily_range_chk'),
        Index('stock_score_daily_date_idx', 'score_date'),
    )


class SymbolListingEvent(Base):
    """Append-only record of symbols that disappear from NSE's listing (scripts/sync_listing_status.py)."""
    __tablename__ = "symbol_listing_events"
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    stock_symbol = Column(Text, nullable=False)
    event_date = Column(Date, nullable=False)
    event_type = Column(Text, nullable=False)   # not_in_listing | delisted | suspended | symbol_changed
    source = Column(Text, nullable=False)
    detail = Column(Text, nullable=True)
    detected_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        CheckConstraint("event_type IN ('not_in_listing','delisted','suspended','symbol_changed')",
                        name='symbol_listing_events_type_chk'),
        UniqueConstraint('stock_symbol', 'event_type', 'event_date', name='symbol_listing_events_uq'),
    )


# ---------------------------------------------------------------------------------------------
# Ask AI rebuild tables (spec/data.md -> "Ask AI rebuild"). The tables already exist in the database,
# created by the manual DDL there (with the partial indexes, row-level security and revokes that
# create_all() can never produce). They are declared on their OWN declarative base, so
# Base.metadata.create_all() in main.py never sees them and can neither create nor alter them.
# Indexes are deliberately not declared here: the manual DDL owns them.
# ---------------------------------------------------------------------------------------------
from sqlalchemy import ForeignKey, Numeric, text as _sql_text  # noqa: E402
from sqlalchemy.dialects.postgresql import ARRAY, JSONB  # noqa: E402
from sqlalchemy.orm import declarative_base  # noqa: E402

ChatBase = declarative_base()
_TS = DateTime(timezone=True)
# Nullable JSONB columns persist Python None as SQL NULL (not the JSON value null): the analytics views test
# "interrupt IS NOT NULL" and similar, so a JSON null would silently count every run.
_JSONB_NULLABLE = JSONB(none_as_null=True)
_EMPTY_ARR = _sql_text("'{}'")
_EMPTY_OBJ = _sql_text("'{}'::jsonb")
_EMPTY_LIST = _sql_text("'[]'::jsonb")


class ChatThread(ChatBase):
    __tablename__ = "chat_threads"
    id = Column(UUID(as_uuid=False), primary_key=True, server_default=_sql_text("gen_random_uuid()"))
    user_id = Column(Text, nullable=False)
    title = Column(Text, nullable=True)
    summary = Column(Text, nullable=True)
    summary_through_message_id = Column(UUID(as_uuid=False), nullable=True)
    entity_memory = Column(JSONB, nullable=False, server_default=_EMPTY_OBJ)
    message_count = Column(Integer, nullable=False, server_default="0")
    created_at = Column(_TS, nullable=False, server_default=func.now())
    last_active_at = Column(_TS, nullable=False, server_default=func.now())


class ChatMessage(ChatBase):
    __tablename__ = "chat_messages"
    id = Column(UUID(as_uuid=False), primary_key=True, server_default=_sql_text("gen_random_uuid()"))
    thread_id = Column(UUID(as_uuid=False), ForeignKey("chat_threads.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Text, nullable=False)
    role = Column(Text, nullable=False)
    kind = Column(Text, nullable=False, server_default="text")
    content = Column(Text, nullable=False)
    payload = Column(_JSONB_NULLABLE, nullable=True)
    run_id = Column(UUID(as_uuid=False), nullable=True)
    client_message_id = Column(UUID(as_uuid=False), nullable=True)
    created_at = Column(_TS, nullable=False, server_default=func.now())
    __table_args__ = (
        CheckConstraint("role IN ('user','assistant')", name="chat_messages_role_chk"),
        CheckConstraint("kind IN ('text','choices','confirm')", name="chat_messages_kind_chk"),
    )


class ChatRun(ChatBase):
    __tablename__ = "chat_runs"
    id = Column(UUID(as_uuid=False), primary_key=True, server_default=_sql_text("gen_random_uuid()"))
    user_id = Column(Text, nullable=True)
    user_pseudo_id = Column(Text, nullable=False)
    thread_id = Column(UUID(as_uuid=False), nullable=True)
    turn_index = Column(Integer, nullable=True)
    user_message_id = Column(UUID(as_uuid=False), nullable=True)
    assistant_message_id = Column(UUID(as_uuid=False), nullable=True)
    query_text = Column(Text, nullable=True)
    answer_text = Column(Text, nullable=True)
    primary_intent = Column(Text, nullable=True)
    intents = Column(ARRAY(Text), nullable=False, server_default=_EMPTY_ARR)
    stock_symbols = Column(ARRAY(Text), nullable=False, server_default=_EMPTY_ARR)
    entities = Column(JSONB, nullable=False, server_default=_EMPTY_OBJ)
    slots_missing = Column(ARRAY(Text), nullable=False, server_default=_EMPTY_ARR)
    tools_used = Column(JSONB, nullable=False, server_default=_EMPTY_LIST)
    fallback_types = Column(ARRAY(Text), nullable=False, server_default=_EMPTY_ARR)
    fallbacks_used = Column(JSONB, nullable=False, server_default=_EMPTY_LIST)
    gaps = Column(JSONB, nullable=False, server_default=_EMPTY_LIST)
    missing_cards = Column(JSONB, nullable=False, server_default=_EMPTY_LIST)
    verifier = Column(_JSONB_NULLABLE, nullable=True)
    verifier_issue_codes = Column(ARRAY(Text), nullable=False, server_default=_EMPTY_ARR)
    regenerations = Column(SmallInteger, nullable=False, server_default="0")
    safe_template_used = Column(Boolean, nullable=False, server_default="false")
    cache_hit = Column(Boolean, nullable=False, server_default="false")
    models = Column(JSONB, nullable=False, server_default=_EMPTY_LIST)
    external_calls = Column(JSONB, nullable=False, server_default=_EMPTY_LIST)
    tokens_in = Column(Integer, nullable=True)
    tokens_out = Column(Integer, nullable=True)
    cost_usd = Column(Numeric(12, 6), nullable=True)
    latency_ms = Column(Integer, nullable=True)
    latency_by_node = Column(_JSONB_NULLABLE, nullable=True)
    error_codes = Column(ARRAY(Text), nullable=False, server_default=_EMPTY_ARR)
    interrupt = Column(_JSONB_NULLABLE, nullable=True)
    pause_resolution = Column(Text, nullable=True)
    outcome = Column(Text, nullable=False)
    improvement_consent = Column(Boolean, nullable=False, server_default="false")
    prompt_version = Column(Text, nullable=True)
    graph_version = Column(Text, nullable=True)
    cards_version = Column(Text, nullable=True)
    created_at = Column(_TS, nullable=False, server_default=func.now())
    content_deleted_at = Column(_TS, nullable=True)
    __table_args__ = (
        CheckConstraint("outcome IN ('answered','partial','asked','declined','refused','error','cancelled','expired')", name="chat_runs_outcome_chk"),
        CheckConstraint("pause_resolution IS NULL OR pause_resolution IN ('answered','expired','dropped','cancelled')", name="chat_runs_pause_chk"),
        CheckConstraint("jsonb_typeof(gaps) = 'array'", name="chat_runs_gaps_chk"),
        CheckConstraint("jsonb_typeof(missing_cards) = 'array'", name="chat_runs_missing_cards_chk"),
    )


class ChatFeedback(ChatBase):
    __tablename__ = "chat_feedback"
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    run_id = Column(UUID(as_uuid=False), nullable=False)
    message_id = Column(UUID(as_uuid=False), nullable=False)
    user_id = Column(Text, nullable=True)
    rating = Column(Text, nullable=False)
    reason_code = Column(Text, nullable=True)
    reason_text = Column(Text, nullable=True)
    created_at = Column(_TS, nullable=False, server_default=func.now())
    updated_at = Column(_TS, nullable=False, server_default=func.now())
    __table_args__ = (
        CheckConstraint("rating IN ('up','down')", name="chat_feedback_rating_chk"),
        UniqueConstraint("message_id", "user_id", name="chat_feedback_uq"),
    )


class ChatAction(ChatBase):
    __tablename__ = "chat_actions"
    id = Column(UUID(as_uuid=False), primary_key=True, server_default=_sql_text("gen_random_uuid()"))
    user_id = Column(Text, nullable=False)
    thread_id = Column(UUID(as_uuid=False), nullable=True)
    run_id = Column(UUID(as_uuid=False), nullable=True)
    action_type = Column(Text, nullable=False)
    params = Column(_JSONB_NULLABLE, nullable=True)
    summary = Column(Text, nullable=True)
    status = Column(Text, nullable=False, server_default="proposed")
    idempotency_key = Column(Text, nullable=False)
    confirmation_token_hash = Column(Text, nullable=False)
    confirmed_via = Column(Text, nullable=True)
    proposed_at = Column(_TS, nullable=False, server_default=func.now())
    expires_at = Column(_TS, nullable=False)
    decided_at = Column(_TS, nullable=True)
    executed_at = Column(_TS, nullable=True)
    result = Column(_JSONB_NULLABLE, nullable=True)
    error_code = Column(Text, nullable=True)
    __table_args__ = (
        CheckConstraint("action_type IN ('add_holding','edit_holding','remove_holding','record_sale','create_alert','edit_alert','delete_alert')", name="chat_actions_type_chk"),
        CheckConstraint("confirmed_via IS NULL OR confirmed_via IN ('tapped','typed')", name="chat_actions_via_chk"),
        CheckConstraint("status IN ('proposed','confirmed','executed','cancelled','expired','failed')", name="chat_actions_status_chk"),
        UniqueConstraint("user_id", "idempotency_key", name="chat_actions_idem_uq"),
    )


class UserProfile(ChatBase):
    __tablename__ = "user_profiles"
    user_id = Column(Text, primary_key=True)
    usual_horizon = Column(Text, nullable=True)
    risk_comfort = Column(Text, nullable=True)
    watchlist = Column(ARRAY(Text), nullable=False, server_default=_EMPTY_ARR)
    language = Column(Text, nullable=False, server_default="en")
    setting_sources = Column(JSONB, nullable=False, server_default=_EMPTY_OBJ)
    notice_version_accepted = Column(Text, nullable=True)
    notice_accepted_at = Column(_TS, nullable=True)
    improvement_consent = Column(Boolean, nullable=False, server_default="false")
    improvement_consent_version = Column(Text, nullable=True)
    improvement_consent_at = Column(_TS, nullable=True)
    created_at = Column(_TS, nullable=False, server_default=func.now())
    updated_at = Column(_TS, nullable=False, server_default=func.now())
    __table_args__ = (
        CheckConstraint("usual_horizon IS NULL OR usual_horizon IN ('short','medium','long')", name="user_profiles_horizon_chk"),
        CheckConstraint("risk_comfort IS NULL OR risk_comfort IN ('low','moderate','high')", name="user_profiles_risk_chk"),
    )


class IngestQueue(ChatBase):
    __tablename__ = "ingest_queue"
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    kind = Column(Text, nullable=False)
    stock_symbol = Column(Text, nullable=True)
    idempotency_key = Column(Text, nullable=False)
    payload = Column(JSONB, nullable=False)
    source = Column(Text, nullable=True)
    status = Column(Text, nullable=False, server_default="pending")
    attempts = Column(Integer, nullable=False, server_default="0")
    last_error = Column(Text, nullable=True)
    enqueued_by_run = Column(UUID(as_uuid=False), nullable=True)
    created_at = Column(_TS, nullable=False, server_default=func.now())
    processed_at = Column(_TS, nullable=True)
    __table_args__ = (
        CheckConstraint("kind IN ('news_article','filing','other')", name="ingest_queue_kind_chk"),
        CheckConstraint("status IN ('pending','processing','done','failed','skipped')", name="ingest_queue_status_chk"),
        UniqueConstraint("kind", "idempotency_key", name="ingest_queue_uq"),
    )


class ModelArtifact(Base):
    """A frozen probability model and its line table (spec/capabilities/probability-scores.md rule 62). Written by
    training/publish.py; read by the daily probability_scores stage, which loads a model only when the SHA-256 of
    `model` equals the value pinned in config/probability_models.json."""
    __tablename__ = "model_artifacts"
    model_id = Column(Text, primary_key=True)
    label = Column(Text, nullable=False)
    horizon_days = Column(Integer, nullable=False)
    timeframe = Column(Text, nullable=False)
    spec = Column(JSONB, nullable=False)
    model = Column(LargeBinary, nullable=False)
    sha256 = Column(Text, nullable=False)
    line_table = Column(JSONB, nullable=False)
    status = Column(Text, nullable=False, server_default="live")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        CheckConstraint("label IN ('xs','beat')", name="model_artifacts_label_chk"),
        CheckConstraint("timeframe IN ('short','medium','long')", name="model_artifacts_timeframe_chk"),
        CheckConstraint("status IN ('live','retired')", name="model_artifacts_status_chk"),
    )


class StockProbabilityDaily(Base):
    """One row per stock, date and timeframe from the daily probability_scores stage (rule 62). Never written by
    request code. Numbers are N in 100 from past out-of-sample cases of the same score fifth."""
    __tablename__ = "stock_probability_daily"
    stock_symbol = Column(Text, primary_key=True)
    score_date = Column(Date, primary_key=True)
    timeframe = Column(Text, primary_key=True)
    horizon_days = Column(Integer, nullable=False)
    model_score = Column(Float, nullable=False)
    score_fifth = Column(SmallInteger, nullable=False)
    beats_most = Column(SmallInteger, nullable=False)
    nifty_fifth = Column(SmallInteger, nullable=False)
    beat_nifty = Column(SmallInteger, nullable=True)
    beat_nifty_avg = Column(SmallInteger, nullable=True)
    went_up = Column(SmallInteger, nullable=True)
    went_up_big = Column(SmallInteger, nullable=True)
    fell_big = Column(SmallInteger, nullable=True)
    usual_move_pct = Column(Float, nullable=True)
    usual_loss_pct = Column(Float, nullable=True)
    confidence = Column(Text, nullable=False, server_default="low")
    shadow = Column(Boolean, nullable=False, server_default=true())
    limited_history = Column(Boolean, nullable=False, server_default="false")
    model_main = Column(Text, nullable=False)
    model_beat = Column(Text, nullable=False)
    model_version = Column(Text, nullable=False)
    # Rule 65 (2026-12-22): rank among the day's stocks, finer rank group, and the average stock's numbers.
    score_rank = Column(Integer, nullable=True)
    rank_total = Column(Integer, nullable=True)
    score_group = Column(SmallInteger, nullable=True)
    nifty_group = Column(SmallInteger, nullable=True)
    beats_most_avg = Column(SmallInteger, nullable=True)
    went_up_avg = Column(SmallInteger, nullable=True)
    went_up_big_avg = Column(SmallInteger, nullable=True)
    usual_loss_avg_pct = Column(Float, nullable=True)
    groups_version = Column(Text, nullable=True)
    # Rule 69 (2026-12-22): the direct went-up / went-down models, the more probable shown, with its band's track record.
    up_model = Column(SmallInteger, nullable=True)
    down_model = Column(SmallInteger, nullable=True)
    dir_shown = Column(Text, nullable=True)
    dir_n = Column(SmallInteger, nullable=True)
    dir_came_true = Column(SmallInteger, nullable=True)
    dir_cases = Column(Integer, nullable=True)
    dir_lowest_year = Column(SmallInteger, nullable=True)
    dir_highest_year = Column(SmallInteger, nullable=True)
    # Rule 70 (2026-12-22): rose / fell touch_pct at some point in the period: the models' numbers and their track records.
    touch_pct = Column(Float, nullable=True)
    tup_n = Column(SmallInteger, nullable=True)
    tup_came_true = Column(SmallInteger, nullable=True)
    tup_lowest_year = Column(SmallInteger, nullable=True)
    tup_highest_year = Column(SmallInteger, nullable=True)
    tdn_n = Column(SmallInteger, nullable=True)
    tdn_came_true = Column(SmallInteger, nullable=True)
    tdn_lowest_year = Column(SmallInteger, nullable=True)
    tdn_highest_year = Column(SmallInteger, nullable=True)
    # Rule 71 (2026-12-23): the biggest rise / fall reached at some point in 60 of 100 similar past cases, with track records.
    mv_conf = Column(SmallInteger, nullable=True)
    mv_up_pct = Column(Float, nullable=True)
    mv_up_came_true = Column(SmallInteger, nullable=True)
    mv_up_lowest_year = Column(SmallInteger, nullable=True)
    mv_up_highest_year = Column(SmallInteger, nullable=True)
    mv_dn_pct = Column(Float, nullable=True)
    mv_dn_came_true = Column(SmallInteger, nullable=True)
    mv_dn_lowest_year = Column(SmallInteger, nullable=True)
    mv_dn_highest_year = Column(SmallInteger, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        CheckConstraint("timeframe IN ('short','medium','long')", name="stock_probability_daily_timeframe_chk"),
        CheckConstraint("score_fifth BETWEEN 1 AND 5 AND nifty_fifth BETWEEN 1 AND 5", name="stock_probability_daily_fifth_chk"),
        CheckConstraint("confidence IN ('high','medium','low')", name="stock_probability_daily_confidence_chk"),
    )
