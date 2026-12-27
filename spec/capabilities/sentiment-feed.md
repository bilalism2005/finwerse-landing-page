# Capability: Sentiment Feed

## What It Does
A browsable news feed with sentiment scores — not just a chatbot input. Defaults to articles for the user's held portfolio stocks, falls back to a market-wide feed so the screen is never blank, and supports free-text search across stock symbol/company name/keyword.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| (portfolio view) Authorization header | JWT, optional | Supabase session | no — anonymous falls back to market feed |
| (search view) q | string | user typing | yes |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Article list (up to 50) | list of `{id, stock_symbol, article_date, polarity, source_url, headline}` — deliberately excludes `full_text`/`summary` (see In-App Article Reading below) | Sentiment Feed screen (list) |
| Article detail (single) | `{id, stock_symbol, article_date, polarity, source_url, headline, full_text, summary}` — `full_text`/`summary` nullable | Sentiment Feed screen (in-app reader), fetched on tap |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| `stock_news` table | read | — |
| `resolve_symbol` (fuzzy/alias resolution) | search-term → canonical symbol | search still matches on raw ILIKE against symbol/URL even if resolution misses |

## Business Rules
- No new data pipeline — reuses the same daily article database that powers the Sentiment Score calculation and the chatbot's `tool_news_sentiment`; this is purely a display/query layer over shared data. Articles come from IndianAPI's per-stock `recentNews` (EODHD was dropped entirely 2026-08-31 — zero India/NSE coverage, was silently returning wrong-company news for most stocks). **As shipped:** per-article `polarity` is scored by FinVADER (free, in-process) first, escalating to a Groq call only when FinVADER's two lexicons disagree or its score is near zero. **Superseded by "News sentiment, tagging and freshness fix (2026-12-27)" below (built on staging 2026-12-27, not on main):** that scheme saturates toward positive on long texts (91% of stored rows are positive), so stored `polarity` stops counting; the AI reader that re-scores articles is built but switched off (O-N6). Production on `main` still runs the shipped scheme until the staging-to-main PR ships.
- **News coverage is tiered (2026-11-28, IndianAPI quota):** articles are only fetched for Nifty 100 stocks (daily) and Nifty 101-500 stocks (every 4th trading day); all other stocks get no news and show sentiment `"Not Available"`. The feed therefore only contains articles for tier-1/2 stocks going forward — see `spec/capabilities/daily-batch-data-refresh.md`.
- The articles also feed the per-timeframe Sentiment Score (short 3 d / medium 15 d / long 30 d windows). When a stock has no article in the last 3 days but has one within 15, its stored short Sentiment takes the medium value, so the short score can reflect news up to 15 days old — a batch-time rule, see `spec/capabilities/daily-batch-data-refresh.md` rule 12. The feed's own article lists are unaffected.
- Default (portfolio) view: articles for the user's Held-status stocks; if the user is anonymous or has no held stocks, falls back to the market-wide feed rather than showing an empty screen
- Search view: matches on canonical resolved symbol OR partial symbol match OR partial source_url match (`OR` across all three)
- **List endpoints (`/market`, `/portfolio`, `/search`) must never include `full_text` or `summary`** — a deliberate, reasoned choice so list payloads don't grow by the full text of every article shown, only the ones a user actually opens (`GET /sentiment-feed/article/{id}`, fetch-on-tap). Since these three handlers return ORM rows without an explicit field projection today, this must be enforced explicitly in the handler (project only the lightweight fields), not left to "the model just doesn't have those columns" — adding `full_text`/`summary` as real columns on `StockNews` would otherwise leak them into every list response by default.

