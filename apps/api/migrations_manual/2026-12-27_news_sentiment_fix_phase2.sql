-- News sentiment fix, PHASE 2 (2026-12-27): one row per (story, stock).
-- DO NOT APPLY while production runs code that inserts into stock_news with ON CONFLICT (source_url):
-- that is the batch on `main` as of 2026-12-27. Apply only after the staging->main PR that carries the
-- 2026-12-27 sentiment fix is merged and deployed (the new code inserts with a target-less ON CONFLICT DO NOTHING,
-- which works with either index). Then set NEWS_ROW_PER_STOCK=true on the batch services and redeploy them
-- (tech-stack.md: a cron service only sees a changed env var after a deploy).
--
-- First confirm the name of the existing unique object (expected: the unique index ix_stock_news_source_url that
-- SQLAlchemy created from unique=True, index=True):
--   SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'stock_news';
--   SELECT conname, contype FROM pg_constraint WHERE conrelid = 'stock_news'::regclass;
-- If it is a constraint rather than a plain index, drop it with ALTER TABLE ... DROP CONSTRAINT instead.

BEGIN;
CREATE UNIQUE INDEX IF NOT EXISTS stock_news_url_symbol_uq ON stock_news (source_url, stock_symbol);
DROP INDEX IF EXISTS ix_stock_news_source_url;
CREATE INDEX IF NOT EXISTS ix_stock_news_source_url ON stock_news (source_url);
COMMIT;
-- models.py then changes with it: StockNews.source_url loses unique=True and gains
-- UniqueConstraint("source_url", "stock_symbol", name="stock_news_url_symbol_uq").
