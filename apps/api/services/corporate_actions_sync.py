"""NSE corporate-actions sync (spec/capabilities/price-adjustment.md rules 23-24, 40).

Network access (`fetch_nse_actions`) and database access (`load_known_symbols`,
`count_stored_nse_rows`, `insert_new_actions`) sit behind small functions; classification
(`classify_rows`) is pure. `sync_corporate_actions` ties them together and NEVER raises for an
NSE failure: it logs `CORPORATE_ACTIONS_SYNC_FAILED reason=...` at ERROR and returns
`SyncResult.failed`, so the caller can keep scoring on stored actions and exit non-zero at the
end of the run (rule 24). It never fakes success and never silently skips.

NSE needs no credentials; nothing here reads a secret.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import httpx

from services.price_adjustment import (
    BEFORE_FIRST_CANDLE,
    IGNORED,
    NO_MATCHING_SEAM,
    NO_SEAM,
    NSE_FUTURE_DAYS,
    IST,
    NSE_LOOKBACK_DAYS,
    NSE_MALFORMED_MAX_SHARE,
    QUARANTINED,
    classify_subject,
    ist_trading_dates,
    normalize_subject,
)

logger = logging.getLogger(__name__)

NSE_HOME_URL = "https://www.nseindia.com/"
NSE_API_URL = "https://www.nseindia.com/api/corporates-corporateActions"
NSE_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}
NSE_TIMEOUT = httpx.Timeout(20.0, connect=10.0)
NSE_MAX_ATTEMPTS = 3
NSE_RETRY_BACKOFF_SECONDS = 2.0
NSE_CHUNK_DAYS = 183                  # half-year requests for the one-time backfill
NSE_REQUIRED_KEYS = ("symbol", "exDate", "subject")
SYNC_FAILED_MARKER = "CORPORATE_ACTIONS_SYNC_FAILED"


class NseSyncError(Exception):
    """A loud NSE failure; `reason` is a short stable code (no payload, no secrets)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ---------------------------------------------------------------- network
def date_chunks(start: date, end: date, chunk_days: int = NSE_CHUNK_DAYS) -> List[Tuple[date, date]]:
    out = []
    cur = start
    while cur <= end:
        stop = min(cur + timedelta(days=chunk_days - 1), end)
        out.append((cur, stop))
        cur = stop + timedelta(days=1)
    return out


def _bootstrap(client, attempt_sleep: Callable[[float], None]) -> None:
    """First request to the homepage for cookies. The homepage itself may answer 403; only a
    transport failure is retried here (the API call decides whether the session is usable)."""
    for attempt in range(1, NSE_MAX_ATTEMPTS + 1):
        try:
            client.get(NSE_HOME_URL, headers=NSE_BROWSER_HEADERS)
            return
        except httpx.HTTPError:
            if attempt == NSE_MAX_ATTEMPTS:
                raise NseSyncError("bootstrap_network_error")
            attempt_sleep(NSE_RETRY_BACKOFF_SECONDS * attempt)


def _fetch_chunk(client, start: date, end: date, attempt_sleep: Callable[[float], None]):
    params = {
        "index": "equities",
        "from_date": start.strftime("%d-%m-%Y"),
        "to_date": end.strftime("%d-%m-%Y"),
    }
    last_reason = "unknown"
    for attempt in range(1, NSE_MAX_ATTEMPTS + 1):
        try:
            resp = client.get(NSE_API_URL, params=params, headers=NSE_BROWSER_HEADERS)
        except httpx.HTTPError:
            last_reason = "network_error"
        else:
            if resp.status_code == 200:
                try:
                    payload = resp.json()
                except ValueError:
                    last_reason = "malformed_json"
                else:
                    return _check_payload(payload)
            else:
                last_reason = f"http_{resp.status_code}"
        if attempt < NSE_MAX_ATTEMPTS:
            attempt_sleep(NSE_RETRY_BACKOFF_SECONDS * attempt)
            _bootstrap(client, attempt_sleep)   # a blocked session is usually cured by fresh cookies
    raise NseSyncError(last_reason)


def _is_well_formed(row) -> bool:
    return isinstance(row, dict) and not any(row.get(k) in (None, "") for k in NSE_REQUIRED_KEYS)


def _check_payload(payload):
    """(usable rows, malformed count). A non-list payload is a shape failure; individual rows
    missing symbol/exDate/subject are tolerated here and judged against NSE_MALFORMED_MAX_SHARE
    over the whole fetch."""
    if not isinstance(payload, list):
        raise NseSyncError("unexpected_shape")
    good = [r for r in payload if _is_well_formed(r)]
    return good, len(payload) - len(good)


def make_client() -> httpx.Client:
    """The default NSE client: follows redirects (nseindia.com -> nseindia.in), short explicit
    timeout, a cookie jar that lives for the whole sync."""
    return httpx.Client(follow_redirects=True, timeout=NSE_TIMEOUT)


