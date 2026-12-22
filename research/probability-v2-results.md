# Probability scores, version 2 results (2026-12-22)

Method: `research/probability-methodology-review.md`. In short, the model learns "will this stock do better than the day's
middle stock" from inputs ranked among all stocks of the same day. It is tested on 7 years (2015-2021), each learning
only from earlier finished cases; 2022 onwards stays sealed. 1,175 stocks, survivors only. Every attempt is in
`research/training-ledger.jsonl`; frozen models are in `research/training-registry.jsonl`.

Measures, in plain words:
- **Rank IC:** how well the score's order matches what stocks did next among the stocks of that day (0 = no link,
  1 = perfect; signals professionals use are usually about 0.02-0.06).
- **Top minus bottom:** the average return after costs of the top fifth by score minus the bottom fifth, per trade.
- **Accuracy:** right or wrong on "does better than most stocks" against plain guessing (50%).
- **Off by:** when the shown chance says X in 100, how far the real share was, on average (calibration).

## 1. Each strategy family alone (beats most stocks)

| Family | IC 15 days (years above zero) | IC 60 days | Top minus bottom, 60 days |
|---|---|---|---|
| Trend strength | 0.056 (7/7) | 0.055 (7/7) | +2.7% |
| Crossovers (MACD, RSI, CCI; day, week, month) | 0.054 (7/7) | 0.044 (5/7) | +1.5% |
| Volatility | 0.054 (7/7) | 0.067 (5/7) | +0.3% |
| 52-week high | 0.052 (7/7) | 0.071 (5/7) | +0.8% |
| Golden cross | 0.047 (7/7) | 0.056 (6/7) | +2.7% |
| Momentum | 0.045 (7/7) | 0.059 (6/7) | +3.0% |
| Breakouts and volume | 0.044 (7/7) | 0.027 (6/7) | +0.1% |
| Donchian breakouts | 0.035 (7/7) | 0.038 (6/7) | +2.2% |
| Bounce back | 0.032 (7/7) | 0.036 (7/7) | +2.0% |
| Chart patterns | 0.029 (7/7) | 0.033 (6/7) | +0.8% |
| Bollinger squeeze | 0.011 | 0.017 | +0.9% |
| Candle patterns | 0.003 | 0.002 | 0.0% |
| Seasonality, market trend | cannot rank stocks on their own | | |

## 2. All inputs in one model

| | 15 days | 60 days |
|---|---|---|
| Rank IC (years above zero) | **0.091** (7/7), t = 5.9 | **0.095** (7/7), t = 3.7 |
| Top minus bottom, per trade after costs | +1.6% | +3.4% |
| Beats most stocks: accuracy vs guessing, off by | **53.3% vs 50%, 1.3** | 52.9% vs 50%, 2.4 |
| Same with scrambled answers (luck) | IC 0.009 | IC -0.012 |

The old way of asking (will it rise at all) gives the same ranking skill (IC 0.076 at 15 days) but its chance cannot be
made reliable, because the whole market's direction decides most of it.

## 3. The deep search (inputs, groups of inputs, settings)

For each test year, the weight of every input was measured on the year before it, groups of inputs that say the same
thing were tried for removal, and 8 model settings were tried, all inside the training window.

| | Search | All inputs, standard settings | The whole search on scrambled answers |
|---|---|---|---|
| Beats most stocks, 15 days, IC | 0.096 (6/6 years) | 0.091 | 0.011 |
| Beats most stocks, 60 days, IC | 0.087 (6/6) | 0.091-0.095 | -0.000 |
| Beat Nifty, 15 days, IC | 0.083 (6/6) | 0.074 | |
| Beat Nifty, 60 days, IC | 0.084 (6/6) | 0.090 | |

The search kept 85-101 of 107 inputs each year and gained little or nothing over simply using all inputs, so the
simpler model is kept. The heaviest inputs (average weight on the practice years):

- 15 days: volatility (63 and 21 days), the size of the last year's fall, the market's 6-month median move, monthly RSI,
  daily ADX, the 5-day drop, then chart patterns (cup, triangle), 60-day highs and the distance from the 20-day average.
- 60 days: volatility (63 days), monthly RSI, distance from the 52-week high, the Nifty's 1-year and 6-month moves,
  weekly and daily ADX, monthly CCI(60).
- By family, 15 days: volatility, 52-week high, crossovers, market, bounce, trend, patterns. 60 days: volatility, market,
  crossovers, 52-week high, trend. Candles, Donchian, seasonality, golden cross and Bollinger carry almost nothing once
  the others are in.

## 4. One model for all, per stock trend, or per size group (owner asked to test again at the end)

| | IC 15 | Accuracy, off by (15) | IC 60 | Accuracy, off by (60) |
|---|---|---|---|---|
| One model for all | 0.091 (t 5.8) | 53.3%, 1.3 | 0.091 (t 3.1) | 52.7%, 2.7 |
| One per stock trend (bull / bear / sideways) | 0.091 (t 6.3) | 53.1%, **1.0** | 0.086 (t 4.5) | 52.9%, **1.5** |
| One per size group | 0.086 (t 6.1) | 53.0%, 0.9 | 0.083 (t 3.4) | 52.5%, 1.4 |

