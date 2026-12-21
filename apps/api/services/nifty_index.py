"""Nifty 50 index history: fetch, validate, window, idempotent upsert, and the `nifty_sync` batch stage
(spec/capabilities/data-foundations-for-models.md section 1).

Pure logic plus two injected edges so everything is testable offline:
  * `fetch(from_str, to_str)` -> the provider's candle rows (list of [timestamp, o, h, l, c, v]) or None on a
    provider error. In the batch / scripts it is `BatchProcessor.fetch_angel_candles` (the shared Angel One
    limiter, retry and re-login) bound to the index token.
  * a store (`SqlNiftyStore` in production) with max_date / min_date / close_before / existing / upsert / commit.

Confirmed in code and live (2026-12-21): index token 99926000, exchange NSE (the client's default), interval ONE_DAY,
timestamps like `1995-12-29T00:00:00+05:30`; the provider SILENTLY TRUNCATES a window longer than about 2,000 days
(it returns only the newest ~2,000 days, no error), so every window here is at most 1,999 days and a window whose first
row is far after its requested start is treated as a truncation error.
"""
import logging
import math
import os
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))

NIFTY_TOKEN = "99926000"        # NSE index token for the Nifty 50 (spec section 1)
NIFTY_EXCHANGE = "NSE"
NIFTY_INTERVAL = "ONE_DAY"
SOURCE = "angel_one"
FIRST_DATE = date(1990, 7, 6)   # first index date (research/strategy-families.md); the provider may return a little earlier/later
MAX_WINDOW_DAYS = 1999          # span of one request (to - from); the provider keeps only ~2,000 days
OVERLAP_DAYS = 10               # daily stage re-fetches from last stored date - 10 days
MAX_DAILY_MOVE = 0.25           # |close / previous close - 1| above this is rejected (largest real Nifty day is about 17%)
GAP_CHECK_FROM = date(2002, 1, 1)
MAX_GAP_DAYS = 7                # a longer hole after 2002 is reported
TRUNCATION_SLACK_DAYS = 14      # a window's first row may be this late (weekends, holidays) before it counts as truncated
VALUE_EPS = 1e-6                # two stored values closer than this are "the same"
_UPSERT_CHUNK = 1000

ENV_SWITCH = "NIFTY_SYNC_ENABLED"


class NiftyValidationError(Exception):
    """The provider's payload is structurally wrong (disordered or duplicated dates, malformed rows)."""


class NiftyFetchError(Exception):
    """The provider returned an error, nothing, or a silently truncated window."""


@dataclass(frozen=True)
class Candle:
    date: date
    open: float
    high: float
    low: float
    close: float
    volume: Optional[float]


@dataclass
class ValidationReport:
    valid: List[Candle] = field(default_factory=list)
    rejected: List[Tuple[object, str]] = field(default_factory=list)   # (date or raw label, reason)
    weekend_dates: List[date] = field(default_factory=list)            # listed, never rejected (special Saturday sessions)


@dataclass
class SyncResult:
    rows_fetched: int = 0
    rows_new: int = 0
    rows_changed: int = 0
    rows_revised_old: int = 0
    rows_rejected: int = 0
    windows: int = 0
    last_date: Optional[date] = None
    skipped_reason: Optional[str] = None
    rejected: List[Tuple[object, str]] = field(default_factory=list)
    weekend_dates: List[date] = field(default_factory=list)

    def merge(self, other: "SyncResult") -> None:
        for name in ("rows_fetched", "rows_new", "rows_changed", "rows_revised_old", "rows_rejected", "windows"):
            setattr(self, name, getattr(self, name) + getattr(other, name))
        self.rejected += other.rejected
        self.weekend_dates += other.weekend_dates
        if other.last_date and (self.last_date is None or other.last_date > self.last_date):
            self.last_date = other.last_date


# ------------------------------------------------------------------------------------------ parsing / validation
def parse_candle_date(ts) -> date:
    """The IST trading date exactly as the provider labels the candle (`...T00:00:00+05:30` -> that date). A timestamp
    in another zone is converted to IST first; a naive one is taken as it is."""
    if isinstance(ts, datetime):
        dt = ts
    else:
        try:
            dt = datetime.fromisoformat(str(ts).strip())
        except ValueError:
            raise NiftyValidationError(f"unreadable candle timestamp {str(ts)[:40]!r}")
    if dt.tzinfo is not None:
        dt = dt.astimezone(IST)
    return dt.date()


