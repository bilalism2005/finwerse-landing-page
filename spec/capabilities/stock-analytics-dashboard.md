# Capability: Stock Analytics Dashboard

## What It Does
Lets a user search or browse any tracked NSE stock and see its four precomputed scores (Overall/Technical/Safety/Sentiment) across three holding-period timeframes, with a top-10 ranked view per score type/timeframe/market-cap category. (Changed 2027-01-02: the mobile Home top 10 is picked by the probability rank and the mobile stock page hides the Technical, Safety and Overall scores for now; see "Stock page without the old scores; Home top 10 by rank" below.)

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| score_type | enum (`overall`\|`technical`\|`safety`\|`sentiment`) | user selection | yes (top list) |
| timeframe | enum (`short`\|`medium`\|`long`) | user selection (global toggle) | yes |
| search query | string | user typing | yes (search) |
| symbol | string | user selection / stock detail navigation | yes (detail view) |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Ranked stock list (symbol, score, sector) | list | Discover screen |
| Full score breakdown for one stock | object | StockDetail screen |
| AI Summary handoff | chat pre-load | opens Ask AI Chatbot with the stock's context pre-loaded |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| `stock_scores` table | read | 400/404 per `spec/api.md` `/stocks/*` |

## Business Rules
- No live price / day-change shown on dashboard or search dropdown (V1 scope decision, deliberate)
- **Search (changed 2026-11-28, built and verified, pending deploy):** on mobile, search is now on-device, name-aware and typo-tolerant, from the first character — owned by `spec/capabilities/stock-search.md`. The "min 2 chars" rule applies only to `GET /stocks/search` (web / fallback path), which also gains name matching and an additive `company_name` field.
- Scores are read-only, never computed live — precomputed daily batch is the only writer
- **Missing is missing, never 0 (owner, 2026-12-23).** A company figure the provider does not report (PE, operating margin, ROCE, ROE and its inputs, EPS, FII holding) is left out of Safety and re-weighted away like any absent indicator. Before, `safe_float`'s 0.0 default scored an absent PE as "PE under 10" (+75) and an absent margin / ROCE as "under 5%" (a penalty); about 430 of 1,435 stocks with stored components moved by a median of 15 (Short), 7 (Medium), 3 (Long) points. A stored PE of 0 is skipped by the daily recombine. Stored zeros written before the fix (opm 799, roce 825, roe 746, pe 1,116 rows) stay until the 90-day refetch unless the one-time clean-up (zeros to NULL, OPM / ROCE / ROE dropped from `safety_components` in 372 rows) is run.
- Safety is recombined daily from stored fundamentals components plus fresh price-driven indicators (52W High Gap, PE rescaled to latest close, RVOL); the fundamentals themselves refresh only every 90 days, and `GET /stocks/{symbol}/score` exposes `safety_as_of` + `sentiment_available` so staleness/absence is visible — see `spec/capabilities/daily-batch-data-refresh.md`
- Same -100..+100 scale and Red<40/Amber41-65/Green66-100 color bands apply everywhere this data is shown

## Success Criteria
- [x] `GET /stocks/top` returns a valid ranked list for every score_type × timeframe combination
- [x] `GET /stocks/search` returns matches for partial symbol queries (min 2 chars) — must not regress when it gains name matching (`spec/capabilities/stock-search.md`)
- [x] `GET /stocks/{symbol}/score` returns all 4 scores for the requested timeframe or 404s cleanly
- [ ] `GET /stocks/{symbol}/score` additionally returns `safety_as_of` (nullable datetime) and `sentiment_available` (bool), with all prior fields unchanged
- [ ] ~~AI Summary icon on StockDetail correctly pre-loads chatbot context~~ **Checked 2026-12-27: no such entry exists on mobile Stock Detail.** Replaced by the "Ask AI about this" entry below.

## Home and Stock Detail clarity fixes (2026-12-27; audit items 4, 7 and 9; owner approved; built on staging 2026-12-27 (not on main); `apps/mobile` only, presentation only, no API change)
Screen details and exact copy: `spec/ui.md` -> "Screen: Home" (2026-12-27 block) and "Screen: Stock Detail" ("Ask AI about this").
- **Home context lines make no claim that changes over time** (the Medium line "Medium-term signals are strongest this week" was hard-coded and could be false on any day). All three lines become fixed, true descriptions of what the period's score leans on, from the weights in `services/scoring.py` (not restated here).
- **Home score bar uses the score's band colour and fills from the centre** (0 = empty; positive to the right, negative to the left), replacing the always-accent bar whose `(score + 100) / 2` width made a score of 0 look half full.
- **Home names the bands and the periods:** the first-run tip explains the three bands with the cut-offs the app uses, and Short / Medium / Long show their lengths (7-30 days, 1-4 months, 4-12 months).
- **Stock Detail gains "Ask AI about this"**, which opens Ask AI with a question about that stock filled in, not sent (`ask-ai-chatbot.md` K2, K3).

