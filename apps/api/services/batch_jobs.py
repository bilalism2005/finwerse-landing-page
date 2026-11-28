"""Orchestration of the two split daily-batch jobs
(spec/capabilities/batch-performance.md rules 25-32, 35).

  Job A  prices_technical : stock loop (candles + Technical), batch_runs row, heartbeat.
  Job B  news_safety      : wait for Job A, stock loop (news + Safety + Overall), then
                            alerts -> NSE filings -> old-alert GC, then the batch_runs
                            row is closed (so it records the whole pipeline).

The entry scripts (scripts/run_batch_prices_technical.py, run_batch_news_safety.py)
are thin wrappers; everything testable lives here with injectable dependencies.
"""
import logging
from datetime import datetime, timezone

from services import batch_runs
from services.batch_runs import (
    JOB_NEWS, JOB_PRICES, STATUS_COMPLETED, STATUS_FAILED, STATUS_TIME_BUDGET,
    BatchRunTracker, ist_today, wait_for_prices_job,
)

logger = logging.getLogger(__name__)


def _finish_counts(result: dict) -> dict:
    return dict(total=result["total"], ok=result["ok"], failed=result["failed"],
                skipped=result["skipped"], summary=result["summary_json"])


def run_prices_technical_job(processor, store, now=None, prices_budget=None):
    """Job A. Returns the processor's result dict. An uncaught crash marks the
    row `failed` and re-raises (the script exits non-zero)."""
    from services.batch_processor import prices_job_time_budget
    now = now or (lambda: datetime.now(timezone.utc))
    budget = prices_budget if prices_budget is not None else prices_job_time_budget()
    run_date = ist_today(now())
    tracker = BatchRunTracker(store, JOB_PRICES, run_date, now=now)
    tracker.start()
    try:
        result = processor.run(job=JOB_PRICES, time_budget=budget, heartbeat=tracker.heartbeat)
    except Exception as e:
        logger.error(f"Job A (prices_technical) crashed: {e}")
        tracker.finish(STATUS_FAILED)
        raise
    status = STATUS_TIME_BUDGET if result["time_budget_stopped"] else STATUS_COMPLETED
    tracker.finish(status, **_finish_counts(result))
    logger.info(f"Job A (prices_technical) finished with status={status}.")
    return result


def run_news_safety_job(processor, store, post_steps, gc_step=None, now=None, sleep=None,
                        news_budget=None, max_wait=None, poll_seconds=None):
    """Job B. `post_steps()` runs alerts then the NSE filings sync; `gc_step()` the
    old-triggered-alerts garbage collection (always attempted, as in run_daily_batch).
    Returns the processor's result dict. The row becomes terminal only after the post
    steps finish; any crash marks it `failed` and re-raises (the script exits non-zero)."""
    import time
    from services.batch_processor import news_job_max_wait, news_job_time_budget
    now = now or (lambda: datetime.now(timezone.utc))
    sleep = sleep or time.sleep
    budget = news_budget if news_budget is not None else news_job_time_budget()
    cap = max_wait if max_wait is not None else news_job_max_wait()
    started = now()  # the budget clock starts here: it includes the wait for Job A
    run_date = ist_today(started)
    tracker = BatchRunTracker(store, JOB_NEWS, run_date, now=now)
    tracker.start()
    try:
        # The wait can never exceed Job B's own budget.
        wait_kwargs = {} if poll_seconds is None else {"poll_seconds": poll_seconds}
        outcome, detail = wait_for_prices_job(
            store, run_date, min(cap, budget), now=now, sleep=sleep,
            on_poll=lambda: tracker.heartbeat(force=True), **wait_kwargs)
        if outcome != batch_runs.WAIT_COMPLETED:
            logger.error(f"Job B proceeds after Job A outcome={outcome} ({detail}).")

        result = processor.run(job=JOB_NEWS, time_budget=budget, budget_started_at=started,
                               heartbeat=tracker.heartbeat)
        status = STATUS_TIME_BUDGET if result["time_budget_stopped"] else STATUS_COMPLETED

        post_steps()  # alerts, then NSE filings (rule 31)
    except Exception as e:
        logger.error(f"Job B (news_safety) failed: {e}")
        tracker.finish(STATUS_FAILED)
        raise
    finally:
        # As in run_daily_batch.py: the old-alert GC is attempted however the rest ended.
        if gc_step is not None:
            try:
                gc_step()
            except Exception as gc_e:
                logger.error(f"Failed to garbage collect alerts: {gc_e}")
    # Terminal status written only after alerts + filings finished (rule 31).
    tracker.finish(status, **_finish_counts(result))
    logger.info(f"Job B (news_safety) finished with status={status}.")
    return result
