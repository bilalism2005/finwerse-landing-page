"""Manual run of the score_snapshot stage (spec/capabilities/data-foundations-for-models.md section 2 rule 9).

    cd apps/api && python -m scripts.snapshot_scores --dry-run   # same statement in a transaction, prints counts and a
                                                                 # hash of the would-be rows, ROLLS BACK
    cd apps/api && python -m scripts.snapshot_scores             # writes (upserts) TODAY's (IST) snapshot

There is deliberately no option to choose the date: current scores must never be filed under an earlier date. The real
(non dry) run is refused on a day the market is closed and before 15:45 IST. Needs the data-foundations DDL. Exit code 1 on failure.
"""
import argparse
import logging
import os
import sys
from datetime import datetime, time, timedelta, timezone

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from dotenv import load_dotenv

from services import score_snapshot as ss

load_dotenv()
logger = logging.getLogger(__name__)


BATCH_TIME_IST = time(15, 45)


def main(argv=None, session_factory=None, now_utc=None) -> int:
    ap = argparse.ArgumentParser(description="Snapshot today's scores into stock_score_daily.")
    ap.add_argument("--dry-run", action="store_true", help="print counts and a hash, write nothing")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO)

    from config.holidays import is_market_open
    from services.batch_runs import ist_today
    now_utc = now_utc or datetime.now(timezone.utc)
    today = ist_today(now_utc)
    if not args.dry_run and not is_market_open(today):
        logger.error(f"Market is closed today ({today}); refusing to write a snapshot for a non-trading day.")
        return 1
    ist_now = now_utc.astimezone(timezone(timedelta(hours=5, minutes=30)))
    if not args.dry_run and ist_now.time() < BATCH_TIME_IST:
        logger.error("Today's batch has not run yet (before 15:45 IST): the current scores belong to the previous "
                     "trading day, refusing to file them under today.")
        return 1
    if session_factory is None:
        from database import SessionLocal as session_factory
    db = session_factory()
    try:
        if not args.dry_run:
            check = ss.run_snapshot(db, today, ss.new_batch_run_id(), ss.current_code_commit(), dry_run=True)
            if check.stale > 0.05 * max(check.rows, 1):     # the batch is still running or failed: yesterday's scores
                logger.error(f"{check.stale} of {check.rows} scores are not from today's batch: refusing to file them under today.")
                return 1
        res = ss.run_snapshot(db, today, ss.new_batch_run_id(), ss.current_code_commit(), dry_run=args.dry_run)
        print(ss.format_snapshot_line(res))
        if args.dry_run:
            print(f"DRY RUN: rolled back, nothing written. hash={res.digest}")
        return 0
    except Exception as e:  # noqa: BLE001
        logger.error(f"SCORE_SNAPSHOT_FAILED reason={type(e).__name__}: {str(e)[:300]}")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
