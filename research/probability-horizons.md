# Probability scores p3: which length for Short, Medium and Long (2026-12-22)

Owner, 2026-12-22: the lengths are not fixed; pick them by how good the shown numbers are, accuracy first (a call
must come true more often than plain guessing), then the gap between top and bottom stocks, then how far off.
Method: rolling walk-forward 2015-2026 (each year trained and its numbers built only from cases finished before it),
one model per length (`training/horizon_search.py`, table `training/horizon_table.py`; full numbers in
`research/probability-p3/`). Plain guessing = always call what most earlier cases did.

| Length (trading days) | Beats most stocks: right / guess | top vs bottom tenth gap | off by | Went up: right / guess | off by | Beat Nifty: right / guess |
|---|---|---|---|---|---|---|
| 3 | 53.4 / 50 | 14 | 0.4 | 52.4 / 51.3 | 1.0 | 60.3 / 60.3 |
| 5 | 53.5 / 50 | 15 | 0.2 | 52.1 / 50.6 | 1.0 | 58.8 / 58.8 |
| 10 | 53.5 / 50 | 15 | 0.4 | 51.6 / 48.2 | 1.6 | 57.0 / 57.1 |
| 15 | 53.3 / 50 | 14 | 0.2 | 51.3 / 48.7 | 2.1 | 56.3 / 56.4 |
| 21 | 53.5 / 50 | 15 | 0.4 | 51.5 / 49.0 | 2.3 | 55.4 / 55.9 |
| 30 | 53.2 / 50 | 15 | 0.3 | 50.1 / 47.6 | 3.4 | 54.7 / 55.3 |
| 42 | 53.1 / 50 | 14 | 0.6 | 50.7 / 48.9 | 4.3 | 53.6 / 55.0 |
| 60 | 53.0 / 50 | 13 | 1.0 | 50.4 / 47.5 | 5.1 | 52.8 / 51.4 |
| 84 | 52.5 / 50 | 13 | 1.3 | 49.8 / 47.4 | 8.2 | 50.8 / 50.8 |
| 105 | 52.9 / 50 | 13 | 1.0 | 49.4 / 46.1 | 8.2 | 50.5 / 50.4 |
| 126 | 52.9 / 50 | 14 | 1.0 | 49.2 / 46.3 | 9.2 | 51.1 / 50.0 |
| 170 | 53.1 / 50 | 12 | 1.3 | 48.1 / 45.8 | 11.9 | 48.8 / 49.3 |
| 210 | 52.8 / 50 | 13 | 0.8 | 49.1 / 45.4 | 13.2 | 48.0 / 48.3 |
| 250 | 52.6 / 50 | 12 | 1.0 | 48.3 / 46.1 | 14.7 | 46.8 / 47.5 |
| 300 | 50.7 / 50 | 8 | 1.5 | 51.5 / 53.6 | 14.3 | 45.7 / 45.1 |

Findings:
- **Beats most stocks** is the real edge: right about 53 in 100 against 50 at every length from 3 to 250 days, a
  12-15 point gap between the top and bottom tenth, numbers within about 1 point. It fades at 300 days.
- **Went up** beats plain guessing by 1-4 points, but from about 1.5 months its calls are right less than half the time
  and its number drifts 5-15 points off: the market's direction decides it, not the stock.
- **Beat the Nifty 50** as a number is never better than plain guessing (the order still separates stocks by about
  10 points), so it is shown as a rank, not as "N in 100".
- Ways of building the numbers: all earlier years (B) was best or tied almost everywhere; for "went up" past 3 months
  the mix with the Nifty's long-run level was less off but still poor.

Recommendation (owner to decide): Short 10 days, Medium 30 days, Long 126 days; "went up" shown for Short and Medium
only; beat the Nifty shown as a rank only.
