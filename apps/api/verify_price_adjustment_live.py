"""READ-ONLY live check for Stage 1 of spec/capabilities/price-adjustment.md. NOT part of the
default test run (verify_price_adjustment.py is the offline gate).

Run: `venv/Scripts/python verify_price_adjustment_live.py` from apps/api.
Needs DATABASE_URL (loaded from .env, never printed) and internet access.
  1. Live NSE: one real fetch of the last 30 days (+ announced ex-dates) through
     services.corporate_actions_sync, classified; prints counts only.
  2. ETF heuristic over the real symbol_mapping (SELECT stock_symbol, company_name only, inside a
     READ ONLY transaction): proposed ETF count, the 50-150 band, a sample of what it did not catch.
Writes nothing anywhere.
"""
import re
import sys
from datetime import date, timedelta

from sqlalchemy import text

from database import engine
from scripts import classify_instruments as ci
from services import corporate_actions_sync as sync

failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


with engine.connect() as conn:
    conn.execute(text("SET TRANSACTION READ ONLY"))
    rows = conn.execute(text("SELECT stock_symbol, company_name FROM symbol_mapping")).fetchall()
symbols = [r[0] for r in rows]

today = date.today()
try:
    raw = sync.fetch_nse_actions(today - timedelta(days=30), today + timedelta(days=30))
except sync.NseSyncError as e:
    check(f"live NSE fetch ({e.reason})", False)
else:
    batch = sync.classify_rows(raw, symbols)
    print(f"  fetched={len(raw)} stored_candidates={len(batch.actions)} not_stored={batch.rows_not_stored} "
          f"unmatched_symbols={len(batch.unmatched_symbols)} bad_date={batch.rows_bad_date}")
    check("live NSE returns rows with symbol/exDate/subject", len(raw) > 0)
    check("live NSE rows classify without a bad date", batch.rows_bad_date == 0)

proposal = ci.propose([(r[0], r[1]) for r in rows], ci.load_overrides())
n = sum(1 for k in proposal.values() if k == "etf")
print(f"  symbol_mapping={len(rows)} proposed_etfs={n}")
check(f"proposed ETF count {n} inside the plausibility band {ci.ETF_COUNT_BAND}", ci.ETF_COUNT_BAND[0] <= n <= ci.ETF_COUNT_BAND[1])
missed = sorted(s for s, k in proposal.items() if k == "equity" and re.search(r"GOLD|SILVER|LIQUID|NIFTY|NEXT50|SENSEX", s))
print(f"  ETF-looking symbols the heuristic leaves as equity (candidates for config/instrument_overrides.json): {len(missed)}")

sys.exit(1 if failures else 0)
