"""Fixed settings of the probability-score training programme (spec/capabilities/probability-scores.md).
Changing a value here is a new programme version: it is recorded in every ledger row."""
from datetime import date

PROGRAMME_VERSION = "p2-harness-1"

# The most recent years are the one-time final exam (rule 12). Nothing at or after this date is exported or read
# by anything but the exam script, which does not exist yet and needs the owner's approval to run.
LOCK_DATE = date(2022, 1, 1)
HISTORY_FROM = date(2009, 1, 1)
NIFTY_FROM = date(2008, 1, 1)

HORIZONS = (15, 60)                  # trading days: Short, Medium (owner 2026-12-22: Long later)
TEST_YEARS = (2019, 2020, 2021)      # development walk-forward test years
SIGNAL_EVERY = 5                     # one signal date every 5 trading days (common calendar)
SIGNALS_FROM = date(2011, 1, 1)

MIN_SESSIONS = 504                   # about 2 years of prices before a stock gets a case
LIQUIDITY_FLOOR_RS = 5_000_000.0     # median daily traded value over 60 sessions (data-foundations 4a)
COST_TIERS = ((1e8, 0.0035), (1e7, 0.0055), (0.0, 0.0105))   # round-trip cost by median traded value (4b)
SPLIT_SEAM_MOVE = 0.45               # a one-day move this large is an unadjusted split: windows across it are dropped

USUAL_MOVE_DAYS = 63                 # "how much": the stock's usual move over h days = daily volatility (63 sessions) x sqrt(h)
MAX_TRAIN_ROWS = 300_000
TOO_GOOD_ACCURACY = 0.60             # owner decision 14: near or above 60% starts a leakage investigation
