# Probability scores: first trial (2026-12-21)

## Verdict

**No skill we can trust yet.** On 2019-2021, two price-based strategies did not clearly beat plain guessing once the market's own swings are allowed for. Do not show probability scores on this evidence.

One faint, consistent sign: the fifth of cases a model rated highest ended well more often than all cases, by 2.4 to 5.6 points, in 47 of 48 model-and-year checks. These are not 48 independent checks (same stocks, same years), and dead companies are missing, which flatters the number.

## What was tested

- **Strategies:** S1 (RSI, CCI and MACD at several settings) and S3 (1 to 12 month returns, alone and against the Nifty 50).
- **Horizons:** 15 and 60 trading days. **Targets:** profit after costs; beat the Nifty 50.
- **Data:** 1,170 stocks with at least 2 years of prices and Rs 50 lakh median daily trading, 487,004 signal cases. Prices from 2009 to 2021, adjusted for the applied splits and bonuses. **2022 onwards was never loaded** (the locked final exam).
- **Method:** buy at the next day's close, train only on cases that had already finished, test each of 2019, 2020 and 2021. Costs 0.35% to 1.05% by liquidity. Two model types (logistic, small trees). 16 models, so 16 tries.

## Results

"Gain" is how much better the model's log-loss is than always guessing the past rate. The pass mark in the plan is at least +0.5%. The range is a 95% interval resampled by month.

| Strategy | Target | Days | Model | Gain | AUC (0.5 = coin toss) | Top fifth vs all | Top fifth minus all, 2019 / 2020 / 2021 |
|---|---|---|---|---|---|---|---|
| Trend indicators (S1) | Profit | 15 | logistic | -0.19% (-0.8 to +0.4) | 0.513 | 53.4% vs 50.9% (+2.5) | +1.8 / +4.1 / +1.7 |
| Trend indicators (S1) | Profit | 15 | trees | -0.08% (-0.8 to +0.6) | 0.521 | 54.2% vs 50.9% (+3.3) | +2.0 / +4.6 / +3.0 |
| Momentum vs Nifty (S3) | Profit | 15 | logistic | -2.27% (-5.2 to +0.4) | 0.495 | 55.0% vs 50.9% (+4.1) | +5.6 / +6.9 / +0.9 |
| Momentum vs Nifty (S3) | Profit | 15 | trees | +0.80% (-0.2 to +2.2) | 0.546 | 54.6% vs 50.9% (+3.7) | +3.3 / +6.8 / +1.4 |
| Trend indicators (S1) | Beat Nifty | 15 | logistic | +0.15% (-0.3 to +0.6) | 0.525 | 48.6% vs 44.7% (+3.9) | +4.7 / +5.3 / +2.2 |
| Trend indicators (S1) | Beat Nifty | 15 | trees | +0.18% (-0.3 to +0.7) | 0.529 | 49.2% vs 44.7% (+4.6) | +4.1 / +6.3 / +3.5 |
| Momentum vs Nifty (S3) | Beat Nifty | 15 | logistic | -0.39% (-1.0 to +0.2) | 0.498 | 47.1% vs 44.7% (+2.4) | +3.7 / +0.7 / +2.9 |
| Momentum vs Nifty (S3) | Beat Nifty | 15 | trees | +0.21% (-0.3 to +0.8) | 0.532 | 48.4% vs 44.7% (+3.7) | +2.5 / +4.6 / +3.8 |
| Trend indicators (S1) | Profit | 60 | logistic | +0.22% (-1.2 to +1.5) | 0.554 | 64.7% vs 60.0% (+4.7) | +8.3 / +2.2 / +4.6 |
| Trend indicators (S1) | Profit | 60 | trees | -0.07% (-2.0 to +1.7) | 0.547 | 64.4% vs 60.0% (+4.4) | +8.7 / +0.8 / +5.0 |
| Momentum vs Nifty (S3) | Profit | 60 | logistic | -8.55% (-23.0 to +2.5) | 0.539 | 64.5% vs 60.0% (+4.6) | +10.1 / +0.7 / +4.4 |
| Momentum vs Nifty (S3) | Profit | 60 | trees | +3.75% (-0.4 to +9.3) | 0.626 | 63.4% vs 60.0% (+3.4) | +7.6 / +1.0 / +2.8 |
| Trend indicators (S1) | Beat Nifty | 60 | logistic | +0.35% (-0.9 to +1.4) | 0.540 | 51.7% vs 47.0% (+4.7) | +8.1 / +3.8 / +2.8 |
| Trend indicators (S1) | Beat Nifty | 60 | trees | +0.08% (-1.5 to +1.5) | 0.534 | 51.6% vs 47.0% (+4.5) | +7.6 / +2.7 / +4.0 |
| Momentum vs Nifty (S3) | Beat Nifty | 60 | logistic | -1.92% (-5.3 to +0.7) | 0.487 | 50.2% vs 47.0% (+3.2) | +8.3 / -3.5 / +6.5 |
| Momentum vs Nifty (S3) | Beat Nifty | 60 | trees | +1.07% (-0.2 to +2.5) | 0.560 | 52.6% vs 47.0% (+5.6) | +7.2 / +2.1 / +8.1 |

## Self-checks

| Days | Target | Scrambled answers (should be about zero) | Leaked future price (should be large) |
|---|---|---|---|
| 15 | Profit | +0.67% (-0.2 to +2.0) | +98% (AUC 1.00) |
| 15 | Beat Nifty | -0.07% (-0.3 to +0.1) | +51% (AUC 0.94) |
| 60 | Profit | +3.89% (-0.2 to +9.8) | +99% (AUC 1.00) |
| 60 | Beat Nifty | +0.66% (+0.2 to +1.1) | +26% (AUC 0.91) |

