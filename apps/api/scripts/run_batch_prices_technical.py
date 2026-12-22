"""Job A of the split daily batch: Prices (Angel One candles) + Technical scores.

Render cron start command (apps/api): `python -m scripts.run_batch_prices_technical`
Schedule `15 10 * * 1-5` UTC. See spec/capabilities/batch-performance.md rules 25, 29, 30, 33.

Needs only DATABASE_URL and the ANGEL_ONE_* credentials (no IndianAPI / Groq).
"""
import sys
import os
import logging
from datetime import datetime, timezone
from dotenv import load_dotenv

# Ensure the parent directory (apps/api) is in the python path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

load_dotenv()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def run():
    from config.holidays import is_market_open
    from database import SessionLocal
    from services.batch_jobs import run_prices_technical_job
    from services.batch_processor import BatchProcessor
    from services.batch_runs import BatchRunStore, ist_today
    from services import rescore_mode

    if rescore_mode.mode_active():
        # Manual re-score mode (price-adjustment rules 45-50): any day, pending stocks only, no batch_runs row.
        db = SessionLocal()
        try:
            code = rescore_mode.run_rescore_pending(db, BatchProcessor(db))
        except Exception as e:
            logger.error(f"BATCH_MODE=rescore_pending failed: {e}")
            code = 1
        finally:
            db.close()
        sys.exit(code)

    today = ist_today(datetime.now(timezone.utc))
    if not is_market_open(today):
        logger.info(f"Market is closed today ({today}). Exiting Job A (prices_technical) early.")
        sys.exit(0)

    logger.info(
        f"Market is open today ({today}). Starting Job A (prices_technical). "
        f"commit={os.getenv('RENDER_GIT_COMMIT') or 'unknown'}"
    )
    db = SessionLocal()
    try:
        processor = BatchProcessor(db)
        from services.adjustment_stage import prepare_run
        from services.nifty_index import run_nifty_sync_stage
        from services.score_snapshot import new_batch_run_id
        from services.probability_scoring import run_probability_stage
        result = run_prices_technical_job(
            processor, BatchRunStore(SessionLocal), adjustment_factory=lambda: prepare_run(db),
            nifty_stage=lambda: run_nifty_sync_stage(processor), batch_run_id=new_batch_run_id(),
            probability_stage=lambda: run_probability_stage(db))
    except Exception as e:
        logger.error(f"Job A (prices_technical) failed: {e}")
        sys.exit(1)
    finally:
        db.close()
    if result.get("adjustment_sync_failed"):
        # Scoring finished from the stored corporate actions; the exit code makes Render show the run failed.
        logger.error("Job A (prices_technical) finished but CORPORATE_ACTIONS_SYNC_FAILED; exiting non-zero.")
        sys.exit(1)
    if result.get("nifty_sync_failed"):
        # Every stock was scored; the exit code makes Render send its failure email.
        logger.error("Job A (prices_technical) finished but NIFTY_SYNC_FAILED; exiting non-zero.")
        sys.exit(1)
    if result.get("probability_scores_failed"):
        # Every stock was scored; yesterday's probability rows stay. The exit code makes Render send its failure email.
        logger.error("Job A (prices_technical) finished but PROBABILITY_SCORES_FAILED; exiting non-zero.")
        sys.exit(1)
    logger.info("Job A (prices_technical) complete.")


if __name__ == "__main__":
    run()
