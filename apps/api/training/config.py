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
TUNE_GRID = ({"max_depth": 3, "learning_rate": 0.05}, {"max_depth": 3, "learning_rate": 0.1},
             {"max_depth": 6, "learning_rate": 0.05}, {"max_depth": 6, "learning_rate": 0.1})
