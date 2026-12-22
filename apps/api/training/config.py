"""Fixed settings of the probability-score training programme (spec/capabilities/probability-scores.md).
Changing a value here is a new programme version: it is recorded in every ledger row."""
from datetime import date

PROGRAMME_VERSION = "p2-harness-2"      # v2 (2026-12-22): relative label, ranked features, 7 test years, IC, track record

# The most recent years are the one-time final exam (rule 12). Nothing at or after this date is exported or read
# by anything but the exam script, which does not exist yet and needs the owner's approval to run.
LOCK_DATE = date(2022, 1, 1)
HISTORY_FROM = date(2009, 1, 1)
NIFTY_FROM = date(2008, 1, 1)

HORIZONS = (15, 60, 170)             # trading days: Short, Medium, Long (~8 months, middle of the 4-12 month bucket; owner 2026-12-22)
TEST_YEARS = (2015, 2016, 2017, 2018, 2019, 2020, 2021)   # development walk-forward test years (v2: 7, was 3)
SIGNAL_EVERY = 5                     # one signal date every 5 trading days (common calendar)
SIGNALS_FROM = date(2011, 1, 1)

MIN_SESSIONS = 504                   # about 2 years of prices before a stock gets a case
LIQUIDITY_FLOOR_RS = 5_000_000.0     # median daily traded value over 60 sessions (data-foundations 4a)
COST_TIERS = ((1e8, 0.0035), (1e7, 0.0055), (0.0, 0.0105))   # round-trip cost by median traded value (4b)
SPLIT_SEAM_MOVE = 0.45               # a one-day move this large is an unadjusted split: windows across it are dropped

USUAL_MOVE_DAYS = 63                 # "how much": the stock's usual move over h days = daily volatility (63 sessions) x sqrt(h)
MAX_TRAIN_ROWS = 300_000
TOO_GOOD_ACCURACY = 0.60             # owner decision 14: near or above 60% starts a leakage investigation
RAW_FEATURE_PREFIXES = ("mkt_", "sea_")   # same for every stock on a date: kept raw; all other features are ranked per date
TRACK_RECORD_YEARS = 2                # the shown chance = what happened to similar scores in the last 2 finished years
# Final-exam settings (O11 accepted as proposed; fixed 2026-12-22 BEFORE the exam was run, recorded in its ledger rows)
LEAKAGE_REVIEW_ACCURACY = 0.58       # rule 16d: at or above this accuracy, or AUC above LEAKAGE_REVIEW_AUC, the candidate is held
LEAKAGE_REVIEW_AUC = 0.62
LEAKAGE_REVIEW_EDGE_PP = 10.0        # ...or an edge over plain guessing of 10 points or more
CONFIDENCE_HIGH_EDGE_PP = 5.0        # rule 49: High = at least 5 points better than plain guessing (and all marks hold)
CONFIDENCE_MEDIUM_EDGE_PP = 2.0      # Medium = 2 to 5 points
CONFIDENCE_MIN_CASES = 100           # fewer independent cases = Low
MIN_INDEPENDENT_CASES = 30           # mark 4: a year or condition needs this many independent cases to count
MARK1_LOGLOSS_GAIN_PCT = 0.5         # mark 1
MARK3_TOP_FIFTH_PTS = 5.0            # mark 3
MARK4_YEAR_SHARE = 0.70              # mark 4: years where marks 1 and 3 hold
MARK4_CONDITIONS = 3                 # ...and at least 3 of the 4 market conditions
ORDER_STEP_TOLERANCE_PTS = 1.0       # mark 2: no step down between fifths larger than this
EXAM_ONE_SIDED_ALPHA = 0.05          # mark 5 at the exam: IC t above the one-sided bar, Bonferroni over the examined candidates
TUNE_GRID = ({"max_depth": 3, "learning_rate": 0.05}, {"max_depth": 3, "learning_rate": 0.1},
             {"max_depth": 6, "learning_rate": 0.05}, {"max_depth": 6, "learning_rate": 0.1})
