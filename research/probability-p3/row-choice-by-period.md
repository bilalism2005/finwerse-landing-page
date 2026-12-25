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

## Owner's rule: "if either side's accuracy is 60%+, show the side with the higher accuracy" (2026-12-25)

Same data and split. Otherwise (and on a tie) today's rule. Bars tried: 55, 58, 60, 62, 65, and no bar at all.
Numbers on 2022-2026 (bigger move right / claim came true / fall row shown / share of stock-days that change row):

| Period | Today's rule | Bar 60 | Bar 65 | Always the higher accuracy |
|---|---|---|---|---|
| 2 weeks | 50.7 / 60.0 / 42% | 49.4 / 60.5 / 54% / 15% change | 50.6 / 60.2 / 44% / 2% change | 50.1 / 59.9 / 22% |
| 1.5 months | 50.8 / 58.8 / 29% | 49.2 / 59.5 / 31% / 19% change | 49.6 / 59.1 / 35% / 7% change | 48.5 / 57.9 / 21% |
| 6 months | 52.3 / 58.4 / 24% | 50.0 / 60.0 / 29% / 20% change | 50.4 / 59.4 / 29% / 6% change | 48.4 / 60.1 / 34% |

What it means:
- The shown number comes true slightly more often (+0.5 to +1.6 points at bar 60), but the side shown is the bigger move
  less often (-1.3 to -2.3 points). The two measures pull apart.
- Why: the accuracy is measured per size of move, and a smaller claimed move is easier to reach. Choosing the side with
  the higher accuracy mostly chooses the smaller, safer claim (Reliance 1.5 months: fall 4.6% at 65% against rise 5.7% at
  58%), not the side that tells more about the stock.
- At 6 months the rule is unstable: on 2016-2021 its worst year was right only 24 times in 100 (today's rule: 44).
- Recommendation: do not adopt. Bar 65 is nearly today's rule (2-7% of stock-days change) and adds nothing measurable.

## Judged only by "came true" (owner 2026-12-25: if the card says "at least 3.4%, 58 in 100", how often did it really happen?)

"Card said" = the accuracy the card would show for the row picked (built from earlier years only); "came true" = how often
the shown claim really happened. Today's rule vs "60%+: show the side with the higher accuracy".

| Period | Years | Today: said / came true / worst year | Bar 60: said / came true / worst year |
|---|---|---|---|
| 2 weeks | 2016-21 | 60.0 / 59.7 / 53.3 | 60.7 / 59.1 / 49.9 |
| 2 weeks | 2022-26 | 58.4 / 60.0 / 54.4 | 58.8 / 60.5 / 52.9 |
| 1.5 months | 2016-21 | 59.7 / 59.7 / 49.7 | 61.4 / 61.6 / 53.7 |
| 1.5 months | 2022-26 | 59.4 / 58.8 / 57.8 | 60.4 / 59.5 / 57.7 |
| 6 months | 2016-21 | 54.9 / 58.3 / 47.0 | 63.2 / 59.2 / 48.3 |
| 6 months | 2022-26 | 60.1 / 58.4 / 51.4 | 61.6 / 60.0 / 51.2 |

- 1.5 months: better on both sets of years (+1.9 and +0.7), the card's number stays honest (within 1 point), the worst year
  is better or the same. Supported.
- 6 months: better on both (+0.9 and +1.6), but on 2016-21 the card would say 63 while 59 came true (4 points too high).
  Supported with that caveat.
- 2 weeks: worse on 2016-21 (-0.6, worst year 50 vs 53), slightly better on 2022-26 (+0.5). Not supported: keep today's rule.

## Full grid, judged by "came true" (owner 2026-12-25)

Tried every split (bottom 20% to 80% shows the fall row), every bottom switch (fall -> rise when the rise accuracy is higher
by 0, 3, 5, 7, 10, 12, 15, 20 points, or never) and every top switch (rise -> fall, same gaps). 567 settings per period,
chosen on 2016-2021 (the card's number had to stay within 2 points of what came true, and the worst year could not drop by
more than 1 point), then checked once on 2022-2026. Full numbers: `row-choice-grid.json`.

| Period | Rule | 2016-21 came true | 2022-26 came true | Days that change |
|---|---|---|---|---|
| 2 weeks | today (split 50%, bottom switch 7, no top switch) | 59.7 | 60.0 | |
| 2 weeks | best: split 40%, bottom switch 7, top switch at any gap | 60.0 | 60.7 | 22% |
| 1.5 months | today | 59.7 | 58.8 | |
| 1.5 months | grid best: split 80%, bottom switch 0, top switch 10 | 62.6 | 57.8 (worse) | 29% |
| 1.5 months | earlier "60%+: higher accuracy" rule | 61.6 | 59.5 | 19% |
| 6 months | today | 58.3 | 58.4 | |
| 6 months | best: split 80%, show rise only when its accuracy is at least the fall's, no top switch | 59.6 | 60.2 | 21% |

- 2 weeks: a small gain on both sets of years (+0.4, +0.8).
- 1.5 months: the grid's best did worse on the new years, so it was luck on the old years. The earlier "60%+" rule held up.
- 6 months: a gain on both (+1.4, +1.8), and the card's number stays within about 1 point of what came true.
- All gains are 2 points or less, and 567 settings were tried per period, so some of the gain may be luck even after the
  2022-2026 check. The live trial should confirm before anything ships.