def fetch_nse_actions(start: date, end: date, client=None,
                      sleep: Callable[[float], None] = time.sleep, report: Optional[dict] = None) -> List[dict]:
    """All usable NSE equities corporate-action rows with ex-date in [start, end]. Raises
    NseSyncError on a persistent 403/HTTP error, malformed JSON, a non-list payload, zero rows
    overall, zero USABLE rows, or more than NSE_MALFORMED_MAX_SHARE malformed rows (reason
    unexpected_shape). Malformed rows below that share are skipped and counted in
    `report["malformed"]` (and logged as a WARNING). `client` is injectable (tests); the default
    is `make_client()`."""
    own = client is None
    if own:
        client = make_client()
    try:
        _bootstrap(client, sleep)
        rows: List[dict] = []
        malformed = 0
        for chunk_start, chunk_end in date_chunks(start, end):
            good, bad = _fetch_chunk(client, chunk_start, chunk_end, sleep)
            rows.extend(good)
            malformed += bad
    finally:
        if own:
            client.close()
    total = len(rows) + malformed
    if total == 0:
        raise NseSyncError("zero_rows")
    if not rows or malformed > NSE_MALFORMED_MAX_SHARE * total:
        raise NseSyncError("unexpected_shape")
    if malformed:
        logger.warning("corporate_actions_sync skipped %d of %d NSE rows missing symbol, exDate or subject", malformed, total)
    if report is not None:
        report["malformed"] = malformed
    return rows


# ---------------------------------------------------------------- classification (pure)
@dataclass(frozen=True)
class NewAction:
    """A classified NSE row ready to insert. Status is provisional: the evaluator sets the real one."""
    stock_symbol: str
    ex_date: date
    action_type: str
    subject: str
    expected_factor: Optional[float]
    status: str
    reason: Optional[str]
    isin: Optional[str]


@dataclass
class ClassifiedBatch:
    actions: List[NewAction] = field(default_factory=list)
    unmatched_symbols: set = field(default_factory=set)
    rows_not_stored: int = 0       # dividends, AGMs, interest...
    rows_bad_date: int = 0


def parse_ex_date(value) -> Optional[date]:
    try:
        return datetime.strptime(str(value).strip(), "%d-%b-%Y").date()
    except ValueError:
        return None


def classify_rows(raw_rows: Iterable[dict], known_symbols: Optional[Iterable[str]],
                  first_candle: Optional[Dict[str, date]] = None) -> ClassifiedBatch:
    """Classify NSE rows (rule 4). Rows for symbols outside symbol_mapping are counted, not
    stored; `known_symbols=None` disables the filter. Rows equal in (symbol, ex_date, action_type,
    subject) collapse to one (the unique key).

    Not-yet-evaluated adjusting rows get the provisional status `no_seam`/`no_matching_seam`
    (never `applied`, so nothing changes any price until the evaluator runs); rows that can
    never apply keep their final classification (`quarantined` + reason); a row whose ex-date is
    before the stock's first stored candle (`first_candle`, IST date per symbol) is inserted
    directly as `ignored`/`before_first_candle` (spec rule 3)."""
    known = None if known_symbols is None else {s.upper() for s in known_symbols}
    batch = ClassifiedBatch()
    seen = set()
    for raw in raw_rows:
        subject = normalize_subject(raw.get("subject"))
        c = classify_subject(subject)
        if not c.store:
            batch.rows_not_stored += 1
            continue
        symbol = str(raw.get("symbol", "")).strip().upper()
        if known is not None and symbol not in known:
            batch.unmatched_symbols.add(symbol)
            continue
        ex_date = parse_ex_date(raw.get("exDate"))
        if ex_date is None:
            batch.rows_bad_date += 1
            continue
        key = (symbol, ex_date, c.action_type, subject)
        if key in seen:
            continue
        seen.add(key)
        first = (first_candle or {}).get(symbol)
        if first is not None and ex_date < first:
            status, reason = IGNORED, BEFORE_FIRST_CANDLE
        elif c.adjusting:
            status, reason = NO_SEAM, NO_MATCHING_SEAM
        else:
            status, reason = QUARANTINED, c.reason
        isin = (raw.get("isin") or "").strip() or None
        batch.actions.append(NewAction(symbol, ex_date, c.action_type, subject, c.expected_factor, status, reason, isin))
    return batch


def lookback_window(today: date) -> Tuple[date, date]:
    return today - timedelta(days=NSE_LOOKBACK_DAYS), today + timedelta(days=NSE_FUTURE_DAYS)


# ---------------------------------------------------------------- database (thin, Postgres only)
def load_known_symbols(db) -> set:
    import models
    return {s for (s,) in db.query(models.SymbolMapping.stock_symbol).all()}