def _num(x) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def validate_candles(rows, today: date, prev_close: Optional[float] = None) -> ValidationReport:
    """Validate the provider's rows (spec section 1 rule 2). Raises NiftyValidationError for disordered or duplicate dates
    or an unreadable row shape (the payload cannot be trusted at all); a row that is merely bad (non-positive price, high
    below low, high/low not containing open and close, a date in the future, a one-day move beyond MAX_DAILY_MOVE) is
    REJECTED with a reason and reported, never stored. The move check compares with the last accepted close only while
    that is at most MAX_GAP_DAYS old: the provider's history has holes (e.g. before January 2000) across which the level
    legitimately differs by far more, and a stale reference would reject every following row. A volume of 0 or missing becomes None (an index has no volume).
    Weekend-dated rows are listed in `weekend_dates` but kept."""
    report = ValidationReport()
    parsed = []
    last_date = None
    for raw in rows or []:
        if not isinstance(raw, (list, tuple)) or len(raw) < 5:
            raise NiftyValidationError(f"candle row has the wrong shape: {str(raw)[:60]!r}")
        d = parse_candle_date(raw[0])
        if last_date is not None and d <= last_date:
            kind = "duplicate" if d == last_date else "out-of-order"
            raise NiftyValidationError(f"{kind} candle date {d} after {last_date}: dates must be strictly increasing")
        last_date = d
        parsed.append((d, raw))

    prev = prev_close if (prev_close is not None and prev_close > 0) else None
    prev_date = None        # of the last accepted row; prev_close itself is the stored row just before this window
    for d, raw in parsed:
        o, h, l, c = (_num(raw[i]) for i in (1, 2, 3, 4))
        v = _num(raw[5]) if len(raw) > 5 else None
        if None in (o, h, l, c):
            report.rejected.append((d, "non-numeric or non-finite price"))
            continue
        if o <= 0 or h <= 0 or l <= 0 or c <= 0:
            report.rejected.append((d, "price not above 0"))
            continue
        if h < l:
            report.rejected.append((d, "high below low"))
            continue
        tol = 1e-9 * h
        if h + tol < max(o, c) or l - tol > min(o, c):
            report.rejected.append((d, "high/low do not contain open and close"))
            continue
        if d > today:
            report.rejected.append((d, "date in the future"))
            continue
        recent = prev is not None and (prev_date is None or (d - prev_date).days <= MAX_GAP_DAYS)
        if recent and abs(c / prev - 1.0) > MAX_DAILY_MOVE:
            report.rejected.append((d, f"close moved more than {MAX_DAILY_MOVE:.0%} in one day"))
            continue
        if d.weekday() >= 5:
            report.weekend_dates.append(d)
        report.valid.append(Candle(d, o, h, l, c, v if (v is not None and v > 0) else None))
        prev, prev_date = c, d
    return report


def find_gaps(dates, from_date: date = GAP_CHECK_FROM, max_gap_days: int = MAX_GAP_DAYS):
    """[(earlier, later, days)] for adjacent stored dates (both on or after `from_date`) more than `max_gap_days` apart."""
    ds = sorted(d for d in dates if d >= from_date)
    return [(a, b, (b - a).days) for a, b in zip(ds, ds[1:]) if (b - a).days > max_gap_days]


def plan_windows(start: date, end: date, max_days: int = MAX_WINDOW_DAYS) -> List[Tuple[date, date]]:
    """Ascending, non-overlapping request windows covering [start, end]; each spans (to - from) <= max_days."""
    out = []
    cur = start
    while cur <= end:
        to = min(end, cur + timedelta(days=max_days))
        out.append((cur, to))
        cur = to + timedelta(days=1)
    return out


def format_window(from_d: date, to_d: date) -> Tuple[str, str]:
    """The provider's date strings. The daily candle is stamped 00:00 of its date, so `to` at 15:30 includes that day."""
    return f"{from_d.isoformat()} 00:00", f"{to_d.isoformat()} 15:30"


def ist_today(now_utc: Optional[datetime] = None) -> date:
    return (now_utc or datetime.now(timezone.utc)).astimezone(IST).date()


