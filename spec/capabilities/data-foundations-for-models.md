# Capability: Data Foundations for the Probability Models (Phase 1)

## Status
**Spec'd 2026-12-20; Phase 1 approved to build by the owner the same day. Code written 2026-12-21; the DDL is not yet applied, the backfill not run, nothing deployed (see "Build notes").** Scope is `apps/api` only (two new stages in the daily batch, three manual scripts, three new tables, one manual DDL migration). No endpoint in `spec/api.md`, no screen in `spec/ui.md` and no agent tool in `spec/agent.md` changes. This is Phase 1 of the programme in [probability-scores.md](probability-scores.md); it exists so the later phases have data that cannot be recreated afterwards (Nifty 50 history, a daily record of every score) and so the training universe and cost rules are written down before anyone trains anything.

**Prerequisite:** [price-adjustment.md](price-adjustment.md) (built and run on staging; production waits for the staging-to-main pull request, which Sai Krishna reviews as for every change). Phase 1 does not depend on it technically (it adds tables and two stages); the later phases do.

**What was and was not verified in this pass.** The code-map tool could not be queried in this session, so no `apps/api` source was read. Facts about the batch come from `spec/capabilities/batch-performance.md`, `daily-batch-data-refresh.md` and `price-adjustment.md`; facts about Angel One come from those files, the research note `research/strategy-families.md` ("index token 99926000 on NSE, tested live", 8,119 daily candles from 6 Jul 1990 to 18 Dec 2026) and the 1,999-day window noted in `price-adjustment.md` ("Problem", marked there as unverified against source). Anything below that depends on code is marked **Builder to confirm**.

## What It Does
Stores the Nifty 50 index's daily history (one-time backfill plus a daily append), starts a never-overwritten daily record of the Overall, Technical, Safety and Sentiment scores of every stock, starts recording delistings, and writes down the training-universe, liquidity and trading-cost rules, all without changing any existing score.

## Owner decisions recorded (2026-12-20)
| # | Decision |
|---|---|
| 1 | Phase 1 (this file) is approved to build |
| 2 | The liquidity floor and trading-cost assumptions in section 4 are approved |
| 3 | Safety and Sentiment are not retrained; only the technical score will be; but their daily history must start being stored now (section 2) |

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| Angel One candle history for the Nifty 50 index (NSE, token `99926000`, interval one day) | HTTP | existing Angel One client and shared rate limiter (`ANGEL_ONE_MAX_RPS`, default 2) | yes |
| `stock_scores` (current scores, `data_status`, `technical_status`, `computed_at`, `technical_computed_at`) | table read | `spec/data.md` -> StockScore | yes |
| `stock_fundamentals.updated_at` (for `safety_as_of`) | table read | `spec/data.md` -> StockFundamental | yes |
| NSE `EQUITY_L.csv` and `symbolchange.csv` (already used by `sync_company_names.py`) | file download | `spec/capabilities/stock-search.md` | yes (listing sync only) |
| `symbol_mapping` incl. `instrument_type`, `training_eligible`, `aliases` | table read | `spec/data.md` -> SymbolMapping | yes |
| `NIFTYBEES` candles in `stock_candles` | table read | `spec/data.md` -> StockCandle | yes (verification only) |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Nifty 50 daily candles | rows | new table `nifty_index_candles` |
| One row per stock per trading day with all four scores for all three timeframes | rows | new table `stock_score_daily` |
| Delisting / disappearance events | rows | new table `symbol_listing_events` |
| `NIFTY_SYNC`, `SCORE_SNAPSHOT` and `LISTING_SYNC` log lines; `NIFTY_SYNC_FAILED` / `SCORE_SNAPSHOT_FAILED` at ERROR on failure | log | Render logs; a failure makes the process exit non-zero at the end of the run, which triggers Render's existing failure email |
| Verification reports | stdout, exit code | the `verify_*` scripts in section 5 |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| Angel One `getCandleData` (index) | backfill: about 7 windows of at most 1,999 days; daily: one request for `last stored date - 10 days` to today | Existing retry/backoff of the Angel One client; after it is exhausted: `NIFTY_SYNC_FAILED` at ERROR, the rest of the batch runs normally, the process exits non-zero at the end (Render failure email). Never silent, never fails a stock |
| Postgres | upserts and the set-based snapshot insert | `SCORE_SNAPSHOT_FAILED` at ERROR, logged and counted, rest of the batch unaffected, non-zero exit at the end |
| NSE `EQUITY_L.csv` | monthly listing check (manual script) | the script writes nothing and exits non-zero |

