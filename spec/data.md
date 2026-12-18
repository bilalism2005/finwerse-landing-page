# Data Model

## Storage Technology

**Supabase Postgres** (with the `pgvector` extension for embeddings). Auth (`auth.users`) is Supabase's; app tables below live in the same Postgres database, defined via SQLAlchemy models in `apps/api/models.py` and created via `Base.metadata.create_all()` at API startup (`apps/api/main.py` lifespan) — there is no Alembic; `apps/api/init_db.py` / `seed_and_run.py` are the local bootstrap scripts.

## Entities

### Entity: SymbolMapping
Maps a canonical stock symbol to the identifiers each external data provider uses for it, and (from 2026-11-28) carries the display/search metadata — company name, aliases, news tier — read by the mobile search index (`GET /stocks/search-index`).

| Field | Type | Required | Description |
|---|---|---|---|
| stock_symbol | String | yes | Primary key — canonical NSE symbol |
| angel_token | String | no | Angel One broker API token |
| indianapi_id | String | no | IndianAPI identifier |
| eodhd_symbol | String | no | EODHD identifier |
| created_at | DateTime | yes | |
| news_tier | SmallInteger | yes | Default `3`. `1` = Nifty 100 (news checked daily), `2` = Nifty 101-500 (news checked every 4th trading day), `3` = everything else (no news request). Populated by `apps/api/scripts/sync_news_tiers.py`, not the daily cron. Added 2026-11-28 — see `spec/capabilities/daily-batch-data-refresh.md` |
| last_news_check | DateTime (tz) | no | When this stock's IndianAPI `/stock` response was last successfully fetched and its news ingested (by a news check or a fundamentals fetch). NULL = never. Added 2026-11-28 |
| company_name | Text | no | NSE `NAME OF COMPANY` (e.g. `ETERNAL LIMITED`), whitespace-collapsed. Written only by `apps/api/scripts/sync_company_names.py`. NULL until that script has run / for symbols it cannot match. Backs name search — `spec/capabilities/stock-search.md`. Added 2026-11-28 (spec only) |
| aliases | Text (JSON array of strings) | no | Former tickers, former company names and curated nicknames, e.g. `["zomato"]`. NULL = none. Fully reassigned by `sync_company_names.py` for rows it matches. Added 2026-11-28 (spec only) |
| instrument_type | Text | no | `equity` \| `etf` \| `other`; NULL = not yet classified (treated as eligible). Written only by `apps/api/scripts/classify_instruments.py` after human review of its dry-run list. Spec'd 2026-12-19, not built — `spec/capabilities/price-adjustment.md` rules 32-37 |
| training_eligible | Boolean | yes | Default `true`. `false` for `etf` in v1; the one flag the (future) model-training pipeline reads. Liquidity is NOT stored here (evaluated point-in-time in training, Open Decision 9). Spec'd 2026-12-19, not built |

### Entity: StockScore
Current computed scores per stock — the primary read path for `/stocks/*`.

| Field | Type | Required | Description |
|---|---|---|---|
| stock_symbol | String | yes | Primary key |
| computed_at | DateTime | yes | Last batch run that updated this row. **From Part 2 step 5:** means "the News+Safety job (Job B) finished this stock's full score refresh"; set explicitly by Job B, the model's automatic Python-side `onupdate=func.now()` is removed so Job A's technical-only write does not bump it. Also feeds `GET /stocks/{symbol}/score` `last_updated` (`spec/capabilities/batch-performance.md` rule 28) |
| technical_computed_at | DateTime (tz) | no | Part 2 step 5. When Job A (Prices + Technical) last wrote this stock's technical scores. Job A skips a stock if this is within 20 h; Job B uses it to decide whether Job A's result is fresh. NULL = never written under the split. Added 2026-11-28 |
| technical_status | String | no | Part 2 step 5. Job A's Angel One outcome for this stock: `SUCCESS` \| `RATE_LIMITED` \| `FAILED`; merged worst-wins into `data_status` by Job B (`spec/capabilities/batch-performance.md` rule 27). Added 2026-11-28 |
| data_status | String | no | `SUCCESS` \| `RATE_LIMITED` \| `FAILED`. `RATE_LIMITED` only when a provider call actually got a 429 or the monthly IndianAPI cap blocked a needed call; a stock simply not due/not admitted today is `SUCCESS` (semantics fixed 2026-11-28 — `spec/capabilities/daily-batch-data-refresh.md` rule 23) |
| technical_score_{short,medium,long} | Float | no | -100..100, `CheckConstraint` enforced |
| safety_score_{short,medium,long} | Float | no | -100..100 |
| sentiment_score_{short,medium,long} | String | no | Stored as string — value or `"Not Available"`. Article windows: short 3 d, medium 15 d, long 30 d. **`sentiment_score_short` takes the medium value when the 3-day window is empty but the 15-day one is not** (batch-set, indistinguishable from a genuine short value by design; no flag column — `spec/capabilities/daily-batch-data-refresh.md` rule 12) |
| overall_score_{short,medium,long} | Float | no | -100..100, indexed — the four-score/three-timeframe matrix the whole product is built on |
| sector | String | no | |
| market_cap_category | String | no | |

