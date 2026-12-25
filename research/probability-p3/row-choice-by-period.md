# Rise or fall row: should the 7-point rule differ by period? (2026-12-25)

Owner question: the card shows the rise row for a stock in the top half of the day's rank and the fall row for the bottom
half, unless the bottom-half stock's rise reading came true 7+ points more often than its fall reading. Should the 7 be
different for 2 weeks, 1.5 months and 6 months, or should any other part of the rule change?

Method (`apps/api/training/row_choice_study.py`, numbers in `row-choice-by-period.json`): the walk-forward predictions of
23 Dec (each stock-day predicted only from cases finished before its year; nothing retrained). Each row's "accuracy" was
rebuilt the way the card builds it, from earlier years only. Settings were chosen on 2016-2021 and then checked once on
2022-2026. Tried: the bottom share that shows the fall row (30, 40, 50, 60, 70%) and the gap (0, 3, 5, 7, 10, 12, 15,
20 points, or never). Note: 2022-2026 are the locked exam years and the 23 Dec table already used them, so this check is
a second look at those years, not a clean exam.

Two ways a shown row is judged:
- **Bigger move**: the side shown really had the bigger move (highest rise against deepest fall in the period).
- **Claim came true**: the shown "rose / fell at least X%" really happened (what the card's accuracy number reports).

## Result (2022-2026, the years not used to choose)

| Period | Rule | Bigger move right | Claim came true | Fall row shown |
|---|---|---|---|---|
| 2 weeks | today's rule (half, 7) | 50.7 | 60.0 | 42% |
| 2 weeks | best gap for this period | 7 again: no change | | |
| 2 weeks | best of any setting (bottom 30%, gap 12) | 51.8 | 59.7 | 29% |
| 1.5 months | today's rule (half, 7) | 50.8 | 58.8 | 29% |
| 1.5 months | best gap on 2016-2021 (3) | 50.2 (worse) | 57.7 | 20% |
| 1.5 months | best of any setting (bottom 30%, gap 12) | 52.7 | 58.7 | 27% |
| 6 months | today's rule (half, 7) | 52.3 | 58.4 | 24% |
| 6 months | best gap for this period | 7 again: no change | | |
| 6 months | best of any setting (bottom 40%, never override) | 54.0 | 57.9 | 40% |
| all | always the rise row | 51.5 / 53.2 / 58.7 | 58.3 / 57.4 / 59.6 | 0% |

## What it means

1. **A different 7 for each period does not help.** For 2 weeks and 6 months the best gap is 7 already. For 1.5 months
   the gap that looked best on 2016-2021 (3) did worse on 2022-2026. Keep 7 for all three.
2. **Moving where the "bottom" starts helps a little: 1 to 2 points.** A 30% cut with a 12-point gap for 2 weeks and 1.5
   months, and a 40% cut with no switch for 6 months. That is small next to how much one year differs from another
   (single years range from about 46 to 60), and part of it comes from showing the fall row less often.
3. **The card's own accuracy number hardly moves (57-60 in every rule).** Each row's "came true" is honest whichever row
   is shown, so the choice of row changes which side the user sees, not how true the shown number is.
4. **The fall row is the weaker statement.** When it is shown, the fall really was the bigger move only 36-50 times in
   100. Showing the rise row always is the most "accurate" on bigger move, because prices drift up over time, but it
   would hide the risk side for weak stocks.

## Recommendation (owner to decide)

- Keep today's rule: half-way cut, 7 points, the same for all three periods. The gains found are small and not stable
  enough to be worth a rule that differs by period.
- If fewer fall rows is wanted for weak stocks, the one change with support is "bottom 30% shows the fall row" for 2 weeks
  and 1.5 months. It needs the live trial to confirm before it ships.
- Keep the fall row's wording plain about what it is: the risk side, with its own accuracy shown.
