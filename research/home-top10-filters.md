# Home screen top 10: three filters tested (2027-01-02)

Owner proposal: replace the home screen's top 10 (today sorted by the overall score) with a filter of (1) highest rise %,
(2) highest rise came true, (3) highest difference between rise and fall came true, ties broken by rank.

Method (`apps/api/training/top10_study.py`): the walk-forward predictions of 23 Dec (move models and main model, each
predicted only from cases finished before its year; came-true rates from earlier years only, by size band as the card
shows). Every 5 trading days 2017-2026 each filter picks its 10 stocks per period; outcomes close to close, no costs.
Reference: the top 10 by rank alone, and all stocks. About 490 dates per period.

| Period | List | Avg return | Median | Ended higher | Beat Nifty 50 | Reached its rise no. | Reached its fall no. | Years avg return beat Nifty | Worst / best year vs Nifty |
|---|---|---|---|---|---|---|---|---|---|
| 2 weeks | all stocks | 0.74% | -0.08% | 49.4 | 46.1 | 58.6 | 58.5 | 7/10 | -1.2 / +1.2 |
| 2 weeks | 1 highest rise % | 1.40% | -0.28% | 48.8 | 47.0 | 61.5 | 63.1 | 7/10 | -1.1 / +5.0 |
| 2 weeks | 2 highest rise came true | 0.97% | 0.46% | 55.0 | 50.4 | 58.8 | 51.0 | 9/10 | -0.1 / +1.5 |
| 2 weeks | 3 highest came-true gap | 1.09% | 0.02% | 50.1 | 47.3 | 63.1 | 56.6 | 6/10 | -0.8 / +1.8 |
| 2 weeks | top 10 by rank | 1.49% | 0.71% | 55.4 | 51.7 | 59.7 | 55.1 | 10/10 | +0.1 / +2.0 |
| 1.5 months | all stocks | 2.27% | 0.40% | 51.3 | 46.2 | 58.2 | 57.9 | 7/10 | -3.7 / +4.1 |
| 1.5 months | 1 | 4.52% | 0.61% | 51.3 | 47.4 | 60.5 | 63.1 | 7/10 | -4.3 / +13.5 |
| 1.5 months | 2 | 2.72% | 1.88% | 58.3 | 51.9 | 59.3 | 52.0 | 8/10 | -0.1 / +5.3 |
| 1.5 months | 3 | 2.40% | 0.44% | 51.3 | 46.5 | 63.0 | 53.9 | 7/10 | -3.9 / +5.0 |
| 1.5 months | top 10 by rank | 3.84% | 2.30% | 58.3 | 53.5 | 59.0 | 56.8 | 9/10 | -2.0 / +6.7 |
| 6 months | all stocks | 10.21% | 2.89% | 54.1 | 46.6 | 60.0 | 56.4 | 7/10 | -13.8 / +18.5 |
| 6 months | 1 | 18.65% | 5.43% | 55.7 | 49.7 | 60.9 | 60.3 | 8/10 | -13.8 / +41.3 |
| 6 months | 2 | 7.91% | 5.07% | 61.1 | 49.5 | 62.5 | 53.5 | 6/10 | -7.9 / +11.1 |
| 6 months | 3 | 9.45% | 1.29% | 51.6 | 43.1 | 67.2 | 51.5 | 6/10 | -14.2 / +24.9 |
| 6 months | top 10 by rank | 12.46% | 7.21% | 62.3 | 53.4 | 58.7 | 58.3 | 9/10 | -6.5 / +17.3 |

Nifty 50 average over the same windows: 0.51% / 1.54% / 5.97%.

Reading:
- **1 (highest rise %)** picks the jumpiest stocks (shown rise about 6% / 12% / 26%). A few big winners lift the average,
  but the median and "ended higher" are about the same as all stocks, they hit their fall number more often (63 in 100),
  and single years swing widely.
- **2 (highest rise came true)** picks calm stocks with small rise numbers (3% / 6% / 13%). Came-true rates are per size
  band, so on about 99% of dates more than ten stocks tie and the rank decides; the list is effectively "calm stocks
  ordered by rank". Steadiest list: ended higher 55 / 58 / 61, fewer falls hit, smaller returns.
- **3 (gap)** adds little over all stocks, and at 6 months beat the Nifty only 43 in 100.
- **Top 10 by rank** was the best or joint best on ended higher, beat the Nifty and median return at every period, and its
  average return beat the Nifty in 10 / 9 / 9 of 10 years.
