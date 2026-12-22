# "Went up N in 100" as the primary number (2026-12-22)

**Owner goal:** the main number is "in similar past situations the stock went up from that price N in 100 times"; the
model's job is to recognise the situation so that N comes true as closely as possible, with as much real spread as
possible. Judged by the Brier score (mean squared gap between N said and what happened), which is exactly accuracy
(reliability) plus spread (resolution) together. Walk-forward 2015-2026, judged on 2016-2026; every number for a year is
built only from cases finished before that year. Code: `apps/api/training/rise_study.py`, strategy inputs
`apps/api/training/strategy_features.py` (point-in-time tested, `verify_strategy_features.py`). Numbers:
`research/probability-p3/rise.json`.

## Methods
- climatology: the plain past share of rises for every stock
- A today's card: rank by the beats-most model, read the past went-up share of its 13-group
- B a direct went-up model (gradient-boosted trees, today's ~100 price inputs + market inputs), its raw output
- C B corrected by its own past record (isotonic); D C + 18 strategy inputs (12-1 momentum, 5-day reversal, RSI(2),
  MAX effect, beta, idiosyncratic volatility, Amihud illiquidity, OBV slope, 200-day distance, 50/200, Minervini
  template, 52-week-low distance, gaps, close location, streaks, volatility trend, turn of month); F D tuned
- also: A with the market condition or the stock's volatility in the situation; ranking by B/D instead of the
  beats-most model; B/D/F with a one-factor pull towards the middle learned from earlier years

## Results (Brier, lower is better; "off by" = average gap between said and happened, points)
| Length | climatology | A today's card | B direct raw | C/D corrected | best other |
|---|---|---|---|---|---|
| 2 weeks | 0.2507 (off 2.6) | **0.2497 (off 1.3)**, range 42-57 | 0.2521 (off 4.4), range 30-74 | 0.2506-0.2513 | F-shrink 0.2502 |
| 1.5 months | 0.2522 (off 6.0) | **0.2512 (off 3.7)**, range 40-59 | 0.2536 (off 6.7), range 28-82 | 0.2509-0.2515 (off 6.5) | F 0.2509 |
| 6 months | 0.2578 (off 14.1) | 0.2572 (off 8.7) | **0.2499 (off 6.6)**, range 27-81 | 0.2625-0.2631 | - |

Tails of the direct model (B): 2 weeks, said 60+ (11% of cases) -> 59 went up; said 40 or less -> 46. 1.5 months, said
60+ (22%) -> 59; said 40 or less -> 48. 6 months, said 60+ (30%) -> 62; said 40 or less (15%) -> 49.

## Findings
1. At 2 weeks and 1.5 months the most accurate "went up N in 100" is today's card method. Its honest range is about
   42-57 / 40-59 (1st-99th percentile). Nothing tested spreads wider without becoming wrong at the ends.
2. Whether a stock ends higher is dominated by whether the whole market rises in the period, which no price input
   predicts reliably: even the plain average is 5-9 points off within a year at 2 weeks and 1.5 months, 16 at 6 months.
   Methods that spread wider (direct models, market state in the situation) do it by learning the market's direction
   from past years, which does not repeat.
3. The 18 classic strategy inputs added nothing measurable (D vs C), as chart patterns did not (rule 67).
4. At 6 months the raw direct model had the best Brier, with real spread on the upper side (said 60+ -> 62 went up)
   but none on the lower side (said 40 or less -> 49). Every correction built from earlier years made it worse, so its
   numbers cannot be checked before they are shown; it is a candidate for the live trial, not for the card.
5. "Beat most stocks" removes the market's swing and stays accurate to about 0.5-1 point at all three lengths.
