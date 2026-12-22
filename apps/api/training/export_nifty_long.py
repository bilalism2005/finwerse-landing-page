"""Export the full Nifty 50 closing history before the lock date (READ-ONLY), for the Long-timeframe market study.

    venv/Scripts/python.exe -m training.export_nifty_long <out.pkl>"""
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from dotenv import load_dotenv
from sqlalchemy import text

from training import config


def main(out: str) -> int:
    load_dotenv()
    from database import SessionLocal
    db = SessionLocal()
    try:
        db.execute(text("set transaction read only"))
        rows = [(r[0], float(r[1])) for r in db.execute(
            text("select date, close from nifty_index_candles where date < :l and close > 0 order by date"),
            {"l": config.LOCK_DATE})]
    finally:
        db.close()
    if rows and rows[-1][0] >= config.LOCK_DATE:
        raise SystemExit("locked years reached the export")
    with open(out, "wb") as fh:
        pickle.dump({"nifty": rows, "lock_date": config.LOCK_DATE.isoformat()}, fh)
    print(f"nifty rows {len(rows)} from {rows[0][0]} to {rows[-1][0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
