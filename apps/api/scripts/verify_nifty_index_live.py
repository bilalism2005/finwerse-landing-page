"""READ-ONLY live check of the Nifty 50 index history (spec/capabilities/data-foundations-for-models.md section 1
rule 6). Writes nothing.

    cd apps/api && python -m scripts.verify_nifty_index_live

The reference is NSE's own daily index file (ind_close_all_DDMMYYYY.csv): at least 95% of the sampled closes must be
within 0.01% of it and every one within 0.2%.
1. Always: the last 120 days fetched from Angel One (15 sampled dates).
2. Only when nifty_index_candles exists and has rows (after the backfill): 60 sampled stored dates from August 2013
   onward, plus row count, gaps after 2002 and the latest date.
NIFTYBEES is only a date-alignment sanity check (the ETF does not track the index closely enough to judge the data):
same-day return correlation above 0.9 and far above the one-day-shifted one, and on the stored rows 20-day returns
correlating at least 0.99 since 2021. Days on which NIFTYBEES moved more than 25% are unadjusted-split seams and are
left out. Needs DATABASE_URL, the ANGEL_ONE_* credentials and access to nsearchives.nseindia.com. Exit code 1 on a
failed check.
"""
import csv
import io
import os
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from dotenv import load_dotenv

from scripts.sync_company_names import NameSyncAbort, download_csv
from services import nifty_index as ni

load_dotenv()
LIVE_DAYS = 120
NSE_URL = "https://nsearchives.nseindia.com/content/indices/ind_close_all_{d:%d%m%Y}.csv"
NSE_FROM = date(2013, 8, 6)     # first date after the older provider hole; the NSE files are read from here
CLOSE_TOLERANCE = 0.0001        # 0.01%
CLOSE_LIMIT = 0.002             # 0.2%
MIN_SHARE_EXACT = 0.95
MIN_LAG0 = 0.9
MIN_LAG_MARGIN = 0.5
LONG_DAYS = 20
MIN_LONG_CORRELATION = 0.99
LONG_FROM = date(2021, 1, 1)
# Holes in the provider's history, confirmed 2026-12-21 (NSE has closes for them, Angel One has none).
KNOWN_HOLES = {(date(2013, 6, 25), date(2013, 8, 5)), (date(2017, 8, 24), date(2017, 9, 13))}
MAX_LAST_DATE_LAG = 7
REFERENCE_ROWS = 8119           # provider rows on 2026-12-18 (research/strategy-families.md)
failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


def official_close(csv_text: str):
    for row in csv.DictReader(io.StringIO(csv_text)):
        if (row.get("Index Name") or "").strip().lower() == "nifty 50":
            return float(row["Closing Index Value"])
    return None


def sample_dates(dates, n: int) -> list:
    """n dates spread evenly over the list, the newest included."""
    ds = sorted(dates)
    if len(ds) <= n:
        return ds
    return sorted({ds[round(i * (len(ds) - 1) / (n - 1))] for i in range(n)})


def check_official(index_close: dict, n: int, label: str, download=download_csv):
    diffs, unavailable = [], []
    for d in sample_dates([x for x in index_close if x >= NSE_FROM], n):
        try:
            ref = official_close(download(NSE_URL.format(d=d)))
        except NameSyncAbort:
            ref = None
        if ref is None:
            unavailable.append(str(d))
            continue
        diffs.append((abs(index_close[d] / ref - 1), d))
    share = sum(1 for x, _ in diffs if x <= CLOSE_TOLERANCE) / len(diffs) if diffs else 0.0
    worst = max(diffs) if diffs else (0.0, None)
    print(f"{label}: compared={len(diffs)} within_0.01%={share:.1%} worst={worst[0]:.4%} on {worst[1]} "
          f"no_nse_file={unavailable}")
    check(f"{label}: at least {round(n * 0.8)} dates compared with NSE", len(diffs) >= round(n * 0.8))
    check(f"{label}: at least {MIN_SHARE_EXACT:.0%} of closes within 0.01% of NSE", share >= MIN_SHARE_EXACT)
    check(f"{label}: every close within 0.2% of NSE", bool(diffs) and worst[0] <= CLOSE_LIMIT)


def _corr(xs, ys) -> float:
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return cov / (sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys)) ** 0.5


def returns(index_close: dict, proxy_close: dict, step: int = 1):
    """Returns over `step` common dates of both series, split seams of the proxy left out."""
    common = sorted(set(index_close) & set(proxy_close))
    seams = {i for i in range(1, len(common))
             if abs(proxy_close[common[i]] / proxy_close[common[i - 1]] - 1) > ni.MAX_DAILY_MOVE}
    xs, ys = [], []
    for i in range(step, len(common)):
        if any(k in seams for k in range(i - step + 1, i + 1)):
            continue
        xs.append(index_close[common[i]] / index_close[common[i - step]] - 1)
        ys.append(proxy_close[common[i]] / proxy_close[common[i - step]] - 1)
    return xs, ys