### Success Criteria (2026-12-27)
- [ ] `index.tsx` contains none of the old context lines and no sentence with "this week", "today" or "strongest".
- [ ] A score of 0 shows an empty bar; +50 fills a quarter of the track to the right of centre in the band colour of 50 (Okayish); -50 fills a quarter to the left in the Weak colour; the colour comes from `getBand`/`getBandColor` on the rounded score.
- [ ] The tip names Strong 66 or more, Okayish 40 to 65, Weak under 40, matching `getBand`; each row's status word is Strong / Okayish / Weak from the same helper.
- [ ] Short / Medium / Long on Home show "7-30 days", "1-4 months", "4-12 months".
- [ ] On Stock Detail, "Ask AI about this" opens the chat tab with "Why does <SYMBOL> have this score for <range>?" in the message box and nothing sent.

## Stock page without the old scores; Home top 10 by rank (owner 2027-01-02; spec'd, building on staging 2027-01-02; `apps/api` + `apps/mobile`)
The rules are `spec/capabilities/probability-scores.md` rule 73 (not restated here); endpoint `spec/api.md` -> `GET /stocks/top-ranked`; screens `spec/ui.md` -> "Screen: Home" and "Screen: Stock Detail" (2027-01-02 blocks). What it changes in this capability:
- **Outputs:** the Home ranked list is no longer "symbol, score, sector" ordered by the Overall score; it is the 10 best-ranked stocks of the period by the probability rank, shown by their rise level (name, ticker, price, "▲ ₹level (+X%)"), with no score. The stock page's "full score breakdown" output is reduced, on the mobile stock page only, to the scores card and the News mood row.
- **Inputs:** `score_type` is no longer chosen by Home (the new endpoint has only `timeframe`).
- **External calls:** the Home list reads `stock_probability_daily`, `stock_candles` and `symbol_mapping` (read only) instead of `stock_scores`.
- **Unchanged:** `GET /stocks/top`, `GET /stocks/search` and `GET /stocks/{symbol}/score` keep every field (legacy Home for older app versions, search's score map, Ask AI); the batch computes all four scores as before; search rows on Home still show the Overall score.
- **Temporary (tracked gap in `spec/roadmap.md`):** the Technical, Safety and Overall scores are off the stock page until the technical score redesign (`research/technical-score-redesign.md`) is specified; Portfolio Health, the Impulse Analyzer, alerts and Ask AI keep using them as today.
- **Help (rule 73h):** a "?" after the heading "Top 10 stocks by rank" opens "How this list works", a five-sentence plain-words explanation whose stock count comes from the response's `rank_total` (rounded down to 100 in the app; no number when it is missing).
- The rule above "No live price / day-change shown on dashboard" still holds: the tile's price is the stored close on the score date, not a live price.

## Known Gaps / Future Work (mobile Stock Detail redesign, 2026-08-25; stub sections removed 2026-08-26)

`apps/mobile`'s Stock Detail screen (`spec/ui.md` → "Screen: Stock Detail") was redesigned presentation-only against the existing `GET /stocks/{symbol}/score` response. Three sections were spec'd 2026-08-25 as honest "coming soon" visual stubs; the user rejected that treatment and, as of 2026-08-26, the spec removes all three sections entirely instead — no placeholder copy or disabled controls render anywhere on the screen today. The three ideas below remain real, tracked future work — each would need real data/wiring before it could be added back as an actual (not stubbed) feature:

- **Price + interactive chart** — no OHLCV/price-history endpoint exists anywhere in `spec/api.md`; would need a new data source (market data provider) and endpoint, plus a batch or on-demand ingestion decision, before this can render real data. Not scoped as part of this redesign pass.
- **Signal drivers** (Momentum / Trend strength / Volume confirmation / Financial safety, per-driver evidence) — no per-driver breakdown is currently computed or stored anywhere in `spec/data.md`'s score tables; would need new batch-computed fields, not a live computation (per Standing Platform Rule 5), before this can show real values.
- **"More on this stock" disclosure rows** (Fundamentals, Earnings & financials, News & sentiment, Peer comparison, Score history) — News & sentiment could plausibly reuse the existing Sentiment Feed data (`spec/api.md` `/sentiment-feed/search`); Score history could plausibly reuse `StockHistoricalScore` (`spec/data.md`); Fundamentals, Earnings & financials, and Peer comparison have no backing data source today. Each row needs its own scoping pass before being un-stubbed — do not assume they're all the same size of work.
- **Favorite/watch toggle** — currently session-local component state only; no `Watchlist` table or endpoint exists in `spec/data.md`/`spec/api.md`. A persisted, cross-device watchlist would be a new capability (new table + endpoints), not a small addition to this one.
