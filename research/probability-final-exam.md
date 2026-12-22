# Probability scores: the one-time final exam (2026-12-22)

The frozen candidates of `research/probability-v2-results.md` were judged **once** on the locked years: signal dates
from 2022-01-07 to the last date whose outcome was known on 2026-12-21 (Short to 2026-11-26, Medium to 2026-09-21,
Long to 2026-04-13). Owner approval: 2026-12-22. Code: `apps/api/training/exam.py`, rehearsed first on 2015-2021 only
(pretend lock 2020-01-01; all refusal checks passed). Pass marks and cut-offs were committed (`d0fbd0f`) before the run.
Nothing was trained on the locked years: each frozen model file scored them as it was. The rebuilt development cases
matched each candidate's frozen training set exactly (8 of 8). Every exam is a `final_exam` row in
`research/training-ledger.jsonl` and `research/training-registry.jsonl`; the full numbers are in
`research/probability-v2/final_exam.json`. These candidates cannot be examined again (rule 14).

"Beats most stocks" = the stock ends ahead of the day's middle stock. "Rank IC" = how well the score puts stocks in the
right order (0 = no better than random). "Edge" = how much more often the model's lean (score 50 or above) came true
than plain guessing in the same trend.

## 1. Result in one table (locked years 2022-2026)

| Score | Rank IC (each year) | Top fifth vs bottom fifth came true | Accuracy vs plain guessing | Edge | Marks held (of 6) | Exam label |
|---|---|---|---|---|---|---|
| Beats most stocks, 15 days | **0.092** (all 5 years positive, t 8.0) | 55.2% vs 43.2% | 53.3% vs 50.0% | 2.9 | 1,2,3,5,6 | **Medium** |
| Beats most stocks, 60 days | **0.094** (all 5, t 4.6) | 55.6% vs 43.6% | 53.5% vs 50.0% | 2.5 | 2,3,5,6 | **Medium** |
| Beats most stocks, 170 days | 0.103 (all 5, t 1.8, only ~5 separate 8-month periods) | 56.6% vs 43.7% | 54.1% vs 50.0% | 1.4 | 2,3,6 | Low |
| Beat Nifty 50, 15 days | 0.068 (all 5, t 7.5) | 47.9% vs 38.5% | 56.4% vs 56.4% | 0.0 | 2,5,6 | Low |
| Beat Nifty 50, 60 days | 0.087 (all 5, t 5.0) | 50.6% vs 40.9% | 54.1% vs 54.0% | 0.1 | 2,5,6 | Low |
| Beat Nifty 50, 170 days | 0.093 (all 5, t 1.9) | 53.4% vs 42.5% | 52.3% vs 52.4% | -1.6 | 2,3,6 | Low |
| Alternate: 15 days per stock trend | 0.091 (all 5, t 8.8) | 55.5% vs 43.4% | 53.4% | 3.1 | 1,2,3,5,6 | Medium |
| Alternate: 60 days per stock trend | 0.090 (all 5, t 4.4) | 55.6% vs 44.3% | 53.2% | 2.2 | 2,3,5,6 | Medium |

- **The ranking held on years it never saw.** Rank IC on the locked years (0.07 to 0.10) matches development (0.07 to
  0.10), and it was above zero in every locked year for every score. Top-fifth stocks earned more after costs than the
  day's average: +0.55% per 15 days, +1.37% per 60 days, +2.77% per 170 days (intervals above zero).
- **No score passed every mark, so none reaches High.** Mark 4 (holds in 70% of years and 3 of 4 market conditions)
  failed for all: the log-loss gain is small and dips below 0.5% in several years, and the top fifth's lead is under
  5 points in the volatile rising market. Rule 20: a model that misses a mark is kept and labelled, not scrapped.
- **Beat Nifty 50: right order, wrong level.** These models order stocks well but their numbers sit near the base rate
  (about 44 in 100), so their lean is no better than guessing (edge about 0) and log loss is worse than the constant
  at 60 and 170 days. Top-fifth return ahead of the Nifty after costs: 15 days +0.41% (interval -0.34 to +1.03, not
  proven), 60 days +3.16% (+1.04 to +5.03), 170 days +9.88% (+4.41 to +15.43).
- **No leakage flag:** no accuracy at or above 58%, no AUC above 0.62 (highest 0.553), no edge of 10 points.
- **Alternates:** the per-stock-trend models tie with one model for all (15 days slightly better, 60 days slightly
  worse). By the rule fixed before the run they are reported only; the one-for-all models stay the candidates.
- Shown with the score: every label is capped at Low until the live trial ends without a fail (rule 43).

## 2. The shown lines on the locked years

Each year's line was built only from cases finished before that year (development and earlier locked years).

| Line | 15 days: off by | 15 days: year error | 60 days: off by | 60 days: year error | 170 days: off by | 170 days: year error |
|---|---|---|---|---|---|---|
| Went up X in 100 (rule 58 at 15/60, rule 60 at 170) | 2.7 | 5.4 | 4.0 | 10.2 | **15.6** | **19.8** |
| Beat the Nifty 50 X in 100 | 1.8 | 2.8 | 2.7 | 7.1 | 4.0 | 10.0 |
| Beat most stocks X in 100 | 0.5 | 0.0 | 0.7 | 0.0 | 0.9 | 0.0 |

- 15 and 60 days: the up/down line behaved as in development (about 4 and 12 points off there).
- **170 days: the long-run line said about 70 in 100 every year; 58, 83, 44, 43 and 52 happened.** In 2024 and 2025
  most stocks fell over 8 months while the Nifty's long history says it usually rises. Off by 16 points, worse than in
  development (11). The up/down line at Long should not be shown as a number; the beat-most-stocks line (off by 1) is
  the honest Long line.
- The up/down lines are right about their level, not about direction: their accuracy (51.6% at 15 days) is no better
  than guessing the more common outcome. The score's real value is ordering stocks against each other.

## 3. What this means for the product (proposals, owner to decide)

1. Short and Medium "beats most stocks": usable, Medium from the exam, shown at Low during the live trial.
2. Beat Nifty 50: show only as an order ("ranked in the top fifth") or fix its level with a calibration step fitted on
   development years only (a new recipe, so it needs the live trial as its exam), not as "N in 100" from the model.
3. Long: Low; keep the beat-most-stocks line, drop the up/down number at Long (rule 60 superseded).
4. Start the live trial (rule 43): the daily job stores scores with `shadow = true`.

## Limits
- Stocks that left the market are missing (today's eligible list), as in development.
- Long has only about 5 separate 8-month periods in the locked years, so its t-values are weak however good its IC is.
- Mark 5 at the exam is read as: rank IC t above the one-sided 5% bar with a Bonferroni split over the 8 examined
  candidates (2.50); the full search replay of rule 15 was not built.