def check_alignment(index_close: dict, proxy_close: dict, label: str):
    xs, ys = returns(index_close, proxy_close)
    if len(xs) < 30:
        check(f"{label}: at least 30 common daily returns (got {len(xs)})", False)
        return
    lag0, before, after = _corr(xs, ys), _corr(xs[1:], ys[:-1]), _corr(xs[:-1], ys[1:])
    print(f"{label}: NIFTYBEES correlation same_day={lag0:.3f} shifted={before:.3f}/{after:.3f}")
    check(f"{label}: dates line up with NIFTYBEES (same-day correlation high, shifted low)",
          lag0 >= MIN_LAG0 and lag0 - max(before, after) >= MIN_LAG_MARGIN)


def main() -> int:
    from sqlalchemy import text
    import models
    from database import SessionLocal
    from services.batch_processor import BatchProcessor

    today = ni.ist_today()
    db = SessionLocal()
    try:
        db.execute(text("SET TRANSACTION READ ONLY"))
        C = models.StockCandle
        rows = db.query(C.date, C.close).filter(C.stock_symbol == 'NIFTYBEES', C.timeframe == 'D').all()
        bees = {d.astimezone(ni.IST).date(): float(c) for d, c in rows if c}
        print(f"NIFTYBEES stored candles={len(bees)} latest={max(bees) if bees else None}")
        check("NIFTYBEES candles are stored", bool(bees))
        db.rollback()

        processor = BatchProcessor(db)
        processor._angel_login(stale_token=None)
        f_str, t_str = ni.format_window(today - timedelta(days=LIVE_DAYS), today)
        data = processor.fetch_angel_candles(ni.NIFTY_TOKEN, ni.NIFTY_INTERVAL, f_str, t_str)
        report = ni.validate_candles(data or [], today)
        print(f"Angel One index rows={len(data or [])} valid={len(report.valid)} rejected={len(report.rejected)} "
              f"latest={report.valid[-1].date if report.valid else None} "
              f"weekend_dated={[str(d) for d in report.weekend_dates]} "
              f"gaps={[(str(a), str(b)) for a, b, _ in ni.find_gaps([c.date for c in report.valid])]}")
        check("the live index candles all pass validation", bool(report.valid) and not report.rejected)
        live = {c.date: c.close for c in report.valid}
        check_official(live, 15, f"live {LIVE_DAYS} days")
        check_alignment(live, bees, f"live {LIVE_DAYS} days")

        store = ni.SqlNiftyStore(db)
        try:
            count = store.count()
        except Exception:
            db.rollback()
            count = None
        if not count:
            print("SKIP stored-table checks: nifty_index_candles is missing or empty (run the DDL and the backfill first)")
        else:
            stored = {d: v[3] for d, v in store.existing(ni.FIRST_DATE - timedelta(days=30), today).items()}
            print(f"nifty_index_candles rows={count} first={min(stored)} last={max(stored)}")
            check_official(stored, 60, "stored from August 2013")
            xs, ys = returns({d: c for d, c in stored.items() if d >= LONG_FROM}, bees, LONG_DAYS)
            long_corr = _corr(xs, ys) if len(xs) >= 30 else 0.0
            print(f"stored since {LONG_FROM.year}: {LONG_DAYS}-day return correlation={long_corr:.4f}")
            check(f"stored: {LONG_DAYS}-day returns correlate with NIFTYBEES >= {MIN_LONG_CORRELATION}",
                  long_corr >= MIN_LONG_CORRELATION)
            check(f"stored row count is at least 99% of {REFERENCE_ROWS}", count >= 0.99 * REFERENCE_ROWS)
            gaps = ni.find_gaps(stored)
            print(f"gaps over {ni.MAX_GAP_DAYS} days after 2002: {[(str(a), str(b)) for a, b, _ in gaps]}")
            unknown = [(str(a), str(b)) for a, b, _ in gaps if (a, b) not in KNOWN_HOLES]
            check(f"no gap over 7 days after 2002 other than the two known provider holes (unexplained: {unknown})",
                  not unknown)
            check(f"the latest stored date is within {MAX_LAST_DATE_LAG} days of the latest NIFTYBEES date",
                  abs((max(stored) - max(bees)).days) <= MAX_LAST_DATE_LAG)
    finally:
        db.rollback()
        db.close()
    print("\nALL CHECKS PASSED" if not failures else f"\n{len(failures)} CHECK(S) FAILED: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
