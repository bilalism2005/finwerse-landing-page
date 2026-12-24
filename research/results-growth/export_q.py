"""READ-ONLY: export parsed quarterly results (market data, no user data) to a local pickle."""
import os, sys
API = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "apps", "api")
sys.path.insert(0, API)
from dotenv import load_dotenv
load_dotenv(os.path.join(API, ".env"))
import pandas as pd
from sqlalchemy import text
from database import SessionLocal

db = SessionLocal()
try:
    rows = db.execute(text(
        "select stock_symbol, period_start, period_end, statement, filed_at, revenue, total_income, profit, eps_basic "
        "from quarterly_results where parse_status = 'ok' and filed_at < '2026-12-22'")).all()
finally:
    db.close()
df = pd.DataFrame(rows, columns=["symbol", "period_start", "period_end", "statement", "filed_at", "revenue", "total_income", "profit", "eps"])
out = r"./quarterly.pkl"
df.to_pickle(out)
print(len(df), df.symbol.nunique(), df.filed_at.min(), df.filed_at.max())
