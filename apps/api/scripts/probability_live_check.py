"""Live check of the stored probability scores (services/probability_check.py). READ ONLY.

    cd apps/api && venv/Scripts/python.exe -m scripts.probability_live_check [--out report.md] [--stocks stocks.csv]

Prints, per timeframe and score fifth, what the stored numbers said against what happened, for every row whose length
(10 / 30 / 126 trading days) has passed; --stocks writes each checked row with its outcome."""
import argparse
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pandas as pd
from dotenv import load_dotenv
from sqlalchemy import text


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--stocks", default=None)
    a = ap.parse_args(argv)
    load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))
    from database import SessionLocal
    from services.probability_check import outcomes, report, summary
    from training.export import read_market
    db = SessionLocal()
    try:
        db.execute(text("SET TRANSACTION READ ONLY"))
        res_ = db.execute(text("select * from stock_probability_daily order by score_date"))
        rows = pd.DataFrame(res_.fetchall(), columns=list(res_.keys()))
        nifty_dates = [r[0] for r in db.execute(text("select date from nifty_index_candles order by date desc limit 400"))]
    finally:
        db.rollback()
        db.close()
    if rows.empty:
        print("no stored rows")
        return 0
    dates = sorted(nifty_dates)
    rows["score_date"] = pd.to_datetime(rows["score_date"])
    # a row is due when at least horizon_days Nifty trading days have closed after its score date
    pos = {pd.Timestamp(d): i for i, d in enumerate(dates)}
    last = len(dates) - 1
    rows["due"] = [pos.get(d, -10**6) + h <= last for d, h in zip(rows["score_date"], rows["horizon_days"])]
    waiting = rows[~rows["due"]].groupby("timeframe").size().to_dict()
    due = rows[rows["due"]]
    res = {}
    if len(due):
        since = (due["score_date"].min() - pd.Timedelta(days=130)).date()
        data = read_market(date.today() + timedelta(days=1), since=since, symbols=due["stock_symbol"].unique().tolist(), min_sessions=1)
        nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
        done = outcomes(due, data["stocks"], nifty)
        res = summary(done)
        if a.stocks:
            done.to_csv(a.stocks, index=False)
    text_out = report(res, waiting)
    print(text_out)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            fh.write(text_out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
