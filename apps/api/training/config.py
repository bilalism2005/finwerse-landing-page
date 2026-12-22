"""Fixed settings of the probability-score training programme (spec/capabilities/probability-scores.md).
Changing a value here is a new programme version: it is recorded in every ledger row."""
from datetime import date

PROGRAMME_VERSION = "p3-horizons-1"     # p3 (2026-12-22, owner): after the exam, develop on all years to today; pick each
                                      # bucket's horizon and line method by how close the shown numbers come true

# Development reads nothing at or after LOCK_DATE (the export, walk-forward and freeze refuse it).
EXAM1_LOCK_DATE = date(2022, 1, 1)    # the first final exam (spent 2026-12-22, research/probability-final-exam.md)
LOCK_DATE = date(2026, 12, 22)        # p3: development uses everything before this; the days after it are the live trial
HISTORY_FROM = date(2009, 1, 1)
NIFTY_FROM = date(2008, 1, 1)

HORIZONS = (15, 60, 170)             # trading days: Short, Medium, Long (~8 months, middle of the 4-12 month bucket; owner 2026-12-22)
TEST_YEARS = tuple(range(2015, 2027))   # walk-forward test years (p3: 12, 2015-2026; v2: 7)
HORIZON_CANDIDATES = {"short": (5, 10, 15, 21), "medium": (30, 42, 60, 84), "long": (105, 126, 170, 210, 250)}  # trading days
SIGNAL_EVERY = 5                     # one signal date every 5 trading days (common calendar)
SIGNALS_FROM = date(2011, 1, 1)

MIN_SESSIONS = 504                   # about 2 years of prices before a stock gets a case
LIQUIDITY_FLOOR_RS = 5_000_000.0     # median daily traded value over 60 sessions (data-foundations 4a)
COST_TIERS = ((1e8, 0.0035), (1e7, 0.0055), (0.0, 0.0105))   # round-trip cost by median traded value (4b)
SPLIT_SEAM_MOVE = 0.45               # a one-day move this large is an unadjusted split: windows across it are dropped

TOUCH_PCT = {10: 0.05, 30: 0.10, 126: 0.20}   # rule 70: "rose / fell X% at some point" per length (trading days)
TOUCH_PCT_DEFAULT = 0.10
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