## Success Criteria
- [x] `GET /sentiment-feed/market` returns the latest 50 articles regardless of auth state
- [x] `GET /sentiment-feed/portfolio` falls back to market feed for anonymous users or users with no held stocks — never returns an empty list when market data exists
- [x] `GET /sentiment-feed/search` resolves aliased/fuzzy stock names via `resolve_symbol` before falling back to raw ILIKE matching
- [x] `/market`, `/portfolio`, `/search` responses never contain a `full_text` or `summary` key, even though `StockNews` now has those columns
- [x] `GET /sentiment-feed/article/{id}` returns the full single-article row including `full_text`/`summary` (nullable), `404` for an unknown id
- [x] `StockNews.full_text` is populated by the batch job only when `trafilatura.extract()` genuinely succeeded (mirrors the existing in-memory `len(extracted.strip()) > 50` condition in `batch_processor.py`) — never populated with the short IndianAPI summary as a substitute
- [x] `StockNews.summary` is populated from IndianAPI's `recentNews[].summary` whenever non-empty, independent of whether `full_text` extraction succeeded that same run
- [x] Existing rows (scored before this column existed) read back with `full_text`/`summary` both NULL, and the mobile reader renders a complete, non-blank screen for such a row (headline + whichever of {summary, nothing} is available + a labeled external-open link)

## Known Gaps / Future Work (mobile Market News redesign, 2026-08-25)

`apps/mobile`'s Market News screen (`spec/ui.md` → "Screen: Market News") was redesigned presentation-only against the three list endpoints above. Two design elements had no backing data and were removed rather than fabricated or stubbed:

- **Market-context strip** (NIFTY 50 / SENSEX / BANK NIFTY live index values) — no market-index entity or endpoint exists anywhere in `spec/data.md`/`spec/api.md`. Would need a new index-price data source (a market data provider) plus a batch or on-demand ingestion decision before this could be real. Not scoped as part of this redesign pass. **Still open** — unrelated to the In-App Article Reading addition below.
- ~~**News Detail expanded view** ("Why this matters" / "Market impact" / "Related stocks" / "Explain this news" AI action) — `StockNews` (`spec/data.md`) stores only `stock_symbol, article_date, polarity, source_url, headline`; none of those four sub-sections has a backing data source... Removed entirely; tapping an article keeps the existing direct-open-URL behavior (`Linking.openURL`) instead.~~ **Superseded 2026-08-31 by In-App Article Reading below** — the specific blocker (`StockNews` had no article-body data) is now resolved for the article's own text, but the four AI-enrichment sub-sections ("Why this matters" / "Market impact" / "Related stocks" / "Explain this news") described in the original brief still have **no** backing data and are **not** part of this addition — this is a plain reader for the article's own real text plus its already-existing sentiment score, not a reintroduction of that AI-driven detail view. A Groq-escalated article's one-sentence `reasoning` field is still logged but not persisted — could become real backing data for "Why this matters" if that's revisited as its own, separate future increment.

## In-App Article Reading (mobile, added 2026-08-31)

**What it adds:** tapping an article in the mobile Sentiment Feed (`news.tsx`) opens a native in-app reader screen instead of leaving the app via `Linking.openURL`. Resolves the "News Detail expanded view" blocker above for the article's own text specifically (not the four AI-enrichment sub-sections, which remain unaddressed and out of scope for this addition).

**What changed to make this possible (already shipped, not redesigned here):**
- `StockNews.headline` (added earlier, 2026-08-31) — the list no longer has to guess a headline from the URL slug.
- `StockNews.full_text` / `StockNews.summary` (added by this pass, `spec/data.md`) — the batch job (`apps/api/services/batch_processor.py`) already ran `trafilatura.extract()` on every article's page to get better-informed sentiment scoring (`text_for_scoring`), but discarded the extracted text immediately after scoring. This pass persists it instead of discarding it — no new external call, no new computation, purely "stop throwing away a value already computed this run."

