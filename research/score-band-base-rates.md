# Score-band base rates: does a Finwerse score band precede better outcomes?

Study date 2026-12-20. Read-only study on Finwerse's own stored market data (Supabase, SELECT only). Plain report, no spec change. This is the **baseline** that later probability models (profit, beat Nifty 50) must beat; see section 12.

## 1. Verdict (read this first)

1. **No usable edge.** Over 1997-2026, de-overlapped, liquid, training-eligible, non-ETF stocks, the share that ended higher is about the same in every band: at 30 days Red 51.1%, Amber 51.6%, Green 53.0%, against 51.2% for all cases. Green minus Red is +1.9 pp with a 95% interval of -1.0 to +4.7 pp, so it includes zero. The same holds at all seven matching horizon/timeframe combinations tested.
2. **The ordering Green > Amber > Red does not hold.** At 120 and 250 days Amber (58.3%, 60.3%) beats Green (54.7%, 59.4%). By year, Green > Amber > Red held in only 3 of 24 years at 15 days and 8 of 21 at 30 days (a coin would give 1 in 6). In 2025-2026 every band lost money more often than not (about 43-50% ended higher).
3. **As a continuous ranker the score carries no information:** mean rank IC is between -0.005 and +0.014 at every horizon, all intervals include zero; a stock's band does not improve Brier score or AUC out of sample (AUC 0.50-0.52). Only a small, unstable relative effect shows for the thin Green group at 30 days: it beat the median stock about 52% of the time vs 50%, and beat the Nifty proxy with Green-minus-Red of +0.9 to +5.6 pp. It reverses in 2025-2026, and with about 150 contrasts looked at it would not survive a correction.
4. **Most of the "up" frequency is the market, not the score.** 50% (15 d) to 55% (250 d) of ALL cases ended higher; a Green 57% would be little, and Green is only 1% of cases (Red is 89%, because the Red band covers -100 to 40).
5. **Honest app wording:** descriptive history only (N, period, all-case rate beside the band rate, "does not show the score predicts direction"); never "likely", never a probability, never per-stock band statistics except where N >= 100. Section 11.

## 2. Data and method