Practically a tie on ranking. The per-trend models give a slightly steadier result and a better-calibrated chance at
60 days; one model for all ranks a little better on average. Both are frozen and go to the final exam side by side.

## 5. The shown "went up X in 100" line (owner's definition: all earlier years, similar score, no trend)

| | 15 days | 60 days |
|---|---|---|
| Off by | 4.0 points | 10.5 points |
| How much one year differs from another (the floor) | 7.0 | 15.6 |

## 6. Long timeframe (170 trading days, about 8 months; added 2026-12-22 at the owner's request, before the exam)

Same harness, all inputs, test years 2015-2021 (2021 only half tested: later exits fall in the sealed years).

| Long, 170 days | IC (years positive) | t | Top minus bottom | Accuracy | Off by |
|---|---|---|---|---|---|
| Beats most stocks, one model for all | **0.082** (6/7) | 2.0 | +3.4% | 52.9% | 5.4 |
| Beats most stocks, per stock trend | 0.057 (6/7) | 1.5 | +2.1% | 51.8% | 6.6 |
| Beats most stocks, per size group | 0.072 (6/7) | 1.8 | +3.8% | 52.3% | 6.2 |
| Beat the Nifty, one model for all | 0.074 (6/7) | 1.4 | +4.0% | 49.1% | 10.7 |
| Beat the Nifty, per stock trend | 0.058 (6/7) | 1.5 | +3.1% | 48.4% | 12.1 |
| Beat the Nifty, per size group | 0.074 (6/7) | 1.7 | +3.5% | 49.8% | 10.6 |
| Scrambled check (beats most / beat Nifty) | -0.012 / 0.000 | | | | |

The one bad year is 2020 (Covid crash and rebound; IC -0.07). Seven years hold only about ten separate 8-month periods,
so certainty is lower than at 15 and 60 days. At Long, one model for all wins; the split models are not kept.

- "Beats most stocks" at Long ranks about as well as the shorter timeframes; t 2.0 is borderline.
- "Beat the Nifty" at Long is not proven (t 1.4): research only unless the exam backs it.
- The shown up/down chance from the track record ranks correctly (top tenth went up 65% of the time, bottom tenth
  53%) but its level is off by about 29 points, because whole years move together over 8 months. At Long the
  "went up X in 100" line should not be shown, or only marked as rough.

### 6a. Making the Long "went up X in 100" line better (owner 2026-12-22)

Why it was off: over 8 months the share of stocks that rose swung from 18% (signals in early 2018) to 97% (mid 2020).
Inside a year the score tenth moves it 10-25 points; the market moves the whole year by up to 60. So the line is now
built in parts, the way market-risk models are (`apps/api/training/long_line.py`): the market's next-170-day move
from the Nifty 50's own history since 1990 (6,888 days, read-only export before the lock date,
`training/export_nifty_long.py`), how the typical stock follows the market, and the stock's score tenth. Test years
2016-2021, each built only from windows that finished before the year began.

| Method | Says the right direction | Off by (points) | Error per year | Brier |
|---|---|---|---|---|
| B: similar score, all earlier years (rule 58) | 38.3% | 20.3 | 28.1 | 0.277 |
| Market spread from Nifty since 1990 + tenth | 55.3% | 14.4 | 22.6 | 0.258 |
| Same, moved by market state (1-year trend) | 52.9% | 12.5 | 22.4 | 0.256 |
| Same, moved by drawdown / trend+swings / all | 50-52% | 13.0-17.5 | 22.3-23.5 | 0.256-0.263 |
| Plus the typical stock's wander, per-tenth strength | 54-56% | 12.4-14.7 | 22.4-22.7 | 0.255-0.258 |
| **Long-run level (Nifty's own share of rising 8-month windows since 1990) + tenth** | **56.4%** | **10.8** | **20.5** | 0.257 |
| Ceiling: knows the Nifty's real move | 63.7% | 9.2 | 12.3 | 0.209 |
| Most common outcome (plain guess) | 57.1% | | | |

- The long-run level halves the error (20.3 to 10.8) and almost reaches the ceiling that knows the Nifty's real move.
  The top tenth said 76.5 in 100 and 76.4 happened.
- What is left is the market's own 8-month direction. No market-state input tested (trend, distance from the high,
  swings) predicted it, which matches what is known about index timing over months. 2018-19 is the worst case: the
  Nifty rose while most smaller stocks fell, so even the ceiling misses those years.
- A good-year/bad-year range (10th-90th) holds the real share 79% of the time, as it should, but is about 76 points
  wide (16 to 98 in 100 for a middle stock): honest and useless, so not proposed.
- Recommendation: at Long, the shown line uses the long-run level and says it is "over many years"; it is still
  about 20 points off in any single year and is marked as rough. Short and Medium keep definition B.

## Frozen candidates (registry, 2026-12-22)

Beats most stocks at 15 and 60 days and beat the Nifty at 15 and 60 days: all inputs, one model for all stocks; plus the
per-stock-trend versions at 15 and 60 days as alternates. Long (170 days): beats most stocks `6172499df9ec0a67` and beat
the Nifty `52e1857e7e6794cc`, one model for all. The final exam on the sealed years waits for the owner.

## Limits

Survivors only; no company results, market cap, shareholding or sector history; one model type (gradient-boosted trees);
the search tried 8 settings, not a full grid.
