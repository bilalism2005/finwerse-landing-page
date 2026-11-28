"""Run-status coordination for the split daily batch
(spec/capabilities/batch-performance.md rules 30-32, spec/data.md -> BatchRun).

Job A (`prices_technical`) and Job B (`news_safety`) each own one `batch_runs`
row per IST date. Job B polls Job A's row before starting its stock loop.

Every DB call here uses its own short-lived session from `session_factory`
(never a worker's session) and is best-effort: a coordination-table problem is
logged as ERROR and never takes down the stock loop.
"""
import logging
import time
from datetime import date, datetime, timedelta, timezone

import models

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))

JOB_PRICES = "prices_technical"
JOB_NEWS = "news_safety"

STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_TIME_BUDGET = "time_budget_stopped"
STATUS_FAILED = "failed"
TERMINAL_STATUSES = (STATUS_COMPLETED, STATUS_TIME_BUDGET, STATUS_FAILED)

POLL_SECONDS = 30                          # rule 30
HEARTBEAT_STALE = timedelta(minutes=15)    # rule 30: older heartbeat = Job A was killed
HEARTBEAT_EVERY_SECONDS = 60               # rule 30: at least every 60 s ...
HEARTBEAT_EVERY_STOCKS = 50                # ... or every 50 stocks

# Outcomes of wait_for_prices_job (everything except "completed" is logged as ERROR).
WAIT_COMPLETED = "completed"
WAIT_TIME_BUDGET_STOPPED = "time_budget_stopped"
WAIT_FAILED = "failed"
WAIT_STALE = "stale_heartbeat"
WAIT_CAP = "wait_cap"
WAIT_NEVER_RAN = "never_ran"