# ------------------------------------------------------------------------------------------------- the store
class SqlNiftyStore:
    """The only SQL of this module (PostgreSQL). Everything takes and returns plain values."""

    def __init__(self, session):
        self.session = session

    def _m(self):
        import models
        return models.NiftyIndexCandle

    def max_date(self) -> Optional[date]:
        from sqlalchemy import func
        M = self._m()
        return self.session.query(func.max(M.date)).scalar()

    def min_date(self) -> Optional[date]:
        from sqlalchemy import func
        M = self._m()
        return self.session.query(func.min(M.date)).scalar()

    def count(self) -> int:
        from sqlalchemy import func
        M = self._m()
        return int(self.session.query(func.count(M.date)).scalar() or 0)

    def close_before(self, d: date) -> Optional[float]:
        M = self._m()
        row = self.session.query(M.close).filter(M.date < d).order_by(M.date.desc()).first()
        return float(row[0]) if row else None

    def existing(self, lo: date, hi: date) -> Dict[date, Tuple[float, float, float, float, Optional[float]]]:
        M = self._m()
        rows = self.session.query(M.date, M.open, M.high, M.low, M.close, M.volume).filter(M.date >= lo, M.date <= hi).all()
        return {r[0]: (r[1], r[2], r[3], r[4], r[5]) for r in rows}

    def all_dates(self) -> List[date]:
        M = self._m()
        return [r[0] for r in self.session.query(M.date).order_by(M.date).all()]

    def upsert(self, candles: List[Candle], fetched_at: datetime) -> None:
        """INSERT .. ON CONFLICT (date) DO UPDATE, writing only where a value really differs."""
        if not candles:
            return
        from sqlalchemy import or_
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        M = self._m()
        for i in range(0, len(candles), _UPSERT_CHUNK):
            chunk = candles[i:i + _UPSERT_CHUNK]
            ins = pg_insert(M).values([
                dict(date=c.date, open=c.open, high=c.high, low=c.low, close=c.close, volume=c.volume,
                     source=SOURCE, fetched_at=fetched_at) for c in chunk])
            ex = ins.excluded
            stmt = ins.on_conflict_do_update(
                index_elements=[M.__table__.c.date],
                set_=dict(open=ex.open, high=ex.high, low=ex.low, close=ex.close, volume=ex.volume,
                          source=ex.source, fetched_at=ex.fetched_at),
                where=or_(M.__table__.c.open.is_distinct_from(ex.open), M.__table__.c.high.is_distinct_from(ex.high),
                          M.__table__.c.low.is_distinct_from(ex.low), M.__table__.c.close.is_distinct_from(ex.close),
                          M.__table__.c.volume.is_distinct_from(ex.volume)))
            self.session.execute(stmt)

    def commit(self) -> None:
        self.session.commit()

    def rollback(self) -> None:
        self.session.rollback()


# ----------------------------------------------------------------------------------------------- the sync core
def _same(a: Optional[float], b: Optional[float]) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= VALUE_EPS


def _row_same(old, c: Candle) -> bool:
    return all(_same(x, y) for x, y in zip(old, (c.open, c.high, c.low, c.close, c.volume)))


def sync_window(store, fetch: Callable, from_d: date, to_d: date, today: date, now_utc: datetime,
                overlap_cutoff: Optional[date] = None, dry_run: bool = False) -> SyncResult:
    """Fetch one window, validate, classify against the stored rows, upsert what is new or changed, commit.
    `overlap_cutoff`: a stored row OLDER than this that the provider now returns with different values is still updated
    but counted in rows_revised_old and logged at WARNING (`nifty_rows_revised`): an index history should not be revised.
    Returns the counts; rejected candles are returned, never stored."""
    f_str, t_str = format_window(from_d, to_d)
    rows = fetch(f_str, t_str)
    if rows is None:
        raise NiftyFetchError(f"provider returned an error for {from_d}..{to_d}")
    res = SyncResult(windows=1, rows_fetched=len(rows))
    if not rows:
        return res
    report = validate_candles(rows, today, prev_close=store.close_before(from_d))
    res.rejected = report.rejected
    res.rows_rejected = len(report.rejected)
    res.weekend_dates = report.weekend_dates
    first = parse_candle_date(rows[0][0])
    # Silent truncation (a window past the provider's ~2,000 days returns only the newest part): the first row is then far
    # after the requested start. Only meaningful for long windows and for dates the index certainly existed.
    if (to_d - from_d).days > 60 and from_d >= FIRST_DATE and first > from_d + timedelta(days=TRUNCATION_SLACK_DAYS):
        raise NiftyFetchError(f"window {from_d}..{to_d} starts at {first}: the provider truncated it")
    valid = report.valid
    if not valid:
        return res
    stored = store.existing(valid[0].date, valid[-1].date)
    to_write = []
    revised = []
    for c in valid:
        old = stored.get(c.date)
        if old is None:
            res.rows_new += 1
            to_write.append(c)
        elif not _row_same(old, c):
            res.rows_changed += 1
            to_write.append(c)
            if overlap_cutoff is not None and c.date < overlap_cutoff:
                res.rows_revised_old += 1
                revised.append(c.date)
    if revised:
        logger.warning(f"nifty_rows_revised count={len(revised)} oldest={min(revised)} newest={max(revised)}: "
                       f"the provider returned different values for stored rows older than the {OVERLAP_DAYS}-day overlap")
    if not dry_run and to_write:
        try:
            store.upsert(to_write, now_utc)
            store.commit()
        except Exception:
            store.rollback()
            raise
    res.last_date = valid[-1].date
    return res


