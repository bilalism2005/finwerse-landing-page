"""The `probability_scores` stage in its own process (spec/capabilities/probability-scores.md rule 63).

The daily batch entry scripts hand over to this script as their very LAST step with `os.execv`, which replaces the
batch process (and frees all of its memory) with a fresh one: on 2026-12-22 the stage ran inside the batch process,
pushed the 512 MB cron over its limit and was killed, and the alerts and NSE filings steps after it never ran.
Now every other step has already finished when this starts, and a failure here can only cost the probability rows.

    python -m scripts.run_probability_stage [--prior-exit N]

Exits with the larger of N (the batch's own result) and 1 when the stage failed, so Render still reports either."""
import argparse
import logging
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prior-exit", type=int, default=0)
    a = ap.parse_args(argv)
    from database import SessionLocal
    from services.probability_scoring import run_probability_stage
    db = SessionLocal()
    try:
        outcome = run_probability_stage(db)
    finally:
        db.close()
    code = a.prior_exit
    if outcome.failed:
        logger.error("Batch finished but PROBABILITY_SCORES_FAILED; exiting non-zero.")
        code = max(code, 1)
    return code


def hand_over(prior_exit: int) -> None:
    """Called by the batch entry scripts as their last line: replace this process with the stage (Linux execv). When
    the switch is off nothing is started and the batch ends as before (exit code on failure, plain return on success)."""
    from services.probability_scoring import switch_enabled
    sys.stdout.flush()
    sys.stderr.flush()
    if not switch_enabled():
        logging.getLogger(__name__).info("PROBABILITY_SCORES skipped: PROBABILITY_SCORES_ENABLED is off")
        if prior_exit:
            sys.exit(prior_exit)
        return                          # exactly as before the stage existed: the script just ends
    os.execv(sys.executable, [sys.executable, "-m", "scripts.run_probability_stage", "--prior-exit", str(prior_exit)])


if __name__ == "__main__":
    sys.exit(main())
