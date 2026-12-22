# Chart patterns study (2026-12-22)

**Question (owner):** add double top/bottom, support/resistance, cup and handle, triangles, channel breakouts, flags and
more to the models, or as models of their own. Main criteria: spread and accuracy.

**Answer: they add nothing usable.** Added to today's models they change accuracy by under 0.001 IC and the spread by
under 1 point; on their own they have about half the skill and a narrower spread. They are not added to the live models.

## Method
- `apps/api/training/chart_patterns.py`: swing points from a zigzag (a swing counts only once price has moved 2 ATR away,
  so only swings already visible are used), then textbook rules (Bulkowski; Lo, Mamaysky and Wang 2000): double and triple
  bottoms/tops, head and shoulders and inverse, ascending / descending / symmetric triangles, rising and falling wedges,
  rectangles, 60-day price channels, bull and bear flags, cup and handle, support/resistance levels (distance, touches,
  breaks). A pattern is an input from its breakout day for 20 bars while price holds beyond the line; setups and
  continuous readings too. Point-in-time tested (`verify_chart_patterns.py`: values unchanged when later prices are cut,
  synthetic and 12 real stocks).
- `apps/api/training/pattern_study.py`: (1) each pattern's own past results 2016-2026; (2) the same walk-forward as the
  live models (12 test years, same folds): A today's inputs, B today's + patterns, C patterns only.
- Numbers: `research/probability-p3/patterns.json`.

## Models (out of sample 2016-2026)
| Length | Model | Rank IC | Went up, bottom 1% -> top 1% | Beat most, bottom 1% -> top 1% | Off by (went up / beat most) |
|---|---|---|---|---|---|
| 2 weeks | A today | 0.097 | 39.4 -> 55.4 | 37.5 -> 57.7 | 1.8 / 0.5 |
| | B + patterns | 0.097 | 39.7 -> 56.1 | 37.9 -> 58.4 | 1.8 / 0.5 |
| | C patterns only | 0.052 | 45.7 -> 53.2 | 46.4 -> 54.8 | 2.3 / 0.4 |
| 1.5 months | A | 0.091 | 39.8 -> 58.7 | 37.1 -> 58.6 | 3.4 / 0.6 |
| | B | 0.091 | 39.8 -> 58.8 | 37.3 -> 58.5 | 3.7 / 0.6 |
| | C | 0.047 | 45.4 -> 57.5 | 43.6 -> 56.0 | 4.4 / 0.3 |
| 6 months | A | 0.082 | 47.9 -> 62.9 | 42.0 -> 57.7 | 11.6 / 1.1 |
| | B | 0.082 | 48.1 -> 62.3 | 42.2 -> 57.1 | 11.6 / 0.7 |
| | C | 0.061 | 48.9 -> 62.5 | 43.4 -> 57.0 | 12.1 / 1.1 |

## Each pattern on its own (2 weeks; average stock: went up 49.6, beat most 50.0)
Most patterns move outcomes by under 2 points with years flipping sign. The steady effects run opposite to the textbook:
a 60-day channel breakout UP was followed by weaker results (went up 46.4, 11 of 11 years below average on beat-most),
a break DOWN by stronger ones (54.1): short-term snap-back. Against cases of the same model tenth, almost every pattern
adds about 0 points: the existing momentum, Bollinger, Donchian and 52-week-high inputs already carry this.
Cup and handle (24 cases) and bear flags (154) were too strict on daily prices; loosening them is unlikely to change the
verdict given the model results above.

## Why
Chart patterns are summaries of recent price shape; the models already see that shape through about 100 price inputs.
Over weeks to months, Indian stock moves are mostly driven by information prices do not contain yet, which is why the
next test is company results (quarterly results backfill, spec rule 66).