## 1. Nifty 50 index history

**Table `nifty_index_candles`** (`spec/data.md` -> NiftyIndexCandle): one row per IST trading date: `date` (PK), `open`, `high`, `low`, `close`, `volume` (NULL when the provider gives 0 or nothing, which is the case for an index), `source` (`angel_one`), `fetched_at`. It is a price index (dividends excluded), like the NIFTYBEES proxy; no total-return index is stored (Open decision D2).

Rules:
1. **Date convention:** `date` is the IST trading date of the candle as the provider labels it. The stock candles have a known one-day oddity (TECHM stored on a Sunday, `price-adjustment.md` finding 4); the index must not inherit it: the build pins the conversion with the first candle (1990-07-06) and a handful of known recent dates, and a weekday check reports any weekend-dated row (a few special Saturday sessions are legitimate and are only listed, not rejected).
2. **Backfill script** `apps/api/scripts/backfill_nifty_index.py` (manual, run once per environment): `--from` (default 1990-07-06), `--to` (default today), `--dry-run`. It walks the range in windows of at most 1,999 days (confirmed 2026-12-21: the stock path uses 1,999 days, and the provider silently returns only the newest ~2,000 days of a longer window, with no error; a window that starts far after its requested start is therefore an error), paced by the shared limiter (about 7 requests in total, a few seconds), validates every candle (open, high, low, close all above 0, high not below low, date not in the future, no duplicate date), **commits after every window**, and upserts on `date`. **Resumable and idempotent:** re-running re-fetches and upserts the same dates, and by default it starts at the oldest missing window found from the stored dates, so an interrupted run continues where it stopped. A window that returns zero rows is logged and is not an error for the oldest windows (the index may start later than 1990 for some intervals) but is an error for any window after 2002.
3. **Daily append** (new batch stage `nifty_sync`): runs once per run **after** the market-closed check and the Angel One login, before the per-stock loop, in the single job today and at the start of Job A after the split (`batch-performance.md` rule 25); it is skipped in `BATCH_MODE=rescore_pending`. It fetches `[last stored date - 10 calendar days, today]` in one request and upserts on `date` (`ON CONFLICT (date) DO UPDATE`, writing only when a value differs). The 10-day overlap heals a missed day and replaces a partial candle if the provider returned one before it was final; a longer outage heals automatically because the window starts from the last stored date. Rows of dates older than the 10-day overlap that the provider returns with different values are updated but logged at WARNING (`nifty_rows_revised`), since an index history should not be revised. If the table is empty the stage logs `NIFTY_BACKFILL_NEEDED` at WARNING and does nothing else (the cron never runs the backfill).
4. **Failure isolation:** the stage is wrapped so that any exception becomes `NIFTY_SYNC_FAILED reason=...` at ERROR; the batch continues; the process exits non-zero at the end. It is switched off with `NIFTY_SYNC_ENABLED=false` (default true) without a deploy.
5. **Log line**, one per run: `NIFTY_SYNC rows_fetched=N rows_new=N rows_changed=N rows_revised_old=N last_date=YYYY-MM-DD`.
6. **Verification** (`apps/api/scripts/verify_nifty_index_live.py`, read-only). **Changed 2026-12-21:** the reference is NSE's own daily index file (`ind_close_all_DDMMYYYY.csv`), not NIFTYBEES, which does not track the index closely enough to judge the data (see Build notes). On sampled dates (60 stored dates from 2016, the NSE files being incomplete before that, 15 from the last 120 days) at least 95% of closes are within 0.01% of NSE and all within 0.2%. NIFTYBEES is only an alignment check: same-day return correlation at least 0.9 and at least 0.5 above the one-day-shifted correlation, and 20-day returns since 2021 correlating at least 0.99. The stored row count is within 1% of the provider's count at the time (8,119 on 2026-12-18 per the research); no gap longer than 7 calendar days after 2002 other than the two known provider holes (2013-06-25 to 2013-08-05, 2017-08-24 to 2017-09-13); the latest date is within 7 days of the latest NIFTYBEES date. **NIFTYBEES stays the benchmark proxy for every existing and new study until this check passes in the environment the studies read from**; after that the studies use `nifty_index_candles`, and the proxy is kept only as a cross-check.
7. **How the chat's market tool will use it (later, not in Phase 1):** the market tool today gives the live quote only and labels trend and pattern a gap `nifty_history_not_stored` (`spec/agent.md` market row). After this phase the gap can be closed by a later change to that tool: read the last ~260 rows and make bounded calculations at request time (change over 1, 3 and 12 months, position against the 50 and 200 day averages); nothing about patterns or scores is computed at request time. That change is a separate spec and build.

