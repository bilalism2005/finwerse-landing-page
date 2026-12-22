"""READ-ONLY export of adjusted daily candles and the Nifty 50 BEFORE the lock date, to a local cache file.
Run with the API's own environment (database access):  cd apps/api && venv/Scripts/python.exe -m training.export <out.pkl>
Market tables only (symbol_mapping, stock_candles, corporate_actions, nifty_index_candles); no user data."""
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
from dotenv import load_dotenv
from sqlalchemy import text

from training import config


def main(out_path: str) -> int:
    data = read_market(config.LOCK_DATE)
    latest = max(d[-1] for d, _ in data["stocks"].values())
    if latest >= np.datetime64(config.LOCK_DATE):
        raise SystemExit("refusing to write: data at or after the lock date was read")
    with open(out_path, "wb") as fh:
        pickle.dump({"stocks": data["stocks"], "nifty": data["nifty"], "lock_date": config.LOCK_DATE.isoformat(),
                     "programme": config.PROGRAMME_VERSION}, fh)
    print(f"stocks {len(data['stocks'])} rows {sum(len(d) for d, _ in data['stocks'].values())} nifty {len(data['nifty'])} latest {latest}")
    return 0


def read_market(until, since=None, on_chunk=None, symbols=None, min_sessions=None) -> dict:
    """Read candles and the Nifty 50 for dates before `until` (READ ONLY). The development export passes the lock date;
    only the final-exam export (training/exam.py, owner-approved) passes a later date. `since` (default HISTORY_FROM)
    lets a caller read only recent years. `on_chunk(stocks, nifty_rows)` (the daily probability stage) receives each chunk of up to
    100 adjusted stocks instead of keeping them all, so memory stays small; the result's "stocks" is then empty.
    `symbols` limits the read; `min_sessions` (default MIN_SESSIONS) is the fewest candles a stock needs to be kept."""
    load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))
    from database import SessionLocal
    from services import price_adjustment as pa
    lock = until.isoformat()
    db = SessionLocal()
    try:
        db.execute(text("SET TRANSACTION READ ONLY"))
        syms = [r[0] for r in db.execute(text(
            "select stock_symbol from symbol_mapping where training_eligible and coalesce(instrument_type,'') <> 'etf' order by 1"))]
        if symbols is not None:
            want = set(symbols)
            syms = [s for s in syms if s in want]
        groups = {}
        for s, seam, f, ex in db.execute(text("select stock_symbol, seam_date, applied_factor, ex_date from corporate_actions "
                                              "where status = 'applied' and seam_date is not null and applied_factor is not null")):
            groups.setdefault(s, {})[(seam, f)] = pa.AppliedGroup(seam, f, ex)
        nifty = [(r[0], float(r[1])) for r in db.execute(
            text("select date, close from nifty_index_candles where date >= :f and date < :l order by date"),
            {"f": config.NIFTY_FROM.isoformat(), "l": lock})]
        db.rollback()
        stocks = {}
        for i in range(0, len(syms), 100):
            part = syms[i:i + 100]
            db.execute(text("SET TRANSACTION READ ONLY"))
            rows = db.execute(text(
                "select stock_symbol, date, open, high, low, close, volume from stock_candles where timeframe = 'D' "
                "and stock_symbol = any(:s) and date >= :f and date < (:l)::date - interval '5 hours 30 minutes' order by stock_symbol, date"),
                {"s": part, "f": (since or config.HISTORY_FROM).isoformat(), "l": lock}).fetchall()
            db.rollback()
            by = {}
            for r in rows:
                by.setdefault(r[0], []).append(tuple(r[1:]))
            for s, rs in by.items():
                if len(rs) < (config.MIN_SESSIONS if min_sessions is None else min_sessions):
                    continue
                rs = pa.adjust_candle_rows(rs, list(groups.get(s, {}).values()))
                dates = pa.ist_trading_dates([x[0] for x in rs])
                stocks[s] = (dates, np.array([[x[1], x[2], x[3], x[4], x[5] or 0] for x in rs], dtype="float64"))
            if on_chunk is not None:
                on_chunk(stocks, nifty)
                stocks = {}
            else:
                print(f"{min(i + 100, len(syms))}/{len(syms)} symbols", flush=True)
    finally:
        db.rollback()
        db.close()
    return {"stocks": stocks, "nifty": nifty}


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
