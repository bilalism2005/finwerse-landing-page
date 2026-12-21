"""Read-only export of adjusted daily candles BEFORE 2022-01-01 (the locked exam years are never read)."""
import os, sys, pickle
sys.path.insert(0, os.getcwd())
from dotenv import load_dotenv; load_dotenv(os.path.join(os.getcwd(), ".env"))
from sqlalchemy import text
from database import SessionLocal
from services import price_adjustment as pa
import numpy as np
db = SessionLocal()
db.execute(text("SET TRANSACTION READ ONLY"))
syms = [r[0] for r in db.execute(text("select stock_symbol from symbol_mapping where training_eligible and coalesce(instrument_type,'')<>'etf' order by 1"))]
groups = {}
for s, seam, f, ex in db.execute(text("select stock_symbol, seam_date, applied_factor, ex_date from corporate_actions where status='applied' and seam_date is not null and applied_factor is not null")):
    g = groups.setdefault(s, {})
    g[(seam, f)] = pa.AppliedGroup(seam, f, ex)
nifty = [(r[0], float(r[1])) for r in db.execute(text("select date, close from nifty_index_candles where date < '2022-01-01' and date >= '2008-01-01' order by date"))]
db.rollback()
out = {}
for i in range(0, len(syms), 100):
    part = syms[i:i+100]
    db.execute(text("SET TRANSACTION READ ONLY"))
    rows = db.execute(text("select stock_symbol, date, open, high, low, close, volume from stock_candles where timeframe='D' and stock_symbol = any(:s) and date < '2021-12-31 18:30+00' and date >= '2009-01-01' order by stock_symbol, date"), {"s": part}).fetchall()
    db.rollback()
    by = {}
    for r in rows:
        by.setdefault(r[0], []).append(tuple(r[1:]))
    for s, rs in by.items():
        if len(rs) < 260: continue
        rs = pa.adjust_candle_rows(rs, list(groups.get(s, {}).values()))
        d = pa.ist_trading_dates([x[0] for x in rs])
        out[s] = (d, np.array([[x[1], x[2], x[3], x[4], x[5] or 0] for x in rs], dtype="float64"))
    print(f"{min(i+100,len(syms))}/{len(syms)} symbols, kept {len(out)}", flush=True)
with open(sys.argv[1], "wb") as fh:
    pickle.dump({"stocks": out, "nifty": nifty}, fh)
print("rows", sum(len(v[0]) for v in out.values()), "nifty", len(nifty))
