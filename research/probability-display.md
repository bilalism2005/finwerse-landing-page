# Probability scores p3: what the shown lines say at 10, 30 and 126 days (2026-12-22)

Out-of-sample walk-forward scores 2016-2026 (`training/display_study.py`, numbers in `research/probability-p3/display.json`).
"Off by" = how far each fifth's number was from what happened, when built only from earlier finished cases.

| Line, by fifth of the score (bottom ... top) | 10 days | 30 days | 126 days |
|---|---|---|---|
| Beat the Nifty 50 (after costs) | 39 / 42 / 43 / 45 / 47 (all 43), off 0.8 | 40 / 43 / 44 / 46 / 49 (all 45), off 2.3 | 42 / 45 / 46 / 48 / 51 (all 46), off 6.6 |
| Beats most stocks | 43 / 48 / 51 / 53 / 56, off 0.5 | 44 / 48 / 51 / 52 / 56, off 0.8 | 45 / 48 / 50 / 52 / 56, off 1.0 |
| Went up | 45 / 48 / 50 / 51 / 54, off 1.7 | 47 / 50 / 52 / 54 / 56, off 3.8 | 51 / 54 / 55 / 57 / 60, off 11.8 |
| Went up by more than the usual move | 14 ... 19, off 1.1 | 15 ... 22, off 2.5 | 21 ... 28, off 8.0 |
| Fell by more than the usual move | 12 ... 12 | 11 ... 11 | 9 ... 8 |
| Usual loss when it fell | -5.2% ... -3.5% | -8.9% ... -6.7% | -17.4% ... -13.6% |
| Usual gain when it rose | 5.6% ... 4.4% | 10.2% ... 9.2% | 25.0% ... 22.4% |

The median usual move is 7.7% (10 days), 13.3% (30) and 27.4% (126). Top-scored stocks get more big rises and smaller
losses, not bigger gains: the score picks steadier stocks. Owner decision 2026-12-22: spec rule 62.
