# Which came first, the rise or the fall? (2027-01-02)

Owner question: can the scores card tell a trader which of its two move numbers (rise X% and fall Y% at some point,
each reached in 60 of 100 similar cases) is usually touched **first**, and show the side that comes first more often?

## Method

- Every stock-day of the walk-forward test years 2016-2026 (about 455,000 at 2 weeks, 451,000 at 1.5 months,
  427,000 at 6 months). Each case uses its **own** rise and fall numbers, predicted only from cases finished before
  its year (the move models' walk-forward predictions of 23 Dec; nothing retrained).
- From the signal-day close, each next day's high and low are checked; the first number touched is recorded:
  rise first, fall first, same day (daily bars cannot order them), or neither.
- Option A (`apps/api/training/first_study.py`): counts overall, by the card's 13 rank groups, by how lopsided the two
  numbers are, and by year; plus a rule test against today's card rule.
- Option B probe (`apps/api/training/first_probe.py`): a walk-forward model (same trees as the live models) on the
  usual inputs plus the two numbers and the rank score, predicting "rise first" stock by stock. Recorded in the ledger.

## Results

### Overall: a coin toss

| Period | Rise first | Fall first | Same day | Neither | Rise first, of decided |
|---|---|---|---|---|---|
| 2 weeks | 46.5 | 47.3 | 0.7 | 5.5 | 49.6 |
| 1.5 months | 46.3 | 48.5 | 0.1 | 5.1 | 48.9 |
| 6 months | 47.9 | 47.7 | 0.0 | 4.5 | 50.1 |

### By rank group: almost no spread

Rise first, among cases where one side came first, top 1% to bottom 1% of the day:

| Period | Top 1% | Middle (40-60%) | Bottom 1% |
|---|---|---|---|
| 2 weeks | 50.7 | 49.6 | 48.0 |
| 1.5 months | 47.9 | 49.1 | 46.8 |
| 6 months | 47.2 | 49.7 | 55.3 |

At 2 weeks and 1.5 months every group sits within 47-51. At 6 months it runs the other way from the rank: the
lowest-ranked stocks touch their rise first slightly more often (55), because they swing more.

### Rule test (2017-2026, past years only for each rate)

| Period | Rule | Shown line came true | Shown side came first | Other side came first |
|---|---|---|---|---|
| 2 weeks | today's card rule | 59.9 | 48.1 | 45.9 |
| 2 weeks | show the side that came first more often | 58.8 | 46.5 | 47.5 |
| 1.5 months | today's card rule | 60.1 | 50.4 | 44.5 |
| 1.5 months | show the side that came first more often | 56.0 | 45.7 | 49.2 |
| 6 months | today's card rule | 60.7 | 51.2 | 44.6 |
| 6 months | show the side that came first more often | 52.5 | 42.9 | 53.0 |

The "came first" rule is worse on every measure and every period. Today's rule already shows the side that came first
slightly more often than the other (by 2-7 points).

### Option B probe: a model adds little and is unsteady

| Period | Top tenth: rise first | Bottom tenth: rise first | Top tenth, lowest-highest year | Model said (top tenth) vs happened |
|---|---|---|---|---|
| 2 weeks | 51.7 | 47.3 | 38-70 | 57 vs 52 |
| 1.5 months | 50.7 | 46.0 | 31-74 | 57 vs 51 |
| 6 months | 54.9 | 44.7 | 22-84 | 58 vs 55 |

Within a day the model separates by 4-10 points, but across all days its ordering is worse than guessing (AUC 0.44-0.48),
single years swing from 22 to 84, and it overstates its own numbers by 3-6 points. Which side comes first is decided by
the whole market's direction in that period, which the inputs cannot see in advance.

## Conclusion

- "Which came first" is close to 50/50 for every group and period. Shown on the card it would read like "rise first 49 in
  100", which tells a trader nothing and could be misread as a timing signal.
- Do not change the rise/fall rule: the "came first" rule made the shown line come true less often (by 1-8 points).
- Do not build Option B: a per-stock model separates only a little, is not stable year to year, and overstates itself.
- If a timing idea is wanted later, the one place with some signal is 6 months for the lowest-ranked stocks (55 rise first);
  too small and too unsteady to show today.