**Data-model decision (full_text vs. summary — the one open design question left to spec-writer's judgment):** two separate nullable columns, not one column with a discriminator flag. `full_text` is defined narrowly as *only* genuine `trafilatura`-extracted body text — its own nullability already tells the reader "we have the real article" (non-null) vs. "we don't" (null), so no separate boolean flag is needed to distinguish the two cases. `summary` is a second, independently-populated column for IndianAPI's short blurb (`recentNews[].summary`), needed because that text was never persisted anywhere before this pass (only ever held in memory as part of the scoring fallback) and the mobile reader needs *something* better than a bare headline to show when `full_text` is null. The two columns are populated independently each batch run — an article can have `summary` only, `full_text` only (summary was empty in the source payload), both, or neither.

**Endpoint:** `GET /sentiment-feed/article/{id}` (`spec/api.md`) — fetch-on-tap, not bundled into the list responses (see Business Rules above for why, and the concrete implementation risk of the columns leaking into the list endpoints if not explicitly excluded).

**Sentiment score display (superseded 2026-12-27, built on staging, not on main: the reader shows the same word label as the list, and no number; see rule N12 below):** the reader shows a numeric score, not just the list's existing Bullish/Bearish/Neutral badge. Computed client-side as `round(polarity * 100)` (a display-only unit conversion of an already-batch-computed value, not new computation — same category as the app's existing `(score + 100) / 2` bar-width transforms), banded via the **existing** `getBand()`/`getBandColor()` (`apps/mobile/src/theme/score-band.ts`) — standing color bands (Red <40, Amber 41-65, Green 66-100), no bespoke scheme for this screen. The list's own Bullish/Bearish/Neutral badge (a separate, pre-existing, unrelated scheme using raw -1..1 thresholds) is unchanged.

**Missing-data handling (never a broken/blank screen):**
| `full_text` | `summary` | Reader shows |
|---|---|---|
| present | — | Full article body, scrollable; a small, non-prominent "Source: {domain}" attribution line (not a prompt) |
| null | present | Headline + the summary text + a prominent, clearly-labeled "Read full article on {domain}" external-open button (`Linking.openURL(source_url)` — the correct fallback, not a regression) |
| null | null | Headline + a short "Full article text isn't available for this story." note + the same prominent "Read full article on {domain}" button |

## Success Criteria (In-App Article Reading)
- [ ] Tapping any article row in `news.tsx` navigates to the in-app reader (`router.push`), never calls `Linking.openURL` directly from the list anymore
- [ ] The reader renders a complete, non-blank screen for all three rows of the missing-data table above, verified against real rows in each state
- [ ] The reader's numeric sentiment score equals `round(polarity * 100)` and its color band matches `getBand()`'s standard thresholds
- [ ] The external-open button, when shown, opens `source_url` in the system browser (unchanged `Linking.openURL` behavior) and is labeled with the actual domain, not a generic "Read more"
- [ ] `news.tsx` no longer contains `extractHeadline` — the list renders `item.headline` directly

## News sentiment, tagging and freshness fix (2026-12-27; audit items 1-3, owner approved; built on staging 2026-12-27 (not on main))

**Build status (2026-12-27):** N1-N19 are built on staging, with three exceptions: (1) the AI scorer switch `SENTIMENT_AI_ENABLED` is **off**, because the validation did not pass (Part D results, O-N6); (2) the re-score of stored rows has **not** been applied (no `--apply` run); (3) the one-row-per-stock key is **phase 2, pending** (`spec/data.md` -> "News sentiment fix (2026-12-27)"). So today every row has no label and none counts: Sentiment is "Not Available" everywhere (N2). The phase-1 DDL is applied to the shared database.

**Why (checked against live data 2026-12-27):** `stock_news` holds 3,466 rows, the newest dated 2026-12-01. 91% have `polarity` above 0.05 (3,156 positive, 295 negative, 15 neutral). A bank-strike story scored 0.97 and "Did Tech Mahindra shares crash 50% today?" scored 0.98. Cause: `score_sentiment()` runs FinVADER's compound score on the whole article text, and that score runs toward +1 on long texts; Groq is asked only in a few cases. These numbers feed the Sentiment component and so the Overall score. Tagging is also wrong: a "Top stocks to watch today: HDFC Bank, Tata Group..." story is stored under BANKBARODA, and a strike story about several banks is stored under BANKBARODA only (`source_url` is unique in the whole table, so the first stock to ingest a story keeps it). The news is old because the IndianAPI quota ran out (the calendar-month bug fixed 2026-12-17; `daily-batch-data-refresh.md` rule 15 starts a new cycle when the provider renews, expected about 2026-12-28), yet the News screen says "Real-time".

