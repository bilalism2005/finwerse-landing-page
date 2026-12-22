# Which move row to show: rise or fall (2026-12-23)

Owner: show one row (rose / fell at some point, the size reached in 60 of 100 cases, with its past accuracy). The rank
decides (top half of the day's stocks: rise; bottom half: fall), with an override when one row's chance (its past
accuracy) is clearly higher. Lookup over every stock-day 2016-2026 (walk-forward predictions of `training/move_study.py`):
for each gap, how often the override was right (the shown direction really had the bigger move).

| Override | 10 days | 30 days | 126 days |
|---|---|---|---|
| bottom-half stock shown the RISE, rise chance higher by 7+ | 0.7% of stock-days, right 58 | 2.2%, right 54 | 28.6%, right 56 |
| top-half stock shown the FALL, fall chance higher by 7+ | 1.7%, right 48 | 1.3%, right 35 | 5.0%, right 33 |
| rank only: top half, rise row | right 54.4 | right 56.8 | right 61.1 |
| rank only: bottom half, fall row | right 48.5 | right 46.6 | right 42.4 |

Gaps of 0-5 points override too often (right about 50-53 for the rise override); the fall override is wrong 52-75
times in 100 at every gap from 0 to 15. Chosen: one-sided, 7 points (`PROFIT_OVERRIDE_PTS` in
`apps/mobile/src/probability/lines.ts`). Note: even for bottom-half stocks the biggest fall beat the biggest rise only
42-49 times in 100, so the fall row's own past-accuracy line carries the honest caveat.
