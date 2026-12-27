import sys
import os
import logging
from datetime import date
from dotenv import load_dotenv

# Ensure the parent directory (apps/api) is in the python path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from config.holidays import is_market_open
from database import SessionLocal
from services.batch_processor import BatchProcessor

load_dotenv()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def run():
    from services import rescore_mode
    if rescore_mode.mode_active():
        # Manual re-score mode (price-adjustment rules 45-50): any day, pending stocks only.
        db = SessionLocal()
        try:
            code = rescore_mode.run_rescore_pending(db, BatchProcessor(db))
        except Exception as e:
            logger.error(f"BATCH_MODE=rescore_pending failed: {e}")
            code = 1
        finally:
            db.close()
        sys.exit(code)

    # 1. Check if today is a trading day
    today = date.today()
    if not is_market_open(today):
        logger.info(f"Market is closed today ({today}). Exiting cron job early.")
        sys.exit(0)
        
    logger.info(f"Market is open today ({today}). Starting daily batch job for Finwerse scores...")
    
    # 2. Run the batch processor
    db = SessionLocal()
    adjustment = None
    stages_failed = []
    crashed = False
    try:
        processor = BatchProcessor(db)
        # Price adjustment: NSE sync, then the run context (spec/capabilities/price-adjustment.md rule 23).
        from services.adjustment_stage import prepare_run
        adjustment = prepare_run(db)
        processor.adjustment = adjustment
        # Ask AI write-back queue (C17): apply the chat's queued news before any stock is scored.
        from services.batch_jobs import drain_ask_ai_queue, retry_unscored_news
        drain_ask_ai_queue(processor)
        retry_unscored_news(processor)  # sentiment-feed.md N10 (only with SENTIMENT_AI_ENABLED on)
        # Data Foundations stages (spec/capabilities/data-foundations-for-models.md). Neither ever raises.
        from services.nifty_index import ist_today, run_nifty_sync_stage
        from services.score_snapshot import new_batch_run_id, run_score_snapshot_stage
        run_date = ist_today()   # the date this run started
        nifty = run_nifty_sync_stage(processor)
        processor.run()
        adjustment.finish()
        # LAST in the loop and before alerts.
        snapshot = run_score_snapshot_stage(db, run_date, new_batch_run_id(), processor=processor)
        stages_failed = [name for name, outcome in (("NIFTY_SYNC_FAILED", nifty), ("SCORE_SNAPSHOT_FAILED", snapshot))
                         if outcome.failed]
        
        # 3. Run Alerts Processor immediately after scores are updated
        from services.alerts_processor import AlertsProcessor
        alerts = AlertsProcessor(db)
        alerts.run()
        
        # 4. Scrape new NSE corporate filings for the RAG chatbot
        from services.nse_scraper import NSEFilingsScraper
        logger.info("Starting NSE Filings Sync...")
        scraper = NSEFilingsScraper(db)
        scraper.process_announcements()
        
    except Exception as e:
        logger.error(f"Failed to run batch processor: {e}")
        crashed = True
    finally:
        # Garbage collect triggered alerts older than 30 days
        try:
            db.rollback()
            from sqlalchemy import text
            db.execute(text("DELETE FROM alerts WHERE status = 'triggered' AND triggered_date < NOW() - INTERVAL '30 days';"))
            db.commit()
            logger.info("Garbage collected old triggered alerts.")
        except Exception as gc_e:
            logger.error(f"Failed to garbage collect alerts: {gc_e}")
            
        db.close()
    
    code = 1 if crashed else 0
    if not crashed and adjustment is not None and adjustment.sync_failed:
        # Everything above scored from the stored actions; fail the cron visibly (rule 24).
        logger.error("Batch finished but CORPORATE_ACTIONS_SYNC_FAILED; exiting non-zero.")
        code = 1
    if not crashed and stages_failed:
        logger.error(f"Batch finished but {', '.join(stages_failed)}; exiting non-zero.")
        code = 1
    if not crashed:
        logger.info("Batch job complete.")
    # LAST of all (rule 63): the probability scores in a fresh process, after alerts and filings, so they can never
    # stop those steps and the batch's memory is released first (2026-12-22: in-process it was killed at 512 MB).
    from scripts.run_probability_stage import hand_over
    hand_over(code)

if __name__ == "__main__":
    run()
