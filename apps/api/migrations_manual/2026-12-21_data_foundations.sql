-- Data Foundations for the probability models (Phase 1)
-- Source of truth: spec/data.md -> "Data Foundations (2026-12-20)" and spec/capabilities/data-foundations-for-models.md.
-- MANUAL DDL: apply by hand (a Supabase migration), STAGING FIRST, then production before the code reaches production.
-- Additive only (three new tables, one new index), idempotent (safe to re-run), alters no existing table.
-- Row-level security is ON with no policies, and nothing is granted to anon / authenticated.
-- apps/api/models.py (NiftyIndexCandle, StockScoreDaily, SymbolListingEvent) declares the same columns.
-- After applying, check: SELECT grantee, table_name, privilege_type FROM information_schema.role_table_grants
--   WHERE table_name IN ('nifty_index_candles','stock_score_daily','symbol_listing_events')
--   AND grantee IN ('anon','authenticated');   -- must return no rows

CREATE TABLE IF NOT EXISTS nifty_index_candles (
    date        date             PRIMARY KEY,
    open        double precision NOT NULL,
    high        double precision NOT NULL,
    low         double precision NOT NULL,
    close       double precision NOT NULL,
    volume      double precision NULL,
    source      text             NOT NULL DEFAULT 'angel_one',
    fetched_at  timestamptz      NOT NULL DEFAULT now(),
    CONSTRAINT nifty_index_candles_chk CHECK (open > 0 AND low > 0 AND close > 0 AND high >= low)
);

CREATE TABLE IF NOT EXISTS stock_score_daily (
    stock_symbol            text        NOT NULL,
    score_date              date        NOT NULL,
    overall_score_short     double precision NULL,
    overall_score_medium    double precision NULL,
    overall_score_long      double precision NULL,
    technical_score_short   double precision NULL,
    technical_score_medium  double precision NULL,
    technical_score_long    double precision NULL,
    safety_score_short      double precision NULL,
    safety_score_medium     double precision NULL,
    safety_score_long       double precision NULL,
    sentiment_score_short   double precision NULL,
    sentiment_score_medium  double precision NULL,
    sentiment_score_long    double precision NULL,
    data_status             text        NULL,
    technical_status        text        NULL,
    scores_computed_at      timestamptz NULL,
    technical_computed_at   timestamptz NULL,
    safety_as_of            date        NULL,
    scoring_version         text        NOT NULL,
    batch_run_id            text        NOT NULL,
    code_commit             text        NULL,
    created_at              timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (stock_symbol, score_date),
    CONSTRAINT stock_score_daily_range_chk CHECK (
        COALESCE(overall_score_short, 0)     BETWEEN -100 AND 100 AND COALESCE(overall_score_medium, 0)     BETWEEN -100 AND 100
    AND COALESCE(overall_score_long, 0)      BETWEEN -100 AND 100 AND COALESCE(technical_score_short, 0)    BETWEEN -100 AND 100
    AND COALESCE(technical_score_medium, 0)  BETWEEN -100 AND 100 AND COALESCE(technical_score_long, 0)     BETWEEN -100 AND 100
    AND COALESCE(safety_score_short, 0)      BETWEEN -100 AND 100 AND COALESCE(safety_score_medium, 0)      BETWEEN -100 AND 100
    AND COALESCE(safety_score_long, 0)       BETWEEN -100 AND 100 AND COALESCE(sentiment_score_short, 0)    BETWEEN -100 AND 100
    AND COALESCE(sentiment_score_medium, 0)  BETWEEN -100 AND 100 AND COALESCE(sentiment_score_long, 0)     BETWEEN -100 AND 100)
);
CREATE INDEX IF NOT EXISTS stock_score_daily_date_idx ON stock_score_daily (score_date);

CREATE TABLE IF NOT EXISTS symbol_listing_events (
    id            bigserial   PRIMARY KEY,
    stock_symbol  text        NOT NULL,
    event_date    date        NOT NULL,
    event_type    text        NOT NULL,
    source        text        NOT NULL,
    detail        text        NULL,
    detected_at   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT symbol_listing_events_type_chk CHECK (event_type IN ('not_in_listing','delisted','suspended','symbol_changed')),
    CONSTRAINT symbol_listing_events_uq UNIQUE (stock_symbol, event_type, event_date)
);

ALTER TABLE nifty_index_candles    ENABLE ROW LEVEL SECURITY;
ALTER TABLE stock_score_daily      ENABLE ROW LEVEL SECURITY;
ALTER TABLE symbol_listing_events  ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON nifty_index_candles, stock_score_daily, symbol_listing_events FROM anon, authenticated;
REVOKE ALL ON SEQUENCE symbol_listing_events_id_seq FROM anon, authenticated;
