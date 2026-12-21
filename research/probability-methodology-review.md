# Probability scores: method review against common quant / finance-ML practice (2026-12-22)

What the harness did (v1), where it differs from how quantitative researchers usually build stock-selection models,
and what v2 changes. References are to widely used practice (cross-sectional factor research, López de Prado's
"Advances in Financial Machine Learning", Gu, Kelly and Xiu "Empirical Asset Pricing via Machine Learning").

## Findings

| # | v1 did | Common practice | Why it matters here | v2 |
|---|---|---|---|---|
| 1 | Label = will the price rise / fall (absolute) | Predict the stock's return **relative to the market or to other stocks** on the same date (cross-sectional), and treat the market's own direction as a separate problem | Most of a stock's absolute move is the market's move, which price features of single stocks barely predict. That is exactly why accuracy stayed at plain-guessing level and why the 60-day numbers drifted 10 points: the models learned the training years' share of rising stocks, and 2019-2021 had more | Train the stock model on **"beats the day's middle stock"** (relative). Build the shown rise / fall chance from the relative score plus the market's recent share of rises, from the track record (item 6) |
| 2 | Raw feature values | **Rank-normalise each feature among all stocks of the same date** | Raw levels shift with the market (volatility in 2020, RSI in a bull year); ranks keep a feature's meaning stable across years and remove outliers | Per-date ranks for stock features; market features (same for all stocks that day) stay raw |
| 3 | 3 test years (2019-2021) | As many out-of-sample years as possible (expanding window) | Three years hold few market phases; a result can look good or bad by chance | Test years **2015-2021** (7), each trained only on cases finished before it |
| 4 | Main measure: top fifth vs the day's average, plus accuracy and calibration | **Rank IC** (correlation between score and later return among stocks of the same date), its t-statistic, **top-minus-bottom fifth return** after costs, turnover; calibration for any probability shown | IC is the standard skill measure for ranking models; a top-minus-bottom spread shows money, not only hit rates | Rank IC (mean, t-statistic on non-overlapping dates), fifth-by-fifth returns after costs, hit rates, accuracy, calibration |
| 5 | Model numbers shown as they are | Map model ranks to **observed frequencies on earlier out-of-sample data** (equivalent to isotonic calibration, refit as time passes) | The raw model number was 10 points off at 60 days. A trailing track record moves with the market | "Track-record probability": for each score band, the share of earlier out-of-sample cases (last 2 years, already finished) that rose; marked on accuracy and calibration |
| 6 | Fixed model settings | Small tuning grid chosen on an **inner validation year** inside each training window | Untuned trees can under- or over-fit; choosing settings on the test year would leak | Two depths x two learning rates chosen on the last year of each training window |
| 7 | Overlapping labels (a case every 5 days, 60-day windows) | Account for overlap: purge, embargo, and count **independent** cases | Overlap makes results look more certain than they are | Purge kept; t-statistics and intervals use non-overlapping dates; the 300k training cap is drawn date-by-date |
| 8 | Luck bar = best scrambled run | Deflated Sharpe ratio / probability of backtest overfitting; count of tries | The simple bar is a lower bound on the luck a search of N tries can find | Ledger count kept; luck bar kept; deflated-Sharpe style penalty in the report |
| 9 | No sector information | Sector-relative features or sector-neutral targets are common | Part of a stock's move is its sector's | Not yet: sector history is not stored point-in-time (only today's label); listed as a gap |
| 10 | Survivors only | Use a point-in-time universe including delisted stocks | Inflates every result; worst for "buy after a fall" rules | Still a gap (no source); stated in every report |

## What does not change

Point-in-time features (completed weekly/monthly bars), the locked 2022+ exam, the ledger written before results,
the planted-leak and scrambled-label checks, liquidity floor and costs.
