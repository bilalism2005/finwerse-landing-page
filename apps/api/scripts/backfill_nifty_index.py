"""One-time (per environment) backfill of the Nifty 50 index history into nifty_index_candles
(spec/capabilities/data-foundations-for-models.md section 1 rule 2). Manual; never in the cron.

    cd apps/api && python -m scripts.backfill_nifty_index [--from 1990-07-06] [--to YYYY-MM-DD] [--dry-run] [--no-resume]

Walks the range oldest first in windows of at most 1,999 days through the batch's Angel One client and shared limiter,
validates every candle, commits after every window and upserts on date, so it is resumable (by default it continues from
the latest stored date) and idempotent. `--dry-run` fetches and validates but writes nothing (works before the DDL is
applied). Exit code 1 on any failure.
"""
import argparse
import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from dotenv import load_dotenv

from services import nifty_index as ni

load_dotenv()
logger = logging.getLogger(__name__)


def resume_start(store, from_d: date) -> date:
    """Where to start: the requested `from` for an empty table or one missing its oldest part; else just before the latest
    stored date (the windows are written oldest first, so an interrupted run leaves a gap-free prefix)."""
    newest = store.max_date()
    if newest is None or store.min_date() > from_d + timedelta(days=ni.TRUNCATION_SLACK_DAYS):
        return from_d
    return max(from_d, newest - timedelta(days=ni.OVERLAP_DAYS))


def run_backfill(store, fetch, from_d: date, to_d: date, today: date, now_utc: datetime,
                 dry_run: bool = False, resume: bool = True) -> ni.SyncResult:
    start = from_d
    if resume:
        try:
            start = resume_start(store, from_d)
        except Exception:
            if not dry_run:
                raise
            store.rollback()        # dry run before the DDL is applied: nothing stored
    windows = ni.plan_windows(start, to_d)
    total = ni.SyncResult()
    for i, (lo, hi) in enumerate(windows, 1):
        res = ni.sync_window(_DryStore(store) if dry_run else store, fetch, lo, hi, today, now_utc, dry_run=dry_run)
        logger.info(f"NIFTY_BACKFILL window={i}/{len(windows)} {lo}..{hi} fetched={res.rows_fetched} "
                    f"new={res.rows_new} changed={res.rows_changed} rejected={res.rows_rejected}"
                    + (" (dry run, nothing written)" if dry_run else ""))
        if res.rows_fetched == 0:
            if hi >= ni.GAP_CHECK_FROM:
                raise ni.NiftyFetchError(f"window {lo}..{hi} returned no rows")
            logger.warning(f"NIFTY_BACKFILL no rows for the old window {lo}..{hi}")
        total.merge(res)
    return total


class _DryStore:
    """Read-only view for a dry run: a table that does not exist yet reads as empty."""

    def __init__(self, store):
        self.store = store

    def _read(self, fn, default):
        try:
            return fn()
        except Exception:
            self.store.rollback()
            return default

    def close_before(self, d):
        return self._read(lambda: self.store.close_before(d), None)

    def existing(self, lo, hi):
        return self._read(lambda: self.store.existing(lo, hi), {})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Backfill the Nifty 50 index history.")
    ap.add_argument("--from", dest="from_d", type=date.fromisoformat, default=ni.FIRST_DATE)
    ap.add_argument("--to", dest="to_d", type=date.fromisoformat, default=None)
    ap.add_argument("--dry-run", action="store_true", help="fetch and validate, write nothing")
    ap.add_argument("--no-resume", action="store_true", help="walk the whole range again (idempotent)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO)

    now_utc = datetime.now(timezone.utc)
    today = ni.ist_today(now_utc)
    from database import SessionLocal
    from services.batch_processor import BatchProcessor
    db = SessionLocal()
    try:
        processor = BatchProcessor(db)
        processor._angel_login(stale_token=None)
        fetch = lambda f, t: processor.fetch_angel_candles(ni.NIFTY_TOKEN, ni.NIFTY_INTERVAL, f, t)  # noqa: E731
        store = ni.SqlNiftyStore(db)
        total = run_backfill(store, fetch, args.from_d, args.to_d or today, today, now_utc,
                             dry_run=args.dry_run, resume=not args.no_resume)
        logger.info(f"NIFTY_BACKFILL done fetched={total.rows_fetched} new={total.rows_new} "
                    f"changed={total.rows_changed} rejected={total.rows_rejected} last_date={total.last_date} "
                    f"weekend_dated={len(total.weekend_dates)}")
        for d, why in total.rejected[:20]:
            logger.warning(f"NIFTY_BACKFILL rejected {d}: {why}")
        if not args.dry_run:
            dates = store.all_dates()
            gaps = ni.find_gaps(dates)
            logger.info(f"NIFTY_BACKFILL stored rows={len(dates)} first={dates[0] if dates else None} "
                        f"last={dates[-1] if dates else None} gaps_over_{ni.MAX_GAP_DAYS}_days_after_2002={len(gaps)}")
            for a, b, n in gaps[:20]:
                logger.warning(f"NIFTY_BACKFILL gap {a} -> {b} ({n} days)")
        return 0
    except Exception as e:  # noqa: BLE001
        logger.error(f"NIFTY_BACKFILL_FAILED reason={type(e).__name__}: {str(e)[:300]}")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