- The leaked price was caught every time, so the test rig can detect real information.
- Answers were scrambled **among stocks on the same day**, so each day's overall up or down stays. The model still "gained" up to +3.9% at 60 days. That gain comes from guessing which **days** were good for everything, not which **stocks**, and three years hold too few separate market moves to trust it.
- Taking the scrambled gain away, no model is left clearly above +0.5%. The 60-day Beat Nifty check also fails the plan's own scrambled-answer rule (its range is above zero).
- The best-looking result (momentum, beat Nifty, 60 days, trees: gain +1.07%, top fifth +5.6 points) has a range that includes zero, and +0.66% of it appears with scrambled answers.

## Second look: stocks compared within the same day (added after review)

The pooled numbers above mix stock picking with market timing. Comparing each model's top fifth with all stocks **on the same day** removes the timing part (tree models, `within_day.py`):

| Strategy | Target | Days | Top fifth minus all, same day (95% range) |
|---|---|---|---|
| Momentum (S3) | Profit | 15 | +2.3 (0.4 to 4.5) |
| Trend (S1) | Profit | 15 | +1.7 (-0.4 to 3.9) |
| Momentum (S3) | Beat Nifty | 15 | +3.8 (1.7 to 5.9) |
| Trend (S1) | Beat Nifty | 15 | +3.0 (0.3 to 6.2) |
| Momentum (S3) | Profit | 60 | +4.4 (-0.9 to 10.4) |
| Trend (S1) | Profit | 60 | +5.2 (1.3 to 10.0) |
| Momentum (S3) | Beat Nifty | 60 | +7.5 (0.5 to 15.0) |
| Trend (S1) | Beat Nifty | 60 | +5.7 (-0.1 to 11.8) |

All 8 are positive and 6 ranges are above zero. With scrambled answers the same measure ranged from -2.2 to +2.3 (reviewer's run, one seed). So there **may be a small real ability to rank stocks**, which the first verdict understated. It still does not justify showing scores: 16 tries, survivors only, and the plan's log-loss pass mark is not met.

## Second trial: ranking stocks against each other (`rank.py`)

Stocks are compared on the same dates. The model learns whether a stock will beat that day's middle stock. Each reading is turned into the stock's place among all stocks that day. A second model also gets volume, volatility and liquidity readings (company results are not stored over time, so they cannot be tested). The comparison is a one-line rule: rank by the last 6 months' return. 2019-2021, 1,170 stocks, 536 dates from 2011.

"Wins more often" is how many points more often the top fifth beat the middle stock than an average stock did. "Extra return" is the top fifth's average return after costs, minus the day's average.

| Days | Method | Wins more often, points (95% range) | Extra return per trade (95% range) | Points by year, 2019 / 2020 / 2021 |
|---|---|---|---|---|
| 15 | one-line rule: 6-month momentum | +1.4 (-0.3 to +3.3) | +0.48% (-0.04 to +0.96) | +1.6 / +1.4 / +1.0 |
| 15 | model: price signals | +4.5 (+0.6 to +8.4) | +0.50% (-0.37 to +1.25) | +7.8 / +3.3 / +2.3 |
| 15 | model: price, volume and risk | +5.1 (+1.0 to +9.1) | +0.29% (-0.57 to +1.09) | +8.7 / +4.2 / +2.1 |
| 60 | one-line rule: 6-month momentum | +3.7 (+1.2 to +6.1) | +2.36% (+1.68 to +3.08) | +7.1 / +1.7 / +1.8 |
| 60 | model: price signals | +4.9 (+0.1 to +9.8) | +1.26% (-0.34 to +2.89) | +12.6 / -1.1 / +2.7 |
| 60 | model: price, volume and risk | +5.3 (-0.7 to +11.2) | +1.26% (-0.66 to +3.22) | +14.4 / -2.7 / +4.0 |

With scrambled answers the models' win measure ran from -1.1 to +0.5 points (3 seeds per horizon), against +4.5 to +5.3 for the real ones.

### What it means

- **There is a real, small ability to rank stocks.** It is well above the scrambled runs.
- **It does not beat the one-line rule on money.** At 60 days simple momentum earned +2.36% extra per trade with a range above zero; the models earned about +1.26% with ranges that include zero. At 15 days neither clearly earns anything.
- **It fades.** Most of the models' edge is 2019; at 60 days 2020 was below zero.
- **Winning more often is not earning more.** The models raise the win rate without clearly raising the average return.
- Still survivors only, which flatters momentum in particular, and these 4 models add to the 16 tries already spent on the same three years.

### Suggested decision

Do not build the 20-30 strategy library yet. Treat the 6-month momentum rank as the bar any model has to beat, and decide whether the scores should aim at "wins more often" or at "earns more", because the two gave different answers here.

## Not done in this trial

Weekly and monthly indicator versions (longer daily settings stand in), per-stock and group models, choosing by market condition, the penalty for the number of tries, the point-in-time recompute check, and results split by today's colour bands. Delisted companies are missing (survivors only).

## Suggested next step

1. Judge stock picking **within each day** (rank stocks against each other), which removes the market-timing effect that dominates above.
2. Try inputs other than price (company results, sentiment history). Sentiment history is only now starting to be saved.
3. Do not build the full 20-30 strategy library before one of these shows a clear gain.

Scripts and raw numbers: `research/probability-pilot/` (`export.py`, `model.py`, `results.json`).