**Columns used below** (DDL in `spec/data.md` -> "News sentiment fix (2026-12-27)"): `stock_news.relevance`, `sentiment_score`, `sentiment_label`, `sentiment_version`, `sentiment_scored_at` (phase 1, applied). The unique key moves from `source_url` to (`source_url`, `stock_symbol`) **only in phase 2** (DDL not applied) **and with `NEWS_ROW_PER_STOCK` on** (default off). Until then a story keeps one row, under the first stock that ingests it, so a story about several stocks is tagged to one of them only.

### Part A: stop the old numbers counting (ships first)
- **N1. Only trusted rows count.** The batch's sentiment step (`daily-batch-data-refresh.md` rule 12) reads only rows where `relevance = 'subject'` and `sentiment_version` equals the current version constant (`SENTIMENT_VERSION`, first value `ai-1`). It feeds `sentiment_score / 100` into the unchanged `compute_timeframe_sentiment` (the function expects -1..1 and multiplies by 100). The old `polarity` column is never read for scoring again.
- **N2. What happens until rows are re-scored.** No row has a version yet, so every timeframe of every stock gets Sentiment `"Not Available"` (the existing path). Overall then uses the existing missing-sentiment branch of `compute_overall_score`: the Technical and Safety weights are scaled to sum to 1 (`services/scoring.py` `OVERALL_WEIGHTS`, not restated here). The short-to-medium fallback (rule 12) does not apply because medium is also missing. Visible effects, all accepted by this decision: Overall changes for every stock that had news; `sentiment_available` is `false`; Stock Detail's news row shows "No recent news"; `GET /stocks/top?score_type=sentiment` returns an empty list; sentiment-type alerts cannot fire; Portfolio Health's sentiment is `null`; Ask AI says sentiment is not available; `stock_score_daily` stores `"Not Available"` for these days (a step in that history, accepted). It takes effect at the first batch run (Job B) after deploy; nothing is recomputed at request time.
- **N3. Every reader moves to the new fields.** Every place that reads `stock_news.polarity` for meaning (the feed endpoints, Article Detail, the Ask AI news tool and its `news_list` tone chip, the old chatbot's news tool) reads `sentiment_label` instead. A row with no `sentiment_label` (not yet re-scored, or scoring failed) has no label: the feed shows none; the Ask AI news tool gives its tone as "Unscored" and the `news_list` tone chip shows "unknown"; the old chatbot's news tool says "Not rated". `polarity` stays in the table for history; new rows store `sentiment_score / 100` there so the column stays filled, but nothing reads it.

### Part B: the new scorer
- **N4. Who scores.** An AI model reads each article for one company: Groq `openai/gpt-oss-120b`, falling back to `openai/gpt-oss-20b` on an error, timeout, 429 or invalid answer (no Anthropic key is assumed). FinVADER is no longer used to decide a score (it may be kept only as a logged comparison; it never writes a column).
- **N5. What it reads.** The company name and symbol, the headline, and the first 1,200 characters of the article body (the extracted full text when there is one, else IndianAPI's summary, else the headline alone). Nothing else.
- **N6. What it returns** (JSON only, checked in code): `relevance` = `subject` (the company is a main subject of the story; a story about a few named companies can have each as a subject), `mentioned` (named, but the story is about something else or about many companies), or `not_relevant`; `score` = a whole number from -100 to 100 for how good or bad the news is for that company as the story tells it (not a forecast of the price); `label` = `positive`, `neutral` or `negative`. The answer is rejected as invalid when it is not that JSON, the score is out of range, or the label disagrees with the score (`positive` with a score below 0, `negative` with a score above 0, `neutral` with a score beyond ±30). An invalid answer from the first model goes to the fallback model once.
- **N7. Lists are never the subject.** Whatever the model says, a story whose headline matches the list patterns (case-insensitive: "stocks to watch", "shares to watch", "stocks in focus", "stocks in news", "buzzing stocks", "top gainers", "top losers", "stocks to buy", "stocks to sell", "top picks", "stocks that will be in focus") is stored as `mentioned` at most. The model prompt says the same, so both agree.
- **N8. Storage.** A `subject` or `mentioned` answer is stored with all five new columns set (`sentiment_version` = the current constant, `sentiment_scored_at` = now). A `not_relevant` answer: a new article is not stored (as today); an already-stored row being re-scored keeps its row with `relevance = 'not_relevant'` (nothing is deleted, so the change can be undone) and is hidden from every feed and never counted. When both models fail (or are rate limited), a new article is still stored (headline, text, date) with `polarity` set to `0.0` and the five columns NULL, so it shows in the feed with no label and does not count; it is retried as in N10.
- **N9. Switch.** The new scorer runs on new articles only when `SENTIMENT_AI_ENABLED` is on (default off). It is switched on only after the validation in Part D passes. While it is off, new articles are stored the old way with the five columns NULL (shown, no label, not counted). Part A does not depend on the switch.
- **N10. Retries in the daily job.** When the switch is on, Job B's news stage also scores up to `SENTIMENT_RETRY_PER_RUN` (default 50) stored rows of the last 30 days whose `sentiment_version` is NULL, oldest first, through the same rate limiter as N11. These calls are Groq calls, not IndianAPI calls, so they do not touch the IndianAPI budget.
- **N11. Groq limits.** At most one sentiment call per 1.5 s (`SENTIMENT_MIN_INTERVAL_S`), and a run stops making sentiment calls after both models answer 429 in the same minute (the rows stay unscored and are retried next run). A full turn costs about 800 tokens; the free Groq tier may not cover the re-score in one day (owner action on model capacity, `ask-ai-chatbot.md` C31).

### Part C: one-off re-score of stored articles
`apps/api/scripts/rescore_news_sentiment.py`, run by hand, never from the cron:
- **Dry run by default:** reads rows, calls the models, writes the answers to a local CSV (`--out`, default `rescore_dry_run.csv`) and makes no database write. `--apply` writes the five columns.
- **Batched and rate limited:** `--batch-size` (default 50 rows, one commit per batch with `--apply`), `--limit`, `--since YYYY-MM-DD`, `--ids-file` (only these ids; used for the validation sample), and the N11 limiter.
- **Idempotent and resumable:** with `--apply`, rows already at the current `SENTIMENT_VERSION` are skipped (unless `--force`), so a re-run continues where it stopped; a dry run skips ids already in its output file. On a 429 from both models it stops with exit code 2 and the message "Rate limited, run again later"; any other failure on one row is logged by id and the run continues.
- **Output:** a final line with counts (scored, subject, mentioned, not relevant, invalid, failed) and the label split. Logs carry row ids and symbols only, never article text.

### Part D: validation before switching on
- **N12. The sample.** 100 stored rows chosen with a fixed random seed: 60 at random, 20 where the old score was above 0.9 and the headline has a clearly bad word (strike, crash, fall, loss, fraud, probe, penalty, downgrade, plunge, slump, default, raid), 10 list-style headlines (N7), 10 with a negative old score. A person (the owner or someone the owner names) labels each one before seeing any model answer: `label` (positive / neutral / negative), `relevance` (subject / mentioned / not relevant) and `clearly_negative` (yes / no). Stored in `research/news-sentiment-validation.md` with the labels in `research/news-sentiment-validation/sample.csv` (row id, symbol, headline, the three human fields).
- **N13. The gate** (real Groq calls, the script with `--ids-file`, dry run): ship only if (a) the model's label equals the person's label on at least 75 of 100, and (b) no story the person marked `clearly_negative` gets the label `positive`. The research file reports the 3x3 label confusion matrix, the relevance confusion matrix (reported, not gated; open item O-N3), the model used per row and the date. **If the prompt is changed after seeing the results**, the version constant is bumped, the attempt is recorded, and a fresh sample of 50, labelled the same way, must also reach at least 75% agreement and meet (b), so the prompt is not tuned to the 100.
- **N13a. Gate under option A (owner 2026-12-27, O-N6).** Labels are shown and counted only on rows the model marks `subject` (N1, N15), so the gate is judged on those rows: (a) label agreement on the rows **the model** marks `subject` is at least 75%, and (b) as before. Agreement on the rows **the person** marks `subject` is reported too (it is the number the owner chose A on), but the model's own `subject` rows are what users see. The all-100 figure is reported, not gated.
- **N14. Order of work:** Part A and the DDL ship first; then Part B and C are built; then the validation runs; only after it passes: `SENTIMENT_AI_ENABLED` on, then the re-score with `--apply`. Sentiment comes back on the first batch run after that.

**Validation result (2026-12-27, version `ai-1`; dry run with `--ids-file` on the 100-row sample in `research/news-sentiment-validation.md`; the person's labels were set before any model answer was seen):**
| Check | Result | Gate |
|---|---|---|
| (a) Label agreement, all 100 rows | 67 of 100 = 67% | **FAIL** (needs at least 75%) |
| (b) Clearly negative stories labelled positive | 0 | **PASS** |
| Label agreement on the 43 rows the person marked `subject` | 36 of 43 = 84% | report only |
| Label agreement on the 47 rows the model marked `subject` (option A gate, N13a) | 35 of 47 = 74% | **just below 75%** |
| Rows the model marked `subject` that the person marked `mentioned` | 5 of 47 | report only |
| Opposite-direction misses (positive vs negative) on model-`subject` rows | 0 | report only |

All 7 misses on `subject` rows are neutral against a mild positive or negative. Most misses overall are list or `mentioned` rows, where the model labelled the mood of the whole article rather than the news for that one stock. Because (a) failed, `SENTIMENT_AI_ENABLED` stays off and no `--apply` re-score is run (open item O-N6). Under option A (N13a) the gated figure is 74%, one row short of 75%; all 12 misses are a person's "neutral" against the model's mild positive or negative, none the opposite direction. So the switch stays off until the owner accepts 74% or asks for option B's prompt change (O-N6).

### Part E: what the user sees (mobile News screen and Article Detail; screen details in `spec/ui.md` -> "Screen: Market News")
- **N15. Label words: Positive / Neutral / Negative**, not Bullish / Neutral / Bearish. Reason: they are plain words a beginner knows, and "Bullish" reads like a price call, which is close to buy/sell framing (platform rule 1). Colours: Positive, Warning (neutral) and Negative tokens. Shown only on rows with a `sentiment_label`; other rows show no label at all (no "Neutral" stand-in). **Option A (owner 2026-12-27):** the API sends `sentiment_label` only for `relevance = 'subject'` rows at the current `SENTIMENT_VERSION` (`services/news_sentiment.shown_label`), on every list item, Article Detail and both chat news tools; `mentioned` rows and older-version rows are sent with `sentiment_label: null`, so "Also mentioned" rows never carry a label. The stored column is unchanged.
- **N16. Who sets it.** One line under the mode switcher on the News screen and under the label on Article Detail: "Sentiment is set by an AI reading the headline and start of the article. It can be wrong."
- **N17. Article Detail shows the label, not a number.** The numeric `round(polarity * 100)` score and its Strong/Steady/Weak band are removed: the standard score bands do not fit news tone (neutral news would show as red "Weak"), and the AI's number is not more exact than its label.
- **N18. Tagging in the feed.** The market feed shows each story once (deduplicated by `source_url`), only from `subject` rows and rows not yet re-scored, with the stock it is a subject for (and any other subject stocks as extra badges, at most 3). A feed for one stock (search that resolves to a symbol, and each held stock in the portfolio feed) shows that stock's `subject` rows first, then a section headed "Also mentioned" with its `mentioned` rows. `not_relevant` rows appear nowhere. Article Detail lists "Also mentioned: <symbols>" when the story has `mentioned` rows.
- **N19. Freshness.** The subtitle "Real-time financial sentiment & corporate coverage" is removed. The subtitle becomes "Newest story: <date>" from `GET /sentiment-feed/freshness` (`spec/api.md`), or "No stories yet" when there is none. When the newest story is more than 2 days old (calendar days, phone's date), a plain note shows under the subtitle: "No new stories since <date>. News updates may be paused." The search placeholder becomes "Search company or symbol".

### Limits and non-goals
- A story is only scored for the stocks whose IndianAPI news returned it; the scorer does not find other companies in the text and add them (that needs name-to-symbol matching of free text; open item O-N4). So a strike story about five banks is a subject for each of those banks only if IndianAPI returned it for each.
- No change to the 3 / 15 / 30-day windows, the decay, the tiers or the IndianAPI budget.

### Success Criteria (2026-12-27 fix)
- [ ] With no row at the current `SENTIMENT_VERSION`, a batch run stores `"Not Available"` for all three sentiment timeframes of every stock, and `overall_score_<tf>` equals `compute_overall_score(tech, safety, "Not Available", tf)` (unit test on the batch's sentiment assembly with legacy rows present).
- [ ] A row with `relevance = 'mentioned'`, or `'not_relevant'`, or an older `sentiment_version`, or NULL version, never changes a stock's Sentiment (unit test); a `subject` row at the current version with score -60 gives a negative Sentiment.
- [ ] The scorer sends only company name, symbol, headline and at most 1,200 body characters (test inspects the request); an answer with the label disagreeing with the score, or a score outside -100..100, is rejected and sent to the fallback model once.
- [ ] A headline "Top stocks to watch today: HDFC Bank, Tata Group" is stored as `mentioned` even when the model answers `subject` (unit test).
- [ ] **Phase 2 only (phase-2 DDL applied and `NEWS_ROW_PER_STOCK` on):** the same story ingested for two stocks makes two rows (unique on `source_url` + `stock_symbol`); the market feed shows it once. **Phase 1 (now, flag off):** the second stock's copy is skipped as a duplicate by `source_url`, and the insert uses `ON CONFLICT DO NOTHING` with no conflict target.
- [ ] `rescore_news_sentiment.py` without `--apply` makes no database write (recording session); with `--apply` a second run scores 0 rows; after a stop with exit code 2 a re-run continues from the remaining rows.
- [ ] The validation file reports the confusion matrices and the switch stays off unless agreement is at least 75% and no clearly negative story is labelled positive (checked by reading the file before the switch is flipped).
- [ ] News list and Article Detail show Positive / Neutral / Negative only for rows with a `sentiment_label`, nothing for other rows, the "It can be wrong" line, and no numeric sentiment score on Article Detail.
- [ ] The News subtitle shows "Newest story: <date>" from the freshness endpoint; with the newest story 3 days old the paused note shows; the words "Real-time" appear nowhere on the screen; the search placeholder is "Search company or symbol".
- [ ] A one-stock feed shows "Also mentioned" rows under the main rows, and `not_relevant` rows nowhere.

### Open items (sentiment fix)
- **O-N1** Who labels the 100 (and, if needed, the 50) validation articles: the owner, or a person the owner names.
- **O-N2** The subtitle says "Newest story: <date>" rather than the audit's "Updated <date>", because the date is the newest article's publish date, not the time of the last news check; confirm.
- **O-N3** Whether relevance agreement should also be a ship gate (proposal: report only in this pass).
- **O-N4** Finding other companies named in a story's text (so a multi-company story is tagged to all of them) is not in this pass.
- **O-N5** "No recent news" on Stock Detail is shown while Sentiment is held back (N2), although news exists; a separate wording ("News mood is being re-checked") would need a new field; proposal: accept for the few days until the re-score. (With O-N6 open, "a few days" may be longer.)
- **O-N6 (owner) — the AI scorer failed the validation gate. Owner chose A on 2026-12-27; labels-on-subject-only is built (N15). Still open: the A gate (N13a) came out at 74% on the model's own `subject` rows, one short of 75%; the owner decides whether to accept that and switch on, or to do B. The original choices were:**
  - **A)** Show and count labels only on `subject` rows, and judge the gate on `subject` rows only (84% there). `mentioned` rows would show no label. This changes N13's gate and N15's display rule, so the spec is updated first.
  - **B)** Change the prompt (rate the news for this one stock, not the article's mood), bump the version (`ai-2`), and run a fresh 50-row sample, labelled the same way, which must also reach 75% and meet (b) (N13's rule for a changed prompt).
  - **C)** Keep the switch off. Sentiment stays "Not Available" everywhere and Overall keeps its missing-sentiment weights.
  Until the owner chooses, C is in effect. Note: the 100 labels were set by Claude with the owner's go-ahead (O-N1); the owner may relabel rows, which would change the numbers.
