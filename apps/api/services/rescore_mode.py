"""Manual re-score mode, BATCH_MODE=rescore_pending (spec/capabilities/price-adjustment.md rules 45-50).

Read by scripts/run_daily_batch.py and scripts/run_batch_prices_technical.py (Job B's script exits at
once). Re-scores exactly the stocks having an `applied` corporate_actions row with `rescored_at IS
NULL`, on any day (no market-closed check), with no news, no IndianAPI request, no NSE sync, no
alerts and no filings sync. The per-stock work is BatchProcessor's normal code path (see
BatchProcessor._rescore_stock); this module only selects the stocks, guards against a concurrent
run, and reports.

In-progress detection (Open Decision 18), with no DDL and no batch_runs write:
  * a `batch_runs` row in status `running` whose heartbeat is younger than HEARTBEAT_STALE (split
    topology: Job A / Job B) -> refuse;
  * a stock_scores write younger than RECENT_WRITE_WINDOW (detects a single-job cron run, which writes
    no batch_runs row);
  * a transaction-level advisory lock held on one dedicated open connection so two re-score runs
    cannot overlap (pooler-safe, see AdvisoryLock).
Remaining blind spot: a single-job run that has not yet written any stock_scores row (first minutes).
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from services import adjustment_stage

logger = logging.getLogger(__name__)

MODE_ENV = "BATCH_MODE"
MODE_RESCORE_PENDING = "rescore_pending"
ADVISORY_LOCK_KEY = 7_450_645_001      # arbitrary constant, "finwerse rescore"


def mode_active(environ=None) -> bool:
    return (environ if environ is not None else os.environ).get(MODE_ENV, "").strip().lower() == MODE_RESCORE_PENDING


def warn_mode_active() -> None:
    logger.warning(
        "BATCH_MODE=rescore_pending is ACTIVE: this run only re-scores stocks with a pending corporate-action "
        "adjustment (no news, no IndianAPI, no NSE sync, no alerts, no filings). Remove the variable after the "
        "manual run; scheduled runs with it set do no normal work.")


def pending_symbols(ctx) -> list:
    return sorted({r.stock_symbol for r in ctx.pending_applied()})


class RunInProgress(Exception):
    pass


RECENT_WRITE_WINDOW = timedelta(minutes=10)   # S6: stock_scores written this recently = a run is active


def check_no_run_in_progress(db, now: Optional[datetime] = None) -> None:
    """Raise RunInProgress if a batch run looks active. Read-only, no DDL:
      1. a `batch_runs` row in status `running` with a heartbeat younger than HEARTBEAT_STALE
         (split topology: Job A / Job B);
      2. any `stock_scores.technical_computed_at` or `.computed_at` newer than RECENT_WRITE_WINDOW
         (detects a single-job cron run, which writes no batch_runs row). Side effect: a re-score
         retried within 10 minutes of the previous run's own writes is refused; wait and retry."""
    from services.batch_runs import HEARTBEAT_STALE
    from sqlalchemy import func
    import models
    now = now or datetime.now(timezone.utc)
    rows = db.query(models.BatchRun.job, models.BatchRun.run_date, models.BatchRun.heartbeat_at).filter(
        models.BatchRun.status == "running").all()
    latest = db.query(func.max(models.StockScore.technical_computed_at), func.max(models.StockScore.computed_at)).first()
    db.commit()
    for job, run_date, beat in rows:
        if beat is not None:
            if beat.tzinfo is None:
                beat = beat.replace(tzinfo=timezone.utc)
            if now - beat <= HEARTBEAT_STALE:
                raise RunInProgress(f"batch_runs shows job={job} running for {run_date} (heartbeat {now - beat} ago)")
    for label, ts in zip(("technical_computed_at", "computed_at"), tuple(latest or (None, None))):
        if ts is not None:
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            if now - ts <= RECENT_WRITE_WINDOW:
                raise RunInProgress(f"stock_scores.{label} was written {now - ts} ago (a cron run looks active)")


class AdvisoryLock:
    """Transaction-level advisory lock (`pg_try_advisory_xact_lock`) held for the whole run on ONE
    dedicated connection that is kept inside an open transaction. Unlike a session-level lock this
    survives a transaction-mode pooler (the open transaction pins the server connection) and is
    released by Postgres itself if the process dies. If the lock cannot be taken because of an error
    (not because someone holds it) a WARNING is logged and the run proceeds: the batch_runs and
    stock_scores guards still apply. Caveat: a server `idle_in_transaction_session_timeout` would end
    the lock early, which only weakens this secondary guard."""

    def __init__(self, engine=None):
        self.engine, self.conn = engine, None

    def acquire(self) -> bool:
        """False only when another process holds the lock."""
        try:
            from sqlalchemy import text
            if self.engine is None:
                from database import engine
                self.engine = engine
            self.conn = self.engine.connect()
            got = self.conn.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": ADVISORY_LOCK_KEY}).scalar()
        except Exception as e:
            logger.warning(f"rescore_pending: advisory lock unavailable ({type(e).__name__}); relying on the "
                           f"batch_runs / stock_scores guards only")
            self.release()
            return True
        if not got:
            self.release()
            return False
        return True            # the transaction stays open: that IS the lock

    def release(self) -> None:
        if self.conn is not None:
            try:
                self.conn.rollback()       # ends the transaction -> lock released
            except Exception:
                pass
            try:
                self.conn.close()
            except Exception:
                pass
        self.conn = None


def run_rescore_pending(db, processor, store=None, lock=None, guard=check_no_run_in_progress) -> int:
    """Returns the process exit code: 0 if no pending stock failed (including none pending), 1 if any
    failed or a concurrent run was detected. `processor` is a BatchProcessor (not yet configured)."""
    warn_mode_active()
    ctx = adjustment_stage.AdjustmentContext.load(db, store)   # one SELECT; unreadable table fails loudly
    symbols = pending_symbols(ctx)
    if not symbols:
        logger.info("BATCH_MODE=rescore_pending processed=0 failed=0 status_preserved=0")
        ctx.finish()
        return 0
    lock = lock or AdvisoryLock()
    try:
        guard(db)
        if not lock.acquire():
            raise RunInProgress("another re-score run holds the advisory lock")
    except RunInProgress as e:
        logger.error(f"BATCH_MODE=rescore_pending refused to start, another run is in progress: {e}")
        return 1
    try:
        processor.adjustment = ctx
        processor.rescore_mode = True
        processor.rescore_committed = {}
        logger.info(f"BATCH_MODE=rescore_pending selected {len(symbols)} stocks: {', '.join(symbols)}")
        result = processor.run(only_symbols=symbols)
    finally:
        lock.release()
    # A stock is processed iff its re-score COMMITTED. One that raised, was rolled back, was never
    # started (time budget) or is still pending is failed. A committed stock whose data_status stayed
    # RATE_LIMITED/FAILED (kept deliberately: no provider call can cure it) is processed, and is
    # reported separately as status_preserved.
    committed = {s: st_ for s, st_ in processor.rescore_committed.items() if s in set(symbols)}
    processed = len(committed)
    failed = len(symbols) - processed
    preserved = sum(1 for st_ in committed.values() if st_ != "SUCCESS")
    ctx.stats.stocks_rescored = processed     # a rolled-back stock must not count as re-scored
    ctx.finish()
    logger.info(f"BATCH_MODE=rescore_pending processed={processed} failed={failed} status_preserved={preserved}")
    return 1 if failed else 0
