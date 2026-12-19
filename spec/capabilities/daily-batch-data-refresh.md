# Capability: Daily Batch Data Refresh (IndianAPI Quota Governance)

## What It Does
Keeps every tracked stock's Technical/Safety/Sentiment/Overall scores computed daily while spending no more than the IndianAPI Developer plan's 10,000 requests/month (hard-stopped at 9,500 for the batch, a setting `BATCH_INDIANAPI_CYCLE_CAP`; the Ask AI chat lane has its own 950-call counter, and the batch cap is to be set to 8,550 at chat launch, spec'd 2026-12-19, code change to follow with the build) and 1 request/second, by refreshing fundamentals on a 90-day staggered cycle, checking news on a tier-based schedule, and keeping price-driven Safety indicators fresh from stored candles instead of API calls.

> Spec'd 2026-11-28. Scope is `apps/api` only (batch + one additive read field). `apps/mobile`/`apps/web` need no change. Supersedes the old "6 fundamentals calls per stock weekly + Friday refresh + 1 `/stock` news call per stock daily, 3 concurrent workers" behavior (~105k calls/month, which produced 429s on every run).

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| `symbol_mapping` rows incl. `news_tier`, `last_news_check` | table read | `spec/data.md` → SymbolMapping | yes |
| `stock_fundamentals` rows incl. `updated_at`, `price_at_fetch`, `safety_components` | table read | `spec/data.md` → StockFundamental | yes |
| `stock_candles` (timeframe `D`) | table read | `spec/data.md` → StockCandle | yes |
| `api_usage` row for `('indianapi', cycle start 'YYYY-MM-DD')` (plus `indianapi_blocked`) | table read/write | `spec/data.md` → ApiUsage | yes |
| NSE holiday calendar | in-code | `apps/api/config/holidays.py` (`is_market_open`) | yes |
| Nifty 100 / Nifty 500 constituent CSVs | file download | `https://www.niftyindices.com/IndexConstituent/ind_nifty100list.csv`, `.../ind_nifty500list.csv` (columns `Company Name,Industry,Symbol,Series,ISIN Code`; require a browser `User-Agent`) | only for the tier-sync script |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Daily-refreshed `StockScore` for every stock (Technical, Safety, Sentiment, Overall x 3 timeframes) | rows | `stock_scores` |
| Refreshed fundamentals + `price_at_fetch` + `safety_components` for stocks that were due | rows | `stock_fundamentals` |
| New articles for stocks whose news was checked | rows | `stock_news` |
| Per-request IndianAPI usage counter | integer, per month | `api_usage` |
| `news_tier` assignments | smallint per stock | `symbol_mapping` (via `sync_news_tiers.py`) |
| `safety_as_of`, `sentiment_available` | additive response fields | `GET /stocks/{symbol}/score` (`spec/api.md`) |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| IndianAPI `/stock` | price/PE/market cap/52W/`recentNews` (1 request) | non-429 error: stock marked `FAILED`, counts toward circuit breaker. 429: stock marked `RATE_LIMITED`, counts toward circuit breaker. No fundamentals/news written for that stock this run |
| IndianAPI `/historical_stats` x 5 (`ratios`, `quarter_results`, `yoy_results`, `balancesheet`, `shareholding_pattern_quarterly`) | the other five fundamentals inputs (5 requests) | same as above. Bundle is all-or-nothing (see rule 5) |
| niftyindices.com CSVs | downloaded by `sync_news_tiers.py` only, never by the daily cron | script aborts with no DB changes (see rule 13) |
| Angel One (candles) | unchanged by this capability | unchanged (`RATE_LIMITED`/`FAILED` per existing handling) |
| Groq / FinVADER | unchanged | unchanged |

## Business Rules

### Fundamentals (Safety inputs) — 90-day staggered refresh
1. **Due** = a stock is fundamentals-due if ANY of: (a) no `stock_fundamentals` row; (b) `updated_at` older than 90 days; (c) `safety_components IS NULL`. Condition (c) is an addition to the "older than 90 days or missing" rule and is required for correctness: before this change a failed fetch still wrote a placeholder `stock_fundamentals` row (all-zero metrics, fresh `updated_at`) — that is why ~1,970 stocks currently have no real fundamentals despite a recent `updated_at` — and every pre-change row lacks `safety_components`. Without (c), those placeholder rows would be treated as fresh for 90 days. Net effect: every stock is due once (full backfill, ~2,440 stocks x 6 requests = ~14.6k requests), then returns to the 90-day cycle.
2. The old "refresh on Friday" rule and the old 7-day rule are removed. Nothing else triggers a fundamentals fetch.
3. **Order** among due stocks: `news_tier` ascending (1, then 2, then 3), then oldest first — missing row and NULL `safety_components` sort as oldest, then `updated_at` ascending, then `stock_symbol` for determinism. Only as many stocks as the day's allowance covers are refreshed (rules 17-18); the rest wait, which is what staggers the load.
4. **All 6 endpoints are still required** (verified): `ratios` -> ROCE; `quarter_results` -> OPM; `yoy_results` -> EPS 3Y CAGR, Revenue Growth, ROE; `balancesheet` -> Debt/Equity, ROE; `shareholding_pattern_quarterly` -> FII Activity; `/stock` -> PE, Market Cap, 52W-gap fallback inputs, `recentNews`. Cost = 6 requests per stock (5 if the `/stock` response was already fetched earlier in the same run for a news check — reuse it, never fetch twice).
5. **All-or-nothing bundle:** requests are issued sequentially, `/stock` first. On the first failure the remaining requests for that stock are not issued, and NO `stock_fundamentals` row is written or updated (no more placeholder rows) — the stock stays due and, being oldest, is retried first next run. **Open risk (not solved here):** a permanently un-fetchable stock (e.g. delisted) would burn up to 6 requests every day; a retry back-off is a possible later increment.
6. On a successful bundle, persist the existing fundamentals columns plus `price_at_fetch` (the `/stock` response's `stockDetailsReusableData.price`; falling back to the latest daily close if absent/zero) and `safety_components` (rule 7), and set `updated_at`.

### Safety score — recombined daily without API calls
7. `compute_safety_scores` splits its 11 indicators into two groups:
   - **Stored (non-price) components**, banded sub-scores (-100..100): OPM, ROCE, ROE, EPS 3Y CAGR, Revenue Growth YoY, Debt to Equity, FII Activity, plus Market Cap. Persisted at fetch time in `stock_fundamentals.safety_components` as a JSON object keyed by indicator name (`"OPM"`, `"ROCE"`, `"ROE"`, `"EPS 3Y CAGR"`, `"Revenue Growth YoY"`, `"Debt to Equity"`, `"FII Activity"`, `"Market Cap"`); an indicator that could not be scored is simply absent. Market Cap is frozen between refreshes (accepted: its band boundaries are coarse and its weight is 1-4%).
   - **Price-driven components**, recomputed fresh on every daily run from data already in the DB, using the same banding tables as today:
     - **RVOL** — already candle-based (today's volume vs. prior-20-day mean), unchanged.
     - **52W High Gap** — `(max(high) over the most recent ~252 daily candles - latest close) / max(high) * 100`, banded as today. Replaces the `/stock` `yhigh`/`price` inputs. If no candles exist, the indicator is omitted.
     - **PE Ratio** — `pe_ratio * latest_close / price_at_fetch` (stored TTM PE rescaled to today's price), banded as today. Omitted if `price_at_fetch` is NULL/<= 0 or no candles exist.
8. The three timeframe Safety scores = the existing timeframe weights (defined once in `apps/api/services/scoring.py`; this spec does not restate them) applied to stored components + the three fresh price-driven components, with the existing proportional re-weighting over whichever indicators are present. The same code path is used on a refresh day (fresh components + the same candle-based price-driven components), so refresh day and non-refresh days are consistent.
   - **Stocks without usable components** (no `safety_components` yet — i.e. still waiting in the bootstrap queue, including all pre-change rows): Safety is NOT recomputed from price-only indicators (that would re-weight onto 2-3 indicators and mislead). The previously stored `stock_scores.safety_score_*` values carry forward unchanged (existing behavior; neutral 50.0 if none was ever stored). Assumed: confirm this carry-forward is acceptable.
   - Overall is recomputed daily for every stock from Technical + the day's Safety + cached Sentiment via the unchanged `compute_overall_score`.

### News / sentiment tiers
9. `symbol_mapping.news_tier`: **1** = Nifty 100 (news checked every trading day); **2** = Nifty 101-500 (news checked every 4th trading day); **3** = everything else (no news request, ever).
10. **News-due** — tier 1: `last_news_check` is NULL or on an earlier IST date than today. Tier 2: NULL, or >= 4 NSE trading days (per `config/holidays.py`) have elapsed since `last_news_check`; additionally at most `ceil(tier-2 stock count / 4)` (~100) tier-2 news checks are issued per day, oldest `last_news_check` first (NULL first), which de-synchronizes the tier-2 population instead of letting all ~400 fall due on the same day every 4th day. Tier 3: never due.
11. A `/stock` request made for any reason (fundamentals bundle or news check) counts as that stock's news check: its `recentNews` is ingested through the unchanged pipeline (market-wrap filter, relevance validation, full-text fetch, FinVADER/Groq scoring, `ON CONFLICT DO NOTHING`) and `last_news_check` is set — no second `/stock` request. `last_news_check` is only set when the `/stock` request succeeded. **Tier 3 exception (Assumed):** when a tier-3 stock's `/stock` response is fetched for fundamentals, its `recentNews` is NOT ingested and `last_news_check` is not set, keeping "tier 3 = no news" simple and consistent.
12. Sentiment per stock is still computed every day from cached `stock_news` rows via the unchanged `compute_timeframe_sentiment` (`apps/api/services/scoring.py`), so recency weighting keeps decaying between news checks. Each timeframe has its own article window: **short = 3 days, medium = 15 days, long = 30 days**, each with the existing linear decay (weight 1.0 today down to 0.1 at the window's oldest boundary). A timeframe with no articles in its window has sentiment `"Not Available"` and Overall is computed without sentiment for that timeframe (proportional re-weighting of Technical + Safety, unchanged). Tier-3 stocks never gain new articles, so they converge to `"Not Available"` as any older cached articles age out of the 30-day window.
    - **Short-sentiment fallback to medium (decided 2026-11-28):** after the three values are computed in the batch (Job B, `services/batch_processor.py`, where `sentiment_scores` short/medium/long are built from `stock_news`), if the short value is `"Not Available"` and the medium value is not, the **stored** `stock_scores.sentiment_score_short` is set to the medium value (the identical 15-day-window number, not a recomputation). Nothing else changes: long stays its own 30-day window; if medium is also `"Not Available"` short stays `"Not Available"`; medium never falls back to long; long never falls back. This is applied once, before Overall is computed and before the write, and is a daily-batch step like everything else here, never request-time.
    - **Overall uses the fallback value (intended, user's choice):** because the substitution happens before Overall, `overall_score_short` consumes the fallback Sentiment at its normal short weight (30%, defined in `compute_overall_score`, not restated here) instead of dropping Sentiment and re-weighting Technical + Safety. Consequence to accept: the short-term Sentiment (and the short Overall, and the short sentiment leaderboard) can now reflect news up to 15 days old, weighted by the medium window's linear decay (a 14-day-old article still carries weight ~0.16 of a fresh one), rather than only the last 3 days. This is deliberate, not a defect.
    - **Not exposed to the API:** there is no `sentiment_short_is_fallback` field and no new `stock_scores` column. See `spec/api.md` → `GET /stocks/{symbol}/score` for the reasoning; `sentiment_available` is `true` for a fallback short value.

### Tier population (`apps/api/scripts/sync_news_tiers.py`)
13. Manual, run roughly monthly after index reconstitution — **not** in the daily cron. Downloads both CSVs (browser `User-Agent` header required), matches CSV `Symbol` (trimmed, upper-cased) against `symbol_mapping.stock_symbol`, and in one transaction sets `news_tier = 1` for Nifty 100 matches, `2` for Nifty 500 matches not in Nifty 100, and `3` for every other row (so stocks that dropped out of an index demote; unmatched CSV symbols are only logged, count reported). Idempotent. Must not touch `last_news_check`. Fails closed: if either download fails/non-200, or parses to implausibly few rows (fewer than 90 for Nifty 100 or 450 for Nifty 500), it exits non-zero with **no** DB writes.
14. Deployment order matters: the new column defaults to `3`, so until the script has been run once, no stock gets news. Run it immediately after the migration (`spec/data.md`), before/at deploy.

### Quota governor
15. Every IndianAPI HTTP request (success, 429, error, timeout, each counted once, no automatic retries) increments `api_usage` for `('indianapi', <billing-cycle start date>)`. The increment is an atomic upsert committed independently of the per-stock transaction, so a later rollback or process kill cannot lose counted requests (worst case: the single in-flight request is uncounted). **Billing cycle, not calendar month (fixed 2026-12-17):** the provider's quota runs 30 days from the day the plan was (re)newed. Keying it to the calendar month let the run on the month's last trading day spend ~9,500 requests at once and exhaust the real quota. At run start the batch takes the latest cycle row; if that cycle is 30 or more days old, or its counter reached the cap, or the key was marked as refusing requests, it sends **one probe request**. Success after an over or exhausted cycle starts a new cycle dated that day (so a late or early renewal needs no configuration); success for a mere block inside a live cycle keeps the count; a refusal (429) means no IndianAPI requests that run, with a WARNING, and it probes again next run. A run whose circuit breaker opens on 429s marks the cycle as refusing.
16. **Hard stops: `BATCH_INDIANAPI_CYCLE_CAP` calls per billing cycle (default 9,500) and 600 calls per run.** *(Revised 2026-12-19, owner decision, spec'd, code change (the setting plus the chat-lane counter) follows with the Ask AI build: there are no users yet, so the batch budget stays unchanged at 9,500, but the cap becomes a setting. The Ask AI chat lane is capped at 10% of the plan, 950 calls per cycle, enforced from the start in its own counter `api_usage` `('indianapi_chat', <cycle start>)`; chat calls are never added to the batch's `('indianapi', ...)` row. **LAUNCH CHECKLIST: when the chat is opened to real users, set `BATCH_INDIANAPI_CYCLE_CAP` to 8,550 so batch plus chat stay inside the 9,500 plan.** Until the build ships, nothing changes and the chat lane's live IndianAPI fetches stay disabled.)* When either is reached (or the key is refusing requests, rule 15) no further IndianAPI request is issued that run; log one clear WARNING ("IndianAPI budget unavailable"), not an error; behave like an open circuit breaker but do NOT count it as a failure. Every stock that needed a call and was blocked this way gets `data_status = RATE_LIMITED`. The cycle-wide stop is the named constant for the batch lane (8,550); the chat lane's share is its own constant (950).
17. **Daily allowance** (computed once at run start) = `min(600, floor((BATCH_INDIANAPI_CYCLE_CAP - calls_this_cycle) / trading_days_left_in_cycle))` (cap default 9,500, so the formula is unchanged today; setting added 2026-12-19, spec'd, code change follows with the Ask AI build; `calls_this_cycle` is the batch lane's `indianapi` row only), never negative, where the cycle is the 30 days from its start date (rule 15) and trading days count from today through the cycle's last day (minimum 1). The 600 ceiling holds even if the cycle date is wrong.
18. **Spend priority** (a plan built from DB state before the stock loop; each item is atomic and admitted in order while cumulative planned cost fits the allowance):
    1. Tier-1 news checks (1 request each).
    2. Fundamentals-due stocks, in rule 3 order (tier 1/2 first, oldest first; 6 requests each, or 5 where the `/stock` response was already fetched in step 1).
    3. Tier-2 news checks, in rule 10 order (1 request each), excluding stocks already checked via step 2.
    A stock not admitted today is simply left as-is until a later day — this is deferral, not failure.
19. **Bootstrap (explicit):** ~1,970 stocks have no real fundamentals and, because of rule 1(c), every stock is due once: a full backfill needs ~14.6k requests. It is not special-cased — the allowance (~450/day mid-month at 9,500/month; ~410/day once the cap is set to 8,550 at chat launch) minus tier-1 news (~100/day) leaves ~350/day for fundamentals, so the backfill drains in tier order then oldest-first over roughly 2-3 months, with tier-2 news getting only leftover allowance in the meantime. Nifty 100 stocks finish first, i.e. stocks users actually look at recover first. Until a stock's turn, its stored scores carry forward (rule 8) and `safety_as_of` shows how stale they are.
20. **Steady-state budget check (informational):** per 30-day cycle ~ fundamentals 2,440/3 x 6 = ~4,900 + tier-1 news <= ~2,100 + tier-2 news ~400 x ~5 checks = ~2,000 = ~9,000 requests, under the 9,500 cap. (Informational only: if the cap is later lowered to 8,550 at chat launch, the lowest-priority spend, tier-2 news, is the first to be deferred by rule 18; no consequence is accepted or planned today.) The governor, not this estimate, is the guarantee.

### Rate limiter and circuit breaker
21. One shared, thread-safe limiter enforces a **minimum 1.0 s between any two IndianAPI requests** across the whole process. It replaces the 3-worker `ThreadPoolExecutor` and the `INDIANAPI_DELAY` (2-3 req/s) assumption; the six fundamentals requests run sequentially through the limiter.
22. The existing consecutive-failure circuit breaker is kept (`CIRCUIT_BREAKER_THRESHOLD` = 5): once open, no more IndianAPI requests this run. It is distinct from the monthly cap (rule 16), which is not a failure.

### data_status semantics
23. `stock_scores.data_status`: `RATE_LIMITED` only when (a) an IndianAPI request for that stock actually returned HTTP 429, or (b) the monthly cap (rule 16) blocked a request that stock needed, or (c) its needed request was skipped by a circuit breaker that was opened by 429s, or (d) Angel One rate limiting (unchanged). `FAILED` for any other error, including a circuit breaker opened by non-429 failures. **`SUCCESS` when the stock simply wasn't due or wasn't admitted by the daily allowance.** If several causes apply, worst wins: `FAILED` > `RATE_LIMITED` > `SUCCESS`. (Today every row is `RATE_LIMITED`, which is wrong and noisy.)

### Staleness surfaced (additive API change)
24. `GET /stocks/{symbol}/score` gains `safety_as_of` and `sentiment_available` (`spec/api.md`). Read-only lookups of already-stored values — no computation at request time.

### Standing platform rules
- No live computation at request time: everything above runs in the daily batch or the manual script; the API only reads.
- Scores remain -100..100 with the standard color bands; timeframes remain Short/Medium/Long.

## Success Criteria
- [ ] A stock with no `stock_fundamentals` row, or `updated_at` > 90 days old, or `safety_components IS NULL`, is classified fundamentals-due; one with `updated_at` 89 days old and non-NULL components is not (unit test on the due-classifier, incl. that Friday/7-day no longer matter)
- [ ] Due stocks are selected in order tier ascending, then missing/NULL-components first, then `updated_at` ascending, then symbol
- [ ] A failed or partial fundamentals bundle writes/updates NO `stock_fundamentals` row, leaves the stock due, and stops issuing the remaining requests for that stock after the first failure
- [ ] A successful bundle persists `price_at_fetch` and a `safety_components` JSON containing only scorable indicators among OPM, ROCE, ROE, EPS 3Y CAGR, Revenue Growth YoY, Debt to Equity, FII Activity, Market Cap
- [ ] On a non-refresh day, a stock with stored components gets Safety recombined with candle-based 52W gap (max high of last ~252 daily candles vs latest close), PE = `pe_ratio * latest_close / price_at_fetch`, and RVOL, using the existing weights and proportional re-weighting, with zero IndianAPI requests (verified by asserting `api_usage` unchanged)
- [ ] Changing the latest close of a stock changes its recomputed Safety score on the next run without any IndianAPI request
- [ ] A stock without `safety_components` keeps its previously stored `safety_score_*` unchanged (not recomputed from price-only indicators)
- [ ] Tier-1 stocks get a news check on every trading day; tier-2 stocks only when >= 4 trading days have elapsed and within the ~100/day cap; tier-3 stocks make no news request
- [ ] A `/stock` response fetched for fundamentals is reused as that day's news check (exactly one `/stock` request per stock per run; `last_news_check` set); for a tier-3 stock its `recentNews` is not ingested
- [ ] `sync_news_tiers.py` sets tiers 1/2/3 from the two CSVs by exact symbol match, demotes stocks no longer listed, leaves `last_news_check` untouched, and on download failure or an implausibly small CSV makes no DB writes and exits non-zero
- [ ] Every IndianAPI request (including 429s and errors) increments `api_usage` by exactly 1, durably, even if the surrounding stock transaction rolls back
- [ ] At `BATCH_INDIANAPI_CYCLE_CAP` calls in a cycle (default 9,500; settable, e.g. 8,550 at chat launch) or 600 in a run no further IndianAPI request is made, a WARNING (not ERROR) is logged, circuit-breaker failure count is not incremented, and blocked stocks get `RATE_LIMITED`
- [ ] Daily allowance equals `min(600, floor((BATCH_INDIANAPI_CYCLE_CAP - used) / trading days left in the billing cycle))` (cap default 9,500), including on the last trading day of a calendar month; planned spend never exceeds it and follows priority tier-1 news -> fundamentals-due -> tier-2 news
- [ ] A run starting with all stocks due plans at most `allowance` requests (no run issues the full ~14.6k backfill at once)
- [ ] Two IndianAPI requests are never issued < 1.0 s apart, including when invoked from multiple threads (unit test on the limiter with a fake clock)
- [ ] The circuit breaker still opens after 5 consecutive failures and stops further requests for the run
- [ ] A stock not due and not admitted today ends the run with `data_status = SUCCESS`; a stock whose request returned 429 ends `RATE_LIMITED`
- [ ] `GET /stocks/{symbol}/score` returns `safety_as_of` and `sentiment_available` and every pre-existing field unchanged
- [ ] Short-sentiment fallback (unit test on the batch's sentiment assembly): articles only 10 days old -> stored `sentiment_score_short` equals the stored `sentiment_score_medium` (not `"Not Available"`); articles within 3 days -> short is its own 3-day value (no fallback); no article within 15 days -> short, medium both `"Not Available"`; an article only 20 days old -> short and medium `"Not Available"` and long is a number (medium never falls back to long)
- [ ] In the fallback case `overall_score_short` is computed with the fallback Sentiment as a participating input at the short weight (equals `compute_overall_score(tech, safety, medium_value, 'short')`), not the Technical+Safety-only re-weighting
- [ ] Tier-3 stocks' Overall equals the Technical+Safety-only proportional re-weighting, as today
- [ ] Real-provider smoke (per `harness/rules/ai-agents.md`): one staging cron run against live IndianAPI completes with 0 sustained 429s and an `api_usage` delta within the computed allowance

## Non-Goals (separate, later parts — do not fold into this change)
- Parallelising the per-stock loop — now spec'd in [batch-performance.md](batch-performance.md) (Part 2, step 4)
- Splitting the cron into two jobs — now spec'd in [batch-performance.md](batch-performance.md) (Part 2, step 5)
- Tail-only technical computation (incremental indicator compute instead of full-history recompute) — now spec'd in [batch-performance.md](batch-performance.md) (Part 2, step 3)
- Universe sync (adding/removing symbols in `symbol_mapping`) — still a non-goal, also excluded from Part 2
