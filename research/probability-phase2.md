# Probability scores, Phase 2 development results (2026-12-22)

**Status:** models trained and compared on the development years; one candidate frozen per score and period.
**Not done:** the one-time final exam on the locked years (2022 onwards) needs the owner's approval; the live trial and the
app work follow it. Nothing here is shown to users.

## How it was done

- **Data:** 1,175 stocks with at least 2 years of prices and Rs 50 lakh median daily trading, daily prices 2009-2021
  adjusted for applied splits and bonuses; a signal date every 5 trading days from 2011. Survivors only (companies that
  were delisted are missing), which flatters every result a little.
- **Scores trained (owner decisions 2026-12-22):** chance the price is higher (rise) or lower (fall) than today's close
  after 15 and 60 trading days, and chance of beating the Nifty 50 after costs.
- **Testing:** walk-forward. For each of 2019, 2020 and 2021 the models learn only from cases whose outcome was known
  before that year began, then are scored on that year. 2022 onwards was never read (the code refuses it).
- **Measure:** "points" = how many more times in 100 the model's top fifth did what the score says than the average stock
  on the same day. Comparing on the same day removes the market's own up and down.
- **Luck checks:** every family was also trained on answers scrambled among stocks of the same day; the "luck bar" is the
  best scrambled result for that score. A planted leak (the answer itself) was caught every time.
- **Tries:** every attempt is logged before its result is read: `research/training-ledger.jsonl`.

## 1. Each strategy family alone (points)

| Family | Rise 15 | Fall 15 | Beat 15 | Rise 60 | Fall 60 | Beat 60 |
|---|---|---|---|---|---|---|
| Crossovers (MACD, RSI, CCI on day, week, month) | +1.9 | +2.4 | +2.8 | +1.5 | +0.8 | +1.7 |
| Trend strength (DMI, ADX, averages) | +1.5 | +1.5 | +2.3 | +0.1 | +1.2 | +2.7 |
| Momentum (1-12 month returns, vs Nifty) | +3.0 | +2.3 | +3.3 | +2.6 | +3.4 | **+5.2** |
| 52-week high and size of the last fall | +2.4 | +2.6 | +2.4 | +3.0 | +2.5 | +3.7 |
| Volatility | +1.7 | +3.1 | +1.0 | +2.1 | +3.1 | +2.2 |
| Breakouts and volume | +0.9 | +1.8 | +0.8 | +1.2 | +1.0 | +1.1 |
| Candle patterns (Marubozu, Engulfing, Hammer, star, doji) | +0.1 | -0.1 | +0.2 | +0.6 | +0.9 | +0.6 |
| Bounce back (oversold; Short only) | +0.6 | +2.0 | +0.6 | | | |
| Luck bar (best scrambled) | 0.5 | 1.5 | 0.6 | 0.2 | 2.5 | 1.1 |

Candle patterns on their own carry nothing. Crossovers are steady at 15 days (about +2 to +3 in every year) and weak at 60.
Momentum is the strongest family, above all for beating the Nifty over 60 days.

## 2. Ways of building one score (points; by year 2019 / 2020 / 2021)

| Method | Rise 15 | Fall 15 | Beat 15 | Rise 60 | Fall 60 | Beat 60 |
|---|---|---|---|---|---|---|
| All families in one model | +2.5 | +3.4 | +3.5 | **+3.2** (3.9/1.4/4.7) | **+3.5** (4.1/1.6/5.3) | +2.3 |
| Combined, fixed blend (equal average) | **+3.7** (4.6/3.7/2.7) | **+3.8** (4.7/3.1/3.6) | **+3.4** (3.3/3.3/3.7) | +3.2 | +3.3 | +4.4 |
| Combined, recent winner | +2.2 | +1.6 | +2.2 | +3.0 | +1.8 | +4.4 |
| Combined, best family per market condition | +2.7 | +2.9 | +1.9 | +2.8 | +2.3 | +4.3 |
| One model per stock condition (bull / bear / sideways) | +2.7 | +3.4 | +2.8 | +2.8 | +3.3 | +2.9 |
| One model per Nifty condition | +2.4 | +2.9 | +2.6 | +3.5 | +3.8 | +3.1 |
| One model per size group | +2.8 | +3.9 | +3.3 | +2.1 | +3.0 | +1.5 |
| Logistic instead of trees (all families) | +2.7 | +3.5 | +3.1 | +3.3 | +4.1 (6.2/0.5/6.1) | +2.8 |
| Momentum alone | +3.0 | +2.3 | +3.3 | +2.6 | +3.4 | **+5.2** (7.5/2.3/6.1) |
| One-line rule: near the 52-week high | +2.5 | +2.5 | +2.1 | +3.4 (8.6/-0.4/1.8) | +2.7 | +3.4 |
| **Today's technical score** | **-1.0** | **-0.8** | **-0.4** | **-0.3** | **-0.5** | **+0.4** |

