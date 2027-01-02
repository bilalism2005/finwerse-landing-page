# Technical score redesign study (2027-01-02)

Owner question: the technical score shows no edge (`research/score-band-base-rates.md`). Can its logic be changed so it
really separates stocks, while staying simple enough to explain?

## Today's score (services/scoring.py `compute_technical_scores`)

Nine cells: CCI (30 daily, 60 weekly and monthly), MACD (12/26/9) and RSI (14), each on the Daily, Weekly and Monthly chart.
A cell is +100 on the candle its line crosses above its signal line (RSI and CCI: 9-bar average; MACD: its signal line),
-100 on a cross below, and loses 10 points per candle to a floor of +-10. Cells are averaged with chart weights
(Short D 1 / W 1 / M 1/4; Medium D 1/3 / W 1 / M 1; Long D 1/4 / W 1 / M 1).

Why it cannot work well: it measures only how long ago a line crossed, never the level; after 10 candles every cell is +-10;
the nine cells are three momentum oscillators on one price; nothing compares the stock with other stocks, so a rising
market lifts every score; Red covers -100 to 40, so 89% of cases are Red.

## Method (`apps/api/training/technical_study.py`)

Same point-in-time cases as the probability models (liquid stocks, every 5 trading days, inputs ranked among the day's
stocks). Outcome: did the stock beat the day's middle stock over 10 / 30 / 126 trading days. Judged by the mean daily rank IC
(how well the score orders stocks), how many years it was above zero, and the beat-the-middle rate of the top and bottom
fifth. Development years 2016-2021; held-out years 2022-2026, looked at once.

Candidates: **now** (stored score; its history in the study export ends before 2022, so only development years),
**levels** (the same nine indicators by level, not crossover age), **trend** (a fixed recipe: monthly RSI, 6/12-month
relative return, distance from the 52-week high, above the 200-day average, weekly DMI), **picked** (the 8 inputs with the
strongest development-years IC whose sign held in 5+ of 6 years, equal weights), **model** (the live main model, for
reference).

## Results (held-out 2022-2026; development in brackets)

| Period | Design | Rank IC | Years above 0 | Top fifth beats middle | Bottom fifth | Gap |
|---|---|---|---|---|---|---|
| 2 weeks | now | (-0.009) | (2/6) | (49.3) | (50.3) | (-1.1) |
| 2 weeks | levels | -0.006 | 1/5 | 51.0 | 50.8 | 0.2 |
| 2 weeks | trend | 0.010 | 3/5 | 50.9 | 48.6 | 2.3 |
| 2 weeks | **picked** | **0.061** | **5/5** | **54.4** | **45.1** | **9.3** |
| 2 weeks | model | 0.090 | 5/5 | 55.8 | 43.0 | 12.8 |
| 1.5 months | now | (0.011) | (4/6) | (50.7) | (49.4) | (1.4) |
| 1.5 months | levels | 0.024 | 4/5 | 52.1 | 48.0 | 4.1 |
| 1.5 months | trend | 0.021 | 2/5 | 51.4 | 48.2 | 3.2 |
| 1.5 months | **picked** | **0.051** | **5/5** | **53.7** | **46.0** | **7.7** |
| 1.5 months | model | 0.096 | 5/5 | 55.8 | 42.5 | 13.3 |
| 6 months | levels | 0.058 | 5/5 | 52.9 | 45.6 | 7.3 |
| 6 months | trend | 0.054 | 5/5 | 52.3 | 46.1 | 6.2 |
| 6 months | **picked** | **0.074** | **5/5** | **53.4** | **44.2** | **9.2** |
| 6 months | model | 0.091 | 5/5 | 55.6 | 43.8 | 11.8 |

The stored score shows no ordering at 2 weeks and almost none at 1.5 months, as the 20 Dec study found. Switching the same
nine indicators from crossover age to level helps only at 1.5 and 6 months. The 8-input "picked" recipe works in every
held-out year at every period and gets about 55-80% of the trained model's gap.