def ist_today(now: datetime = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(IST).date()


def _aware(dt):
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class BatchRunStore:
    """Thin DB layer for batch_runs. `session_factory` yields a fresh Session."""

    def __init__(self, session_factory=None):
        self._session_factory = session_factory

    def _session(self):
        if self._session_factory is None:
            from database import SessionLocal  # lazy: needs DATABASE_URL
            self._session_factory = SessionLocal
        return self._session_factory()

    def upsert_start(self, run_date: date, job: str, now: datetime):
        """Insert the row as `running`, or reset an existing one (a same-day re-run)."""
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        reset = {
            "status": STATUS_RUNNING, "started_at": now, "heartbeat_at": now, "finished_at": None,
            "stocks_total": None, "stocks_ok": None, "stocks_failed": None, "stocks_skipped": None,
            "summary": None,
        }
        stmt = pg_insert(models.BatchRun).values(run_date=run_date, job=job, **reset).on_conflict_do_update(
            index_elements=["run_date", "job"], set_=reset)
        self._execute(stmt)

    def heartbeat(self, run_date: date, job: str, now: datetime):
        self._execute(
            models.BatchRun.__table__.update()
            .where(models.BatchRun.run_date == run_date, models.BatchRun.job == job)
            .values(heartbeat_at=now))

    def finish(self, run_date: date, job: str, status: str, now: datetime,
               total=None, ok=None, failed=None, skipped=None, summary=None):
        self._execute(
            models.BatchRun.__table__.update()
            .where(models.BatchRun.run_date == run_date, models.BatchRun.job == job)
            .values(status=status, finished_at=now, heartbeat_at=now, stocks_total=total,
                    stocks_ok=ok, stocks_failed=failed, stocks_skipped=skipped, summary=summary))

    def read(self, run_date: date, job: str):
        """-> dict(status, started_at, heartbeat_at, finished_at) or None if no row."""
        session = self._session()
        try:
            row = session.query(
                models.BatchRun.status, models.BatchRun.started_at,
                models.BatchRun.heartbeat_at, models.BatchRun.finished_at,
            ).filter(models.BatchRun.run_date == run_date, models.BatchRun.job == job).first()
            session.commit()  # end the read transaction
            if row is None:
                return None
            return {"status": row[0], "started_at": row[1], "heartbeat_at": row[2], "finished_at": row[3]}
        finally:
            session.close()

    def _execute(self, stmt):
        session = self._session()
        try:
            session.execute(stmt)
            session.commit()
        except Exception:
            try:
                session.rollback()
            except Exception:
                pass
            raise
        finally:
            session.close()


class BatchRunTracker:
    """One job's own row: start / throttled heartbeat / finish. All best-effort."""

    def __init__(self, store, job: str, run_date: date, now=None):
        self.store = store
        self.job = job
        self.run_date = run_date
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._last_beat = None
        self._last_beat_done = 0

    def start(self):
        now = self._now()
        try:
            self.store.upsert_start(self.run_date, self.job, now)
        except Exception as e:
            logger.error(f"batch_runs: could not write the start row for job={self.job}: {e}")
        self._last_beat = now
        self._last_beat_done = 0

    def heartbeat(self, done: int = 0, force: bool = False):
        """Refresh heartbeat_at if >= 60 s or >= 50 stocks passed since the last write."""
        now = self._now()
        due = (force or self._last_beat is None
               or (now - self._last_beat).total_seconds() >= HEARTBEAT_EVERY_SECONDS
               or (done - self._last_beat_done) >= HEARTBEAT_EVERY_STOCKS)
        if not due:
            return False
        try:
            self.store.heartbeat(self.run_date, self.job, now)
        except Exception as e:
            logger.error(f"batch_runs: heartbeat write failed for job={self.job}: {e}")
        self._last_beat = now
        self._last_beat_done = done
        return True

    def finish(self, status: str, total=None, ok=None, failed=None, skipped=None, summary=None):
        try:
            self.store.finish(self.run_date, self.job, status, self._now(),
                              total=total, ok=ok, failed=failed, skipped=skipped, summary=summary)
        except Exception as e:
            logger.error(f"batch_runs: could not write the terminal row (status={status}) for job={self.job}: {e}")


def wait_for_prices_job(store, run_date: date, max_wait: timedelta, now=None, sleep=time.sleep,
                        poll_seconds: float = POLL_SECONDS, stale_after: timedelta = HEARTBEAT_STALE,
                        on_poll=None):
    """Job B's wait for Job A (rule 30). Polls Job A's row for `run_date` every
    `poll_seconds` until it is terminal, its heartbeat is `stale_after` old, or
    `max_wait` has elapsed. Never raises and never blocks forever.

    Returns (outcome, detail). Outcome is one of the WAIT_* constants. Every
    non-`completed` outcome is logged at ERROR naming the cause; the caller
    proceeds regardless (each stock's own technical_computed_at decides what is
    fresh). `now`/`sleep` are injectable (fake clock in tests)."""
    now = now or (lambda: datetime.now(timezone.utc))
    started = now()
    last_status = None
    while True:
        try:
            row = store.read(run_date, JOB_PRICES)
        except Exception as e:
            row = None
            logger.error(f"batch_runs: could not read Job A's row ({e}); treating it as not found this poll.")

        if row is not None:
            last_status = row["status"]
            if last_status in TERMINAL_STATUSES:
                if last_status == STATUS_COMPLETED:
                    logger.info("Job A (prices_technical) completed; starting Job B.")
                    return WAIT_COMPLETED, last_status
                outcome = WAIT_TIME_BUDGET_STOPPED if last_status == STATUS_TIME_BUDGET else WAIT_FAILED
                logger.error(
                    f"Job A (prices_technical) ended with status={last_status}; Job B proceeds anyway "
                    f"(stocks Job A did not process today are treated as FAILED technical).")
                return outcome, last_status
            beat = _aware(row["heartbeat_at"])
            age = now() - beat if beat is not None else None
            if age is None or age > stale_after:
                logger.error(
                    f"Job A (prices_technical) heartbeat is stale ({age}); treating Job A as dead (killed). "
                    f"Job B proceeds anyway.")
                return WAIT_STALE, str(age)

        waited = now() - started
        if waited >= max_wait:
            if row is None:
                logger.error(
                    f"No Job A (prices_technical) row for {run_date} after waiting {waited}; Job A never ran. "
                    f"Job B proceeds anyway.")
                return WAIT_NEVER_RAN, None
            logger.error(
                f"Job A (prices_technical) still {last_status} after waiting {waited} "
                f"(cap {max_wait}); Job B proceeds anyway.")
            return WAIT_CAP, last_status

        if on_poll is not None:
            try:
                on_poll()
            except Exception as e:
                logger.error(f"batch_runs: on_poll callback failed: {e}")
        # Never sleep past the cap.
        sleep(min(poll_seconds, (max_wait - waited).total_seconds()))  # waited < max_wait here
