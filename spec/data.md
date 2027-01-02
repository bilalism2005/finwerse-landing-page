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
| instrument_type | Text | no | `equity` \| `etf` \| `other`; NULL = not yet classified (treated as eligible). Written only by `apps/api/scripts/classify_instruments.py` (automatic, with a count-plausibility gate; no approval step). Spec'd 2026-12-19, not built — `spec/capabilities/price-adjustment.md` rules 35-39 |
| training_eligible | Boolean | yes | Default `true`. `false` for `etf` in v1; the one flag the (future) model-training pipeline reads. Liquidity is NOT stored here (a proposal for the later training spec, Open Decision 9). Spec'd 2026-12-19, not built |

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
| sector | String | no | NSE's own "sector" level (about 22 values, e.g. "Capital Goods", "Financial Services"), from NSE quote data `secInfo.sector`. **Written only by `scripts/sync_sectors.py`** (manual, roughly monthly; fails closed below 80% found); no daily job writes it, so the batch's keyed upserts never touch it. NULL = not on record (2026-12-24) |
| market_cap_category | String | no | |

### Entity: StockCandle
OHLCV price history, one row per symbol/timeframe/date.

| Field | Type | Required | Description |
|---|---|---|---|
| id | Integer | yes | Autoincrement PK |
| stock_symbol | String | yes | |
| timeframe | String | yes | `D` \| `W` \| `M` |
| date | DateTime | yes | |
| open, high, low, close, volume | Float | yes | `CheckConstraint`: all ≥ 0, high ≥ low. **Stored as Angel One returned them on the day each candle was fetched, NOT consistently adjusted for splits/bonuses: older candles are raw, recently re-fetched ones may already be adjusted by the provider (it adjusts retroactively, with an unpredictable lag), leaving a jump ("seam") that is not necessarily at the ex-date. The rows are never rewritten by the adjustment capability.** Price-derived scores/indicators/training read an adjusted series derived in the batch from these rows plus `corporate_actions` (`spec/capabilities/price-adjustment.md`; spec'd 2026-12-19, not built — until built, every price-derived score for a stock with an unadjusted split/bonus is wrong, see `spec/roadmap.md` Build Status) |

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
| polarity | Float | yes | Sentiment polarity score, -1..1 (FinVADER, escalated to Groq for ambiguous/disagreement cases — see `spec/architecture.md`). **From the 2026-12-27 fix (built on staging 2026-12-27, not on main): no longer read for any meaning or score**; legacy rows keep their value; new rows store `sentiment_score / 100` when the AI scorer answered, `0.0` when both models failed, and the old FinVADER value while `SENTIMENT_AI_ENABLED` is off (`sentiment-feed.md` N3, N8, N9) |
| source_url | String | yes | Used for dedup. **Phase 1 (now): still unique on its own** (unique index `ix_stock_news_source_url`), because production on `main` inserts with `ON CONFLICT (source_url)` on the shared database; so a story keeps one row, under the first stock that ingests it. **Phase 2 (not applied):** unique together with `stock_symbol`, so one story can have a row per stock it was ingested for; needs the phase-2 DDL and `NEWS_ROW_PER_STOCK` on (see "News sentiment fix (2026-12-27)" below) |
| relevance | Text | no | Added 2026-12-27 (column applied to the shared database 2026-12-27). `subject` \| `mentioned` \| `not_relevant` for this row's stock, from the AI scorer (`sentiment-feed.md` N6-N8). NULL = not yet re-scored. Only `subject` rows count toward Sentiment; `not_relevant` rows are hidden everywhere |
| sentiment_score | SmallInteger | no | Added 2026-12-27. -100..100, how good or bad the story is for this stock as it tells it. NULL = not scored by the AI scorer |
| sentiment_label | Text | no | Added 2026-12-27. `positive` \| `neutral` \| `negative`; the only sentiment shown to users. NULL = no label shown |
| sentiment_version | Text | no | Added 2026-12-27. The scorer version that set the three columns above (first value `ai-1`). Only rows at the current version count; NULL = untrusted (every row before the re-score) |
| sentiment_scored_at | DateTime (tz) | no | Added 2026-12-27. When the AI scorer set this row |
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
| cci_value, cci_sma, cci_crossover | Float | no | `cci_crossover` = `cci_value` minus `cci_sma` (no unit; not an age in days) |
| rsi_value, rsi_sma, rsi_crossover | Float | no | `rsi_crossover` = `rsi_value` minus `rsi_sma` (no unit; not an age in days) |
| macd_line, macd_signal, macd_crossover | Float | no | `macd_crossover` = `macd_line` minus `macd_signal` (no unit; not an age in days). User-facing labels: `capabilities/explainer-cards.md` -> "Indicator gap labels" |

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
| provider | Text | yes | PK part 1 — e.g. `indianapi`. Built in Ask AI Stage 2b (`ask-ai-chatbot.md` C1): a lane row `indianapi_chat` counts the Ask AI agent's live IndianAPI calls against its cap of 950 per 30-day cycle (not per day); no schema change, only a new value |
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
NSE splits, bonuses and face-value changes (plus quarantined other price-relevant actions and detector rows for unexplained moves), each with the system's own evaluation against the stored candles. Fully automatic: no human writes or approves rows. Backs the derived adjusted price series (`spec/capabilities/price-adjustment.md`); `stock_candles` itself is never rewritten. The schema's 14th table. **Spec'd 2026-12-19, not built; DDL not yet applied.**

| Field | Type | Required | Description |
|---|---|---|---|
| id | BigInteger | yes | Autoincrement PK |
| stock_symbol | Text | yes | Canonical symbol (no FK, like every stock join) |
| ex_date | Date | yes | NSE ex-date (IST trading date); for a `detected` row, the date of the unexplained move |
| action_type | Text | yes | `split` (incl. face-value split/consolidation) \| `bonus` \| `other` (price-relevant but unsupported in v1: demerger, rights, merger...) \| `unexplained` (detector row) |
| subject | Text | yes | NSE `subject` text verbatim (e.g. `Bonus 13:10`); the constant `unexplained one-day move` for detector rows. Part of the unique key |
| expected_factor | Float | no | `> 0`. Parsed from `subject`: multiplier that puts pre-seam prices on the post-seam basis (1:1 bonus 0.5; face value 10 to 1 gives 0.1; consolidation > 1). NULL for `other`/`unexplained`/unparseable |
| status | Text | yes | `applied` \| `no_seam` \| `quarantined` \| `ignored` — set by the batch's own evaluation, re-evaluated every run. Only `applied` rows change any price |
| reason | Text | no | Why not applied: `no_matching_seam` \| `ambiguous_seam` \| `gap_in_candles` \| `seam_after_ex_date` \| `mild_factor` \| `not_persistent` \| `awaiting_persistence` \| `unsupported_type` \| `unparseable_subject` \| `unexplained_move` (also for `ignored`: `duplicate`, `before_first_candle`) |
| source | Text | yes | `nse` \| `detected` |
| isin | Text | no | From the NSE row, for provenance only (no matching is done on it in v1) |
| seam_date | Date | no | First stored candle on the post-seam basis, found by the seam search; set for `applied`, for `quarantined` rows where a candidate pair was found (e.g. `gap_in_candles`), and for `detected` rows (= the move date). For `applied` rows it is where the factor stops applying (candles strictly before it are multiplied); for quarantined rows it is the event date used by the detector's coverage test |
| observed_price_ratio, observed_volume_ratio | Float | no | Evidence at the seam: `close_t/close_(t-1)` and median volume after/before (NULL if volume unusable). The volume ratio is **evidence only**, never a gate (real volumes are noisy and partly provider-adjusted) |
| applied_factor | Float | no | = `expected_factor` (group product for compound actions on one ex-date) when `status='applied'`, else NULL |
| evaluated_at, status_changed_at | DateTime (tz) | yes | Last evaluation; last time `status`/`seam_date`/`applied_factor` changed |
| rescored_at | DateTime (tz) | no | NULL = the stock's effective adjustment changed and its derived scores/history are not yet re-scored (set NULL by the evaluator on such a change; inserted as `now()` for rows that never applied); set by the batch after a successful re-score |
| created_at, updated_at | DateTime (tz) | yes | |

### Entity: HistoricalScoreRestatement
Archive of `stock_historical_scores` values replaced by the audited, per-stock restatement after an applied corporate action (`spec/capabilities/price-adjustment.md` rule 31; the user approved this restatement, Option A, on 2026-12-19; Sai Krishna still reviews it in the staging-to-main PR). The schema's 15th table. Spec'd 2026-12-19, not built.

| Field | Type | Required | Description |
|---|---|---|---|
| id | BigInteger | yes | Autoincrement PK |
| stock_symbol, date | Text / DateTime (tz) | yes | The restated `stock_historical_scores` row; index `(stock_symbol, date)` |
| technical_score_{short,medium,long} | Float | no | The values **before** restatement |
| corporate_action_id | BigInteger | no | The `corporate_actions` row that triggered it (no FK) |
| restated_at | DateTime (tz) | yes | |

### Ask AI rebuild entities (16th-22nd tables; spec'd 2026-12-19; Stage 1, 2a, 2b and 3a code built on `staging` 2026-12-20, switch on for staging only; DDL application status per environment is not recorded here, apply per the manual DDL discipline)
Seven new tables for the rebuilt Ask AI chatbot (`spec/agent.md`, `spec/capabilities/ask-ai-chatbot.md`, `spec/capabilities/ask-ai-query-log.md`). **Row-level security is on for all of them with no policies and no grants to `anon`/`authenticated`: there is no direct app read; only the API (service/database role) reads or writes.** `user_id` is the Supabase auth UUID as text, like every other user-keyed table, with no FK to `auth.users`. Full types, checks and indexes are in the DDL block under "Ask AI rebuild" below; the tables are summarised here.

| Entity | One row per | Key columns (see DDL for all) | Written by |
|---|---|---|---|
| `chat_threads` | conversation | `id` UUID PK, `user_id`, `title`, `summary` (rolling summary, no numbers or dates), `summary_through_message_id`, `entity_memory` JSONB (last stocks, trade, holding discussed), `message_count`, `created_at`, `last_active_at` | the agent (`persist`) |
| `chat_messages` | message | `id`, `thread_id` (FK, cascade delete), `user_id`, `role` (`user`\|`assistant`), `kind` (`text`\|`choices`\|`confirm`), `content`, `payload` JSONB (choice options, confirmation card), `run_id`, `client_message_id` (unique per user, double-tap safety), `created_at` | the agent |
| `chat_runs` | question (the query log) | `id` (= trace id), `user_id` (nullable after retention/deletion), `user_pseudo_id`, `thread_id`, scrubbed `query_text`/`answer_text`, `primary_intent`, `intents`, `stock_symbols`, `tools_used`, `fallback_types`/`fallbacks_used`, `gaps`, `missing_cards`, `verifier`/`verifier_issue_codes`, `models`, `cost_usd`, `latency_ms`/`latency_by_node`, `error_codes`, `interrupt`/`pause_resolution`, `outcome`, `improvement_consent`, `prompt_version`/`graph_version`/`cards_version`, `created_at`, `content_deleted_at` | the agent |
| `chat_feedback` | rating of an assistant message | `run_id`, `message_id`, `user_id`, `rating` (`up`\|`down`), `reason_code`, scrubbed `reason_text`; unique per (message, user) | `POST /chat/feedback` |
| `chat_actions` | proposed write action (audit) | `id`, `user_id`, `thread_id`, `run_id`, `action_type`, `params`, `summary`, `status`, `idempotency_key` (unique per user), `confirmation_token_hash`, `confirmed_via` (`tapped`\|`typed`), `proposed_at`, `expires_at`, `decided_at`, `executed_at`, `result`, `error_code`. `idempotency_key` equals the proposal's `pending_id`; only the SHA-256 hash of the token is stored. Delete-my-data nulls `params`, `summary` and `result` and keeps the row; retention clears the same three columns (`ask-ai-query-log.md` Q1) | the agent / `POST /chat/confirm` |
| `user_profiles` | user | `user_id` PK, `usual_horizon`, `risk_comfort`, `watchlist` (symbols), `language`, `setting_sources` JSONB, `notice_version_accepted`, `notice_accepted_at`, `improvement_consent`, `improvement_consent_version`, `improvement_consent_at` | the agent (only from first-person statements; `setting_sources` value `stated_in_chat`; `user_edited` for the profile endpoint) and the consent/profile endpoints |
| `ingest_queue` | item to write back | `kind` (`news_article`\|`filing`\|`other`), `stock_symbol`, `idempotency_key` (source URL or key; unique with `kind`), `payload` JSONB, `status`, `attempts`, `last_error`, `created_at`, `processed_at` | the agent appends (live news writes only here); the daily job (`ask-ai-chatbot.md` C17, closed: no separate worker) drains `news_article` rows before scoring (at most 200 rows / 120 s per run, one transaction per row with `FOR UPDATE SKIP LOCKED`, at most 3 attempts); `filing` and `other` rows are not drained and stay `pending` |

**LangGraph's own tables.** The Postgres checkpointer (`langgraph-checkpoint-postgres`) creates and migrates its own tables (checkpoints, checkpoint blobs, writes and a migrations table; the exact names are the library's and are **Unverified until the build**). They are not declared in `models.py`, are created once by a deliberate manual setup step run on staging first (not as a side effect of API startup, same discipline as the manual DDL here), get row-level security enabled and no grants to `anon`/`authenticated` after creation, and are keyed by the chat `thread_id`. **Retention:** only the latest snapshot per thread matters; checkpoint rows are deleted 7 days after the thread goes idle by the daily maintenance stage, and immediately when the user deletes the chat. Connection (as built): the checkpointer uses `CHECKPOINT_DATABASE_URL`, a session connection on port 5432, never the 6543 transaction pooler (it uses prepared statements, which the pooler does not support); it falls back to `DATABASE_URL` only if that is not a transaction pooler.

