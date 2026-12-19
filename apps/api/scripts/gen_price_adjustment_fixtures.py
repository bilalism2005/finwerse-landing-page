"""Regenerate the price-adjustment test fixtures from the live database (READ ONLY).

    cd apps/api && venv/Scripts/python -m scripts.gen_price_adjustment_fixtures --nse-json <path>

Reads stock_candles (daily) with SELECT inside a READ ONLY transaction through the project's own
DATABASE_URL (loaded from apps/api/.env by database.py; never printed) and writes
fixtures/price_adjustment_candles.json (candles within ~60 days either side of each acceptance
event, plus the last few candles before the window, with the stored UTC timestamps untouched) and
fixtures/price_adjustment_nse_rows.json (the NSE rows of those symbols inside each window, plus
the distinct split/bonus/face-value subject strings of the whole NSE file for parser tests).
`--nse-json` is a saved copy of the NSE corporate-actions response (a JSON list of rows).
Not part of any cron; not run by the tests.
"""
import argparse
import json
import os
import re
import sys
from datetime import date, timedelta

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

FIXTURE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'fixtures'))
WINDOW_DAYS = 60
LEAD_CANDLES = 5   # stored candles before the window (a seam pair can straddle a long data gap)

# symbol -> IST event dates the case is about
CASES = {
    "TECHM": [date(2026, 11, 30)],
    "CORDELIA": [date(2026, 8, 25)],
    "TDPOWERSYS": [date(2026, 8, 24)],
    "ARTEMISMED": [date(2021, 9, 23)],
    "KRITIKA": [date(2023, 12, 19)],
    "SHRADHA": [date(2024, 12, 10)],
    "VINNY": [date(2023, 2, 9), date(2023, 2, 24), date(2023, 2, 27)],
    "INDIAGLYCO": [date(2026, 9, 2)],
    "HPAL": [date(2024, 2, 5)],
    "SIGMA": [date(2022, 10, 7)],
    "RADIOCITY": [date(2020, 3, 12)],
    "CUB": [date(2017, 7, 13)],
    "RUCHIRA": [date(2022, 10, 10)],
    "ANUP": [date(2024, 4, 23)],
    "MHRIL": [date(2017, 7, 10), date(2021, 9, 8)],
}
SPLIT_LIKE = re.compile(r"split|splt|sub-?\s*division|face value|consolidation|bonus", re.I)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--nse-json", required=True)
    args = ap.parse_args()

    from sqlalchemy import text
    from database import engine

    with open(args.nse_json, encoding="utf-8") as f:
        nse = json.load(f)

    candles_out, rows_out = {}, {}
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        for symbol, events in CASES.items():
            start, end = min(events) - timedelta(days=WINDOW_DAYS), max(events) + timedelta(days=WINDOW_DAYS)
            lo_ts, hi_ts = start - timedelta(days=1), end + timedelta(days=2)   # UTC slack around IST dates
            rows = conn.execute(
                text("SELECT date, open, high, low, close, volume FROM stock_candles "
                     "WHERE stock_symbol = :s AND timeframe = 'D' AND date >= :lo AND date <= :hi ORDER BY date"),
                {"s": symbol, "lo": lo_ts, "hi": hi_ts}).fetchall()
            lead = conn.execute(
                text("SELECT date, open, high, low, close, volume FROM stock_candles "
                     "WHERE stock_symbol = :s AND timeframe = 'D' AND date < :lo ORDER BY date DESC LIMIT :n"),
                {"s": symbol, "lo": lo_ts, "n": LEAD_CANDLES}).fetchall()
            allrows = list(reversed(lead)) + list(rows)
            candles_out[symbol] = [[r[0].isoformat(), r[1], r[2], r[3], r[4], r[5]] for r in allrows]
            rows_out[symbol] = [
                {k: r.get(k) for k in ("symbol", "exDate", "subject", "isin", "series")}
                for r in nse
                if r["symbol"] == symbol and start <= _ex(r) <= end
            ]
            print(f"{symbol}: {len(allrows)} candles, {len(rows_out[symbol])} NSE rows")

    subjects = sorted({re.sub(r"\s+", " ", r["subject"]).strip() for r in nse if SPLIT_LIKE.search(r["subject"])})
    os.makedirs(FIXTURE_DIR, exist_ok=True)
    with open(os.path.join(FIXTURE_DIR, "price_adjustment_candles.json"), "w", encoding="utf-8") as f:
        json.dump({"note": "stock_candles timeframe D rows as stored (UTC timestamps of IST midnight)",
                   "candles": candles_out}, f, separators=(",", ":"))
    with open(os.path.join(FIXTURE_DIR, "price_adjustment_nse_rows.json"), "w", encoding="utf-8") as f:
        json.dump({"note": "NSE corporates-corporateActions rows per case symbol, plus distinct split-like subjects",
                   "rows": rows_out, "subjects": subjects}, f, separators=(",", ":"))
    print(f"wrote fixtures to {FIXTURE_DIR} ({len(subjects)} distinct split-like subjects)")


def _ex(row) -> date:
    from datetime import datetime
    return datetime.strptime(row["exDate"], "%d-%b-%Y").date()


if __name__ == "__main__":
    main()
