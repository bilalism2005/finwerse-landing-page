"""One-time backfill / manual run of the corporate-action sync and full-history evaluation
(spec/capabilities/price-adjustment.md rule 23).

    cd apps/api && python -m scripts.sync_corporate_actions --since 2016-01-01 [--symbols A,B] [--write]

Without --write this is a READ-ONLY dry run: it fetches NSE (half-year requests), classifies the
rows, merges them in memory with whatever corporate_actions rows are stored, evaluates every stock
over its FULL stored candle history, runs the unexplained-move scan over the full history, and
prints the ADJUSTMENT_SUMMARY plus the applied/quarantined list. It uses a connection forced to
`SET TRANSACTION READ ONLY` issued at the start of every transaction, so any accidental write fails. It works before the
corporate_actions DDL is applied (stored rows are then treated as empty).

With --write it inserts the NSE rows, persists every evaluation (statuses, evidence, detector rows,
`rescored_at = NULL` where an adjustment became effective). It does NOT re-score anything: the next
scheduled batch run re-scores each pending stock (rules 27-28). Exit code is non-zero if the NSE
fetch fails (loudly, CORPORATE_ACTIONS_SYNC_FAILED) or the evaluation cannot be completed.
"""
import argparse
import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone

# Ensure the parent directory (apps/api) is on the path when run as a plain script.
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)


class DryStore:
    """Store that never writes: evaluation results stay in the in-memory context only."""

    def __init__(self):
        self._next_id = -1

    def update_action(self, db, action_id, values):
        pass

    def insert_detected(self, db, symbol, detected, now):
        from services.adjustment_stage import ActionRecord
        out = []
        for d in detected:
            out.append(ActionRecord(self._next_id, symbol, d.ex_date, d.action_type, d.subject, None, d.status,
                                    d.reason, "detected", d.seam_date, d.observed_price_ratio, None, None, now))
            self._next_id -= 1
        return out

    def next_id(self):
        i = self._next_id
        self._next_id -= 1
        return i


READ_ONLY_SQL = "SET TRANSACTION READ ONLY"


def install_read_only(engine):
    """Make every transaction on `engine` start with SET TRANSACTION READ ONLY (the same statement
    adjustment_report.py uses). A per-transaction hook, not a connection startup option: poolers
    may ignore or reject startup options, and the dry run commits between stocks, which would end
    a one-off SET. Returns the handler (tests call it directly)."""
    from sqlalchemy import event

    def begin(conn):
        conn.exec_driver_sql(READ_ONLY_SQL)

    event.listen(engine, "begin", begin)
    return begin


def _readonly_session():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    import database
    engine = create_engine(database.DATABASE_URL)
    install_read_only(engine)
    return sessionmaker(bind=engine, autocommit=False, autoflush=False)()


def evaluate_all(db, ctx, symbols, now) -> int:
    """Full-history evaluation + detector for every symbol; returns the number of stocks processed."""
    import models
    from services import price_adjustment as pa
    from services import tail_mode
    done = 0
    for sym in symbols:
        rows = tail_mode.load_candle_rows(db, models, sym)
        if len(rows) < 2:
            continue
        frame = pa.candles_to_ist_frame(rows)
        if ctx.has_nse_rows(sym):
            ctx.evaluate_stock_actions(db, sym, frame, now)
        else:
            ctx.detect_only(db, sym, frame, now)
        done += 1
    return done


def report(ctx, only=None) -> None:
    from services import price_adjustment as pa
    print(pa.format_adjustment_summary(ctx.stats))
    for w in pa.adjustment_warnings(ctx.stats, ctx.stored_nse_rows_in_window):
        print(w)
    for sym in sorted(ctx.by_symbol):
        if only and sym not in only:
            continue
        for r in ctx.by_symbol[sym]:
            if r.status in (pa.APPLIED, pa.QUARANTINED) and (only or r.status == pa.APPLIED):
                print(f"  {sym:<14} {r.status:<11} ex={r.ex_date} type={r.action_type} reason={r.reason} "
                      f"seam={r.seam_date} price_ratio={r.observed_price_ratio} factor={r.applied_factor}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True, help="first ex-date to fetch, YYYY-MM-DD (e.g. 2016-01-01)")
    ap.add_argument("--symbols", help="comma-separated symbols to evaluate (default: every symbol_mapping row)")
    ap.add_argument("--write", action="store_true", help="persist rows and evaluations (default: read-only dry run)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    from sqlalchemy import text
    from services import corporate_actions_sync as sync
    from services.adjustment_stage import ActionRecord, AdjustmentContext, SqlAdjustmentStore

    since = date.fromisoformat(args.since)
    today = date.today()
    now = datetime.now(timezone.utc)
    only = {s.strip().upper() for s in args.symbols.split(",")} if args.symbols else None

    if args.write:
        from database import SessionLocal
        db = SessionLocal()
    else:
        db = _readonly_session()
    try:
        symbols = [r[0] for r in db.execute(text("SELECT stock_symbol FROM symbol_mapping ORDER BY stock_symbol")).fetchall()]
        if only:
            symbols = [s for s in symbols if s in only]

        if args.write:
            result = sync.sync_corporate_actions(db, since=since, today=today)
            if result.failed:
                print(f"CORPORATE_ACTIONS_SYNC_FAILED reason={result.reason}")
                return 1
            ctx = AdjustmentContext.load(db, scan_last=None)
        else:
            try:
                fetch_report = {}
                raw = sync.fetch_nse_actions(since, today + timedelta(days=sync.NSE_FUTURE_DAYS), report=fetch_report)
            except sync.NseSyncError as e:
                logger.error("%s reason=%s", sync.SYNC_FAILED_MARKER, e.reason)
                return 1
            known = {r[0] for r in db.execute(text("SELECT stock_symbol FROM symbol_mapping")).fetchall()}
            first = sync.load_first_candle_dates(db, known)
            batch = sync.classify_rows(raw, known, first)
            try:
                stored = SqlAdjustmentStore().load_actions(db)
            except Exception as e:
                db.rollback()
                print(f"corporate_actions not readable ({type(e).__name__}); treating stored rows as empty (dry run)")
                stored = []
            have = {(r.stock_symbol, r.ex_date, r.action_type, r.subject) for r in stored}
            store = DryStore()
            fresh = [ActionRecord(store.next_id(), a.stock_symbol, a.ex_date, a.action_type, a.subject,
                                  a.expected_factor, a.status, a.reason, "nse", None, None, None, None, now)
                     for a in batch.actions if (a.stock_symbol, a.ex_date, a.action_type, a.subject) not in have]
            ctx = AdjustmentContext(store, list(stored) + fresh, scan_last=None)
            ctx.stats.nse_rows_fetched = len(raw)
            ctx.stats.nse_rows_malformed = fetch_report.get("malformed", 0)
            ctx.stats.nse_rows_stored_class = len(batch.actions)
            ctx.stats.nse_rows_new = len(fresh)
            ctx.stats.nse_symbols_unmatched = len(batch.unmatched_symbols)

        done = evaluate_all(db, ctx, symbols, now)
        print(f"evaluated {done} stocks over full history ({'WRITTEN' if args.write else 'dry run, nothing written'})")
        report(ctx, only)
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
