"""Pure price-adjustment logic for corporate actions (spec/capabilities/price-adjustment.md).

pandas / numpy / stdlib only: no database, no network. The NSE fetch and the DB writes live in
services/corporate_actions_sync.py; the batch wiring is a later stage.

Stored candles are a raw/adjusted MIX (Angel One adjusts history retroactively), so an adjustment
is anchored on the observed jump ("seam") in the stored candles, never on the NSE ex-date alone.
Evaluation is stateless on the stored candles (rule 10): the same inputs always give the same
outputs, and a series that has already been adjusted evaluates to `no_seam`.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

# ---------------------------------------------------------------- constants (one place)
# Open Decision 6: starting values, named code constants (not env vars).
SEAM_WINDOW_DAYS = 30            # calendar days each side of the ex-date
SEAM_TOLERANCE = 0.08            # relative; ONLY for a seam within SEAM_TOL_NEAR_DAYS of the ex-date
SEAM_TOL_NEAR_DAYS = 1           # calendar days |seam_date - ex_date| that count as "near"
SEAM_TOLERANCE_FAR = 0.03        # relative; any seam farther from the ex-date must be nearly exact
SEAM_AFTER_EX_MAX_DAYS = 2       # a seam more than this many days AFTER the ex-date is rejected
MIN_ADJUST_IMPACT_LN = 0.15      # |ln(expected_factor)| below this (factor above ~0.861) is never applied: mild_factor
SEAM_MAX_GAP_DAYS = 5            # continuity gate: calendar days between the seam pair t-1 and t
VOLUME_FLAG_BAND = (0.5, 2.0)    # volume ratio outside these multiples of 1/factor is FLAGGED, never blocks
VOLUME_INCONSISTENT_WARN_SHARE = 0.5   # WARNING when flagged groups exceed this share of applied groups
PERSIST_CANDLES = 5              # gate (iv)
VOLUME_MEDIAN_CANDLES = 5        # candles each side of the seam for the volume medians
UNEXPLAINED_DOWN = -0.40         # one-day close move that no row explains
UNEXPLAINED_UP = 0.60
DETECTOR_RECENT_CANDLES = 30     # daily scan depth; None = full history (backfill)
NSE_LOOKBACK_DAYS = 90
NSE_FUTURE_DAYS = 30             # announced future ex-dates (rule 23)
NSE_ROWS_WARN_RATIO = 0.5
NSE_MALFORMED_MAX_SHARE = 0.01    # more malformed NSE rows than this share fails the sync loudly
QUARANTINE_WARN_NEW = 25

IST = "Asia/Kolkata"
UNEXPLAINED_SUBJECT = "unexplained one-day move"

# action_type
SPLIT, BONUS, OTHER, UNEXPLAINED = "split", "bonus", "other", "unexplained"
# status
APPLIED, NO_SEAM, QUARANTINED, IGNORED = "applied", "no_seam", "quarantined", "ignored"
# reason
NO_MATCHING_SEAM = "no_matching_seam"
AMBIGUOUS_SEAM = "ambiguous_seam"
GAP_IN_CANDLES = "gap_in_candles"
SEAM_AFTER_EX_DATE = "seam_after_ex_date"
MILD_FACTOR = "mild_factor"
NOT_PERSISTENT = "not_persistent"
AWAITING_PERSISTENCE = "awaiting_persistence"
UNSUPPORTED_TYPE = "unsupported_type"
UNPARSEABLE_SUBJECT = "unparseable_subject"
UNEXPLAINED_MOVE = "unexplained_move"
DUPLICATE = "duplicate"
BEFORE_FIRST_CANDLE = "before_first_candle"

# Statuses whose rows "cover" a big move for the detector (rule 20): a quarantined/ignored row
# whose event date (seam_date, else ex_date) is within SEAM_MAX_GAP_DAYS of the move. `no_seam`
# rows never cover (they would hide the very move that failed to match).
COVERING_STATUSES = (QUARANTINED, IGNORED)

PRICE_COLUMNS = ("open", "high", "low", "close")
CANDLE_COLUMNS = ("open", "high", "low", "close", "volume")


# ---------------------------------------------------------------- NSE subject parser (rules 1, 4)
@dataclass(frozen=True)
class Classification:
    """`store=False`: not a price notice (dividend, AGM, interest...), never stored.
    `reason is None` and `expected_factor` set: an adjusting split/bonus/face-value action.
    Otherwise stored as `quarantined` with `reason` (unsupported_type / unparseable_subject)."""
    store: bool
    action_type: Optional[str] = None
    expected_factor: Optional[float] = None
    reason: Optional[str] = None

    @property
    def adjusting(self) -> bool:
        return self.store and self.reason is None and self.expected_factor is not None


_OTHER_RE = re.compile(
    r"de-?merger|merger|amalgamation|scheme of|sheme of|arrangement|arangement|reconstruction|"
    r"\brights?\b|buy[\s-]?back|capital reduction|redemption"
)
_BONUS_KW_RE = re.compile(r"bonus")
_BONUS_RE = re.compile(r"bonus\s*-?\s*(\d+)\s*:\s*(\d+)")
_FV_KW_RE = re.compile(r"split|splt|sub-?\s*division|face value|\bfv\b|consolidation")
_FV_RE = re.compile(
    r"fr(?:om|m)\s*r[se]\.?\s*(\d+(?:\.\d+)?)\s*(?:/-)?\s*(?:per\s*share)?\s*to\s*r[se]\.?\s*(\d+(?:\.\d+)?)"
)
# Plain notices that never move our stored prices. NSE subjects are full of typos
# ("Annual General Meeing", "Interim Divdend"), hence the loose patterns.
_NON_PRICE_RE = re.compile(
    r"dividend|divdend|dividned|\bdiv\b|\bint div|interest|interst|nterest|distribution|distributn|"
    r"\bgeneral\b|\bgemeral\b|\bgenral\b|\bmeet\w*|\bmeing\b|\bmeting\b|\bmeteing\b|\bmeetin\b|"
    r"book clos|annual clos|\bagm\b|\begm\b|return of capital|return on capital|capital repayment|"
    r"principal|\bordinary\b|\boridinary\b"
)


def normalize_subject(subject: str) -> str:
    return re.sub(r"\s+", " ", subject or "").strip()


def bonus_factor(a: int, b: int) -> Optional[float]:
    """'Bonus a:b' = a new shares per b held; pre-seam prices x b/(a+b) (rule 1)."""
    if a <= 0 or b <= 0:
        return None
    return b / (a + b)


def face_value_factor(old: float, new: float) -> Optional[float]:
    """'From Rs X to Rs Y' -> Y/X; a consolidation (new > old) gives a value above 1."""
    if old <= 0 or new <= 0 or old == new:
        return None
    return new / old


def classify_subject(subject: str) -> Classification:
    s = normalize_subject(subject).lower()
    if not s:
        return Classification(store=False)
    if _OTHER_RE.search(s):
        return Classification(True, OTHER, None, UNSUPPORTED_TYPE)

    bonus_kw = bool(_BONUS_KW_RE.search(s))
    fv_kw = bool(_FV_KW_RE.search(s))
    if bonus_kw or fv_kw:
        factors: List[float] = []
        ok = True
        if bonus_kw:
            matches = _BONUS_RE.findall(s)
            if not matches:
                ok = False
            for a, b in matches:
                f = bonus_factor(int(a), int(b))
                if f is None:
                    ok = False
                else:
                    factors.append(f)
        if fv_kw:
            matches = _FV_RE.findall(s)
            if not matches:
                ok = False
            for old, new in matches:
                f = face_value_factor(float(old), float(new))
                if f is None:
                    ok = False
                else:
                    factors.append(f)
        # A bonus with a face-value change in one subject is stored as 'split'; either way
        # the row's factor is the product of its components.
        action_type = SPLIT if fv_kw else BONUS
        if not ok or not factors:
            return Classification(True, action_type, None, UNPARSEABLE_SUBJECT)
        return Classification(True, action_type, float(np.prod(factors)), None)

    if _NON_PRICE_RE.search(s):
        return Classification(store=False)
    return Classification(True, OTHER, None, UNSUPPORTED_TYPE)


# ---------------------------------------------------------------- candles and adjustment (rules 6, 12-15)
def candles_to_ist_frame(rows: Iterable[Sequence]) -> pd.DataFrame:
    """rows: (timestamp, open, high, low, close, volume). Stored timestamps are UTC instants of
    IST midnight (18:30 UTC the previous day); naive timestamps are taken as UTC. Returns a frame
    indexed by the IST trading date (naive midnight), sorted, one row per date (last wins)."""
    df = pd.DataFrame(list(rows), columns=["date", *CANDLE_COLUMNS])
    if df.empty:
        out = df.drop(columns="date")
        out.index = pd.DatetimeIndex([], name="date")
        return out.astype(float)
    ts = pd.to_datetime(df["date"], utc=True).dt.tz_convert(IST).dt.tz_localize(None).dt.normalize()
    df = df.drop(columns="date")
    df.index = pd.DatetimeIndex(ts, name="date")
    for col in CANDLE_COLUMNS:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df


@dataclass(frozen=True)
class AppliedGroup:
    seam_date: date
    factor: float
    ex_date: Optional[date] = None   # NSE ex-date; only the PE rescale (rule 16) needs it


def adjust_ohlcv(candles: pd.DataFrame, groups: Sequence[AppliedGroup]) -> pd.DataFrame:
    """Adjusted OHLCV. For a candle dated d, cum(d) = product of factors of groups with
    seam_date > d; prices x cum, volume / cum. No groups -> the input object itself (no copy,
    rule 14). Never mutates `candles`; no rounding (rules 13, 15)."""
    if not groups or len(candles) == 0:
        return candles
    cum = np.ones(len(candles), dtype="float64")
    idx = candles.index.values.astype("datetime64[D]")
    for g in groups:
        cum[idx < np.datetime64(g.seam_date)] *= g.factor
    out = candles.copy()
    for col in PRICE_COLUMNS:
        out[col] = candles[col].to_numpy(dtype="float64") * cum
    out["volume"] = candles["volume"].to_numpy(dtype="float64") / cum
    return out


def ist_trading_dates(values) -> np.ndarray:
    """datetime64[D] IST trading dates of stored timestamps (UTC instants of IST midnight;
    naive values are taken as UTC), the same conversion as candles_to_ist_frame."""
    ts = pd.to_datetime(pd.Series(list(values)), utc=True)
    return ts.dt.tz_convert(IST).dt.tz_localize(None).dt.normalize().to_numpy().astype("datetime64[D]")


def cumulative_factors(dates: np.ndarray, groups: Sequence[AppliedGroup]) -> np.ndarray:
    """cum(d) per candle (rule 12): product of factors of groups with seam_date > d."""
    cum = np.ones(len(dates), dtype="float64")
    for g in groups:
        cum[dates < np.datetime64(g.seam_date)] *= g.factor
    return cum


def adjust_candle_rows(rows: Sequence[Sequence], groups: Sequence[AppliedGroup]) -> Sequence[Sequence]:
    """Adjusted copy of (date, open, high, low, close, volume) rows (the shape tail_mode loads).
    No groups -> the same object (identity). Dates keep their stored form."""
    if not groups or len(rows) == 0:
        return rows
    cum = cumulative_factors(ist_trading_dates([r[0] for r in rows]), groups)
    return [(r[0], r[1] * c, r[2] * c, r[3] * c, r[4] * c, (r[5] / c) if r[5] is not None else None)
            for r, c in zip(rows, cum)]


def adjust_frame(df: pd.DataFrame, groups: Sequence[AppliedGroup]) -> pd.DataFrame:
    """Same for a frame with a 'date' column (Safety's recent-candles frame). No groups -> same object."""
    if not groups or len(df) == 0:
        return df
    cum = cumulative_factors(ist_trading_dates(df["date"]), groups)
    out = df.copy()
    for col in PRICE_COLUMNS:
        out[col] = df[col].to_numpy(dtype="float64") * cum
    out["volume"] = df["volume"].to_numpy(dtype="float64") / cum
    return out


def pe_rescale_factor(groups: Sequence[AppliedGroup], fundamentals_updated: date, latest_candle: date) -> float:
    """F of rule 16: product of applied factors whose NSE ex-date is after the fundamentals
    refresh date and on or before the latest candle date (the real ex-date, not seam_date)."""
    f = 1.0
    for g in groups:
        if g.ex_date is not None and fundamentals_updated < g.ex_date <= latest_candle:
            f *= g.factor
    return f


# ---------------------------------------------------------------- evaluation (rules 5, 7-11)
@dataclass(frozen=True)
class ActionRow:
    """One NSE row as the evaluator sees it (stored rows are re-classified from `subject`)."""
    ex_date: date
    action_type: str
    subject: str
    expected_factor: Optional[float] = None
    parse_reason: Optional[str] = None   # unsupported_type / unparseable_subject, else None

    @property
    def adjusting(self) -> bool:
        return self.action_type in (SPLIT, BONUS) and self.expected_factor is not None and self.parse_reason is None

    @staticmethod
    def from_subject(ex_date: date, subject: str) -> Optional["ActionRow"]:
        c = classify_subject(subject)
        if not c.store:
            return None
        return ActionRow(ex_date, c.action_type, normalize_subject(subject), c.expected_factor, c.reason)


@dataclass(frozen=True)
class RowResult:
    status: str
    reason: Optional[str] = None
    seam_date: Optional[date] = None
    observed_price_ratio: Optional[float] = None
    observed_volume_ratio: Optional[float] = None
    applied_factor: Optional[float] = None
    volume_unusable: bool = False
    volume_inconsistent: bool = False   # evidence flag only (rule 8); never changes the status


@dataclass(frozen=True)
class GroupResult:
    ex_date: date
    row_indices: Tuple[int, ...]
    expected_factor: float
    result: RowResult


@dataclass
class StockEvaluation:
    rows: List[RowResult]
    groups: List[GroupResult] = field(default_factory=list)

    def applied_groups(self) -> List[AppliedGroup]:
        return [AppliedGroup(g.result.seam_date, g.result.applied_factor, g.ex_date)
                for g in self.groups if g.result.status == APPLIED]


def _as_day(d: date) -> np.datetime64:
    return np.datetime64(d, "D")


def _seam_candidates(dates, close, ex_date: date, factor: float):
    """(valid, late): positions t (candle on the post-seam basis) whose close ratio to the previous
    stored candle matches `factor`, for candles dated within SEAM_WINDOW_DAYS of ex_date.

    valid: seam at most SEAM_AFTER_EX_MAX_DAYS after the ex-date, within SEAM_TOLERANCE when
    |seam - ex| <= SEAM_TOL_NEAR_DAYS, else within the tighter SEAM_TOLERANCE_FAR.
    late: seam more than SEAM_AFTER_EX_MAX_DAYS after the ex-date, looked for at SEAM_TOLERANCE only
    so the lookalike can be rejected (quarantined seam_after_ex_date) instead of passing silently."""
    if len(close) < 2:
        return [], []
    lo = _as_day(ex_date - timedelta(days=SEAM_WINDOW_DAYS))
    hi = _as_day(ex_date + timedelta(days=SEAM_WINDOW_DAYS))
    prev, cur = close[:-1], close[1:]
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = cur / prev
    seam = dates[1:]
    in_window = (seam >= lo) & (seam <= hi)
    valid_px = np.isfinite(ratio) & (prev > 0) & (cur > 0)
    err = np.abs(ratio / factor - 1.0)
    offset = (seam - _as_day(ex_date)) / np.timedelta64(1, "D")      # + = after the ex-date
    near = np.abs(offset) <= SEAM_TOL_NEAR_DAYS
    late = offset > SEAM_AFTER_EX_MAX_DAYS
    ok = in_window & valid_px
    valid_m = ok & ~late & np.where(near, err <= SEAM_TOLERANCE, err <= SEAM_TOLERANCE_FAR)
    late_m = ok & late & (err <= SEAM_TOLERANCE)
    return ([(int(i) + 1, float(ratio[i])) for i in np.flatnonzero(valid_m)],
            [(int(i) + 1, float(ratio[i])) for i in np.flatnonzero(late_m)])


def _volume_evidence(volume, t: int, factor: float) -> Tuple[Optional[float], bool, bool]:
    """(observed ratio or None, volume_unusable, volume_inconsistent). Evidence only (rule 8):
    medians of up to VOLUME_MEDIAN_CANDLES nonzero volumes after / before the seam."""
    post = volume[t:t + VOLUME_MEDIAN_CANDLES]
    pre = volume[max(0, t - VOLUME_MEDIAN_CANDLES):t]
    post = post[np.isfinite(post) & (post > 0)]
    pre = pre[np.isfinite(pre) & (pre > 0)]
    if len(post) == 0 or len(pre) == 0:
        return None, True, False
    ratio = float(np.median(post) / np.median(pre))
    expected = 1.0 / factor
    flagged = not (VOLUME_FLAG_BAND[0] * expected <= ratio <= VOLUME_FLAG_BAND[1] * expected)
    return ratio, False, flagged


def _persistence_gate(close, t: int, factor: float) -> Optional[bool]:
    """gate (iv). None = fewer than PERSIST_CANDLES candles from the seam (awaiting)."""
    post = close[t:t + PERSIST_CANDLES]
    if len(post) < PERSIST_CANDLES:
        return None
    m = float(np.median(post) / close[t - 1])
    if not (m > 0 and math.isfinite(m)):
        return False
    return abs(math.log(m) - math.log(factor)) < abs(math.log(m))


def evaluate_stock(candles: pd.DataFrame, rows: Sequence[ActionRow]) -> StockEvaluation:
    """Evaluate every NSE row of one stock against its stored candles (IST-date indexed frame).

    Pure function of (candles, rows); never reads previous results (rule 10). Returns one
    RowResult per input row, in order, plus the per-group results."""
    n = len(rows)
    results: List[Optional[RowResult]] = [None] * n
    first = candles.index[0].date() if len(candles) else None

    seen = set()
    for i, row in enumerate(rows):
        key = (row.ex_date, row.action_type, normalize_subject(row.subject).lower())
        if key in seen:
            results[i] = RowResult(IGNORED, DUPLICATE)
        seen.add(key)
    for i, row in enumerate(rows):
        if results[i] is None and (first is None or row.ex_date < first):
            results[i] = RowResult(IGNORED, BEFORE_FIRST_CANDLE)
    for i, row in enumerate(rows):
        if results[i] is None and not row.adjusting and row.parse_reason is not None:
            results[i] = RowResult(QUARANTINED, row.parse_reason)
        elif results[i] is None and not row.adjusting:
            results[i] = RowResult(QUARANTINED, UNSUPPORTED_TYPE)

    by_date: Dict[date, List[int]] = defaultdict(list)
    for i, row in enumerate(rows):
        if results[i] is None:
            by_date[row.ex_date].append(i)

    dates = candles.index.values.astype("datetime64[D]") if len(candles) else np.array([], dtype="datetime64[D]")
    close = candles["close"].to_numpy(dtype="float64") if len(candles) else np.array([])
    volume = candles["volume"].to_numpy(dtype="float64") if len(candles) else np.array([])

    groups: List[GroupResult] = []
    found: Dict[date, Optional[Tuple[int, float]]] = {}
    factors: Dict[date, float] = {}
    for ex_date, idxs in sorted(by_date.items()):
        poisoned = any(
            rows[j].parse_reason == UNPARSEABLE_SUBJECT
            for j in range(n) if rows[j].ex_date == ex_date
        )
        factor = float(np.prod([rows[i].expected_factor for i in idxs]))
        factors[ex_date] = factor
        if poisoned:
            groups.append(GroupResult(ex_date, tuple(idxs), factor, RowResult(QUARANTINED, UNPARSEABLE_SUBJECT)))
            continue
        if abs(math.log(factor)) < MIN_ADJUST_IMPACT_LN:
            # Too close to 1: the seam cannot be told from an ordinary bad day, so never apply (no seam search).
            groups.append(GroupResult(ex_date, tuple(idxs), factor, RowResult(QUARANTINED, MILD_FACTOR)))
            continue
        cands, late = _seam_candidates(dates, close, ex_date, factor)
        if not cands and late:
            # A provider only adjusts history retroactively: a lookalike AFTER the action is something else.
            seam_date = candles.index[late[0][0]].date() if len(late) == 1 else None
            ratio = late[0][1] if len(late) == 1 else None
            groups.append(GroupResult(ex_date, tuple(idxs), factor, RowResult(QUARANTINED, SEAM_AFTER_EX_DATE, seam_date, ratio)))
        elif not cands:
            groups.append(GroupResult(ex_date, tuple(idxs), factor, RowResult(NO_SEAM, NO_MATCHING_SEAM)))
        elif len(cands) > 1:
            groups.append(GroupResult(ex_date, tuple(idxs), factor, RowResult(QUARANTINED, AMBIGUOUS_SEAM)))
        else:
            found[ex_date] = cands[0]

    # Two groups resolving to the same seam candle would double-adjust one jump.
    seam_users: Dict[int, List[date]] = defaultdict(list)
    for ex_date, (t, _) in found.items():
        seam_users[t].append(ex_date)
    for ex_date, (t, ratio) in sorted(found.items()):
        idxs = tuple(by_date[ex_date])
        factor = factors[ex_date]
        seam_date = candles.index[t].date()
        if len(seam_users[t]) > 1:
            res = RowResult(QUARANTINED, AMBIGUOUS_SEAM, seam_date, ratio)
            groups.append(GroupResult(ex_date, idxs, factor, res))
            continue
        vol_ratio, unusable, flagged = _volume_evidence(volume, t, factor)
        ev = dict(volume_unusable=unusable, volume_inconsistent=flagged)
        gap_days = int((dates[t] - dates[t - 1]) / np.timedelta64(1, "D"))
        if gap_days > SEAM_MAX_GAP_DAYS:
            res = RowResult(QUARANTINED, GAP_IN_CANDLES, seam_date, ratio, vol_ratio, **ev)
        else:
            persists = _persistence_gate(close, t, factor)
            if persists is None:
                res = RowResult(QUARANTINED, AWAITING_PERSISTENCE, seam_date, ratio, vol_ratio, **ev)
            elif not persists:
                res = RowResult(QUARANTINED, NOT_PERSISTENT, seam_date, ratio, vol_ratio, **ev)
            else:
                res = RowResult(APPLIED, None, seam_date, ratio, vol_ratio, factor, **ev)
        groups.append(GroupResult(ex_date, idxs, factor, res))

    groups.sort(key=lambda g: g.ex_date)
    for g in groups:
        for i in g.row_indices:
            results[i] = g.result
    return StockEvaluation([r for r in results], groups)


# ---------------------------------------------------------------- unexplained-move detector (rule 20)
@dataclass(frozen=True)
class Move:
    move_date: date
    price_ratio: float


@dataclass(frozen=True)
class DetectedAction:
    """A `source='detected'` row: always quarantined, never applied."""
    ex_date: date
    seam_date: date
    observed_price_ratio: float
    action_type: str = UNEXPLAINED
    subject: str = UNEXPLAINED_SUBJECT
    status: str = QUARANTINED
    reason: str = UNEXPLAINED_MOVE


def covering_dates(rows: Sequence[ActionRow], results: Sequence[RowResult],
                   detected_dates: Iterable[date] = ()) -> List[date]:
    """Event dates (seam_date, else ex_date) of rows that cover a big move: quarantined/ignored
    rows (COVERING_STATUSES) plus the move dates of already-existing detector rows."""
    out = [res.seam_date or r.ex_date for r, res in zip(rows, results) if res.status in COVERING_STATUSES]
    out.extend(detected_dates)
    return out


def find_unexplained_moves(adjusted: pd.DataFrame, covered_by: Sequence[date],
                           scan_last: Optional[int] = DETECTOR_RECENT_CANDLES) -> List[Move]:
    """One-day close-to-close moves of the (adjusted) series beyond UNEXPLAINED_DOWN/UP that no
    covering event date lies within SEAM_MAX_GAP_DAYS of. scan_last = number of most recent candles
    whose move is examined (None = whole history)."""
    if len(adjusted) < 2:
        return []
    close = adjusted["close"].to_numpy(dtype="float64")
    with np.errstate(divide="ignore", invalid="ignore"):
        move = close[1:] / close[:-1] - 1.0
    valid = np.isfinite(move) & (close[:-1] > 0)
    big = valid & ((move < UNEXPLAINED_DOWN) | (move > UNEXPLAINED_UP))
    positions = np.flatnonzero(big) + 1
    if scan_last is not None:
        positions = positions[positions >= len(close) - scan_last]
    cover = [np.datetime64(d, "D") for d in covered_by]
    dates = adjusted.index.values.astype("datetime64[D]")
    window = np.timedelta64(SEAM_MAX_GAP_DAYS, "D")
    out = []
    for t in positions:
        if any(abs(dates[t] - c) <= window for c in cover):
            continue
        out.append(Move(adjusted.index[t].date(), float(close[t] / close[t - 1])))
    return out


def detect_unexplained(adjusted: pd.DataFrame, covered_by: Sequence[date],
                       scan_last: Optional[int] = DETECTOR_RECENT_CANDLES) -> List[DetectedAction]:
    """Detector rows for uncovered moves. Rows created in this call do not cover each other, so
    every uncovered move gets its own row; on the next run each covers itself (idempotent)."""
    return [DetectedAction(m.move_date, m.move_date, m.price_ratio)
            for m in find_unexplained_moves(adjusted, covered_by, scan_last)]


def count_uncovered_moves(adjusted: pd.DataFrame, covered_by: Sequence[date]) -> int:
    """`unexplained_open` building block: full-history moves no row covers (must be 0)."""
    return len(find_unexplained_moves(adjusted, covered_by, scan_last=None))


# ---------------------------------------------------------------- quarantine -> training exclusion (rule 21)
def quarantine_event_dates(rows: Sequence[ActionRow], results: Sequence[RowResult],
                           detected: Sequence[DetectedAction] = ()) -> List[date]:
    """Event dates (seam_date, else ex_date) of every quarantined row of one stock; the training
    pipeline must drop samples whose feature lookback or label horizon contains one."""
    out = {(res.seam_date or row.ex_date) for row, res in zip(rows, results) if res.status == QUARANTINED}
    out.update(d.seam_date for d in detected)
    return sorted(out)


def window_touches_quarantine(event_dates: Sequence[date], start: date, end: date) -> bool:
    return any(start <= d <= end for d in event_dates)


# ---------------------------------------------------------------- ADJUSTMENT_SUMMARY (rules 24-25)
@dataclass
class AdjustmentStats:
    nse_rows_fetched: int = 0
    nse_rows_new: int = 0
    nse_rows_malformed: int = 0       # skipped rows missing symbol/exDate/subject (tolerated up to NSE_MALFORMED_MAX_SHARE)
    nse_rows_stored_class: int = 0    # fetched rows of the stored classes (split/bonus/other) for symbols we hold:
                                      # the like-for-like side of the NSE_ROWS_WARN_RATIO check
    nse_symbols_unmatched: int = 0
    groups_applied: int = 0
    groups_no_seam: int = 0
    groups_quarantined: Dict[str, int] = field(default_factory=dict)   # reason -> count
    groups_ignored: int = 0
    volume_unusable: int = 0
    volume_inconsistent_applied: int = 0
    unexplained_open: int = 0
    stocks_rescored: int = 0
    new_quarantines: int = 0   # this run; drives the QUARANTINE_WARN_NEW warning only

    def add_group(self, result: RowResult) -> None:
        if result.status == APPLIED:
            self.groups_applied += 1
        elif result.status == NO_SEAM:
            self.groups_no_seam += 1
        elif result.status == QUARANTINED:
            self.groups_quarantined[result.reason or "unknown"] = self.groups_quarantined.get(result.reason or "unknown", 0) + 1
        elif result.status == IGNORED:
            self.groups_ignored += 1
        if result.volume_unusable:
            self.volume_unusable += 1
        if result.status == APPLIED and result.volume_inconsistent:
            self.volume_inconsistent_applied += 1


def format_adjustment_summary(stats: AdjustmentStats) -> str:
    """One `key=value` INFO line, same style as BATCH_SUMMARY."""
    by_reason = ",".join(f"{k}:{v}" for k, v in sorted(stats.groups_quarantined.items())) or "none"
    return (
        f"ADJUSTMENT_SUMMARY nse_rows_fetched={stats.nse_rows_fetched} nse_rows_new={stats.nse_rows_new} nse_rows_malformed={stats.nse_rows_malformed} "
        f"nse_symbols_unmatched={stats.nse_symbols_unmatched} groups_applied={stats.groups_applied} "
        f"groups_no_seam={stats.groups_no_seam} groups_quarantined={sum(stats.groups_quarantined.values())} "
        f"groups_quarantined_by_reason={by_reason} groups_ignored={stats.groups_ignored} "
        f"volume_unusable={stats.volume_unusable} volume_inconsistent_applied={stats.volume_inconsistent_applied} "
        f"unexplained_open={stats.unexplained_open} "
        f"stocks_rescored={stats.stocks_rescored}"
    )


def adjustment_warnings(stats: AdjustmentStats, stored_nse_rows_in_window: int) -> List[str]:
    """WARNING lines (rule 25); log lines only."""
    out = []
    if stored_nse_rows_in_window > 0 and stats.nse_rows_stored_class < NSE_ROWS_WARN_RATIO * stored_nse_rows_in_window:
        out.append(
            f"ADJUSTMENT_WARNING fetched stored-class NSE rows ({stats.nse_rows_stored_class} of {stats.nse_rows_fetched} fetched) "
            f"are below {NSE_ROWS_WARN_RATIO:.0%} of the {stored_nse_rows_in_window} stored NSE rows in the same window"
        )
    if stats.new_quarantines > QUARANTINE_WARN_NEW:
        out.append(f"ADJUSTMENT_WARNING new_quarantines={stats.new_quarantines} exceeds {QUARANTINE_WARN_NEW}")
    if stats.groups_applied > 0 and stats.volume_inconsistent_applied > VOLUME_INCONSISTENT_WARN_SHARE * stats.groups_applied:
        out.append(
            f"ADJUSTMENT_WARNING volume_inconsistent_applied={stats.volume_inconsistent_applied} exceeds "
            f"{VOLUME_INCONSISTENT_WARN_SHARE:.0%} of {stats.groups_applied} applied groups"
        )
    if stats.unexplained_open > 0:
        out.append(f"ADJUSTMENT_WARNING unexplained_open={stats.unexplained_open} (must be 0)")
    return out