def run_daily_sync(store, fetch: Callable, today: date, now_utc: Optional[datetime] = None) -> SyncResult:
    """The `nifty_sync` stage body: one request for [last stored date - 10 days, today]. An empty table logs
    NIFTY_BACKFILL_NEEDED at WARNING and does nothing else (the cron never runs the backfill). Raises on any failure
    (the caller, run_nifty_sync_stage, turns that into NIFTY_SYNC_FAILED)."""
    now_utc = now_utc or datetime.now(timezone.utc)
    last = store.max_date()
    if last is None:
        logger.warning("NIFTY_BACKFILL_NEEDED nifty_index_candles is empty: run scripts/backfill_nifty_index.py once; "
                       "the daily stage does nothing until then")
        return SyncResult(skipped_reason="empty_table")
    start = last - timedelta(days=OVERLAP_DAYS)
    total = SyncResult()
    for lo, hi in plan_windows(start, max(today, start)):
        total.merge(sync_window(store, fetch, lo, hi, today, now_utc, overlap_cutoff=start))
    if total.rows_fetched == 0:
        raise NiftyFetchError(f"provider returned no rows for {start}..{today}")
    if total.rows_rejected:
        sample = "; ".join(f"{d}: {why}" for d, why in total.rejected[:3])
        raise NiftyFetchError(f"{total.rows_rejected} candle(s) failed validation and were not stored ({sample})")
    if total.last_date is None or total.last_date < today:
        logger.warning(f"NIFTY_SYNC_STALE latest stored date {total.last_date or last} is before today {today} "
                       f"(the provider may not have published today's candle yet)")
    return total


def format_sync_line(res: SyncResult) -> str:
    return (f"NIFTY_SYNC rows_fetched={res.rows_fetched} rows_new={res.rows_new} rows_changed={res.rows_changed} "
            f"rows_revised_old={res.rows_revised_old} last_date={res.last_date.isoformat() if res.last_date else 'none'}")


# ------------------------------------------------------------------------------------------------ the stage
def switch_enabled(environ=None) -> bool:
    """NIFTY_SYNC_ENABLED, default on. Only an explicit false/0/no/off switches it off."""
    raw = (environ if environ is not None else os.environ).get(ENV_SWITCH)
    return str(raw).strip().lower() not in ("false", "0", "no", "off") if raw is not None else True


@dataclass
class StageOutcome:
    ran: bool = False
    failed: bool = False
    reason: Optional[str] = None      # why it did not run / why it failed
    result: Optional[SyncResult] = None


def run_nifty_sync_stage(processor, today: Optional[date] = None, now_utc: Optional[datetime] = None,
                         store=None, environ=None, fetch: Optional[Callable] = None) -> StageOutcome:
    """The batch stage. NEVER raises: any exception becomes `NIFTY_SYNC_FAILED reason=...` at ERROR and a failed outcome
    (the entry script exits non-zero at the end of the run; every stock is still scored). Skipped when switched off
    (NIFTY_SYNC_ENABLED=false) and in BATCH_MODE=rescore_pending. Logs in to Angel One through the processor (shared
    limiter, serialized) when it has no token yet."""
    environ = environ if environ is not None else os.environ
    if not switch_enabled(environ):
        logger.info("NIFTY_SYNC skipped: NIFTY_SYNC_ENABLED is off")
        return StageOutcome(reason="switched_off")
    from services import rescore_mode
    if rescore_mode.mode_active(environ) or getattr(processor, "rescore_mode", False):
        logger.info("NIFTY_SYNC skipped: BATCH_MODE=rescore_pending")
        return StageOutcome(reason="rescore_pending")
    session = None
    try:
        now_utc = now_utc or datetime.now(timezone.utc)
        today = today or ist_today(now_utc)
        if store is None:
            session = processor.db
            store = SqlNiftyStore(session)
        if fetch is None:
            if not processor.angel_client.jwt_token:
                processor._angel_login(stale_token=None)
            fetch = lambda f, t: processor.fetch_angel_candles(NIFTY_TOKEN, NIFTY_INTERVAL, f, t)  # noqa: E731
        res = run_daily_sync(store, fetch, today, now_utc)
        if res.skipped_reason is None:
            logger.info(format_sync_line(res))
        return StageOutcome(ran=True, result=res, reason=res.skipped_reason)
    except Exception as e:  # noqa: BLE001 - the stage must never fail the batch
        logger.error(f"NIFTY_SYNC_FAILED reason={type(e).__name__}: {str(e)[:300]}")
        try:
            if store is not None and hasattr(store, "rollback"):
                store.rollback()
        except Exception:  # noqa: BLE001
            pass
        return StageOutcome(ran=True, failed=True, reason=f"{type(e).__name__}")
