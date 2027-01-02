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

## Redo as a chart score of the stock itself (owner 2027-01-02: "keep it technical; high positive = good, high negative = big losses from here")

The ranked recipes above turned the score into a second model; the owner asked for a technical chart reading instead.

**Step 1, every element on its own** (`apps/api/training/technical_elements_study.py`): about 75 raw technical elements
(RSI, CCI 20/60, MACD, DMI/ADX, averages, 52-week high, stretch, Bollinger, Donchian, breakouts, volume, rate of change,
swings, the Nifty's chart), each cut into ten zones on 2016-2021 and followed by what the stock itself did next.
Findings: most daily oscillators are near copies (daily RSI, CCI 20, CCI 60, Bollinger %B, channel position, distance from
the 20-day average: Spearman 0.9 or more; the same on the weekly and monthly charts; the 7 and 9 averages 0.92). The
Nifty's own chart moves "ended higher" the most, but its direction flipped between 2016-2021 and 2022-2026, so it is not
put into a stock's score.

**Step 2, the score** (`apps/api/training/technical_v3_study.py`): six elements per period, one per near-duplicate group,
chosen because their zones pointed the same way in both year sets (so 2022-2026 was looked at when choosing them; the live
check is the clean test). Each zone gets points from 2016-2021: (zone ended-higher share - all) + (all big-fall share -
zone big-fall share). Score = sum of points / S x 100, capped at +-100 (S = 99th percentile on 2016-2021). No ranking
against other stocks. Big fall / big rise = the lowest low / highest high at least one usual move from the start.

| Period | Elements |
|---|---|
| Short | stretch above 20-day average, last 5 days' move, weekly CCI 60, monthly CCI 20, weekly ADX, 3-month move |
| Medium | bars since weekly CCI 20 crossed up, weekly CCI 60, 12-month move, weekly ADX, daily DMI, stretch above 50-day average |
| Long | 50-day vs 200-day average, weekly RSI, monthly MACD gap, bars since monthly CCI 20 crossed up, 21/252-day volume, biggest fall in the last year |

Held-out 2022-2026 (share of cases / ended higher / median return / big fall at some point):

| Score | Short (2 weeks) | Medium (1.5 months) | Long (6 months) |
|---|---|---|---|
| -100 to -60 | 15% / 44.5 / -0.7% / 32.6 | 16% / 45.9 / -1.1% / 32.3 | (none) |
| -60 to -20 | 26% / 47.6 / -0.4% / 30.3 | 30% / 50.5 / +0.1% / 28.0 | 16% / 44.0 / -3.5% / 30.3 |
| -20 to +20 | 28% / 49.4 / -0.1% / 28.6 | 31% / 52.6 / +0.8% / 25.7 | 43% / 53.0 / +1.9% / 22.0 |
| +20 to +60 | 25% / 50.0 / 0.0% / 26.0 | 20% / 52.3 / +0.9% / 24.9 | 36% / 59.2 / +7.4% / 13.8 |
| +60 to +100 | 6% / 50.2 / +0.1% / 25.9 | 4% / 54.0 / +1.7% / 25.6 | 5% / 60.6 / +9.1% / 9.8 |
| all cases | 48.4 / -0.2% / 28.8 | 49.8 / 0.0% / 27.6 | 54.5 / +2.9% / 21.4 |

The old score in the same ranges (2016-2021, Short): -100 to -60 ended higher 52.0, +60 to +100 47.4 (the wrong way round).

Years 2016-2026 where the +20-and-above group beat the below -20 group: Short 7/11 ended higher, 9/11 fewer big falls;
Medium 8/11 and 8/11; Long 9/11 and 11/11.

With platform rule 2's bands (Red below 40) 83-90% of stocks are Red on this score, because it centres on 0. A score whose
sign means something needs bands around 0 (owner decision).

## Step 3: a scale where the ends stand out (`apps/api/training/technical_v4_scale.py`)

Owner: "60 doesn't sound nice but 80+ does, and -80 as well." Same elements and points; the raw value is placed on the
FIXED distribution of all 2016-2021 readings (not a ranking against the day's stocks): score = 200 x share of past
readings at or below it - 100. So +80 and above = the top 10% of past readings, -80 and below = the bottom 10%. A 0-100
version is (score + 100) / 2 and carries the same information.

Held-out 2022-2026 (share / ended higher / median return / big fall at some point):

| Score | Short | Medium | Long |
|---|---|---|---|
| -100 to -80 | 14% / 44.3 / -0.7% / 32.7 | 14% / 45.7 / -1.1% / 32.6 | 13% / 43.0 / -4.0% / 31.2 |
| -80 to -40 | 24% / 47.4 / -0.4% / 30.4 | 24% / 49.8 / 0.0% / 28.7 | 24% / 49.8 / -0.1% / 25.1 |
| -40 to 0 | 21% / 49.0 / -0.1% / 29.2 | 21% / 52.2 / +0.7% / 26.5 | 23% / 55.7 / +3.8% / 19.3 |
| 0 to 40 | 18% / 50.0 / 0.0% / 27.6 | 18% / 52.6 / +0.8% / 25.2 | 23% / 57.5 / +5.8% / 15.0 |
| 40 to 80 | 17% / 49.8 / 0.0% / 25.7 | 16% / 52.6 / +1.0% / 24.7 | 15% / 62.6 / +10.4% / 11.3 |
| 80 to 100 | 8% / 50.1 / 0.0% / 25.6 | 7% / 52.4 / +1.0% / 25.5 | 2% / 57.6 / +7.1% / 10.4 |
| all | 48.4 / -0.2% / 28.8 | 49.8 / 0.0% / 27.6 | 54.5 / +2.9% / 21.4 |

Year by year 2016-2026, +80 and above against -80 and below: Short ended higher 7/11, fewer big falls 11/11; Medium 9/11
and 8/11; Long 7/10 and 9/10.

Reading: **-80 and below stands out at every period** (fewer rises, lower median, about a third hit a big fall). The top
does not: at Short and Medium everything above 0 behaves about the same, and at Long the top group is best from +40 on,
with +80 and above no better than +40 to +80 on 2022-2026 (it was on 2016-2021: 74.9 against 66.9 ended higher). These
chart elements warn of trouble much better than they point to extra gains.

## Step 4: upside chart setups (`apps/api/training/technical_upside_study.py`)

Ten yes/no setups of the stock's own chart (breakout to a 55-day high on 1.5x volume, near the 52-week high after a tight
60-day range, fresh golden cross, Bollinger squeeze broken upward, trend lined up on daily/weekly/monthly with weekly ADX
25+, dip below daily RSI 40 in an uptrend, fresh monthly MACD cross-up, weekly RSI 55-70 and rising, bull flag, cup). A setup
was added only if on 2016-2021 it lifted both "ended higher" and "big rise" by 2+ points (Short: 2 setups, Medium: none,
Long: 6).

Held-out 2022-2026, setups alone (ended higher / median return, against all cases 48.4 / 49.8 / 54.5): most setups sit within
about 2 points of all cases at Short and Medium. The clearest at Long: near the high after a tight range 65.6 / +7.9%
(but big falls 21.5, about average), trend lined up 58.7 / +6.8% with big falls 15.6, fresh monthly MACD cross-up 56.7 / +4.6%.
Breakouts on volume did not stand out (Short 48.8).

Score +80 and above, held out, before / after adding the setups: Short 50.1 / 50.9 ended higher, Medium 52.4 / 52.4
(nothing added), Long 57.6 / 59.7 (2.2% / 2.6% of cases). The -80 and below group is unchanged.

Conclusion: classic upside setups lift the top by about 1-2 points at most. On this data, chart readings warn of trouble
(fewer rises, lower median, about a third hit a big fall) far better than they point to extra gains; the top end stays
close to "fewer big falls than usual", except at Long where +40 and above is followed by clearly more rises.
