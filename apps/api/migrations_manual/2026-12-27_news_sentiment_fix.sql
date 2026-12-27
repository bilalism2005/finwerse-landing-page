-- News sentiment fix, PHASE 1 (2026-12-27; spec/capabilities/sentiment-feed.md N1-N19, spec/data.md -> "News sentiment fix").
-- MANUAL DDL: apply by hand, BEFORE deploying the staging code that reads these columns (the staging batch's
-- sentiment step, the feed endpoints and the Ask AI news tool all select them; without them those queries fail).
--
-- PRODUCTION-SAFE by design: staging and production share ONE Supabase database, and production still runs the code
-- on `main`, whose batch inserts news with  INSERT ... ON CONFLICT (source_url) DO NOTHING.  That statement needs a
-- unique index on exactly (source_url); dropping ix_stock_news_source_url would make every production news insert fail
-- ("there is no unique or exclusion constraint matching the ON CONFLICT specification"). So this phase:
--   * adds five NULLABLE columns (old code never names them, so its inserts and selects keep working);
--   * adds CHECK constraints that every existing row and every production insert satisfies (all NULL);
--   * adds a partial index for the counted rows;
--   * does NOT touch the unique index on source_url.
-- The (source_url, stock_symbol) key is PHASE 2 (2026-12-27_news_sentiment_fix_phase2.sql), to apply only after
-- production runs code without ON CONFLICT (source_url).
--
-- Idempotent: safe to re-run (constraints are added only when missing). Changes no existing value.

ALTER TABLE stock_news ADD COLUMN IF NOT EXISTS relevance           text        NULL;
ALTER TABLE stock_news ADD COLUMN IF NOT EXISTS sentiment_score     smallint    NULL;
ALTER TABLE stock_news ADD COLUMN IF NOT EXISTS sentiment_label     text        NULL;
ALTER TABLE stock_news ADD COLUMN IF NOT EXISTS sentiment_version   text        NULL;
ALTER TABLE stock_news ADD COLUMN IF NOT EXISTS sentiment_scored_at timestamptz NULL;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'stock_news_relevance_chk') THEN
    ALTER TABLE stock_news ADD CONSTRAINT stock_news_relevance_chk
      CHECK (relevance IS NULL OR relevance IN ('subject','mentioned','not_relevant'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'stock_news_label_chk') THEN
    ALTER TABLE stock_news ADD CONSTRAINT stock_news_label_chk
      CHECK (sentiment_label IS NULL OR sentiment_label IN ('positive','neutral','negative'));
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'stock_news_score_chk') THEN
    ALTER TABLE stock_news ADD CONSTRAINT stock_news_score_chk
      CHECK (sentiment_score IS NULL OR sentiment_score BETWEEN -100 AND 100);
  END IF;
END $$;

-- The batch's sentiment read (N1) and the retry pick (N10).
CREATE INDEX IF NOT EXISTS stock_news_counted_idx ON stock_news (stock_symbol, article_date)
  WHERE relevance = 'subject' AND sentiment_version IS NOT NULL;
CREATE INDEX IF NOT EXISTS stock_news_unscored_idx ON stock_news (article_date)
  WHERE sentiment_version IS NULL;

-- Check after applying:
--   SELECT column_name, data_type FROM information_schema.columns
--     WHERE table_name = 'stock_news' AND column_name IN
--     ('relevance','sentiment_score','sentiment_label','sentiment_version','sentiment_scored_at');   -- 5 rows
--   SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'stock_news';  -- ix_stock_news_source_url still UNIQUE