**Delete-my-data (owner confirmed 2026-12-20; `spec/api.md`, `ask-ai-query-log.md` rule 9):** deleting removes `chat_threads`, `chat_messages`, feedback content and checkpoints, and redacts `chat_runs` rows: `query_text`, `answer_text`, `entities`, `interrupt`, `gaps` NULL, `user_id` and `thread_id` NULL, `content_deleted_at` set; a counts-only pseudonymous row remains (legal status: open item Q6). The user's `chat_actions` rows keep the audit row but have `params`, `summary` and `result` nulled (Stage 3a; a privacy-friendly default pending owner and legal confirmation, `ask-ai-query-log.md` Q1/Q13). `user_profiles` (notice and consent record) is kept. A failed first turn leaves a `chat_runs` row with `thread_id` set and no `chat_threads` row; delete-all covers it. **Delete-account (built on staging 2026-12-27, not on main; `spec/capabilities/account-deletion.md`):** runs the same chat deletion, then also deletes the user's `chat_feedback` rows and `user_profiles` row, and the user's `portfolio_holdings`, `alerts` and `user_devices` rows, then the Supabase login itself. No table change.

**Answer experience v3 and the playbook router (D15-D19; spec'd 2026-12-20, not built).** **`chat_messages` needs no schema change:** an assistant answer stays `kind = 'text'`; `content` holds the complete plain version of the answer (summary, blocks as text, meaning, limits) and the existing `payload` JSONB holds `{v: 3, prose, blocks, chips, workflow, depth, data_as_of}` (`spec/api.md` -> "Answer experience v3"; blocks and chips contain no secrets and are covered by the same delete-my-data removal as the message). **`chat_runs` gains nullable columns** for the router and the answer shape, applied as manual DDL (staging first, before the code that writes them; nothing here is added by startup code):

**V3-1 as built (2026-12-21):** V3-1 does not write these run-log columns (`workflow`, `chip_id`, `answer_depth`, ...); `models.py` and the persister are unchanged, so no DDL is needed for V3-1. They are added together with their DDL in V3-2, when the router outcome exists.

```sql
ALTER TABLE chat_runs ADD COLUMN IF NOT EXISTS workflow            text         NULL;
ALTER TABLE chat_runs ADD COLUMN IF NOT EXISTS router_confidence   numeric(4,3) NULL;
ALTER TABLE chat_runs ADD COLUMN IF NOT EXISTS router_alternatives jsonb        NULL;
ALTER TABLE chat_runs ADD COLUMN IF NOT EXISTS router_outcome      text         NULL;
ALTER TABLE chat_runs ADD COLUMN IF NOT EXISTS playbook_version    text         NULL;
ALTER TABLE chat_runs ADD COLUMN IF NOT EXISTS chip_id             text         NULL;
ALTER TABLE chat_runs ADD COLUMN IF NOT EXISTS answer_depth        text         NULL;
ALTER TABLE chat_runs ADD COLUMN IF NOT EXISTS blocks_types        text[]       NOT NULL DEFAULT '{}';
ALTER TABLE chat_runs ADD CONSTRAINT chat_runs_router_outcome_chk CHECK (router_outcome IS NULL OR router_outcome IN
    ('structural','ran','asked_slot','asked_which','none_matched','planner'));
ALTER TABLE chat_runs ADD CONSTRAINT chat_runs_depth_chk CHECK (answer_depth IS NULL OR answer_depth IN ('default','deep'));
CREATE INDEX IF NOT EXISTS chat_runs_router_outcome_idx ON chat_runs (router_outcome, created_at)
    WHERE router_outcome IN ('none_matched','planner','asked_which');

CREATE OR REPLACE VIEW v_chat_unmatched_weekly AS
SELECT date_trunc('week', created_at) AS week, router_outcome, workflow AS closest_workflow,
       count(*) AS runs,
       (array_agg(query_text ORDER BY created_at DESC) FILTER (WHERE query_text IS NOT NULL))[1:3] AS example_questions
FROM chat_runs
WHERE router_outcome IN ('none_matched','planner') AND content_deleted_at IS NULL
GROUP BY 1, 2, 3;
```
The new columns hold no personal data (a workflow id, a confidence, outcome words); `query_text` is stored only under the existing query-log and consent rules (`ask-ai-query-log.md`), so with the log off the view's example column is empty and only the counts remain. The constraint lines must not be re-run on a database that already has them (check first; `ADD CONSTRAINT` has no `IF NOT EXISTS`). Playbooks are files in the repository (`apps/api/agent/playbooks/`), not a table, for the same reasons as the explainer cards (`explainer-cards.md` E1).

### Entity: NiftyIndexCandle
Nifty 50 index daily history (price index, dividends excluded), from Angel One (NSE index token `99926000`). Backs the benchmark of the probability programme and, later, the chat's market tool. Spec'd 2026-12-20, not built; DDL below not yet applied. See `spec/capabilities/data-foundations-for-models.md` section 1.

| Field | Type | Required | Description |
|---|---|---|---|
| date | Date | yes | PK. IST trading date as the provider labels the candle |
| open, high, low, close | Float | yes | All above 0, high not below low |
| volume | Float | no | NULL when the provider gives 0 or nothing (an index has no volume) |
| source | Text | yes | `angel_one` |
| fetched_at | DateTime (tz) | yes | Last time the row was written |

### Entity: StockScoreDaily
Never-overwritten daily snapshot of all four scores for all three timeframes per stock: what was published after each batch run. Separate from `stock_historical_scores` (candle-keyed, technical only, restated by price adjustment). Spec'd 2026-12-20, not built. Rules, volume and retention: `data-foundations-for-models.md` section 2.

| Field | Type | Required | Description |
|---|---|---|---|
| stock_symbol, score_date | Text, Date | yes | PK together. `score_date` = IST trading date of the batch run; the row holds scores computed from prices up to that day's close, published after it |
| overall_score_{short,medium,long}, technical_score_{short,medium,long}, safety_score_{short,medium,long}, sentiment_score_{short,medium,long} | Float | no | -100..100. `sentiment_*` NULL = "Not Available" (the live column is text) |
| data_status, technical_status | Text | no | Copies of the `stock_scores` flags |
| scores_computed_at, technical_computed_at | DateTime (tz) | no | Copies; a `scores_computed_at` date earlier than `score_date` means the stock was not refreshed in that run (stale carry-over) |
| safety_as_of | Date | no | Date of `stock_fundamentals.updated_at` at snapshot time |
| scoring_version | Text | yes | Constant in `services/scoring.py` (initial `scoring-v1`); bumped by hand when any formula, weight, threshold, band or input definition changes |
| batch_run_id | Text | yes | UUID generated per batch invocation |
| code_commit | Text | no | `RENDER_GIT_COMMIT` when set |
| created_at | DateTime (tz) | yes | |

### Entity: SymbolListingEvent
Append-only record of symbols that disappear from NSE's listing, written by the manual `scripts/sync_listing_status.py`. Starts recording delistings going forward (survivorship bias); nothing is deleted or hidden because of an event. Spec'd 2026-12-20, not built.

| Field | Type | Required | Description |
|---|---|---|---|
| id | BigInteger | yes | Autoincrement PK |
| stock_symbol | Text | yes | |
| event_date | Date | yes | First absence from the listing (for `initial_sweep` rows, the run date, not a delisting date) |
| event_type | Text | yes | `not_in_listing` \| `delisted` \| `suspended` \| `symbol_changed` |
| source, detail | Text | yes / no | e.g. `nse_equity_l`; `initial_sweep` |
| detected_at | DateTime (tz) | yes | |

### Probability programme tables (spec'd 2026-12-20; DDL is written and applied at the start of the phase that needs it, staging first, RLS on, no anon/authenticated access; nothing here exists yet)
Full behaviour: `spec/capabilities/probability-scores.md`. Summary only, so there is one place for each fact:

| Table | One row per | Key columns | Written by | Needed from |
|---|---|---|---|---|
| `model_trials` | every training/evaluation attempt (append-only ledger; counted for the tries penalty) | strategy or blend, target (`profit`/`beat_nifty`), timeframe, scope, estimator, parameters, selection method, period, kind (`dev`/`final_exam`/`retrain`), result, counted flag | offline training scripts | Phase 2 |
| `model_registry` | trained model (append-only) | id, target, timeframe, family/blend, scope, trained-through date, feature-set hash, optional calibration (internal check only), track-record rate, edge and case counts, metrics, `status` (`candidate`\|`passed`\|`live`\|`degraded`\|`retired`\|`failed`\|`leakage_review`), frozen hash, code commit | offline scripts; promotion by a person | Phase 2 |
| `model_artifacts` | model | `model_id` (PK, the frozen spec hash), `label` (`xs`/`beat`), `horizon_days`, `timeframe`, `spec` (jsonb), `model` (bytea, pickled), `sha256`, `line_table` (jsonb: past outcome rates by score fifth), `status` (`live`/`retired`) — DDL below (2026-12-22) | `training/publish.py upload` | p3 |
| `stock_probability_daily` | stock, run date and timeframe | per rule 62 of `probability-scores.md` (replaces the six-score layout of 2026-12-21): model score, score fifth, beats-most N, Nifty fifth, beat-Nifty N and average (Short/Medium), went-up N, went-up-more-than-usual N, fell-more-than-usual N, usual move %, usual loss % (Short/Medium), confidence, shadow, limited history, models used, version — DDL below (2026-12-22) | the daily `probability_scores` stage of Job A (never request code) | p3 |
| `quarterly_results` | stock, quarter end, statement (standalone/consolidated), filed-at time | quarter start and end, filed_at (IST, when it went public), audited, revenue (interest earned for banks), other income, total income, expenses, profit before tax, profit, basic EPS (rupees as filed), source (`nse_results` / `nse_integrated`), source_url (unique), parse_status (`ok`/`no_numbers`/`failed`); RLS on, nothing granted to anon/authenticated (migration `quarterly_results`, 2026-12-22) | `scripts/backfill_quarterly_results.py` (backfill now; new filings later) | rule 66 |
| `model_monitoring` | live model and week | rolling log loss, calibration gap, top-fifth lift, coverage, feature drift, status change | weekly monitoring job | Phase 3 |

#### DDL: `model_artifacts` and `stock_probability_daily` (2026-12-22, rule 62)
Manual Supabase migration, additive and idempotent, RLS on with no policies, nothing granted to `anon`/`authenticated` (same discipline as the Data Foundations block). The API and batch connect as the database owner.

```sql
CREATE TABLE IF NOT EXISTS model_artifacts (
    model_id      text PRIMARY KEY,
    label         text NOT NULL CHECK (label IN ('xs','beat','rise','fall','tup','tdn','mup','mdn')),   -- rise/fall (69), tup/tdn (70), mup/mdn (71)
    horizon_days  integer NOT NULL,
    timeframe     text NOT NULL CHECK (timeframe IN ('short','medium','long')),
    spec          jsonb NOT NULL,
    model         bytea NOT NULL,
    sha256        text NOT NULL,
    line_table    jsonb NOT NULL,
    status        text NOT NULL DEFAULT 'live' CHECK (status IN ('live','retired')),
    created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS stock_probability_daily (
    stock_symbol    text NOT NULL,
    score_date      date NOT NULL,
    timeframe       text NOT NULL CHECK (timeframe IN ('short','medium','long')),
    horizon_days    integer NOT NULL,
    model_score     double precision NOT NULL,
    score_fifth     smallint NOT NULL,
    beats_most      smallint NOT NULL,
    nifty_fifth     smallint NOT NULL,
    beat_nifty      smallint,
    beat_nifty_avg  smallint,
    went_up         smallint,
    went_up_big     smallint,
    fell_big        smallint,
    usual_move_pct  double precision,
    usual_loss_pct  double precision,
    confidence      text NOT NULL DEFAULT 'low' CHECK (confidence IN ('high','medium','low')),
    shadow          boolean NOT NULL DEFAULT true,
    limited_history boolean NOT NULL DEFAULT false,
    model_main      text NOT NULL,
    model_beat      text NOT NULL,
    model_version   text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    -- rule 65 (2026-12-22, migration probability_rank_groups, additive)
    score_rank      integer,
    rank_total      integer,
    score_group     smallint,          -- 0 (bottom 1%) .. 12 (top 1%)
    nifty_group     smallint,
    beats_most_avg  smallint,
    went_up_avg     smallint,
    went_up_big_avg smallint,
    usual_loss_avg_pct double precision,
    groups_version  text,
    -- rule 69 (2026-12-22, migration probability_direction_models, additive)
    up_model smallint, down_model smallint, dir_shown text CHECK (dir_shown IN ('up','down')), dir_n smallint,
    dir_came_true smallint, dir_cases integer, dir_lowest_year smallint, dir_highest_year smallint,
    -- rule 70 (2026-12-22, migration probability_touch_models, additive)
    touch_pct double precision, tup_n smallint, tup_came_true smallint, tup_lowest_year smallint, tup_highest_year smallint,
    tdn_n smallint, tdn_came_true smallint, tdn_lowest_year smallint, tdn_highest_year smallint,
    -- rule 71 (2026-12-23, migration probability_move_models, additive)
    mv_conf smallint, mv_up_pct double precision, mv_up_came_true smallint, mv_up_lowest_year smallint, mv_up_highest_year smallint,
    mv_dn_pct double precision, mv_dn_came_true smallint, mv_dn_lowest_year smallint, mv_dn_highest_year smallint,
    -- mv_up_pct and mv_dn_pct are both non-negative sizes (clamped at 0 by the stage); the price levels of rule 72
    -- (2027-01-02) are derived at read time from stock_candles' close on score_date and are not stored (no DDL)
    PRIMARY KEY (stock_symbol, score_date, timeframe),
    CONSTRAINT stock_probability_daily_fifth_chk CHECK (score_fifth BETWEEN 1 AND 5 AND nifty_fifth BETWEEN 1 AND 5)
);
CREATE INDEX IF NOT EXISTS stock_probability_daily_date_idx ON stock_probability_daily (score_date, timeframe);
ALTER TABLE model_artifacts         ENABLE ROW LEVEL SECURITY;
ALTER TABLE stock_probability_daily ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON model_artifacts, stock_probability_daily FROM anon, authenticated;
```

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

Same discipline as the blocks above: manual, idempotent, staging first, applied BEFORE deploying the code that reads these tables/columns. `create_all()` would create the two new tables but never the `ALTER`, so run it all by hand. `apps/api/models.py` must declare the same columns/tables. The `historical_score_restatements` table is needed because the user approved the restatement (Open Decision 2, Option A). **Deployment order: apply this whole block (additive; staging first, then production) BEFORE deploying the code**, because `apps/api/models.py` maps the two new `symbol_mapping` columns (`instrument_type`, `training_eligible`) and every query on `symbol_mapping` would fail without them.

```sql
CREATE TABLE IF NOT EXISTS corporate_actions (
    id                    bigserial PRIMARY KEY,
    stock_symbol          text        NOT NULL,
    ex_date               date        NOT NULL,
    action_type           text        NOT NULL,
    subject               text        NOT NULL,
    expected_factor       double precision NULL,
    status                text        NOT NULL,
    reason                text        NULL,
    source                text        NOT NULL,
    isin                  text        NULL,
    seam_date             date        NULL,
    observed_price_ratio  double precision NULL,
    observed_volume_ratio double precision NULL,
    applied_factor        double precision NULL,
    evaluated_at          timestamptz NOT NULL DEFAULT now(),
    status_changed_at     timestamptz NOT NULL DEFAULT now(),
    rescored_at           timestamptz NULL,
    created_at            timestamptz NOT NULL DEFAULT now(),
    updated_at            timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT corporate_actions_uq UNIQUE (stock_symbol, ex_date, action_type, subject),
    CONSTRAINT corporate_actions_factor_chk CHECK (
        (expected_factor IS NULL OR expected_factor > 0) AND (applied_factor IS NULL OR applied_factor > 0)),
    CONSTRAINT corporate_actions_type_chk CHECK (action_type IN ('split','bonus','other','unexplained')),
    CONSTRAINT corporate_actions_status_chk CHECK (status IN ('applied','no_seam','quarantined','ignored')),
    CONSTRAINT corporate_actions_source_chk CHECK (source IN ('nse','detected'))
);
CREATE INDEX IF NOT EXISTS corporate_actions_status_idx ON corporate_actions (status);

CREATE TABLE IF NOT EXISTS historical_score_restatements (
    id                    bigserial PRIMARY KEY,
    stock_symbol          text        NOT NULL,
    date                  timestamptz NOT NULL,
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

`historical_score_restatements.date` is `timestamptz`, aligned with `stock_historical_scores.date`. Optional guard: `CHECK (instrument_type IN ('equity','etf','other'))`. No backfill in SQL: the one-time `sync_corporate_actions.py --since 2016-01-01` run (NSE rows, evaluated and scanned over full history) and `classify_instruments.py` populate the tables. Until the code is deployed the tables are inert.

### Data Foundations (2026-12-20, `spec/capabilities/data-foundations-for-models.md`) — manual DDL, **NOT YET APPLIED; spec only**

Same discipline as the blocks above: manual (a Supabase migration), additive only, idempotent, staging first and production before the code reaches production, row-level security on with no policies and nothing granted to the app roles. `create_all()` would create the tables but never the RLS statements, so run it all by hand; `apps/api/models.py` must declare the same columns. Nothing alters an existing table.

```sql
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
```

**Verification after applying:** query `information_schema.role_table_grants` to confirm no grant to `anon`/`authenticated` on the three tables. **Deployment order:** apply on staging, deploy the code to staging, run `scripts/backfill_nifty_index.py` and the verification; production follows the staging-to-main pull request (DDL first). Until the code is deployed the tables are inert. The DDL above for the probability programme tables is deliberately not written yet (see the summary table above).

### Ask AI rebuild (2026-12-19, `spec/capabilities/ask-ai-chatbot.md`, `ask-ai-query-log.md`) — manual DDL, **NOT YET APPLIED; spec only**

Same discipline as the blocks above: manual, idempotent, staging first, applied BEFORE deploying the code that reads/writes these tables. `create_all()` would create the tables but never the row-level-security statements, the partial indexes or the views, so run all of it by hand; `apps/api/models.py` must declare the same columns. Nothing here alters an existing table. The LangGraph checkpoint tables are separate (see the entity section above). Assumed: `gen_random_uuid()` is available (it is built into the Postgres version Supabase runs).

```sql
CREATE TABLE IF NOT EXISTS chat_threads (
    id                         uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id                    text        NOT NULL,
    title                      text        NULL,
    summary                    text        NULL,
    summary_through_message_id uuid        NULL,
    entity_memory              jsonb       NOT NULL DEFAULT '{}'::jsonb,
    message_count              integer     NOT NULL DEFAULT 0,
    created_at                 timestamptz NOT NULL DEFAULT now(),
    last_active_at             timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS chat_threads_user_active_idx ON chat_threads (user_id, last_active_at DESC);
CREATE INDEX IF NOT EXISTS chat_threads_active_idx      ON chat_threads (last_active_at);

CREATE TABLE IF NOT EXISTS chat_messages (
    id                uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    thread_id         uuid        NOT NULL REFERENCES chat_threads(id) ON DELETE CASCADE,
    user_id           text        NOT NULL,
    role              text        NOT NULL,
    kind              text        NOT NULL DEFAULT 'text',
    content           text        NOT NULL,
    payload           jsonb       NULL,
    run_id            uuid        NULL,
    client_message_id uuid        NULL,
    created_at        timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT chat_messages_role_chk CHECK (role IN ('user','assistant')),
    CONSTRAINT chat_messages_kind_chk CHECK (kind IN ('text','choices','confirm'))
);
CREATE INDEX IF NOT EXISTS chat_messages_thread_idx  ON chat_messages (thread_id, created_at);
CREATE INDEX IF NOT EXISTS chat_messages_created_idx ON chat_messages (created_at);
CREATE UNIQUE INDEX IF NOT EXISTS chat_messages_client_uq
    ON chat_messages (user_id, client_message_id) WHERE client_message_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS chat_runs (
    id                    uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id               text        NULL,
    user_pseudo_id        text        NOT NULL,
    thread_id             uuid        NULL,
    turn_index            integer     NULL,
    user_message_id       uuid        NULL,
    assistant_message_id  uuid        NULL,
    query_text            text        NULL,
    answer_text           text        NULL,
    primary_intent        text        NULL,
    intents               text[]      NOT NULL DEFAULT '{}',
    stock_symbols         text[]      NOT NULL DEFAULT '{}',
    entities              jsonb       NOT NULL DEFAULT '{}'::jsonb,
    slots_missing         text[]      NOT NULL DEFAULT '{}',
    tools_used            jsonb       NOT NULL DEFAULT '[]'::jsonb,
    fallback_types        text[]      NOT NULL DEFAULT '{}',
    fallbacks_used        jsonb       NOT NULL DEFAULT '[]'::jsonb,
    gaps                  jsonb       NOT NULL DEFAULT '[]'::jsonb,
    missing_cards         jsonb       NOT NULL DEFAULT '[]'::jsonb,
    verifier              jsonb       NULL,
    verifier_issue_codes  text[]      NOT NULL DEFAULT '{}',
    regenerations         smallint    NOT NULL DEFAULT 0,
    safe_template_used    boolean     NOT NULL DEFAULT false,
    cache_hit             boolean     NOT NULL DEFAULT false,
    models                jsonb       NOT NULL DEFAULT '[]'::jsonb,
    external_calls        jsonb       NOT NULL DEFAULT '[]'::jsonb,
    tokens_in             integer     NULL,
    tokens_out            integer     NULL,
    cost_usd              numeric(12,6) NULL,
    latency_ms            integer     NULL,
    latency_by_node       jsonb       NULL,
    error_codes           text[]      NOT NULL DEFAULT '{}',
    interrupt             jsonb       NULL,
    pause_resolution      text        NULL,
    outcome               text        NOT NULL,
    improvement_consent   boolean     NOT NULL DEFAULT false,
    prompt_version        text        NULL,
    graph_version         text        NULL,
    cards_version         text        NULL,
    created_at            timestamptz NOT NULL DEFAULT now(),
    content_deleted_at    timestamptz NULL,
    CONSTRAINT chat_runs_outcome_chk CHECK (outcome IN
        ('answered','partial','asked','declined','refused','error','cancelled','expired')),
    CONSTRAINT chat_runs_pause_chk CHECK (pause_resolution IS NULL OR pause_resolution IN
        ('answered','expired','dropped','cancelled')),
    CONSTRAINT chat_runs_gaps_chk CHECK (jsonb_typeof(gaps) = 'array'),
    CONSTRAINT chat_runs_missing_cards_chk CHECK (jsonb_typeof(missing_cards) = 'array')
);
CREATE INDEX IF NOT EXISTS chat_runs_created_idx        ON chat_runs (created_at);
CREATE INDEX IF NOT EXISTS chat_runs_user_created_idx   ON chat_runs (user_id, created_at) WHERE user_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS chat_runs_thread_idx         ON chat_runs (thread_id) WHERE thread_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS chat_runs_intent_created_idx ON chat_runs (primary_intent, created_at);
CREATE INDEX IF NOT EXISTS chat_runs_outcome_idx        ON chat_runs (outcome, created_at) WHERE outcome <> 'answered';
CREATE INDEX IF NOT EXISTS chat_runs_symbols_gin        ON chat_runs USING gin (stock_symbols);
CREATE INDEX IF NOT EXISTS chat_runs_fallbacks_gin      ON chat_runs USING gin (fallback_types);
CREATE INDEX IF NOT EXISTS chat_runs_verifier_gin       ON chat_runs USING gin (verifier_issue_codes);
CREATE INDEX IF NOT EXISTS chat_runs_missing_cards_idx  ON chat_runs (created_at) WHERE missing_cards <> '[]'::jsonb;
CREATE INDEX IF NOT EXISTS chat_runs_training_idx       ON chat_runs (created_at)
    WHERE improvement_consent AND content_deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS chat_feedback (
    id          bigserial   PRIMARY KEY,
    run_id      uuid        NOT NULL,
    message_id  uuid        NOT NULL,
    user_id     text        NULL,
    rating      text        NOT NULL,
    reason_code text        NULL,
    reason_text text        NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT chat_feedback_rating_chk CHECK (rating IN ('up','down')),
    CONSTRAINT chat_feedback_uq UNIQUE (message_id, user_id)
);
CREATE INDEX IF NOT EXISTS chat_feedback_down_idx ON chat_feedback (created_at) WHERE rating = 'down';
CREATE INDEX IF NOT EXISTS chat_feedback_run_idx  ON chat_feedback (run_id);

CREATE TABLE IF NOT EXISTS chat_actions (
    id                       uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id                  text        NOT NULL,
    thread_id                uuid        NULL,
    run_id                   uuid        NULL,
    action_type              text        NOT NULL,
    params                   jsonb       NULL,
    summary                  text        NULL,
    status                   text        NOT NULL DEFAULT 'proposed',
    idempotency_key          text        NOT NULL,
    confirmation_token_hash  text        NOT NULL,
    confirmed_via            text        NULL,
    proposed_at              timestamptz NOT NULL DEFAULT now(),
    expires_at               timestamptz NOT NULL,
    decided_at               timestamptz NULL,
    executed_at              timestamptz NULL,
    result                   jsonb       NULL,
    error_code               text        NULL,
    CONSTRAINT chat_actions_type_chk CHECK (action_type IN
        ('add_holding','edit_holding','remove_holding','record_sale','create_alert','edit_alert','delete_alert')),
    CONSTRAINT chat_actions_via_chk CHECK (confirmed_via IS NULL OR confirmed_via IN ('tapped','typed')),
    CONSTRAINT chat_actions_status_chk CHECK (status IN
        ('proposed','confirmed','executed','cancelled','expired','failed')),
    CONSTRAINT chat_actions_idem_uq UNIQUE (user_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS chat_actions_user_idx    ON chat_actions (user_id, proposed_at DESC);
CREATE INDEX IF NOT EXISTS chat_actions_pending_idx ON chat_actions (expires_at) WHERE status = 'proposed';
-- Added 2026-12-20 (D9, `ask-ai-chatbot.md` rule 21f), ONLY if the builder implements "add a closed trade" as its own action type
-- (not needed if it chains add_holding and record_sale inside one confirmation under one chat_actions row). Apply manually, staging first:
-- ALTER TABLE chat_actions DROP CONSTRAINT IF EXISTS chat_actions_type_chk;
-- ALTER TABLE chat_actions ADD CONSTRAINT chat_actions_type_chk CHECK (action_type IN
--     ('add_holding','edit_holding','remove_holding','record_sale','add_closed_trade','create_alert','edit_alert','delete_alert'));

CREATE TABLE IF NOT EXISTS user_profiles (
    user_id                      text        PRIMARY KEY,
    usual_horizon                text        NULL,
    risk_comfort                 text        NULL,
    watchlist                    text[]      NOT NULL DEFAULT '{}',
    language                     text        NOT NULL DEFAULT 'en',
    setting_sources              jsonb       NOT NULL DEFAULT '{}'::jsonb,
    notice_version_accepted      text        NULL,
    notice_accepted_at           timestamptz NULL,
    improvement_consent          boolean     NOT NULL DEFAULT false,
    improvement_consent_version  text        NULL,
    improvement_consent_at       timestamptz NULL,
    created_at                   timestamptz NOT NULL DEFAULT now(),
    updated_at                   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT user_profiles_horizon_chk CHECK (usual_horizon IS NULL OR usual_horizon IN ('short','medium','long')),
    CONSTRAINT user_profiles_risk_chk    CHECK (risk_comfort IS NULL OR risk_comfort IN ('low','moderate','high'))
);

CREATE TABLE IF NOT EXISTS ingest_queue (
    id               bigserial   PRIMARY KEY,
    kind             text        NOT NULL,
    stock_symbol     text        NULL,
    idempotency_key  text        NOT NULL,
    payload          jsonb       NOT NULL,
    source           text        NULL,
    status           text        NOT NULL DEFAULT 'pending',
    attempts         integer     NOT NULL DEFAULT 0,
    last_error       text        NULL,
    enqueued_by_run  uuid        NULL,
    created_at       timestamptz NOT NULL DEFAULT now(),
    processed_at     timestamptz NULL,
    CONSTRAINT ingest_queue_kind_chk   CHECK (kind IN ('news_article','filing','other')),
    CONSTRAINT ingest_queue_status_chk CHECK (status IN ('pending','processing','done','failed','skipped')),
    CONSTRAINT ingest_queue_uq UNIQUE (kind, idempotency_key)
);
CREATE INDEX IF NOT EXISTS ingest_queue_pending_idx ON ingest_queue (created_at) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS ingest_queue_done_idx    ON ingest_queue (processed_at) WHERE status IN ('done','skipped');

-- Row-level security: on, no policies, nothing granted to the app roles (service/database role only).
ALTER TABLE chat_threads   ENABLE ROW LEVEL SECURITY;
ALTER TABLE chat_messages  ENABLE ROW LEVEL SECURITY;
ALTER TABLE chat_runs      ENABLE ROW LEVEL SECURITY;
ALTER TABLE chat_feedback  ENABLE ROW LEVEL SECURITY;
ALTER TABLE chat_actions   ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_profiles  ENABLE ROW LEVEL SECURITY;
ALTER TABLE ingest_queue   ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON chat_threads, chat_messages, chat_runs, chat_feedback, chat_actions,
              user_profiles, ingest_queue FROM anon, authenticated;
```

Indexes serve: retention (`created_at` / `last_active_at` scans), the thread list (`chat_threads_user_active_idx`), thread load (`chat_messages_thread_idx`), double-tap protection (`chat_messages_client_uq`), the analytics views (`chat_runs_created_idx`, intent, outcome, the three GIN indexes for stocks / fallbacks / verifier codes, the missing-cards and training partial indexes), feedback review (`chat_feedback_down_idx`) and the queue drain (`ingest_queue_pending_idx`). Assumed (to be re-checked against real query plans at build): the table sizes are small enough (tens of thousands of runs per month at most) that these are sufficient.

Analytics views (service-role only; `security_invoker` so the caller's privileges apply; none granted to the app roles). Definitions are part of the same manual DDL:

```sql
CREATE OR REPLACE VIEW v_chat_top_stocks WITH (security_invoker = true) AS
SELECT date_trunc('day', r.created_at)::date AS day, s AS stock_symbol,
       count(*) AS questions, count(DISTINCT r.user_pseudo_id) AS users
FROM chat_runs r CROSS JOIN LATERAL unnest(r.stock_symbols) AS s
GROUP BY 1, 2;

CREATE OR REPLACE VIEW v_chat_unanswered WITH (security_invoker = true) AS
SELECT id, created_at, primary_intent, outcome, query_text, gaps, error_codes
FROM chat_runs
WHERE outcome IN ('partial','declined','error') OR gaps <> '[]'::jsonb;

CREATE OR REPLACE VIEW v_chat_fallback_rate WITH (security_invoker = true) AS
WITH d AS (SELECT date_trunc('day', created_at)::date AS day, count(*) AS runs FROM chat_runs GROUP BY 1)
SELECT date_trunc('day', r.created_at)::date AS day, f AS fallback_type, count(*) AS uses,
       d.runs AS runs_that_day, round(count(*)::numeric / d.runs, 4) AS share_of_runs
FROM chat_runs r CROSS JOIN LATERAL unnest(r.fallback_types) AS f
JOIN d ON d.day = date_trunc('day', r.created_at)::date
GROUP BY 1, 2, d.runs;

CREATE OR REPLACE VIEW v_chat_abandoned_pauses WITH (security_invoker = true) AS
SELECT date_trunc('day', created_at)::date AS day, primary_intent, pause_resolution, count(*) AS pauses
FROM chat_runs WHERE interrupt IS NOT NULL GROUP BY 1, 2, 3;

CREATE OR REPLACE VIEW v_chat_cost_daily WITH (security_invoker = true) AS
SELECT date_trunc('day', created_at)::date AS day, primary_intent, count(*) AS runs,
       sum(cost_usd) AS cost_usd, avg(cost_usd) AS avg_cost_usd,
       percentile_cont(0.5)  WITHIN GROUP (ORDER BY latency_ms) AS p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95_ms
FROM chat_runs GROUP BY 1, 2;

CREATE OR REPLACE VIEW v_chat_verifier_rejects WITH (security_invoker = true) AS
SELECT date_trunc('day', r.created_at)::date AS day, c AS issue_code, count(*) AS runs
FROM chat_runs r CROSS JOIN LATERAL unnest(r.verifier_issue_codes) AS c GROUP BY 1, 2;

CREATE OR REPLACE VIEW v_chat_thumbs_down WITH (security_invoker = true) AS
SELECT f.created_at, f.run_id, f.reason_code, f.reason_text, r.primary_intent, r.query_text, r.answer_text
FROM chat_feedback f JOIN chat_runs r ON r.id = f.run_id WHERE f.rating = 'down';

CREATE OR REPLACE VIEW v_chat_cards_to_write WITH (security_invoker = true) AS
SELECT mc->>'tool' AS tool, mc->>'field' AS field, count(*) AS runs,
       (array_agg(r.query_text ORDER BY r.created_at DESC) FILTER (WHERE r.query_text IS NOT NULL))[1] AS example_question
FROM chat_runs r CROSS JOIN LATERAL jsonb_array_elements(r.missing_cards) AS mc
WHERE r.created_at >= now() - interval '24 hours'
GROUP BY 1, 2;

CREATE OR REPLACE VIEW v_chat_training_candidates WITH (security_invoker = true) AS
SELECT id, user_pseudo_id, primary_intent, query_text, answer_text, created_at
FROM chat_runs
WHERE improvement_consent AND content_deleted_at IS NULL AND outcome = 'answered'
  AND query_text IS NOT NULL AND answer_text IS NOT NULL;

REVOKE ALL ON v_chat_top_stocks, v_chat_unanswered, v_chat_fallback_rate, v_chat_abandoned_pauses,
              v_chat_cost_daily, v_chat_verifier_rejects, v_chat_thumbs_down, v_chat_cards_to_write,
              v_chat_training_candidates FROM anon, authenticated;
```

`v_chat_cards_to_write` is ordered by `runs` descending by the reader (`ORDER BY runs DESC`), not inside the view. **Deployment order:** apply this block (staging first, then production) before deploying the code; the LangGraph checkpointer setup is a separate manual step after it. New secret configuration (names only, full list in `spec/api.md` -> Configuration): `CHAT_PSEUDO_SECRET` (also read as `ANALYTICS_PSEUDONYM_KEY`), `CHECKPOINT_DATABASE_URL`, `REDIS_URL` / `KEY_VALUE_URL`, `ANTHROPIC_API_KEY`, all `sync: false`; the owner adds them in Render and `.env`, never in chat or source (listed in `harness/rules/secret-hygiene.md`).

### News sentiment fix (2026-12-27, `spec/capabilities/sentiment-feed.md` N1-N19) — manual DDL in two phases
Staging and production share **one** Supabase database, and production (the code on `main`) still inserts news with `INSERT ... ON CONFLICT (source_url) DO NOTHING`, which needs a unique index on exactly `source_url`. So the change is split in two.

**Phase 1 — `apps/api/migrations_manual/2026-12-27_news_sentiment_fix.sql`: APPLIED to the shared Supabase database on 2026-12-27.** Safe for the production code: five nullable columns (old code never names them), CHECK constraints that all existing rows and every production insert meet (all NULL), two partial indexes, and the unique index on `source_url` left as it is. Safe to re-run (each CHECK is added only when missing).
```sql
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
```

**Phase 2 — `apps/api/migrations_manual/2026-12-27_news_sentiment_fix_phase2.sql`: NOT APPLIED.** Makes (`source_url`, `stock_symbol`) the unique key and `source_url` a plain (non-unique) index. **Apply only after production runs code without `ON CONFLICT (source_url)`** (that is, after the staging-to-main PR carrying this fix is merged and deployed); then set `NEWS_ROW_PER_STOCK=true` on the batch services and redeploy them (a cron service only sees a changed variable after a deploy, `harness/patterns/tech-stack.md`). Look up the existing unique object's name first (expected: the unique index `ix_stock_news_source_url` from SQLAlchemy's `unique=True, index=True`; if it is a constraint, drop it with `ALTER TABLE ... DROP CONSTRAINT` instead).
```sql
BEGIN;
CREATE UNIQUE INDEX IF NOT EXISTS stock_news_url_symbol_uq ON stock_news (source_url, stock_symbol);
DROP INDEX IF EXISTS ix_stock_news_source_url;
CREATE INDEX IF NOT EXISTS ix_stock_news_source_url ON stock_news (source_url);
COMMIT;
```
With phase 2, `models.py` changes too: `StockNews.source_url` loses `unique=True` and gains `UniqueConstraint("source_url", "stock_symbol", name="stock_news_url_symbol_uq")`.

**How the code works in both phases (built on staging 2026-12-27):**
- The news insert uses `ON CONFLICT DO NOTHING` with **no conflict target**, so it works with the `source_url` index now and with the (`source_url`, `stock_symbol`) index later.
- `NEWS_ROW_PER_STOCK` (batch setting, **default off**): off = the batch treats a story as a duplicate when its `source_url` is already stored (phase 1); on = only when the same `source_url` is stored for the same stock (phase 2). Turn it on only after phase 2 is applied.
- **Until phase 2:** a story keeps one row, under the first stock that ingests it; other stocks that IndianAPI returned it for get no row. Headlines that look like lists are stored as `mentioned` at most (`sentiment-feed.md` N7).
- No existing row changes value in either phase; the re-score script fills the new columns later.

## Data Lifecycle

- **Ask AI rebuild (spec'd 2026-12-19, not built):** `chat_threads`, `chat_messages`, `chat_runs`, `chat_feedback`, `chat_actions` and `user_profiles` are written by the Ask AI agent's `persist` node and the chat endpoints in `apps/api` (request-serving code, an intentional exception to "only the batch writes" because they hold the user's own conversation and audit trail, not market data). `ingest_queue` is appended to by the agent when a live fetch succeeds; it is **drained only by the daily job** (no separate worker) (`ask-ai-chatbot.md` C17), which writes `stock_news` / `corporate_filings`; request code never writes those tables. Retention (proposal, `ask-ai-query-log.md` Q1): conversation and run text 12 months, then run text and identifiers are nulled and counts kept; checkpoints 7 days after idle; processed queue rows pruned after 30 days; a daily maintenance stage applies it.
- `StockScore`, `StockCandle`, `StockFundamental`, `StockIndicatorValue`, `StockHistoricalScore` are written by the daily `BatchProcessor` batch job (`apps/api/services/batch_processor.py`), scheduled via the Render cron service `finwerse-batch-cron` (`15 10 * * 1-5` UTC = weekdays) — never written by request-serving code.
- `StockNews` and `CorporateFiling` are written by `nse_scraper.py` and the news-fetching path within the batch job. `StockNews` rows are only added for tier-1/2 stocks on their scheduled news checks (`SymbolMapping.news_tier`).
- `StockFundamental` is now refreshed per stock only every 90 days (staggered, quota-governed), not weekly; `ApiUsage` is written by the batch job on every IndianAPI request; `SymbolMapping.news_tier` is written only by `scripts/sync_news_tiers.py` (manual, ~monthly), `last_news_check` by the batch job.
- `SymbolMapping.company_name`/`aliases` are written only by `scripts/sync_company_names.py` (manual, ~monthly; never by the cron or request-serving code) and are read by `GET /stocks/search-index` and `GET /stocks/search`.
- **Split batch (Part 2 step 5, spec'd):** Job A (`15 10 * * 1-5` UTC) writes `StockCandle`, `StockHistoricalScore`, `StockIndicatorValue`, `StockScore.technical_*`/`technical_computed_at`/`technical_status`; Job B (`15 11 * * 1-5` UTC) writes `StockScore` safety/sentiment/overall/`data_status`/`computed_at`, `StockFundamental`, `StockNews`, `ApiUsage`, `SymbolMapping.last_news_check`, then alerts/filings. Both write their own `BatchRun` row (retained indefinitely — one row per job per trading day, ~500 rows/year; no pruning planned). Technical computation reads only a warm-up tail of daily candles plus an in-database monthly aggregate (never writes past dates — `StockHistoricalScore` stays append-only).
- **Price adjustment (spec'd 2026-12-19, not built):** `StockCandle` rows stay as stored and are never rewritten by it. `CorporateAction` rows are written only by the daily batch itself (the NSE sync stage, the per-stock seam evaluation and the unexplained-move detector) and by `scripts/sync_corporate_actions.py` (the same stage, for the one-time 2016 backfill); no human edits or approves rows, nothing in the request path writes them, rows are never deleted, and statuses are re-evaluated every run. For a stock with an applied action whose adjustment changed (`rescored_at IS NULL`) the batch additionally rewrites that stock's `StockIndicatorValue` rows and its `StockHistoricalScore` rows — an audited per-stock exception to append-only, approved by the user 2026-12-19 (Sai Krishna still reviews it in the PR), with the replaced values copied to `HistoricalScoreRestatement` first. `SymbolMapping.instrument_type`/`training_eligible` are written only by `classify_instruments.py`.
- **Data foundations (spec'd 2026-12-20, not built):** `NiftyIndexCandle` is written by the one-time `scripts/backfill_nifty_index.py` and the daily batch's `nifty_sync` stage (idempotent upsert); `StockScoreDaily` by the batch's last stage `score_snapshot` (a set-based copy of `stock_scores`, once per run date, never touching an earlier date, not written in `rescore_pending` mode); `SymbolListingEvent` by the manual `scripts/sync_listing_status.py`. Retention: none for the first two (revisit at 1 GB); events are append-only. No request-serving code writes them.
- `PortfolioHolding`, `Alert`, `UserDevice` are written directly by user-facing API requests (`portfolio.py`, `alerts.py`).
- Nothing in this schema is currently archived or time-boxed — historical tables (`StockHistoricalScore`, and from Phase 1 `StockScoreDaily`, about 610,000 rows a year) grow unbounded.

## Sensitive Data

- `PortfolioHolding`, `Alert`, `UserDevice` all key off `user_id` (a Supabase auth UUID) — access is scoped to the authenticated user via `auth.get_current_user` in every read/write path; there is no admin/cross-user read path in the API.
- No PII beyond `user_id` is stored in these tables (email/name live in Supabase `auth.users`, not queried by this API).
- **Account deletion (built on staging 2026-12-27, not on main; needs the key):** `DELETE /account` removes every user-keyed row listed in `spec/capabilities/account-deletion.md` and the `auth.users` login through the Supabase admin API, using `SUPABASE_SERVICE_ROLE_KEY` (new secret, server-side only, `sync: false`; never in the app, source or logs). Without the key it changes nothing and returns `503` (`spec/api.md`).
- **Ask AI conversations and log (spec'd 2026-12-19, not built):** `chat_messages`, `chat_runs`, `chat_feedback`, `chat_actions` and `user_profiles` hold personal data (a user's questions, portfolio facts quoted in answers, actions, preferences, consent records). Row-level security is on with no policies and no grants to `anon`/`authenticated`; only the API reads or writes; analytics use a pseudonymous id and scrubbed text; users can delete their chats. The privacy design, retention proposal and the legal questions (India's DPDP Act 2023 and 2025 Rules; needs the owner, Sai Krishna and possibly legal advice) are in `spec/capabilities/ask-ai-query-log.md`. No legal conclusion is stated here.
- `SUPABASE_JWT_SECRET`, provider API keys (`INDIANAPI_KEY`, `EODHD_API_KEY`, `ANGEL_ONE_*`, `GROQ_API_KEY`, `TWITTER_API_KEY`) are Render environment variables (`render.yaml`, `sync: false`) — never in the DB or source.