- **Today's technical score has no edge at all** on the same cases; every trained method beats it.
- Splitting by market condition (the owner's bullish / bearish / sideways idea) did not beat one model trained on all
  conditions, whether the condition came from the stock's own slope or from the Nifty's.
- **Single-stock models** (rule 9: at least 100 independent past cases and a 1% better log-loss on the previous year) were
  possible only at 15 days (no stock has 100 independent 60-day cases). 85-145 stocks qualified each year, and the result
  got worse: rise +2.7 to +2.4, fall +3.3 to +2.9, beat +2.8 to +2.5. Group models stay.

## 3. Frozen candidates (one per score and period; first choice, by ranking only; see section 4)

Chosen for the highest and steadiest development result; each beats its luck bar and today's score.

| Score | Candidate | Development result | Every year above zero |
|---|---|---|---|
| Rise, 15 days | Fixed blend of the 8 families | +3.7 points | yes |
| Fall, 15 days | Fixed blend of the 8 families | +3.8 | yes |
| Beat Nifty, 15 days | Fixed blend of the 8 families | +3.4 | yes |
| Rise, 60 days | All families in one model | +3.2 | yes |
| Fall, 60 days | All families in one model | +3.5 | yes |
| Beat Nifty, 60 days | Momentum family | +5.2 | yes |

The models are saved with their exact settings (registry: `research/training-registry.jsonl`; files kept locally,
not in the repository). At 60 days the one-line 52-week rule is close (rise +3.4, but -0.4 in 2020); the frozen models
are steadier, but not clearly stronger.

## 4. All three tests (added 2026-12-22, replaces the choice in section 3)

Ranking alone does not show whether a score's number can be trusted. Every saved run was re-marked (no retraining):

- **Accuracy:** right or wrong at "more likely than not", against plain guessing (always the more common answer of that year).
- **Calibration:** when the model says about X in 100, did about X happen? The gap is the average distance in points.
- **Ranking:** the model's top fifth against all stocks on the same days.

| Score | Candidate | Accuracy vs guessing | Calibration gap | Ranking (top fifth vs all, out of 100) |
|---|---|---|---|---|
| Rise, 15 days | Momentum | 53.8% vs 52.7% | 1.9 | 55.5 vs 52.7 |
| Fall, 15 days | Momentum | 53.9% vs 52.9% | 1.9 | 49.3 vs 47.1 |
| Beat Nifty, 15 days | Momentum | 56.1% vs 56.1% | 1.2 | 47.1 vs 43.9 |
| Rise, 60 days | All families | 53.6% vs 60.6% | 10.0 | 63.9 vs 60.6 |
| Fall, 60 days | All families | 53.6% vs 60.6% | 10.1 | 43.1 vs 39.4 |
| Beat Nifty, 60 days | Momentum | **54.1% vs 52.8%** | **2.4** | **52.2 vs 47.2** |

- **Only the momentum models beat plain guessing on accuracy**, and only by about 1 point; every other family is at or
  below guessing. The 15-day blend of section 3 has no probability of its own (it averages ranks), so the 15-day
  candidates are now the momentum models.
- **Beat Nifty over 60 days with momentum passes all three tests.** It is the strongest result of the programme.
- **The 60-day rise and fall models fail accuracy and calibration.** Their order is right, but their level is off: in
  2019-2021 more stocks rose than in the training years, so every number is about 8-10 points too low (it says 36-64 in
  100; 58-69 happened). A shown 60-day rise or fall figure therefore has to come from the track record of similar past
  cases, not from the model's number.
- Calibration of the 15-day momentum models is good (gap under 2 points).

## What this means in plain words

- The trained scores are right about 3 to 5 more times in 100 than an average stock, every year tested. Today's score is
  not better than chance.
- That is a real but modest edge. It is not yet the strong model the owner is aiming for; the biggest likely gains are
  in data we do not store the history of: company results, market cap, shareholding and flows (parked by the owner).
- The money side is less clear: extra returns are small and their ranges include zero for most scores.

## Waiting for the owner

1. **Approve the final exam:** run the six frozen candidates once on 2022 to today. It cannot be repeated.
2. After the exam: the confidence labels (High / Medium / Low), the track record ("right N in 10", "N of 100 similar
   cases"), the live trial (scores shown as Low confidence), then the app and the pull request for Sai.

## Not done

Long (170 days); company results, market cap and flow history; delisted companies; the owner's 15-minute and 3-hour
steps; the formal max-of-N permutation penalty (the luck bar above is its simpler stand-in: the best of the scrambled runs).