## The 8 inputs per period (sign: + higher is better, - lower is better; each ranked among the day's stocks)

| 2 weeks | 1.5 months | 6 months |
|---|---|---|
| 21-day swing size (-) | distance below 52-week high (-) | distance below 52-week high (-) |
| 63-day swing size (-) | 63-day swing size (-) | 50-day vs 200-day average (+) |
| biggest fall in the last year (-) | 21-day swing size (-) | 6-month return vs other stocks (+) |
| distance below 52-week high (-) | 12-month return vs other stocks (+) | 6-month return (+) |
| distance above 20-day average (-) | monthly RSI (+) | weekly RSI (+) |
| monthly RSI (+) | 12-month return (+) | above the 200-day average (+) |
| last 5 days' return (-) | 50-day vs 200-day average (+) | monthly MACD gap (+) |
| monthly CCI 60 (+) | monthly CCI 60 (+) | 12-month return (+) |

Plain reading: calmer stocks, stocks near their 52-week high and stocks with a strong 6-12 month trend did better than the
middle stock; over 2 weeks, stocks that had just jumped above their 20-day average or in the last 5 days tended to lag.
Some inputs come in near-duplicate pairs (6-month return and 6-month return vs others, both swing sizes); a final recipe
should keep one of each pair.

## Caveats

- This is ordering against other stocks, not "will it go up": the whole market still decides that.
- The recipe was chosen once on 2016-2021 and checked once on 2022-2026; a second round of picking on the held-out years
  would spend that check.
- It overlaps heavily with the probability scores' main model (same inputs); its value is that every part can be shown
  and explained.
- Changing the formula changes every stored technical score, the alerts that use it and the Impulse Analyzer's technical
  score on trade dates; history must be recomputed and `SCORING_VERSION` bumped.
- Survivors only (delisted stocks missing), as in all probability studies.

## Final v2 recipe check (`apps/api/training/technical_v2_study.py`)

One of each near-duplicate pair dropped (the one with the smaller development-years IC). Score = the stock's place among
the day's stocks by the plain average of its ranked ingredients, on -100 (lowest) to +100 (highest); bands as platform
rule 2. Recipes: 2 weeks `vol_21-, hi_fall_1y-, hi_gap52w-, bnc_dist20-, bnc_drop5-, m_rsi+`; 1.5 months `hi_gap52w-,
vol_63-, mom_rel252+, m_rsi+, gx_gap+`; 6 months `hi_gap52w-, gx_gap+, mom_rel126+, w_rsi+, m_macd_gap+, mom_rel252+`.

Held-out 2022-2026 (share of cases / beat the middle stock / ended higher; every stock beats the middle 50 times in 100):

| Period | Red | Amber | Green | All ended higher | Green beat Red (years) | Green > Amber > Red (years) | Rank IC |
|---|---|---|---|---|---|---|---|
| 2 weeks | 65% / 48.2 / 47.1 | 14% / 52.2 / 49.9 | 21% / 54.1 / 51.3 | 48.4 | 5/5 | 5/5 | 0.064 |
| 1.5 months | 65% / 48.1 / 48.3 | 14% / 51.7 / 51.5 | 21% / 54.4 / 53.4 | 49.8 | 5/5 | 4/5 | 0.063 |
| 6 months | 67% / 48.1 / 53.0 | 14% / 54.3 / 57.5 | 20% / 53.7 / 56.9 | 54.4 | 5/5 | 1/5 | 0.077 |

Development years 2016-2021 agree (Green beats middle 54.1 / 54.4 / 56.9, Red 47.9 / 47.9 / 47.0). For comparison the old
score's Green > Amber > Red held in 3 of 24 years at 15 days. At 6 months Amber and Green are about equal.
Rank correlation with the probability scores' main model per day: 0.70 (2 weeks), 0.60 (1.5 months), 0.58 (6 months).
The share of Green is about 20%, not 17.5%, because stocks missing an ingredient (too little history) are left out.