| Item | What was used |
|---|---|
| Scores | `stock_historical_scores`: 6,856,046 rows, 2,440 symbols, one row per daily candle, 9 May 1985 to 17 Dec 2026. It holds only the **technical** score for Short, Medium and Long (-100 to +100). **No overall, safety or sentiment history is stored.** The app's ranked list sorts the *overall* score (60% technical), so this study covers the technical component only; the overall score cannot be backtested until its history is stored. |
| Point-in-time? | **Yes, verified.** The code (`services/scoring.py`) uses only trailing indicators; weekly and monthly bars are merged backward. Empirical test: for 25 random stocks without an applied corporate action, I recomputed the scores from candles cut at 50% and 75% of history with the app's own function and compared the last 60 dates with the stored values: largest difference 5e-14 in all 50 cuts (`pit_check.py`). Not verified for stocks that have an applied split/bonus (43 actions; their history was restated once, rule 31); excluding those stocks changes nothing (section 8). |
| Prices | `stock_candles` daily closes (6,856,046 rows). Adjusted with the same logic as `price_adjustment.adjust_candle_rows` (factors of corporate actions with status `applied`, 43 actions). 637 split/bonus rows have status `no_seam` and 22 are quarantined: no adjustment is applied for them. Safety net: a window is dropped if the adjusted close moves below -45% or above +100% in one day inside the forward window (primary also drops a jump in the prior 250 days, since scores built across an unadjusted split are garbage). |
| Universe | `symbol_mapping`: `training_eligible` true and `instrument_type` not `etf` (2,242 equity symbols; 198 ETFs out), **point-in-time** liquidity: median of close x volume over the previous 60 sessions at least Rs 50 lakh (the app's current floor, applied as of the signal date, not today), and at least 252 trading days of history. |
| Benchmark | Nifty 50 index history is not stored. **Proxy: NIFTYBEES** (candles from Jan 2002; no jumps; excludes dividends, so it understates the index slightly). Before 2002 no proxy exists, so the "beat proxy" columns start in 2002. Second benchmark: the same-date median return of the universe ("beat median"). |
| Horizons | Calendar-day windows: 15 d (Short), 30 d (Short/Medium edge), 60 d (Medium), 120 d (Medium/Long edge), 250 d (Long). Entry = close on the signal date t; exit = first trading day on or after t+h (dropped if more than 7 days later). Return = adjusted close(exit) / adjusted close(t) - 1. Matching timeframe: Short for 15 and 30, Medium for 30, 60 and 120, Long for 120 and 250 (15 combos computed, 7 shown). No trading costs, no dividends. |
| Bands | As the app: Red < 40, Amber 40 to 65 inclusive, Green > 65. Also six fixed bins and per-date deciles. |
| De-overlap | Naive = every stock-day. De-overlapped ("grid") = for each stock, the first eligible day in each h-day calendar block, chosen without looking at the score. All headline numbers use the grid. |
| Uncertainty | Cluster bootstrap (2,000 draws) over 30-day calendar clusters, so cases in the same market period move together. Effective N = p(1-p) / bootstrap variance. |
| Run | `build_obs.py` makes the forward-return tables, `analyze.py` the statistics; 6.4 million stock-days per horizon, 3.2-3.4 million after filters. |

## 3. Baseline: how often does ANY stock in the universe end higher?

One case = one stock on one day; de-overlapped = at most one case per stock per h calendar days (the table below uses these). Nifty proxy = NIFTYBEES over the same dates.

| Horizon | Cases (de-overlapped) | Share ended higher | Mean return % | Median return % | Share beating Nifty proxy | Nifty proxy itself ended higher | Up-market (trailing 60d >= 0) / down-market |
|---|---|---|---|---|---|---|---|
| 15 d | 342,673 | **50.0%** | 0.8 | 0.0 | 46.6% | 57.3% | 49.4% / 51.3% |
| 30 d | 174,116 | **51.2%** | 1.5 | 0.3 | 46.6% | 60.7% | 49.6% / 54.5% |
| 60 d | 89,548 | **52.5%** | 3.2 | 0.9 | 46.5% | 63.9% | 51.5% / 54.7% |
| 120 d | 46,709 | **53.1%** | 6.7 | 1.7 | 46.2% | 70.0% | 52.1% / 56.2% |
| 250 d | 23,330 | **54.9%** | 15.4 | 4.3 | 46.7% | 74.4% | 53.9% / 60.1% |

## 4. Results by band and horizon (de-overlapped cases; 95% CI from a bootstrap over 30-day calendar clusters)

Bands exactly as the app: Red below 40, Amber 40 to 65, Green above 65. Share ended higher is shown with the baseline for the same horizon in the heading. `Beat proxy` = share of cases that beat NIFTYBEES over the same window; `Beat median` = share that beat the same-date median stock of the universe. Green-minus-Red CI is from the same bootstrap (it removes the market-wide year effect, so it is much tighter than the CI of a single share).

### 15 days, Short score (baseline ended higher: 50.0%)

| Band | N naive | N de-overl. | Stocks | Ended higher % [95% CI] | Mean % | Median % | 10th / 90th pct % | Beat proxy % [CI] | Beat median % | Mean excess vs proxy % | Eff. N |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Red | 3,045,163 | 302,458 | 1,807 | 50.1 [47.8 to 52.3] | 0.8 | 0.0 | -9 / 11 | 46.7 [45.1 to 48.3] | 50.0 | 0.3 | 1983 |
| Amber | 338,877 | 35,556 | 1,667 | 49.9 [47.5 to 52.3] | 1.0 | 0.0 | -9 / 12 | 46.4 [44.3 to 48.5] | 49.4 | 0.4 | 1668 |
| Green | 41,569 | 4,659 | 1,233 | 50.5 [47.8 to 53.3] | 1.4 | 0.1 | -9 / 13 | 47.3 [44.8 to 49.9] | 50.1 | 0.8 | 1318 |
| ALL | 3,425,609 | 342,673 | 1,808 | 50.0 [47.9 to 52.2] | 0.8 | 0.0 | -9 / 11 | 46.6 [45.1 to 48.2] | 49.9 | 0.3 | 2133 |

Green minus Red, ended higher: **-1.8 to 2.7 pp** (central 50.5 - 50.1 = +0.5 pp; bootstrap share of draws with Green <= Red: 0.34). Green minus Red, beat proxy: -1.6 to 3.0 pp. Green minus all cases: -1.6 to 2.6 pp.

### 30 days, Short score (baseline ended higher: 51.2%)

| Band | N naive | N de-overl. | Stocks | Ended higher % [95% CI] | Mean % | Median % | 10th / 90th pct % | Beat proxy % [CI] | Beat median % | Mean excess vs proxy % | Eff. N |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Red | 3,032,259 | 151,435 | 1,805 | 51.1 [47.9 to 54.2] | 1.4 | 0.3 | -13 / 17 | 46.4 [44.1 to 48.6] | 49.9 | 0.4 | 943 |
| Amber | 337,138 | 19,994 | 1,616 | 51.6 [48.2 to 54.8] | 2.0 | 0.4 | -12 / 17 | 47.6 [45.1 to 50.0] | 49.8 | 1.0 | 873 |
| Green | 41,307 | 2,687 | 1,039 | 53.0 [49.3 to 56.6] | 3.0 | 0.7 | -12 / 19 | 49.7 [46.8 to 52.5] | 52.2 | 1.7 | 730 |
| ALL | 3,410,704 | 174,116 | 1,807 | 51.2 [48.1 to 54.2] | 1.5 | 0.3 | -13 / 17 | 46.6 [44.4 to 48.7] | 49.9 | 0.5 | 1005 |

Green minus Red, ended higher: **-1.0 to 4.7 pp** (central 53.0 - 51.1 = +1.9 pp; bootstrap share of draws with Green <= Red: 0.10). Green minus Red, beat proxy: 0.9 to 5.6 pp. Green minus all cases: -0.9 to 4.4 pp.

### 30 days, Medium score (baseline ended higher: 51.2%)

| Band | N naive | N de-overl. | Stocks | Ended higher % [95% CI] | Mean % | Median % | 10th / 90th pct % | Beat proxy % [CI] | Beat median % | Mean excess vs proxy % | Eff. N |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Red | 3,085,145 | 156,582 | 1,805 | 51.0 [47.6 to 54.1] | 1.4 | 0.2 | -13 / 17 | 46.4 [44.1 to 48.7] | 49.8 | 0.4 | 941 |
| Amber | 298,893 | 15,983 | 1,493 | 53.0 [49.8 to 56.2] | 2.4 | 0.7 | -12 / 18 | 48.0 [45.5 to 50.6] | 50.4 | 1.3 | 952 |
| Green | 26,666 | 1,551 | 728 | 53.2 [49.4 to 56.8] | 2.8 | 1.0 | -12 / 19 | 50.8 [47.2 to 54.1] | 52.2 | 1.9 | 716 |
| ALL | 3,410,704 | 174,116 | 1,807 | 51.2 [48.0 to 54.2] | 1.5 | 0.3 | -13 / 17 | 46.6 [44.4 to 48.8] | 49.9 | 0.5 | 999 |

Green minus Red, ended higher: **-1.3 to 5.5 pp** (central 53.2 - 51.0 = +2.2 pp; bootstrap share of draws with Green <= Red: 0.10). Green minus Red, beat proxy: 1.1 to 7.5 pp. Green minus all cases: -1.4 to 5.1 pp.

### 60 days, Medium score (baseline ended higher: 52.5%)

| Band | N naive | N de-overl. | Stocks | Ended higher % [95% CI] | Mean % | Median % | 10th / 90th pct % | Beat proxy % [CI] | Beat median % | Mean excess vs proxy % | Eff. N |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Red | 3,055,654 | 80,294 | 1,802 | 52.2 [48.4 to 56.1] | 3.1 | 0.8 | -17 / 26 | 46.2 [43.3 to 48.8] | 49.7 | 0.9 | 653 |
| Amber | 297,297 | 8,422 | 1,391 | 55.3 [51.0 to 59.5] | 4.8 | 2.0 | -17 / 29 | 49.0 [46.1 to 51.9] | 50.9 | 2.3 | 532 |
| Green | 26,474 | 832 | 536 | 55.8 [50.2 to 61.2] | 5.0 | 2.1 | -17 / 30 | 49.4 [45.3 to 53.0] | 51.6 | 3.0 | 321 |
| ALL | 3,379,425 | 89,548 | 1,805 | 52.5 [48.8 to 56.3] | 3.2 | 0.9 | -17 / 26 | 46.5 [43.7 to 49.0] | 49.9 | 1.0 | 679 |

Green minus Red, ended higher: **-1.7 to 8.6 pp** (central 55.8 - 52.2 = +3.6 pp; bootstrap share of draws with Green <= Red: 0.10). Green minus Red, beat proxy: -1.0 to 7.2 pp. Green minus all cases: -1.7 to 8.0 pp.

### 120 days, Medium score (baseline ended higher: 53.1%)

| Band | N naive | N de-overl. | Stocks | Ended higher % [95% CI] | Mean % | Median % | 10th / 90th pct % | Beat proxy % [CI] | Beat median % | Mean excess vs proxy % | Eff. N |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Red | 3,001,651 | 41,314 | 1,767 | 52.5 [47.3 to 57.7] | 6.3 | 1.4 | -23 / 41 | 45.7 [42.1 to 49.1] | 49.7 | 2.1 | 341 |
| Amber | 292,465 | 4,900 | 1,277 | 58.3 [52.0 to 64.7] | 9.5 | 5.0 | -24 / 46 | 50.6 [46.7 to 54.3] | 51.7 | 4.8 | 230 |
| Green | 26,023 | 495 | 382 | 53.5 [45.2 to 62.5] | 6.6 | 2.4 | -27 / 40 | 48.2 [42.7 to 53.8] | 50.5 | 4.1 | 137 |
| ALL | 3,320,139 | 46,709 | 1,772 | 53.1 [47.9 to 58.4] | 6.7 | 1.7 | -23 / 41 | 46.2 [42.6 to 49.7] | 49.9 | 2.4 | 338 |

Green minus Red, ended higher: **-5.7 to 8.0 pp** (central 53.5 - 52.5 = +1.1 pp; bootstrap share of draws with Green <= Red: 0.37). Green minus Red, beat proxy: -2.2 to 7.3 pp. Green minus all cases: -6.0 to 7.0 pp.

### 120 days, Long score (baseline ended higher: 53.1%)

| Band | N naive | N de-overl. | Stocks | Ended higher % [95% CI] | Mean % | Median % | 10th / 90th pct % | Beat proxy % [CI] | Beat median % | Mean excess vs proxy % | Eff. N |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Red | 2,974,101 | 40,972 | 1,766 | 52.4 [47.4 to 57.7] | 6.3 | 1.3 | -23 / 40 | 45.6 [42.0 to 49.2] | 49.6 | 2.0 | 362 |
| Amber | 315,295 | 5,190 | 1,292 | 58.3 [52.0 to 64.2] | 9.6 | 5.2 | -23 / 46 | 50.4 [46.3 to 54.3] | 51.6 | 4.9 | 245 |
| Green | 30,743 | 547 | 414 | 54.7 [46.4 to 63.0] | 7.6 | 3.0 | -27 / 45 | 49.4 [44.0 to 54.8] | 51.2 | 5.0 | 137 |
| ALL | 3,320,139 | 46,709 | 1,772 | 53.1 [48.0 to 58.4] | 6.7 | 1.7 | -23 / 41 | 46.2 [42.7 to 49.7] | 49.9 | 2.4 | 358 |

Green minus Red, ended higher: **-4.5 to 8.5 pp** (central 54.7 - 52.4 = +2.2 pp; bootstrap share of draws with Green <= Red: 0.25). Green minus Red, beat proxy: -0.6 to 8.3 pp. Green minus all cases: -4.8 to 7.5 pp.

### 250 days, Long score (baseline ended higher: 54.9%)

| Band | N naive | N de-overl. | Stocks | Ended higher % [95% CI] | Mean % | Median % | 10th / 90th pct % | Beat proxy % [CI] | Beat median % | Mean excess vs proxy % | Eff. N |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Red | 2,859,673 | 20,086 | 1,709 | 54.1 [46.6 to 61.8] | 14.6 | 3.5 | -33 / 73 | 46.2 [40.6 to 51.7] | 49.8 | 6.0 | 162 |
| Amber | 301,250 | 2,919 | 1,097 | 60.3 [51.7 to 68.4] | 20.1 | 10.2 | -31 / 78 | 50.2 [44.2 to 55.4] | 52.0 | 9.8 | 137 |
| Green | 29,491 | 325 | 267 | 59.4 [49.2 to 69.0] | 19.4 | 6.5 | -32 / 73 | 49.2 [41.9 to 55.7] | 52.0 | 9.8 | 91 |
| ALL | 3,190,414 | 23,330 | 1,723 | 54.9 [47.5 to 62.5] | 15.4 | 4.3 | -33 / 74 | 46.7 [41.4 to 52.1] | 50.1 | 6.5 | 167 |

Green minus Red, ended higher: **-3.0 to 12.9 pp** (central 59.4 - 54.1 = +5.3 pp; bootstrap share of draws with Green <= Red: 0.10). Green minus Red, beat proxy: -2.7 to 8.6 pp. Green minus all cases: -3.3 to 11.6 pp.

## 5. Is the ordering monotonic? Six fixed score bins and cross-sectional deciles (share ended higher %, de-overlapped)

Bins: B0 below -60, B1 -60 to -20, B2 -20 to 20, B3 20 to 40, B4 40 to 65 (Amber), B5 above 65 (Green). Deciles: per-date rank of the score among all eligible stocks, D0 lowest to D9 highest.

| Combo | B0 | B1 | B2 | B3 | B4 Amber | B5 Green | D0 | D4 | D9 | D9 - D0 pp |
|---|---|---|---|---|---|---|---|---|---|---|
| 15 days, Short score | 49.4 (n=8,672) | 50.5 (n=94,888) | 49.7 (n=152,227) | 50.5 (n=46,671) | 49.9 (n=35,556) | 50.5 (n=4,659) | 50.6 | 49.9 | 49.4 | -1.2 |
| 30 days, Short score | 50.3 (n=3,684) | 51.0 (n=44,967) | 50.7 (n=77,808) | 52.4 (n=24,976) | 51.6 (n=19,994) | 53.0 (n=2,687) | 51.3 | 50.7 | 50.8 | -0.5 |
| 30 days, Medium score | 48.8 (n=2,200) | 51.2 (n=44,637) | 50.5 (n=80,838) | 51.9 (n=28,907) | 53.0 (n=15,983) | 53.2 (n=1,551) | 51.1 | 50.4 | 51.4 | +0.3 |
| 60 days, Medium score | 50.5 (n=1,120) | 52.1 (n=22,260) | 51.5 (n=41,722) | 54.4 (n=15,192) | 55.3 (n=8,422) | 55.8 (n=832) | 52.6 | 51.4 | 53.5 | +1.0 |
| 120 days, Medium score | 49.8 (n=500) | 47.8 (n=10,117) | 53.0 (n=22,014) | 56.6 (n=8,683) | 58.3 (n=4,900) | 53.5 (n=495) | 52.8 | 52.7 | 54.7 | +1.9 |
| 120 days, Long score | 49.6 (n=607) | 48.1 (n=10,471) | 53.1 (n=21,420) | 56.2 (n=8,474) | 58.3 (n=5,190) | 54.7 (n=547) | 52.4 | 53.0 | 54.8 | +2.4 |
| 250 days, Long score | 51.8 (n=222) | 48.0 (n=5,027) | 55.4 (n=10,516) | 58.0 (n=4,321) | 60.3 (n=2,919) | 59.4 (n=325) | 53.9 | 54.3 | 58.0 | +4.0 |

## 6. Stability

### 6a. Ended-higher share by period (de-overlapped; period = signal year; all cases in the period for ALL)

| Combo | Period | Red | Amber (N) | Green (N) | ALL | Green - Red pp |
|---|---|---|---|---|---|---|
| 30 days, Short score | 1997-2012 | 52.1 | 50.9 (3,811) | 56.8 (549) | 52.0 | +4.8 |
| 30 days, Short score | 2013-2018 | 50.3 | 50.5 (4,051) | 56.9 (540) | 50.4 | +6.5 |
| 30 days, Short score | 2019-2022 | 53.0 | 52.1 (4,795) | 51.1 (607) | 52.9 | -2.0 |
| 30 days, Short score | 2023-2024 | 53.6 | 55.4 (3,173) | 54.0 (513) | 53.8 | +0.4 |
| 30 days, Short score | 2025-2026 | 46.0 | 49.7 (4,164) | 45.6 (478) | 46.5 | -0.4 |
| 60 days, Medium score | 1997-2012 | 53.0 | 54.7 (1,752) | 58.1 (167) | 53.2 | +5.1 |
| 60 days, Medium score | 2013-2018 | 52.1 | 58.3 (1,726) | 55.7 (185) | 52.7 | +3.6 |
| 60 days, Medium score | 2019-2022 | 54.2 | 56.7 (2,317) | 59.6 (203) | 54.5 | +5.4 |
| 60 days, Medium score | 2023-2024 | 54.0 | 55.5 (1,601) | 54.7 (172) | 54.2 | +0.6 |
| 60 days, Medium score | 2025-2026 | 47.1 | 47.9 (1,026) | 46.7 (105) | 47.1 | -0.4 |
| 120 days, Long score | 1997-2012 | 52.4 | 53.8 (1,049) | 50.9 (112) | 52.5 | -1.5 |
| 120 days, Long score | 2013-2018 | 51.6 | 60.4 (903) | 51.7 (87) | 52.4 | +0.1 |
| 120 days, Long score | 2019-2022 | 56.1 | 61.3 (1,491) | 57.1 (140) | 56.9 | +1.0 |
| 120 days, Long score | 2023-2024 | 55.0 | 63.8 (1,196) | 61.2 (139) | 56.3 | +6.1 |
| 120 days, Long score | 2025-2026 | 45.8 | 43.4 (551) | 46.4 (69) | 45.6 | +0.6 |
| 250 days, Long score | 1997-2012 | 53.1 | 64.9 (652) | 57.4 (68) | 54.6 | +4.3 |
| 250 days, Long score | 2013-2018 | 52.7 | 58.0 (826) | 57.6 (92) | 53.6 | +4.9 |
| 250 days, Long score | 2019-2022 | 55.8 | 57.9 (625) | 65.4 (52) | 56.2 | +9.6 |
| 250 days, Long score | 2023-2024 | 59.9 | 65.1 (644) | 58.1 (86) | 60.7 | -1.8 |
| 250 days, Long score | 2025-2026 | 47.6 | 45.3 (172) | 63.0 (27) | 47.6 | +15.4 |

### 6b. Ordering counts (years with at least 30 Green and 30 Amber cases; whole periods)

| Combo | Years usable | Green > Red | Amber > Red | Green > Amber > Red | Periods (of 5) Green > Red | Periods with Green > Amber > Red |
|---|---|---|---|---|---|---|
| 15 days, Short score | 24 | 10 | 10 | 3 | 1 of 5 | 0 of 5 |
| 30 days, Short score | 21 | 11 | 11 | 8 | 3 of 5 | 1 of 5 |
| 30 days, Medium score | 14 | 7 | 6 | 3 | 4 of 5 | 2 of 5 |
| 60 days, Medium score | 10 | 5 | 6 | 5 | 4 of 5 | 2 of 5 |
| 120 days, Medium score | 6 | 1 | 3 | 1 | 2 of 5 | 0 of 5 |
| 120 days, Long score | 8 | 3 | 3 | 0 | 4 of 5 | 0 of 5 |
| 250 days, Long score | 3 | 1 | 1 | 0 | 4 of 5 | 1 of 5 |

### 6c. By year, 30 days with the Short score (the owner's example): share ended higher %

| Year | Red | Amber | Green (N) | ALL (N) | Year | Red | Amber | Green (N) | ALL (N) |
|---|---|---|---|---|---|---|---|---|---|
| 2005 | 60.2 | 51.2 | 45.5 (88) | 58.6 (3,014) | 2016 | 51.5 | 50.3 | 57.6 (125) | 51.5 (6,667) |
| 2006 | 54.8 | 58.4 | 68.2 (44) | 55.3 (2,794) | 2017 | 60.7 | 58.7 | 59.8 (204) | 60.4 (8,917) |
| 2007 | 51.3 | 52.9 | 66.1 (56) | 51.7 (2,993) | 2018 | 36.8 | 35.6 | 32.4 (68) | 36.7 (8,285) |
| 2008 | 34.2 | 27.8 | 45.5 (11) | 33.9 (2,870) | 2019 | 46.9 | 48.5 | 49.5 (99) | 47.1 (6,986) |
| 2009 | 67.2 | 70.8 | 73.5 (49) | 67.7 (3,149) | 2020 | 58.5 | 58.6 | 57.5 (113) | 58.5 (8,095) |
| 2010 | 52.7 | 55.1 | 57.3 (96) | 53.1 (4,641) | 2021 | 57.9 | 56.0 | 56.5 (209) | 57.6 (11,090) |
| 2011 | 41.3 | 25.6 | 28.3 (53) | 39.2 (4,029) | 2022 | 48.6 | 46.3 | 41.9 (186) | 48.2 (12,266) |
| 2012 | 55.5 | 48.9 | 71.8 (39) | 55.0 (3,744) | 2023 | 59.5 | 61.1 | 57.5 (313) | 59.7 (14,542) |
| 2013 | 47.4 | 51.3 | 66.7 (30) | 48.0 (3,486) | 2024 | 48.4 | 48.0 | 48.5 (200) | 48.4 (15,970) |
| 2014 | 59.1 | 61.9 | 75.4 (65) | 59.6 (5,408) | 2025 | 45.6 | 49.8 | 41.3 (259) | 46.2 (16,030) |
| 2015 | 47.7 | 35.6 | 45.8 (48) | 46.7 (6,041) | 2026 | 46.4 | 49.6 | 50.7 (219) | 46.8 (15,659) |

### 6d. Market regime (benchmark's trailing 60-day return >= 0 = up), share ended higher % (N)

| Combo | Up: Red | Up: Amber | Up: Green | Down: Red | Down: Amber | Down: Green |
|---|---|---|---|---|---|---|
| 15 days, Short score | 49.5 (191,101) | 49.2 (27,816) | 50.5 (3,644) | 51.3 (105,422) | 52.1 (7,109) | 50.1 (922) |
| 30 days, Short score | 49.4 (96,025) | 50.8 (15,904) | 52.0 (2,139) | 54.4 (52,329) | 54.9 (3,760) | 56.9 (496) |
| 30 days, Medium score | 49.1 (99,725) | 53.4 (13,055) | 53.9 (1,288) | 54.7 (53,618) | 51.3 (2,716) | 50.2 (251) |
| 60 days, Medium score | 51.0 (49,968) | 55.7 (6,703) | 53.8 (680) | 54.7 (28,559) | 54.6 (1,598) | 66.0 (144) |
| 120 days, Medium score | 51.3 (28,585) | 58.0 (3,982) | 51.4 (428) | 55.8 (11,749) | 61.0 (854) | 71.0 (62) |
| 120 days, Long score | 51.2 (28,351) | 58.1 (4,181) | 52.7 (463) | 55.8 (11,648) | 60.1 (938) | 68.4 (79) |
| 250 days, Long score | 52.8 (14,769) | 59.6 (2,562) | 59.0 (290) | 59.3 (4,753) | 72.6 (292) | 73.3 (30) |

## 7. Rank information coefficient (Spearman of score vs forward return, per date, one date per h-day block)

| Combo | Dates | Mean IC | t-stat | 95% CI (bootstrap over dates) | Share of dates IC > 0 | IC 2013-18 | IC 2019-22 | IC 2023-24 | IC 2025-26 |
|---|---|---|---|---|---|---|---|---|---|
| 15 days, Short score | 708 | -0.0047 | -1.31 | -0.012 to +0.002 | 45.9% | -0.015 | -0.006 | +0.002 | -0.010 |
| 30 days, Short score | 355 | -0.0045 | -0.83 | -0.015 to +0.006 | 50.1% | -0.005 | -0.005 | -0.012 | -0.014 |
| 30 days, Medium score | 355 | +0.0068 | 1.13 | -0.005 to +0.018 | 52.7% | +0.010 | +0.003 | -0.003 | -0.013 |
| 60 days, Medium score | 179 | +0.0144 | 1.74 | -0.002 to +0.030 | 53.1% | +0.031 | -0.015 | +0.011 | -0.027 |
| 120 days, Medium score | 90 | -0.0047 | -0.42 | -0.028 to +0.017 | 55.6% | +0.027 | -0.002 | +0.001 | +0.023 |
| 120 days, Long score | 90 | -0.0054 | -0.48 | -0.029 to +0.015 | 54.4% | +0.028 | -0.003 | +0.002 | +0.023 |
| 250 days, Long score | 43 | +0.0088 | 0.69 | -0.016 to +0.033 | 60.5% | -0.024 | +0.008 | - | - |

## 8. Sensitivity of the Green / Red / all-cases shares to the data choices (de-overlapped, ended higher %)

| Combo | Variant | Red | Green (N) | ALL | Green - Red pp |
|---|---|---|---|---|---|
| 30 days, Short score | primary | 51.1 | 53.0 (2,687) | 51.2 | +1.9 |
| 30 days, Short score | no_jump_exclusion | 51.0 | 52.9 (2,697) | 51.1 | +1.9 |
| 30 days, Short score | fwd_jump_excl_only | 51.0 | 53.0 (2,695) | 51.1 | +1.9 |
| 30 days, Short score | plus_exclude_corp_action_windows | 51.0 | 53.0 (2,687) | 51.1 | +1.9 |
| 30 days, Short score | history_ge_6y | 51.6 | 53.9 (2,055) | 51.7 | +2.3 |
| 30 days, Short score | no_liquidity_filter | 50.2 | 51.4 (4,826) | 50.3 | +1.2 |
| 30 days, Short score | stocks_without_applied_actions_only | 51.1 | 53.0 (2,651) | 51.2 | +2.0 |
| 60 days, Medium score | primary | 52.2 | 55.8 (832) | 52.5 | +3.6 |
| 60 days, Medium score | no_jump_exclusion | 52.1 | 55.7 (838) | 52.4 | +3.6 |
| 60 days, Medium score | fwd_jump_excl_only | 52.1 | 55.8 (837) | 52.5 | +3.7 |
| 60 days, Medium score | plus_exclude_corp_action_windows | 52.1 | 55.9 (830) | 52.4 | +3.8 |
| 60 days, Medium score | history_ge_6y | 52.8 | 56.4 (775) | 53.1 | +3.6 |
| 60 days, Medium score | no_liquidity_filter | 51.6 | 56.1 (1,269) | 52.0 | +4.5 |
| 60 days, Medium score | stocks_without_applied_actions_only | 52.2 | 55.5 (818) | 52.5 | +3.3 |
| 120 days, Long score | primary | 52.4 | 54.7 (547) | 53.1 | +2.2 |
| 120 days, Long score | no_jump_exclusion | 52.4 | 54.3 (552) | 53.0 | +2.0 |
| 120 days, Long score | fwd_jump_excl_only | 52.4 | 54.6 (549) | 53.1 | +2.3 |
| 120 days, Long score | plus_exclude_corp_action_windows | 52.3 | 54.9 (546) | 52.9 | +2.7 |
| 120 days, Long score | history_ge_6y | 53.5 | 55.2 (513) | 54.2 | +1.7 |
| 120 days, Long score | no_liquidity_filter | 52.0 | 55.0 (784) | 52.5 | +3.0 |
| 120 days, Long score | stocks_without_applied_actions_only | 52.4 | 54.1 (536) | 53.1 | +1.7 |

## 9. Probability-style check on the same footing (train: signal and outcome before 2022; test: signals 2023 onward, de-overlapped)

Predict 'ended higher' with (a) one constant, (b) the training share of the case's band, (c) the same stock's own training share in that band, shrunk toward (b) with weight 10. Brier of a perfect-calibration constant on the test set is shown as the floor for a constant predictor.

| Combo | Train N | Test N | Train share higher | Test share higher | Brier constant | Brier band | Brier stock+band | AUC band | AUC stock+band |
|---|---|---|---|---|---|---|---|---|---|
| 15 days, Short score | 194,308 | 123,263 | 51.0 | 48.3 | 0.2505 | 0.2505 | 0.2523 | 0.498 | 0.506 |
| 30 days, Short score | 98,682 | 62,201 | 52.0 | 50.1 | 0.2504 | 0.2504 | 0.2531 | 0.505 | 0.505 |
| 30 days, Medium score | 98,682 | 62,201 | 52.0 | 50.1 | 0.2504 | 0.2504 | 0.2530 | 0.501 | 0.506 |
| 60 days, Medium score | 50,650 | 31,646 | 54.4 | 50.7 | 0.2513 | 0.2512 | 0.2548 | 0.503 | 0.507 |
| 120 days, Medium score | 26,263 | 16,163 | 54.6 | 51.5 | 0.2507 | 0.2504 | 0.2530 | 0.512 | 0.519 |
| 120 days, Long score | 26,263 | 16,163 | 54.6 | 51.5 | 0.2507 | 0.2503 | 0.2530 | 0.511 | 0.519 |
| 250 days, Long score | 13,871 | 7,061 | 55.8 | 55.2 | 0.2473 | 0.2469 | 0.2487 | 0.515 | 0.523 |

## 10. How many independent cases does one stock have in its own band? (de-overlapped cases per stock, whole history, current universe)

| Combo | Band | Stocks with any case | Median cases | 25th - 75th pct | Share of stocks with >= 30 | Share with >= 100 |
|---|---|---|---|---|---|---|
| 15 days, Short score | Red | 1,807 | 116 | 40 - 253 | 79.3% | 54.7% |
| 15 days, Short score | Amber | 1,667 | 15 | 6 - 32 | 27.2% | 0.1% |
| 15 days, Short score | Green | 1,233 | 3 | 1 - 5 | 0.0% | 0.0% |
| 30 days, Short score | Red | 1,805 | 59 | 20 - 127 | 67.9% | 33.4% |
| 30 days, Short score | Amber | 1,616 | 9 | 4 - 18 | 9.2% | 0.0% |
| 30 days, Short score | Green | 1,039 | 2 | 1 - 3 | 0.0% | 0.0% |
| 60 days, Medium score | Red | 1,802 | 32 | 12 - 68 | 51.8% | 12.2% |
| 60 days, Medium score | Amber | 1,391 | 5 | 2 - 9 | 0.0% | 0.0% |
| 60 days, Medium score | Green | 536 | 1 | 1 - 2 | 0.0% | 0.0% |
| 120 days, Long score | Red | 1,766 | 17 | 7 - 36 | 30.9% | 0.0% |
| 120 days, Long score | Amber | 1,292 | 3 | 2 - 6 | 0.0% | 0.0% |
| 120 days, Long score | Green | 414 | 1 | 1 - 2 | 0.0% | 0.0% |

## Drops and filters (naive cases)

| Horizon | All cases with a score and an exit | Dropped: illiquid (point-in-time) | Dropped: < 252 days history | Dropped: jump inside forward window | Dropped: jump in prior 250 days | Left (primary) | Of the left, window holds a non-applied split/bonus/unexplained action date or an applied seam |
|---|---|---|---|---|---|---|---|
| 15 d | 6,501,907 | 2,855,000 | 209,395 | 696 | 11,207 | 3,425,609 | 5,937 |
| 30 d | 6,478,125 | 2,845,776 | 209,374 | 1,165 | 11,106 | 3,410,704 | 11,087 |
| 60 d | 6,431,980 | 2,830,268 | 209,336 | 2,030 | 10,921 | 3,379,425 | 21,070 |
| 120 d | 6,348,319 | 2,805,215 | 208,700 | 3,635 | 10,630 | 3,320,139 | 40,178 |
| 250 d | 6,163,518 | 2,752,615 | 203,711 | 6,637 | 10,141 | 3,190,414 | 76,684 |
## 11. Caveats and biases (what could change the numbers, and in which direction)

| Issue | Direction / size |
|---|---|
| **Survivorship**: only symbols listed today are in `symbol_mapping`; delisted and failed companies are missing. | Inflates every band's ended-higher share (likely 1-3 pp); applies to all bands, so it flatters the baseline more than the band gap. Cannot be quantified from stored data. |
| **Signal and entry on the same close.** The score uses close t, and the batch publishes at 3:45 PM IST, after the close; a real follower enters later. | Slightly flatters all bands; a one-day lag was not run. |
| No transaction costs, no dividends, no slippage; illiquid stocks only filtered at Rs 50 lakh. | Costs would lower every share by a similar amount; no change to the comparison. |
| **Technical score only** (no overall, safety, sentiment history). | The app's Green on the overall score is a different population. Not testable until overall history is stored. |
| Early-history warm-up: the monthly CCI needs about 69 bars (nearly 6 years), missing parts are stored as 0. | Restricting to stocks with 6 or more years of history (section 8) raises all shares by about 0.5 pp and moves Green - Red by at most 0.4 pp. |
| Heavy overlap and shared market moves. | Handled by de-overlapping and the cluster bootstrap; single-share CIs are wide (about +-3 pp at 30 d) because whole years go up or down together. |
| **Multiple looks.** 15 horizon/score combos x (3 bands, 4 outcome measures, 5 periods, about 30 years, 2 regimes, 6 bins, 10 deciles, 7 data-choice variants): well over 150 headline contrasts. | At a 5% level about 8 would look "significant" by luck. Only the 30-day beat-proxy gap (+0.9 to +5.6 pp) exists in several views; treat it as unproven. |
| Quarantined/`no_seam` corporate actions. | Dropping windows with a jump removed 696 to 6,637 forward-window cases and 10-11 thousand back-window cases per horizon (of 3.4 million, under 0.5%); further dropping every window containing a non-applied action date (6-77 thousand) moves Green - Red by at most about 0.3 pp. |
| The start of the data (1985-2001) holds few stocks (a few hundred cases per year); the Nifty proxy starts in 2002. | Older years are noisy; the first period row (1997-2012) is dominated by 2002-2012. |

## 12. Recommended app wording, minimum N, and per-stock use

**Is a per-stock statistic defensible?** No for bands. Cases per stock in its own band (de-overlapped, whole history): Red median 116 at 15 d and 59 at 30 d, but Amber median 15 and 9, Green median 3 and 2 (section 10). A per-stock band hit rate also scored worse than the universe band rate on the 2023+ test (Brier 0.2530 vs 0.2504 at 30 d), because it adds noise. Only the **universe-wide** band statistic is defensible, and it is a weak signal.

**Minimum N** (independent, de-overlapped cases; an approximate 95% half-width at a 50% rate is 1.96 x 0.5 / sqrt(N)):

| N | Half-width | Rule |
|---|---|---|
| under 100 | over 10 pp | App says "not enough history"; no rate shown |
| 100 to 299 | 5.7 to 10 pp | May show the all-time rate for the stock with its N, plainly labelled "wide range"; no band claim |
| 300 or more | under 5.7 pp | May show a universe band rate beside the all-case rate |

Even at N = 2,687 (30-day Green) the interval is about +-3.6 pp (cluster-adjusted), wider than the gap to the baseline. **At most 3 pp separates any band from the baseline, so the statement can only say "about the same".**

**Wording the app can use (descriptive history; numbers go in the blocks):** "Over 30-day periods since 1997, a stock whose Short score was in this band ended higher in about half of 2,687 comparable past cases; across all stocks and dates it was 51%. Past outcomes. Finwerse's score history has not shown that the band predicts direction." Always show N, the period, the horizon and the all-cases rate beside it; show the period-by-period range when asked.

**Must NOT be said:** that a Green (or high) score means the stock "will", "is likely to", "should" or "is more likely to" rise; any probability or "chance" figure derived from these shares; "scores have historically predicted"; "X% of Green stocks rose" without the all-case rate beside it; any per-stock band claim under N = 100; anything that reads as buy/sell/avoid. The fixed spec rule 20 wording ("in N similar past cases over this period, X ended above zero") is safe, if the all-case share is shown with it.

## 13. Protocol for comparing the trained probability models against this baseline

1. **Same universe**: training-eligible, non-ETF, point-in-time liquidity of Rs 50 lakh median traded value (60 days), at least 252 sessions of history, jump-excluded windows, current listed symbols (same survivorship bias stated).
2. **Same windows**: calendar-day horizons 15, 30, 60, 120, 250 with the same exit rule (the research note's trading-day checkpoints of about 15, 60 and 170 sessions equal roughly 21, 85 and 250 calendar days; either convert the labels or add those windows to the baseline script before comparing).
3. **Same out-of-sample periods**, walk-forward with an embargo of h days: train on data before each test period, test on 2019-2022, 2023-2024 and 2025-2026 separately, de-overlapped to one case per stock per h days, never tuning on a test period. Report each period, not just the pooled number.
4. **Metrics** (each with a 30-day-cluster bootstrap 95% CI): ended-higher rate by model band and by per-date decile (and top decile minus bottom decile); Brier score, log loss and a 10-bin calibration curve for the probability output; AUC; rank IC; share beating the Nifty proxy and excess return; all net of estimated costs as the research plan intends.
5. **Bar to beat (from this study, de-overlapped, 2023+ test split):**

| Horizon (Short/Medium/Long score) | Constant-rate Brier | Band Brier (this study) | Band AUC | Top-minus-bottom decile, ended higher | Rank IC |
|---|---|---|---|---|---|
| 15 d, Short | 0.2505 | 0.2505 | 0.498 | -1.2 pp | -0.005 |
| 30 d, Short | 0.2504 | 0.2504 | 0.505 | -0.5 pp | -0.004 |
| 60 d, Medium | 0.2513 | 0.2512 | 0.503 | +0.9 pp | +0.014 |
| 120 d, Long | 0.2507 | 0.2503 | 0.511 | +2.4 pp | -0.005 |
| 250 d, Long | 0.2473 | 0.2469 | 0.515 | +4.1 pp | +0.009 |

6. **Pass rule (proposal):** a model replaces the technical score only if, in at least two of the three out-of-sample periods, its Brier score is below the constant-rate Brier and the AUC interval excludes 0.50, the calibration curve stays within about 3 pp of the diagonal, and its top-decile minus bottom-decile gap is at least 3 pp with an interval above zero in the pooled test and not negative in any single period. Without that, the app keeps today's scores and says nothing predictive.

## 14. What I could not determine

- Survivorship size (delisted stocks are not stored). Overall/safety/sentiment history (not stored). The real Nifty 50 index (proxy only; the research notes say it is available from Angel One but is not stored). Whether the history of restated stocks (those with an applied action) was ever hindsight-affected (excluded: no effect). Next-day-entry results (not run). Trading costs.

## 15. Where the scripts and results are

All in `C:\Users\bilal\AppData\Local\Temp\claude\s\417058692333\scratchpad\study_bands\` (outside the repo, nothing committed):

| File | Purpose |
|---|---|
| `db.py`, `pull.py` | Read-only connection (read-only session, 60 s statement timeout; `DATABASE_URL` loaded from `.env` inside the script, never printed) and the per-stock pull (2,243 small SELECTs plus one for `corporate_actions` and one for `symbol_mapping`) |
| `build_obs.py` | Price adjustment, jump flags, forward returns, benchmark, liquidity, history flags |
| `analyze.py` | Bands, de-overlap, bootstrap, stability, IC, sensitivities, Brier, cell sizes -> `results.json` |
| `pit_check.py` / `pit_check.csv` | Point-in-time recomputation test |
| `gen_report.py` -> `tables.md`, `results_table.csv` | Table generator and the main per-band CSV |
| `explore*.py`, `show*.py`, `order.py`, `dist.py` | Schema discovery and result summaries (`dist.py`: share of cases by band: Red 88.9%, Amber 9.9%, Green 1.2% for the Short score) |
