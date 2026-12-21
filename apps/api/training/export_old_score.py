"""READ-ONLY export of the old technical score's stored daily history BEFORE the lock date, so every trained model can
be compared with what the app shows today on exactly the same cases.
    cd apps/api && venv/Scripts/python.exe -m training.export_old_score <out.pkl>"""
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from dotenv import load_dotenv
from sqlalchemy import text

from training import config


def main(out_path: str) -> int:
    load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))
    from database import SessionLocal
    db = SessionLocal()
    try:
        db.execute(text("SET TRANSACTION READ ONLY"))
        rows = db.execute(text(
            "select stock_symbol, (date at time zone 'Asia/Kolkata')::date, technical_score_short, technical_score_medium "
            "from stock_historical_scores where date >= :f and date < (:l)::date - interval '5 hours 30 minutes'"),
            {"f": config.SIGNALS_FROM.isoformat(), "l": config.LOCK_DATE.isoformat()}).fetchall()
    finally:
        db.rollback()
        db.close()
    with open(out_path, "wb") as fh:
        pickle.dump({"rows": [tuple(r) for r in rows], "lock_date": config.LOCK_DATE.isoformat()}, fh)
    print(f"rows {len(rows)} latest {max(r[1] for r in rows)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