### Entity: StockCandle
OHLCV price history, one row per symbol/timeframe/date.

| Field | Type | Required | Description |
|---|---|---|---|
| id | Integer | yes | Autoincrement PK |
| stock_symbol | String | yes | |
| timeframe | String | yes | `D` \| `W` \| `M` |
| date | DateTime | yes | |
| open, high, low, close, volume | Float | yes | `CheckConstraint`: all ≥ 0, high ≥ low. **Raw exchange values as Angel One returns them, NOT adjusted for splits/bonuses — and they stay that way: raw candles are immutable by design.** Price-derived scores/indicators/training read an adjusted series derived in the batch from these rows plus `corporate_actions` (`spec/capabilities/price-adjustment.md`; spec'd 2026-12-19, not built — until built, every price-derived score for a stock with an unadjusted split/bonus is wrong, see `spec/roadmap.md` Build Status) |

### Entity: StockFundamental
Latest fundamental ratios per stock.

| Field | Type | Required | Description |
|---|---|---|---|
| stock_symbol | String | yes | Primary key |
| period | String | no | e.g. "Q1 2026", "FY2025" |
| sales, eps, opm, roce, roe, debt_to_equity, pe_ratio, market_cap, fii_holding_pct | Float | no | |
| updated_at | DateTime | yes | Last **successful** full fundamentals refresh. A stock is fundamentals-due when the row is missing, this is older than 90 days, or `safety_components` is NULL. A failed fetch must no longer write/touch this row (previously wrote an all-zero placeholder row with a fresh `updated_at`) |
| price_at_fetch | Float | no | Price (`/stock` `stockDetailsReusableData.price`, else latest daily close) at the time of the refresh; denominator for rescaling `pe_ratio` to the latest close. Added 2026-11-28 |
| safety_components | Text (JSON object) | no | Banded (-100..100) non-price Safety sub-scores computed at refresh: keys `OPM`, `ROCE`, `ROE`, `EPS 3Y CAGR`, `Revenue Growth YoY`, `Debt to Equity`, `FII Activity`, `Market Cap` (a key is absent if that indicator couldn't be scored). Recombined daily with freshly computed 52W High Gap / PE / RVOL. NULL = never refreshed under this scheme (also true of every pre-2026-11-28 row). Added 2026-11-28 |

### Entity: StockNews
News articles used for sentiment scoring and the Sentiment Feed.

| Field | Type | Required | Description |
|---|---|---|---|
| id | Integer | yes | Autoincrement PK |
| stock_symbol | String | yes | |
| article_date | DateTime | yes | |
| polarity | Float | yes | Sentiment polarity score, -1..1 (FinVADER, escalated to Groq for ambiguous/disagreement cases — see `spec/architecture.md`) |
| source_url | String | yes | Unique — used for dedup |
| headline | String | no | Article headline, for auditability (added 2026-08-31) |
| full_text | Text | no | Genuine extracted article body, from `trafilatura.extract()` during batch scoring — persisted **only** when extraction actually succeeded (matches the existing in-memory success condition in `apps/api/services/batch_processor.py`: non-empty extraction, >50 chars). NULL for every row scored before this column existed, and for any row where the fetch/extraction failed and scoring fell back to headline+summary — see `spec/capabilities/sentiment-feed.md` (In-App Article Reading). Backs `GET /sentiment-feed/article/{id}` only — **must never appear in `/sentiment-feed/market`, `/portfolio`, or `/search` responses** (added 2026-08-31) |
| summary | Text | no | IndianAPI's short article summary (`recentNews[].summary`), persisted independent of whether `full_text` extraction succeeded — the fallback shown in the mobile in-app reader when `full_text` is NULL. NULL if IndianAPI supplied no summary for that article. Backs `GET /sentiment-feed/article/{id}` only — **must never appear in `/sentiment-feed/market`, `/portfolio`, or `/search` responses** (added 2026-08-31) |

### Entity: StockHistoricalScore
Time series of technical scores — backs the Impulse Analyzer's counterfactual lookups.

| Field | Type | Required | Description |
|---|---|---|---|
| id | Integer | yes | Autoincrement PK |
| stock_symbol | String | yes | |
| date | DateTime | yes | Unique with stock_symbol |
| technical_score_{short,medium,long} | Float | no | -100..100 |

### Entity: StockIndicatorValue
Raw indicator values per stock/date/timeframe — backs `tool_indicator_values` in the chatbot.

| Field | Type | Required | Description |
|---|---|---|---|
| id | Integer | yes | Autoincrement PK |
| stock_symbol, date, timeframe | — | yes | Unique together (`D`/`W`/`M`) |
| cci_value, cci_sma, cci_crossover | Float | no | |
| rsi_value, rsi_sma, rsi_crossover | Float | no | |
| macd_line, macd_signal, macd_crossover | Float | no | |

### Entity: PortfolioHolding
A user's position — held or sold, with partial-sell support (split into two rows).

| Field | Type | Required | Description |
|---|---|---|---|
| id | UUID | yes | PK |
| user_id | String | yes | Supabase auth user UUID as string |
| stock_symbol | String | yes | |
| quantity | Integer | yes | |
| avg_price | Float | yes | |
| purchase_date | Date | yes | |
| intended_holding_period | String | yes | `short` \| `medium` \| `long` |
| status | String | yes | `held` \| `sold`, indexed |
| sold_quantity, sold_price | — | no | Set on sell |
| sold_date | Date | no | |
| created_at, updated_at | DateTime | yes | |

### Entity: CorporateFiling
NSE filing chunks with embeddings — backs the NSE Filings RAG tool (Feature 4a).

| Field | Type | Required | Description |
|---|---|---|---|
| id | Integer | yes | Autoincrement PK |
| stock_symbol, filing_type, filing_date | — | yes | |
| source_url | String | no | |
| chunk_text | Text | yes | |
| embedding_vector | Vector(384) | no | `sentence-transformers/all-MiniLM-L6-v2` embeddings |
| created_at | DateTime | yes | |

### Entity: Alert
User-configured score-threshold alerts.

| Field | Type | Required | Description |
|---|---|---|---|
| id | UUID | yes | PK |
| user_id | String | yes | |
| alert_type | String | yes | `universe_wide` \| `specific_stock` \| `portfolio_only` |
| stock_symbol | String | no | Required only for `specific_stock` |
| score_type | String | yes | `overall` \| `technical` \| `safety` \| `sentiment` |
| timeframe | String | yes | `short` \| `medium` \| `long` |
| threshold_value | Float | yes | |
| direction | String | yes | `above` \| `below` |
| status | String | yes | `active` \| `triggered` |
| triggered_date, triggered_symbol | — | no | Set when triggered |
| created_at | DateTime | yes | |

### Entity: UserDevice
Push-notification device registration for Alerts.

| Field | Type | Required | Description |
|---|---|---|---|
| id | Integer | yes | Autoincrement PK |
| user_id | String | yes | |
| expo_push_token | String | yes | Unique |
| created_at, updated_at | DateTime | yes | |

### Entity: ApiUsage
Per-provider, per-month request counter backing the IndianAPI quota governor (`spec/capabilities/daily-batch-data-refresh.md`). Added 2026-11-28 — the schema's 12th table (the earlier "10 tables" figure in `spec/README.md`/`CLAUDE.md` was already stale: 11 entities above plus this one).

| Field | Type | Required | Description |
|---|---|---|---|
| provider | Text | yes | PK part 1 — e.g. `indianapi` |
| period | Text | yes | PK part 2 — billing-cycle start date `YYYY-MM-DD` (old `YYYY-MM` rows are ignored). `provider = 'indianapi_blocked'` rows mark a cycle whose key is refusing requests |
| calls | Integer | yes | Default 0. Incremented by 1 per HTTP request issued to the provider (successes, 429s and errors all count) via an atomic upsert committed independently of the per-stock transaction |

### Entity: BatchRun
Per-job, per-day run status for the split daily batch (`spec/capabilities/batch-performance.md`, Part 2 step 5). Lets Job B (and anyone debugging) know whether Job A finished, and stores each run's timing summary. The schema's 13th table. Added 2026-11-28 (DDL below **applied to Supabase 2026-11-28**).

| Field | Type | Required | Description |
|---|---|---|---|
| run_date | Date | yes | PK part 1 — IST calendar date of the run |
| job | Text | yes | PK part 2 — `prices_technical` (Job A) \| `news_safety` (Job B) |
| status | Text | yes | `running` \| `completed` \| `time_budget_stopped` \| `failed` (uncaught crash). Job B's `completed` is written only after alerts + NSE filings finish |
| started_at | DateTime (tz) | yes | A re-run on the same day upserts the row and resets it |
| heartbeat_at | DateTime (tz) | yes | Refreshed at least every 60 s / 50 stocks while `running`; a heartbeat > 15 min old means the job was killed |
| finished_at | DateTime (tz) | no | Set with any terminal status |
| stocks_total, stocks_ok, stocks_failed, stocks_skipped | Integer | no | Run counts |
| summary | Text (JSON) | no | The `BATCH_SUMMARY` payload: wall seconds, per-stage sum/p50/p95/max, workers, tail_mode, commit SHA |

### Entity: CorporateAction
Splits, bonus issues and other corporate actions per stock, with review/audit state. Backs the derived, split/bonus-adjusted price series (`spec/capabilities/price-adjustment.md`); `stock_candles` itself is never rewritten. The schema's 14th table. **Spec'd 2026-12-19, not built; DDL not yet applied.**

| Field | Type | Required | Description |
|---|---|---|---|
| id | BigInteger | yes | Autoincrement PK |
| stock_symbol | Text | yes | Canonical symbol (no FK, like every stock join) |
| ex_date | Date | yes | First trading date on the post-action basis |
| action_type | Text | yes | `split` \| `bonus` \| `other`. Unique with `stock_symbol` and `ex_date` |
| ratio_text | Text | no | Ratio as the source or reviewer stated it, e.g. `1:5`, informational only |
| price_factor | Float | yes | `> 0`. Multiplier applied to prices **before** `ex_date` (1:5 split = 0.2; 1:1 bonus = 0.5; reverse split > 1); volume before `ex_date` is multiplied by `1/price_factor`. `other` rows must be `1.0`. On a `detected` row it is the detector's suggestion (nearest clean factor), not authoritative |
| status | Text | yes | `detected` \| `confirmed` \| `rejected`. Only `confirmed` `split`/`bonus` rows change any price |
| source | Text | yes | `detected` \| `manual` \| the feed's name (feed not yet chosen, Open Decision 3) |
| source_ref | Text | no | Source's identifier/URL or announcement reference |
| observed_move_pct, observed_volume_ratio | Float | no | Detector evidence: raw one-day close-to-close move and ex-date volume / median of prior 20 volumes |
| reject_reason | Text | no | `real_move` \| `data_error` \| `duplicate` \| `not_applicable`; required when `status='rejected'` |
| notes | Text | no | |
| detected_at | DateTime (tz) | no | Set when the detector created the row |
| reviewed_by, reviewed_at | Text / DateTime (tz) | no | Operator identifier and time of the last confirm/reject/edit; required when `status` is `confirmed` or `rejected` |
| rescored_at | DateTime (tz) | no | NULL while a confirmed action is not yet reflected in the stock's derived scores/history; set when the batch has re-scored the stock; reset to NULL whenever the row's status or factor changes |
| created_at, updated_at | DateTime (tz) | yes | |

### Entity: HistoricalScoreRestatement
Archive of `stock_historical_scores` values replaced by the audited, per-stock restatement after a confirmed corporate action (`spec/capabilities/price-adjustment.md` rules 27-31; **only exists if Open Decision 2 is approved**). The schema's 15th table. Spec'd 2026-12-19, not built.

| Field | Type | Required | Description |
|---|---|---|---|
| id | BigInteger | yes | Autoincrement PK |
| stock_symbol, date | Text / DateTime | yes | The restated `stock_historical_scores` row; index `(stock_symbol, date)` |
| technical_score_{short,medium,long} | Float | no | The values **before** restatement |
| corporate_action_id | BigInteger | no | The `corporate_actions` row that triggered it (no FK) |
| restated_at | DateTime (tz) | yes | |

### Relationships
All entities relate to a stock via `stock_symbol` (no FK constraint — string join, not enforced at the DB level). `PortfolioHolding`, `Alert`, and `UserDevice` relate to a user via `user_id` (Supabase auth UUID, stored as string, also no FK — Supabase auth is a separate system). No entity has a SQLAlchemy `relationship()` — all joins are done at query time in the routers/services.

## Migrations (2026-11-28 — manual DDL, must be applied to Supabase BEFORE deploying the code)

There is no Alembic, and `Base.metadata.create_all()` creates new tables but never alters existing ones, so the three `ALTER TABLE`s below will NOT happen automatically; run all of this against the Supabase database (staging first, then production) before the new code is deployed — the new code selects these columns and will 500/crash the cron without them. All statements are idempotent.

```sql
ALTER TABLE symbol_mapping
    ADD COLUMN IF NOT EXISTS news_tier smallint NOT NULL DEFAULT 3,
    ADD COLUMN IF NOT EXISTS last_news_check timestamptz NULL;

ALTER TABLE stock_fundamentals
    ADD COLUMN IF NOT EXISTS price_at_fetch double precision NULL,
    ADD COLUMN IF NOT EXISTS safety_components text NULL;

CREATE TABLE IF NOT EXISTS api_usage (
    provider text    NOT NULL,
    period   text    NOT NULL,
    calls    integer NOT NULL DEFAULT 0,
    PRIMARY KEY (provider, period)
);
```

Optional guard: `ALTER TABLE symbol_mapping ADD CONSTRAINT symbol_mapping_news_tier_chk CHECK (news_tier IN (1,2,3));`. After migrating, run `python -m scripts.sync_news_tiers` once (until then every stock is tier 3 and gets no news). `apps/api/models.py` must declare the same columns/table so `create_all()` on a fresh database matches.

### Part 2 (2026-11-28, `spec/capabilities/batch-performance.md`) — needed only for step 5 (split cron); steps 1-4 need no DDL

**Status: APPLIED to Supabase 2026-11-28** (`batch_runs` table and `stock_scores.technical_computed_at`/`technical_status`; Stage D code reads/writes them). Same discipline as above: manual, idempotent, staging first, applied BEFORE deploying the step-5 code (the new code reads/writes these and will fail without them). `Base.metadata.create_all()` would create `batch_runs` but never the two `ALTER`s, so run all of it by hand. `apps/api/models.py` must declare the same columns/table, and must drop `onupdate=func.now()` from `StockScore.computed_at` (Python-side only — no DDL for that).

```sql
ALTER TABLE stock_scores
    ADD COLUMN IF NOT EXISTS technical_computed_at timestamptz NULL,
    ADD COLUMN IF NOT EXISTS technical_status text NULL;

CREATE TABLE IF NOT EXISTS batch_runs (
    run_date      date        NOT NULL,
    job           text        NOT NULL,
    status        text        NOT NULL,
    started_at    timestamptz NOT NULL,
    heartbeat_at  timestamptz NOT NULL,
    finished_at   timestamptz NULL,
    stocks_total  integer     NULL,
    stocks_ok     integer     NULL,
    stocks_failed integer     NULL,
    stocks_skipped integer    NULL,
    summary       text        NULL,
    PRIMARY KEY (run_date, job)
);
```

Optional guards: `CHECK (job IN ('prices_technical','news_safety'))` and `CHECK (status IN ('running','completed','time_budget_stopped','failed'))` on `batch_runs`. No backfill is needed: `technical_computed_at` NULL simply makes Job A process every stock on its first run.

### Stock Search (2026-11-28, `spec/capabilities/stock-search.md`) — manual DDL, **APPLIED to Supabase 2026-11-28**; code built and verified, pending deploy + first name sync

Same discipline as the blocks above: manual, idempotent, staging first, applied BEFORE deploying the code that reads these columns (the `GET /stocks/search-index` handler and the updated `GET /stocks/search` select them and will 500 without them). `create_all()` never alters an existing table, so this will not happen automatically. The index endpoint also selects `news_tier`, so the first Migrations block above (Part 1) must already be applied. `apps/api/models.py` must declare the same two columns.

```sql
ALTER TABLE symbol_mapping
    ADD COLUMN IF NOT EXISTS company_name text NULL,
    ADD COLUMN IF NOT EXISTS aliases text NULL;
```

No backfill in SQL: after deploy, run `cd apps/api && python -m scripts.sync_company_names` once (until then every name is NULL and mobile search works by ticker only). No constraints or indexes: the table is ~2,440 rows and is read whole by the index endpoint.

### Price Adjustment (2026-12-19, `spec/capabilities/price-adjustment.md`) — manual DDL, **NOT YET APPLIED; spec only**

Same discipline as the blocks above: manual, idempotent, staging first, applied BEFORE deploying the code that reads these tables/columns. `create_all()` would create the two new tables but never the `ALTER`, so run it all by hand. `apps/api/models.py` must declare the same columns/tables. The `historical_score_restatements` table is needed only if Open Decision 2 is approved. Source names are deliberately not constrained (the feed is undecided).

```sql
CREATE TABLE IF NOT EXISTS corporate_actions (
    id                    bigserial PRIMARY KEY,
    stock_symbol          text        NOT NULL,
    ex_date               date        NOT NULL,
    action_type           text        NOT NULL,
    ratio_text            text        NULL,
    price_factor          double precision NOT NULL,
    status                text        NOT NULL,
    source                text        NOT NULL,
    source_ref            text        NULL,
    observed_move_pct     double precision NULL,
    observed_volume_ratio double precision NULL,
    reject_reason         text        NULL,
    notes                 text        NULL,
    detected_at           timestamptz NULL,
    reviewed_by           text        NULL,
    reviewed_at           timestamptz NULL,
    rescored_at           timestamptz NULL,
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT corporate_actions_uq UNIQUE (stock_symbol, ex_date, action_type),
    CONSTRAINT corporate_actions_factor_chk CHECK (price_factor > 0),
    CONSTRAINT corporate_actions_type_chk CHECK (action_type IN ('split','bonus','other')),
    CONSTRAINT corporate_actions_status_chk CHECK (status IN ('detected','confirmed','rejected'))
);
CREATE INDEX IF NOT EXISTS corporate_actions_status_idx ON corporate_actions (status);

CREATE TABLE IF NOT EXISTS historical_score_restatements (
    id                    bigserial PRIMARY KEY,
    stock_symbol          text        NOT NULL,
    date                  timestamp   NOT NULL,
    technical_score_short  double precision NULL,
    technical_score_medium double precision NULL,
    technical_score_long   double precision NULL,
    corporate_action_id   bigint      NULL,
    restated_at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS historical_score_restatements_sym_date_idx
    ON historical_score_restatements (stock_symbol, date);

ALTER TABLE symbol_mapping
    ADD COLUMN IF NOT EXISTS instrument_type text NULL,
    ADD COLUMN IF NOT EXISTS training_eligible boolean NOT NULL DEFAULT true;
```

Unverified: the `date` column's exact type in `historical_score_restatements` should match `stock_historical_scores.date` as defined in `apps/api/models.py` (this spec lists it as `DateTime`); align before applying. Optional guard: `CHECK (instrument_type IN ('equity','etf','other'))`. No backfill in SQL: the one-time first-run detector scan, `classify_instruments.py` (after human review) and any feed/`review_corporate_actions.py` entries populate the tables. Until the code is deployed the tables are inert.

## Data Lifecycle

- `StockScore`, `StockCandle`, `StockFundamental`, `StockIndicatorValue`, `StockHistoricalScore` are written by the daily `BatchProcessor` batch job (`apps/api/services/batch_processor.py`), scheduled via the Render cron service `finwerse-batch-cron` (`15 10 * * 1-5` UTC = weekdays) — never written by request-serving code.
- `StockNews` and `CorporateFiling` are written by `nse_scraper.py` and the news-fetching path within the batch job. `StockNews` rows are only added for tier-1/2 stocks on their scheduled news checks (`SymbolMapping.news_tier`).
- `StockFundamental` is now refreshed per stock only every 90 days (staggered, quota-governed), not weekly; `ApiUsage` is written by the batch job on every IndianAPI request; `SymbolMapping.news_tier` is written only by `scripts/sync_news_tiers.py` (manual, ~monthly), `last_news_check` by the batch job.
- `SymbolMapping.company_name`/`aliases` are written only by `scripts/sync_company_names.py` (manual, ~monthly; never by the cron or request-serving code) and are read by `GET /stocks/search-index` and `GET /stocks/search`.
- **Split batch (Part 2 step 5, spec'd):** Job A (`15 10 * * 1-5` UTC) writes `StockCandle`, `StockHistoricalScore`, `StockIndicatorValue`, `StockScore.technical_*`/`technical_computed_at`/`technical_status`; Job B (`15 11 * * 1-5` UTC) writes `StockScore` safety/sentiment/overall/`data_status`/`computed_at`, `StockFundamental`, `StockNews`, `ApiUsage`, `SymbolMapping.last_news_check`, then alerts/filings. Both write their own `BatchRun` row (retained indefinitely — one row per job per trading day, ~500 rows/year; no pruning planned). Technical computation reads only a warm-up tail of daily candles plus an in-database monthly aggregate (never writes past dates — `StockHistoricalScore` stays append-only).
- **Price adjustment (spec'd 2026-12-19, not built):** `StockCandle` rows stay raw and are never rewritten by it. `CorporateAction` candidate rows (`status='detected'`) are written by the daily batch's detector (after the candle upsert); confirm/reject/manual-add and feed rows are written only by the manual scripts `review_corporate_actions.py` / `sync_corporate_actions.py`, never by request-serving code; rows are never deleted. For a stock with a confirmed, not-yet-re-scored action the batch additionally rewrites that stock's `StockIndicatorValue` rows and, only if Open Decision 2 is approved, its `StockHistoricalScore` rows — an audited per-stock exception to append-only, with the replaced values copied to `HistoricalScoreRestatement` first. `SymbolMapping.instrument_type`/`training_eligible` are written only by `classify_instruments.py`.
- `PortfolioHolding`, `Alert`, `UserDevice` are written directly by user-facing API requests (`portfolio.py`, `alerts.py`).
- Nothing in this schema is currently archived or time-boxed — historical tables (`StockHistoricalScore`) grow unbounded.

## Sensitive Data

- `PortfolioHolding`, `Alert`, `UserDevice` all key off `user_id` (a Supabase auth UUID) — access is scoped to the authenticated user via `auth.get_current_user` in every read/write path; there is no admin/cross-user read path in the API.
- No PII beyond `user_id` is stored in these tables (email/name live in Supabase `auth.users`, not queried by this API).
- `SUPABASE_JWT_SECRET`, provider API keys (`INDIANAPI_KEY`, `EODHD_API_KEY`, `ANGEL_ONE_*`, `GROQ_API_KEY`, `TWITTER_API_KEY`) are Render environment variables (`render.yaml`, `sync: false`) — never in the DB or source.