## 2. Daily score history for all scores

**Decision: a new table `stock_score_daily`, not an extension of `stock_historical_scores`.** Reasons: `stock_historical_scores` is keyed by candle date and holds the technical score only; it backs the Impulse Analyzer's counterfactual lookups, it is deliberately restated for stocks with an applied corporate action (`price-adjustment.md` rule 31), and it already has 6.9 million rows. The new table has different semantics: a **published snapshot** (what the app showed after a run), keyed by the run's trading date, never restated, with the flags and versions needed to reproduce a past state. Mixing them would break the append-only promise of the old table and the "never restated" promise of the new one.

**Columns** (`spec/data.md` -> StockScoreDaily): `stock_symbol`, `score_date` (PK together), `overall_score_{short,medium,long}`, `technical_score_{short,medium,long}`, `safety_score_{short,medium,long}`, `sentiment_score_{short,medium,long}` (numbers, -100..100; **NULL = "Not Available"**, since the live column is text), `data_status`, `technical_status`, `scores_computed_at` (copy of `stock_scores.computed_at`), `technical_computed_at`, `safety_as_of` (date of `stock_fundamentals.updated_at`, NULL if none), `scoring_version`, `batch_run_id`, `code_commit`, `created_at`.

Rules:
8. **As-of semantics.** `score_date` is the IST trading date of the batch run. The batch starts at 3:45 PM IST, after the 3:30 PM close, so the row for `score_date = D` holds scores computed from prices up to and including the close of D, published after that close. A model that uses these scores as features treats them as known at the end of day D (a trade can happen on D+1 at the earliest). A stock whose scores were not refreshed in that run (failed, rate-limited, skipped by the time budget) still gets a row, carrying its previous scores with its old `scores_computed_at` and its real `data_status`; consumers decide whether stale rows count (`scores_computed_at` date earlier than `score_date` means stale). The sentiment value for the short window can be the medium value when the short window is empty (`data.md` StockScore note); the snapshot keeps that as stored and does not try to undo it.
9. **Snapshot stage (`score_snapshot`) is set-based and last.** One `INSERT ... SELECT` from `stock_scores` joined to `stock_fundamentals` for every stock with at least one non-NULL score, executed **after the per-stock loop and before alerts**: in the single job today; at the end of Job B's loop in the split topology (so it sees both jobs' work; Job A does not write it). It adds no per-stock work. It is skipped in `BATCH_MODE=rescore_pending` (a re-score fixes derived technical history, it is not a publication). Also callable as `apps/api/scripts/snapshot_scores.py [--dry-run]`; `--dry-run` runs the same statement inside a transaction, prints the counts and rolls back (used for verification, never writes).
10. **Never overwritten, idempotent.** The key is `(stock_symbol, score_date)`. A re-run on the same IST date (for example Job B re-run, or a recovery run) upserts that day's row (`ON CONFLICT ... DO UPDATE`), so the day's snapshot ends as the last complete state of that day; **a row of an earlier `score_date` is never touched by any code path** (the statement only ever inserts rows for the current run date; a test proves no earlier row changes). Price-adjustment restatements and the manual re-score mode do not touch this table: it records what was published, and the corrected technical history lives in `stock_historical_scores`.
11. **`scoring_version`** is a string constant in `services/scoring.py` (initial value `scoring-v1`, a new constant, no score value changes). It is bumped by hand whenever a formula, weight, threshold, band or input definition of any score changes, including the first deployment of price adjustment to a database (the technical series changes meaning for affected stocks). `batch_run_id` is a UUID generated at the start of each batch invocation (single job, Job A, Job B each have their own) and also written into `batch_runs.summary` when that row exists. `code_commit` is `RENDER_GIT_COMMIT` when set.
12. **Volume and cost.** About 2,440 stocks x about 250 trading days = about 610,000 rows a year (an earlier estimate of 890,000 assumed calendar days; the table has no rows for non-trading days). Row width is about 200 bytes plus two indexes, so about 120-180 MB a year, 1 GB in roughly 6 years. **Indexes:** the primary key `(stock_symbol, score_date)` (a stock's history) and `(score_date)` (one day's cross-section). **Retention: none, keep everything**; revisit when the table passes 1 GB or the Supabase plan limit is within 20% (**Builder to confirm** the current plan's database size limit and add the figure to the roadmap). **Cost and speed:** one set-based statement over about 2,440 rows, expected under 5 seconds; a budget of 30 seconds is a test limit, not a promise (measured and recorded in the roadmap after the first staging run).
13. **Log line**, one per run: `SCORE_SNAPSHOT date=YYYY-MM-DD rows=N fresh=N stale=N version=scoring-v1`. A failure logs `SCORE_SNAPSHOT_FAILED` at ERROR, does not stop the batch, and makes the process exit non-zero at the end. Switch-off: `SCORE_SNAPSHOT_ENABLED=false` (default true).
14. **What can and cannot be backfilled.** Technical: already stored for every candle date in `stock_historical_scores` (restated where a split or bonus was applied); `stock_score_daily` is **not** backfilled from it (different semantics, no flags). Safety: the non-price components exist only as the latest fundamentals snapshot (`safety_components`, refreshed every 90 days), so a past day's Safety cannot be reproduced honestly; **no backfill**. Sentiment: about 15 months of patchy news, none since 1 December, and the day-by-day windows were never stored; **no backfill**. Overall: depends on both, **no backfill**. So all three start empty on the first run and accumulate; about a year of daily history is needed before any model could use them as features, which is why capture starts in Phase 1 and why the production date of the first snapshot matters (it starts only where the cron runs this code: staging first, production after the pull request to `main`).

## 3. Event data (plan only; nothing is built in Phase 1)
Source: `research/strategy-families.md` "Event data". Rule for every future event table (set now so nothing is built wrong later): store the date the information became **known** (first seen by us), not only the event date, and never rewrite history, so a model never sees the future.

| Data | Status today | Collection plan | Priority |
|---|---|---|---|
| Splits, bonuses, face-value changes, and quarantined other actions (demerger, rights, merger, buy-back) | **Stored** in `corporate_actions` from NSE since 2016, re-synced daily (`price-adjustment.md`) | Nothing new. Dividends are not stored (a price-index view is enough for the labels in `probability-scores.md`) | done |
| Results dates (board-meeting calendar) | Not stored; source not checked (NSE board meetings) | Later capability: a dated table with first-seen date; also feeds the user-facing "results due" warning | later, low |
| FII/DII daily flows | Not stored (only quarterly FII holding); source not checked | Later: one row per day from NSE data; the research found weak evidence, so it is tested only after the library's price families | later, lowest |
| Delivery percentage | Not stored; source not checked (NSE daily delivery file) | Later: one row per stock per day | later, lowest |
| ASM/GSM lists, F&O ban list, bulk/block deals, SEBI orders, India VIX | Not stored; sources not checked | Not planned until a strategy needs them | not planned |
| Past quarterly results, analyst expectations | Not stored (only the latest values; re-fetching spends IndianAPI quota) / not available | Not planned; needs a source decision | not planned |

Phase 1 stores only what is already collected (`corporate_actions`) plus the three new tables. Each item above gets its own capability spec when picked up.

## 4. Universe and bias rules

### 4a. Training universe (approved; read point-in-time by the later training pipeline, not stored)
A stock-day is a training or scoring case only if all of these held **on that day**:
1. `symbol_mapping.training_eligible` is true and `instrument_type` is not `etf` (NULL counts as eligible; `price-adjustment.md` rules 35-38). The 198 ETF-like symbols are out.
2. **Liquidity:** the median of (close x volume) over the previous 60 trading sessions is at least **Rs 50 lakh** (5,000,000). Evaluated as of the signal date, not today, so a stock illiquid in 2018 is not dropped from 2024 cases and one liquid now is not admitted to 2018 cases. Traded value is the same on stored or adjusted candles (`price-adjustment.md` rule 18). About 1,650 of 2,418 stocks pass today.
3. **History:** at least 252 trading sessions of candles before the signal date (the baseline's rule). A stock with fewer than 504 sessions (under 2 years) is scored but flagged `limited_history` (`probability-scores.md`).
4. **Not under review:** no quarantined or unexplained event (`corporate_actions`, `status = quarantined`) date inside the case's feature lookback or label window (`price-adjustment.md` rule 21c).
5. **No hole:** no gap of more than 5 calendar days between adjacent stored candles inside the feature lookback or label window (`SEAM_MAX_GAP_DAYS`, the Known Gap on stored holes in `spec/roadmap.md`). The count of stocks and windows lost to holes is reported in the first Phase 2 run.
6. A window is **not** dropped merely for a large real move (real shocks stay in; the baseline study's -45% / +100% jump drop was a safety net before quarantine existed and is not carried over).

### 4b. Trading-cost model (approved; used for the "ended above 0% after costs" label)
| Cost | Value |
|---|---|
| Fixed round-trip cost (brokerage, exchange charges, taxes such as securities transaction tax and stamp duty, GST, depository charges), one rounded assumption for a delivery trade, not an itemised calculation | **0.25%** of traded value, both legs together |
| Slippage per side (the buy-sell price gap and impact), by median daily traded value over the previous 60 sessions | over Rs 10 crore: **0.05%**; Rs 1-10 crore: **0.15%**; Rs 50 lakh-1 crore: **0.40%** |
| Total round-trip cost of a case | 0.25% + 2 x the per-side slippage of its tier: **0.35%**, **0.55%** or **1.05%** |
| Not deducted | capital-gains tax, dividends received (not stored), any cost of the benchmark |

Distribution used to size the floor (measured 2026-12-19, 2,418 stocks): under 10 lakh 449; 10-25 lakh 196; 25-50 lakh 125; 50 lakh-1 crore 143; 1-10 crore 750; over 10 crore 755. These constants are named values in one module and logged with every training run; changing one is a new `scoring_version`-style change recorded in the model registry (`probability-scores.md`).

### 4c. Survivorship (the known bias, and what starts now)
`symbol_mapping` holds only symbols listed today; companies that were delisted are missing, so every past hit rate is probably inflated (the baseline study estimated 1-3 percentage points, not measurable from stored data). Phase 1 does two things and states one thing it cannot do:
7. **Start recording going forward.** New table `symbol_listing_events` (append-only: `stock_symbol`, `event_date`, `event_type` in `not_in_listing` | `delisted` | `suspended` | `symbol_changed`, `source`, `detail`, `detected_at`) written by the manual script `apps/api/scripts/sync_listing_status.py` (run monthly with `sync_company_names.py`; `--dry-run`; never in the cron). It compares `symbol_mapping` with NSE `EQUITY_L.csv`; a symbol that is **absent in two consecutive runs at least 25 days apart** and whose old-name mapping in `symbolchange.csv` / `aliases` does not lead to a listed symbol gets one `not_in_listing` event dated at the first absence (renames are `symbol_changed`, not delistings). Rows of `symbol_mapping` and `stock_candles` are never deleted. The script fails closed: an unreadable or implausible file (fewer than 1,500 rows) writes nothing and exits non-zero. About 93 stale rows already exist (`spec/roadmap.md` Stock Search item b); the first run records them with the run's date and `detail = initial_sweep`, which is not a delisting date.
8. **Backfill source, later (not Phase 1).** Candidates, **sources not checked**: NSE's published list of delisted/suspended securities, and BSE's. Even with names and dates, the hard part is the **price history of a delisted stock**, for which no source is known (Angel One's token for a delisted symbol is probably gone). So a true survivorship fix may not be possible; Open decision D1.
9. **Until then:** every result of the programme carries the label "survivors only" and is read with the 1-3 pp caution; a case whose stock has a `not_in_listing` event and whose label window would end after its last candle is treated as **unknown and dropped**, which is itself a (smaller) survivorship bias and is said so in the report.

## 5. Manual DDL, batch changes, verification, risks, rollback

**Manual DDL** (`spec/data.md` -> "Data Foundations (2026-12-20)"): additive only, idempotent, applied by hand through a Supabase migration on **staging first**, then production before the code reaches production; row-level security on with no policies and nothing granted to `anon` or `authenticated`; `models.py` must declare the same tables. The project has no Alembic and `create_all()` never alters or adds RLS, so the block is run by hand. The tables are inert until the code is deployed.

**Batch changes (all additive; no existing computation is edited):**
- Stage `nifty_sync` (rules 3-5) and stage `score_snapshot` (rules 9-13), each behind its own switch (`NIFTY_SYNC_ENABLED`, `SCORE_SNAPSHOT_ENABLED`), each failing without failing the batch.
- Constant `SCORING_VERSION` in `services/scoring.py` (no value changes).
- New scripts: `backfill_nifty_index.py`, `snapshot_scores.py`, `sync_listing_status.py`, `verify_nifty_index_live.py` (all in `apps/api/scripts/`).
- `models.py`: three new models (`NiftyIndexCandle`, `StockScoreDaily`, `SymbolListingEvent`).

**Verification plan** (Postgres only, never SQLite; real Angel One for the live check):
- `apps/api/verify_data_foundations.py` (no network, no database; fake client, recording fake session whose SQL is compiled against the PostgreSQL dialect; prints `ALL CHECKS PASSED`; exit code 1 on failure): candle validation, window splitting at 1,999 days, resume from the oldest missing window, idempotent upsert (second run changes nothing), date convention fixtures, volume 0 becomes NULL, daily overlap and gap healing, the failure path (`NIFTY_SYNC_FAILED`, batch continues, non-zero exit at the end), empty-table warning, snapshot insert content (NULL for "Not Available", flags, version, run id), same-day re-run upserts and an earlier date is never touched (mutation check: a statement that could touch earlier dates must fail the test), `rescore_pending` skips both stages, listing rule (two absences 25 days apart, rename is not a delisting, implausible file writes nothing).
- **Golden fixtures prove the existing scores are unchanged:** before the change, the build records the output of the scoring functions (`services/scoring.py` technical, safety, sentiment, overall) on a fixed set of stored fixtures; the same fixtures run after the change must give identical values (difference at most 1e-9). The diff of the batch files must show only added stage calls.
- **Before/after on staging:** (a) `snapshot_scores.py --dry-run` and the Nifty `--dry-run` change nothing; a hash of `stock_scores`, `stock_historical_scores`, `stock_indicator_values` and `stock_candles` taken before and after a dry run is identical; (b) after the first real weekday run on staging, `stock_score_daily` for that date equals `stock_scores` column by column for every stock (the snapshot is a copy), the number of rows is at least 95% of the stocks with scores, and every `stock_historical_scores` row with a date older than 6 days before the run is byte-identical to before; (c) the 250-symbol sample (first 250 rows of `symbol_mapping` by `md5(stock_symbol)`) has its technical scores recomputed from stored candles with the unchanged functions and they equal the stored values; (d) a second run on the same date leaves the snapshot rows unchanged (idempotence).
- `verify_nifty_index_live.py` (rule 6) after the backfill on each environment.
- **Test commands to add to `harness/rules/ai-agents.md` -> Test Commands, `apps/api` row** (working dir `apps/api`): `venv/Scripts/python.exe verify_data_foundations.py`; `venv/Scripts/python.exe -m scripts.verify_nifty_index_live` (read-only, needs the database and, for the optional provider count, Angel One credentials); `venv/Scripts/python.exe -m scripts.snapshot_scores --dry-run`; `venv/Scripts/python.exe -m scripts.sync_listing_status --dry-run`. The spec pass could not edit `harness/`; the builder adds them.

**Risks**
| Risk | Handling |
|---|---|
| Batch runtime on the Render cron | Adds one Angel One request and one set-based insert (expected well under 1 minute against a run of 30-60 minutes after Part 2, and about 10 hours before it; the 10 h 30 m `RUN_TIME_BUDGET` is untouched); both stages log their seconds under the existing stage timers; measured and recorded in the roadmap |
| Angel One call budget | +1 request a day (about 0.04% of the ~2,440 candle requests) and about 7 once for the backfill, all through the shared limiter |
| IndianAPI quota | Untouched (no IndianAPI call) |
| Provider revises or breaks the index token | Validation plus `NIFTY_SYNC_FAILED` and the non-zero exit; the verify script compares with NSE's official closes |
| Table growth | Section 2 rule 12; no retention until 1 GB |
| History starts late in production | The snapshot and the Nifty append only run where the cron runs this code; the owner should expect production history to begin when the pull request to `main` is merged; staging history starts first |
| Wrong delisting call | Events are append-only and advisory; nothing is deleted or hidden because of them |

**Rollback:** set `NIFTY_SYNC_ENABLED=false` and `SCORE_SNAPSHOT_ENABLED=false` on the cron service (takes effect on the next scheduled run only after a deploy, per the cron environment rule in `harness/patterns/tech-stack.md`), or revert the commit; the tables are additive and inert, so they stay (dropping them is a manual decision, `DROP TABLE` has no automation). No existing table or column is altered.

## Build notes (2026-12-21)
**Confirmed in code and live:** index token `99926000`, exchange `NSE`, interval `ONE_DAY`; shared `AngelOneLimiter` through `BatchProcessor.fetch_angel_candles`; a non-zero exit of a cron run makes Render send its failure email (seen on staging 2026-12-19, `price-adjustment.md`). A full dry-run walk returned 8,120 candles (1990-07-06 to 2026-12-21), none rejected, 38 weekend-dated.

**Implementation choices:** the one-day move check (more than 25% is rejected) only compares with a close at most 7 days old, because the history has holes. For listing events, the first sighting of an absent symbol is stored as `not_in_listing` (that row is the memory of the first absence); a confirmation (still absent 25 or more days later, and no candle showing trading since) is stored as `delisted`, dated at the latest sighting. A symbol that traded after its latest sighting gets a new sighting instead (otherwise a symbol flagged while still trading could never be recorded as delisted). This differs from rule 7's wording ("gets one `not_in_listing` event") because nothing else in the schema can remember a first absence; **owner to confirm**.

**Findings that the success criteria do not yet allow for (1 and 2 resolved by the 2026-12-21 change to rule 6; 3 open):**
1. The provider has two holes after 2002: 2013-06-25 to 2013-08-05 and 2017-08-24 to 2017-09-13. Narrow requests return the same holes. The "no unexplained gap" check of rule 6 will fail until these are accepted as known or filled from another source.
2. NIFTYBEES does not track the index as tightly as rule 6 assumes: about 5.5 years give correlation 0.977 and 98.9% of days within 0.5 pp; the last 120 days give 0.943 and 93.8%. The stored ETF closes equal freshly fetched ones, so this is the ETF, not a data error.
3. A listing dry run on 2026-12-21 found 155 symbols absent from `EQUITY_L.csv`, all typed `equity`, 152 of them traded in the last 7 days (mostly fund-like symbols not classified `etf`). Review before the first real run.

## Open decisions (for the owner; few)
| # | Decision | Recommendation |
|---|---|---|
| D1 | Source for delisted-stock names, dates and especially prices, to reduce survivorship bias (section 4c rule 8) | Not Phase 1. Treat results as "survivors only" until a price source for delisted stocks is found; ask for a source decision before Phase 3's final report |
| D2 | A total-return Nifty 50 index (includes dividends) instead of the price index | Not stored; the price index understates the benchmark's return by about the dividend yield (roughly 1.2% a year), which slightly flatters "beat Nifty 50". The Phase 2 report states this and also reports excess over the benchmark plus 1.2% a year as a sensitivity (an assumed figure, to be checked) |

## Business Rules (summary)
- Phase 1 changes no score, no endpoint, no screen and no agent tool.
- All writes are in the daily batch or manual scripts; nothing is computed at request time (`harness/rules/ai-agents.md` rule 9); no buy/sell wording anywhere.
- Past rows of `stock_score_daily` and `nifty_index_candles` (older than the 10-day overlap) are never rewritten silently; a revision is logged.

## Success Criteria
- [ ] `nifty_index_candles` holds one validated row per trading date from the first available date to the latest close; the backfill is resumable (kill it mid-way, re-run, same final table) and idempotent (a second full run changes no row)
- [ ] The daily stage appends the day's candle after the close, heals a missed day within the overlap and a longer gap from the last stored date, and a forced provider failure logs `NIFTY_SYNC_FAILED`, lets every stock finish and exits non-zero at the end
- [ ] `verify_nifty_index_live.py` passes on staging and (after the pull request) production: closes match NSE's official file (rule 6), dates line up with NIFTYBEES, no unexplained gap after 2002
- [ ] After a normal staging run `stock_score_daily` has one row per stock with scores, equal to `stock_scores`, with NULL for "Not Available", the data and technical status, `scoring_version`, `batch_run_id`; a second run on the same date leaves it unchanged; no row of an earlier date changes in any test
- [ ] Golden-fixture outputs of the existing scoring functions are identical before and after; the before/after hashes of `stock_scores`, `stock_historical_scores`, `stock_indicator_values` and `stock_candles` under the dry runs are identical
- [ ] `BATCH_MODE=rescore_pending` runs neither new stage; both stages can be switched off by their environment variables; a failure of either never fails a stock
- [ ] `sync_listing_status.py --dry-run` lists proposals and writes nothing; a rename is not recorded as a delisting; an implausible file writes nothing and exits non-zero
- [ ] The DDL is applied on staging, additive, with row-level security on and no grants to `anon`/`authenticated` (checked by querying the grants), and `models.py` matches it
- [ ] The first real staging run's added seconds for the two stages are recorded in `spec/roadmap.md`

## Non-Goals
Training or scoring any model; storing Safety, Sentiment or Overall history before today; any event-data collection (section 3); delisted price history (D1); a total-return index (D2); chat or API changes; changing any existing score, band or table column.
