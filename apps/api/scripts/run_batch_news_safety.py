"""Job B of the split daily batch: News + Safety + Sentiment + Overall, then alerts,
NSE filings and old-alert garbage collection.

Render cron start command (apps/api): `python -m scripts.run_batch_news_safety`
Schedule `15 11 * * 1-5` UTC. Waits (up to NEWS_JOB_MAX_WAIT_FOR_PRICES_MINUTES) for Job A's
batch_runs row, then reads Job A's stored technical scores. See
spec/capabilities/batch-performance.md rules 26-32, 33.

Needs only DATABASE_URL, INDIANAPI_KEY and GROQ_API_KEY (no Angel One).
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
    from services.batch_jobs import run_news_safety_job
    from services.batch_processor import BatchProcessor
    from services.batch_runs import BatchRunStore, ist_today
    from services import rescore_mode

    if rescore_mode.mode_active():
        logger.warning("BATCH_MODE=rescore_pending is set: Job B (news_safety) does nothing in this mode; exiting at once.")
        sys.exit(0)

    today = ist_today(datetime.now(timezone.utc))
    if not is_market_open(today):
        logger.info(f"Market is closed today ({today}). Exiting Job B (news_safety) early.")
        sys.exit(0)

    logger.info(
        f"Market is open today ({today}). Starting Job B (news_safety). "
        f"commit={os.getenv('RENDER_GIT_COMMIT') or 'unknown'}"
    )
    db = SessionLocal()

    def post_steps():
        # Alerts need Job B's overall/safety/sentiment AND Job A's technicals (rule 31).
        from services.alerts_processor import AlertsProcessor
        AlertsProcessor(db).run()

        # Scrape new NSE corporate filings for the RAG chatbot
        from services.nse_scraper import NSEFilingsScraper
        logger.info("Starting NSE Filings Sync...")
        NSEFilingsScraper(db).process_announcements()

    def gc_step():
        # Garbage collect triggered alerts older than 30 days
        from sqlalchemy import text
        db.rollback()
        db.execute(text("DELETE FROM alerts WHERE status = 'triggered' AND triggered_date < NOW() - INTERVAL '30 days';"))
        db.commit()
        logger.info("Garbage collected old triggered alerts.")

    try:
        processor = BatchProcessor(db)
        from services.adjustment_stage import AdjustmentContext
        from services.score_snapshot import new_batch_run_id, run_score_snapshot_stage
        result = run_news_safety_job(
            processor, BatchRunStore(SessionLocal), post_steps, gc_step,
            adjustment_factory=lambda: AdjustmentContext.load(db), batch_run_id=new_batch_run_id(),
            snapshot_stage=lambda run_date, run_id: run_score_snapshot_stage(db, run_date, run_id, processor=processor))
    except Exception as e:
        logger.error(f"Job B (news_safety) failed: {e}")
        sys.exit(1)
    finally:
        db.close()
    if result.get("score_snapshot_failed"):
        logger.error("Job B (news_safety) finished but SCORE_SNAPSHOT_FAILED; exiting non-zero.")
        sys.exit(1)
    logger.info("Job B (news_safety) complete.")


if __name__ == "__main__":
    run()