def load_first_candle_dates(db, symbols: Iterable[str]) -> Dict[str, date]:
    """IST date of each symbol's first stored daily candle (SELECT only)."""
    import models
    from sqlalchemy import func
    syms = sorted(set(symbols))
    out: Dict[str, date] = {}
    c = models.StockCandle
    for i in range(0, len(syms), 500):
        chunk = syms[i:i + 500]
        for sym, first in (db.query(c.stock_symbol, func.min(c.date))
                           .filter(c.timeframe == "D", c.stock_symbol.in_(chunk))
                           .group_by(c.stock_symbol).all()):
            out[sym] = ist_trading_dates([first])[0].item()
    return out


def count_stored_nse_rows(db, start: date, end: date) -> int:
    import models
    return (
        db.query(models.CorporateAction)
        .filter(models.CorporateAction.source == "nse",
                models.CorporateAction.ex_date >= start,
                models.CorporateAction.ex_date <= end)
        .count()
    )


def insert_new_actions(db, actions: Sequence[NewAction], now: datetime) -> int:
    """INSERT ... ON CONFLICT (unique key) DO NOTHING; existing rows keep the evaluator's status.
    Returns the number of rows actually inserted. New rows have rescored_at = now (they have
    never applied, so no re-score is pending)."""
    if not actions:
        return 0
    import models
    from sqlalchemy.dialects.postgresql import insert

    values = [
        dict(stock_symbol=a.stock_symbol, ex_date=a.ex_date, action_type=a.action_type, subject=a.subject,
             expected_factor=a.expected_factor, status=a.status, reason=a.reason, source="nse",
             isin=a.isin, rescored_at=now, evaluated_at=now, status_changed_at=now)
        for a in actions
    ]
    stmt = (
        insert(models.CorporateAction)
        .values(values)
        .on_conflict_do_nothing(constraint="corporate_actions_uq")
        .returning(models.CorporateAction.id)
    )
    inserted = len(db.execute(stmt).fetchall())
    db.commit()
    return inserted


# ---------------------------------------------------------------- orchestration
@dataclass
class SyncResult:
    failed: bool = False
    reason: Optional[str] = None
    nse_rows_fetched: int = 0
    nse_rows_new: int = 0
    nse_symbols_unmatched: int = 0
    stored_rows_in_window: int = 0     # before this sync, for the NSE_ROWS_WARN_RATIO warning
    nse_rows_malformed: int = 0
    nse_rows_stored_class: int = 0     # like-for-like with stored_rows_in_window (rows we would store)
    rows_not_stored: int = 0
    rows_bad_date: int = 0


def sync_corporate_actions(db, since: Optional[date] = None, until: Optional[date] = None,
                           today: Optional[date] = None, client=None,
                           sleep: Callable[[float], None] = time.sleep,
                           now: Optional[datetime] = None) -> SyncResult:
    """One NSE fetch + classify + insert. Default window: today-NSE_LOOKBACK_DAYS through
    today+NSE_FUTURE_DAYS; pass `since` (e.g. 2016-01-01) for the one-time backfill."""
    today = today or date.today()
    default_start, default_end = lookback_window(today)
    start, end = since or default_start, until or default_end
    now = now or datetime.now(timezone.utc)

    result = SyncResult()
    result.stored_rows_in_window = count_stored_nse_rows(db, start, end)
    try:
        fetch_report: dict = {}
        raw = fetch_nse_actions(start, end, client=client, sleep=sleep, report=fetch_report)
    except NseSyncError as e:
        logger.error("%s reason=%s window=%s..%s", SYNC_FAILED_MARKER, e.reason, start, end)
        result.failed, result.reason = True, e.reason
        return result
    except Exception as e:  # never let an unforeseen NSE-side error look like success
        logger.error("%s reason=unexpected_%s window=%s..%s", SYNC_FAILED_MARKER, type(e).__name__, start, end)
        result.failed, result.reason = True, f"unexpected_{type(e).__name__}"
        return result

    known = load_known_symbols(db)
    pre = classify_rows(raw, known)
    batch = classify_rows(raw, known, load_first_candle_dates(db, {a.stock_symbol for a in pre.actions}))
    result.nse_rows_fetched = len(raw)
    result.nse_rows_malformed = fetch_report.get("malformed", 0)
    result.nse_rows_stored_class = len(batch.actions)
    result.nse_symbols_unmatched = len(batch.unmatched_symbols)
    result.rows_not_stored = batch.rows_not_stored
    result.rows_bad_date = batch.rows_bad_date
    if batch.rows_bad_date:
        logger.warning("corporate_actions_sync skipped %d NSE rows with an unparseable exDate", batch.rows_bad_date)
    result.nse_rows_new = insert_new_actions(db, batch.actions, now)
    return result
