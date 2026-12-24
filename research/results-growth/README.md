# Results-growth study (2026-12-24)

Step 2 of spec rule 65g / 66: do company results (from the `quarterly_results` backfill) make the scores-card
model rank stocks better?

## What was tested

Eight inputs, each counted only from the day after the result was filed (point in time):

- sales growth vs the same quarter last year
- profit growth vs the same quarter last year
- EPS growth vs the same quarter last year
- profit margin, and its change vs last year
- whether profit growth sped up vs the quarter before
- surprise (this quarter's EPS change vs the company's usual EPS change, last 8 quarters)
- days since the result

Consolidated figures were used when a company has at least 8 consolidated quarters, otherwise standalone. A result older
than 200 days was treated as missing. Each input was ranked among the stocks of the same date, like every other input.

Same cases, same walk-forward (`training/evaluate.walk_forward`) and same tree settings; only the inputs differ.
The labels were "beats the day's middle stock" (xs) and "beats the Nifty 50" (beat) at 15, 60 and 170 trading days.
Every run was written to `research/training-ledger.jsonl` before its result was read (studies `results-growth-1`, `results-growth-2`).

Coverage (share of cases with a result): 2020 56%, 2021-2026 85-95%. Machine-readable results start in mid-2018.

## Results (rank IC averaged over dates; higher = better ordering)

Test 1: trained on all years from 2011, tested 2020-2026 (`results.json`)

| Label | Days | Without results | With results |
|---|---|---|---|
| xs | 15 | 0.0880 | 0.0886 |
| xs | 60 | 0.0716 | 0.0678 |
| xs | 170 | 0.0600 | 0.0470 |
| beat | 15 | 0.0624 | 0.0601 |
| beat | 60 | 0.0752 | 0.0707 |
| beat | 170 | 0.0578 | 0.0437 |

Test 2: trained only on cases from 2018-07 (when results exist), tested 2021-2026 (`results2.json`)

| Label | Days | Without results | With results |
|---|---|---|---|
| xs | 15 | 0.0763 | 0.0772 |
| xs | 60 | 0.0486 | 0.0478 |
| xs | 170 | 0.0370 | 0.0345 |
| beat | 15 | 0.0464 | 0.0465 |
| beat | 60 | 0.0464 | 0.0438 |
| beat | 170 | 0.0344 | 0.0359 |

On their own the inputs do line up with later returns (2020-2026, rank IC with the later return): sales growth 0.036 at
15 days (t 4.7) and 0.052 at 60 days (t 3.3); surprise 0.033 (t 4.6) and 0.045 (t 3.5). That is about as strong as the
52-week-high input the model already uses (-0.045 / -0.056).

## Conclusion

No usable gain. The results carry information, but the price-based inputs already hold it (prices move when results
come out), so adding them changes the model's ordering by less than the year-to-year noise, and makes the longer
periods slightly worse. Training only on the years with results does not change that, and it makes the model weaker
overall (less history). The results inputs are **not added** to the live models.

The backfilled history stays useful for showing results to users (for example in Ask AI or on the stock screen) and
for a later try with a different recipe (for example a separate results-only score, or results around the filing date only).

Files: `study.py` (the study), `export_q.py` (read-only export of the parsed results), `results.json`, `results2.json`.
The scripts read and write their files in the current folder; they import `apps/api` by a repo-relative path.

Backfill state on 2026-12-24: 2,079 stocks, about 89,860 parsed filings. A retry of the 272 failed filings recovered
only a handful; NSE returns "Not Found" for the rest (the files are gone).
