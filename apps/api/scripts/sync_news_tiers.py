"""Populate symbol_mapping.news_tier from the Nifty 100 / Nifty 500 constituent lists.

Manual, run roughly monthly after index reconstitution (and once right after the
news_tier migration) -- NOT part of the daily cron.
See spec/capabilities/daily-batch-data-refresh.md rules 13-14.

    cd apps/api && python -m scripts.sync_news_tiers      # or: python scripts/sync_news_tiers.py

Tiers: 1 = Nifty 100, 2 = Nifty 500 but not Nifty 100, 3 = every other row (so
stocks that dropped out of an index demote). Idempotent. Never touches
last_news_check. Fails closed: if either download fails / is non-200 / parses to
implausibly few rows, exits non-zero with NO database writes.
"""
import csv
import io
import logging
import os
import sys

# Ensure the parent directory (apps/api) is on the path when run as a plain script.
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import httpx
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

NIFTY100_URL = "https://www.niftyindices.com/IndexConstituent/ind_nifty100list.csv"
NIFTY500_URL = "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv"
MIN_NIFTY100_ROWS = 90
MIN_NIFTY500_ROWS = 450

# niftyindices.com rejects requests without a browser User-Agent.
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/csv,*/*;q=0.8",
}


class TierSyncAbort(Exception):
    """Raised for any condition that must abort with no DB writes."""


def download_csv(url: str, client=None) -> str:
    try:
        if client is not None:
            resp = client.get(url, headers=BROWSER_HEADERS, timeout=30.0, follow_redirects=True)
        else:
            resp = httpx.get(url, headers=BROWSER_HEADERS, timeout=30.0, follow_redirects=True)
    except Exception as e:
        raise TierSyncAbort(f"download failed for {url}: {e}")
    if resp.status_code != 200:
        raise TierSyncAbort(f"download of {url} returned HTTP {resp.status_code}")
    return resp.content.decode("utf-8-sig", errors="replace")


def parse_constituents(csv_text: str) -> set:
    """Set of trimmed, upper-cased `Symbol` values from a niftyindices CSV
    (columns: Company Name,Industry,Symbol,Series,ISIN Code)."""
    reader = csv.DictReader(io.StringIO(csv_text))
    symbols = set()
    for row in reader:
        norm = {(k or "").strip().lower(): (v or "") for k, v in row.items()}
        sym = norm.get("symbol", "").strip().upper()
        if sym:
            symbols.add(sym)
    return symbols


def validate_sizes(nifty100: set, nifty500: set):
    if len(nifty100) < MIN_NIFTY100_ROWS:
        raise TierSyncAbort(f"Nifty 100 CSV parsed to only {len(nifty100)} symbols (< {MIN_NIFTY100_ROWS}); refusing to sync")
    if len(nifty500) < MIN_NIFTY500_ROWS:
        raise TierSyncAbort(f"Nifty 500 CSV parsed to only {len(nifty500)} symbols (< {MIN_NIFTY500_ROWS}); refusing to sync")


def assign_tiers(db_symbols, nifty100: set, nifty500: set) -> dict:
    """{db stock_symbol: tier} -- full reassignment of every row. Matching is on
    the trimmed, upper-cased symbol."""
    tiers = {}
    for sym in db_symbols:
        key = (sym or "").strip().upper()
        if key in nifty100:
            tiers[sym] = 1
        elif key in nifty500:
            tiers[sym] = 2
        else:
            tiers[sym] = 3
    return tiers


def main() -> int:
    try:
        n100_text = download_csv(NIFTY100_URL)
        n500_text = download_csv(NIFTY500_URL)
        nifty100 = parse_constituents(n100_text)
        nifty500 = parse_constituents(n500_text)
        validate_sizes(nifty100, nifty500)
    except TierSyncAbort as e:
        logger.error(f"Aborting with no DB changes: {e}")
        return 1

    # Imported here so a download/parse failure never needs a DB connection.
    import models
    from database import SessionLocal

    db = SessionLocal()
    try:
        db_symbols = [r[0] for r in db.query(models.SymbolMapping.stock_symbol).all()]
        tiers = assign_tiers(db_symbols, nifty100, nifty500)

        matched = {(s or "").strip().upper() for s in db_symbols}
        unmatched_100 = sorted(nifty100 - matched)
        unmatched_500 = sorted(nifty500 - matched)
        logger.info(
            f"Unmatched CSV symbols (not in symbol_mapping): nifty100={len(unmatched_100)} "
            f"nifty500={len(unmatched_500)}"
        )
        if unmatched_100:
            logger.info(f"Unmatched Nifty 100 symbols: {unmatched_100}")

        # One transaction; only news_tier is written (last_news_check untouched).
        for tier in (1, 2, 3):
            syms = [s for s, t in tiers.items() if t == tier]
            if syms:
                db.query(models.SymbolMapping).filter(
                    models.SymbolMapping.stock_symbol.in_(syms)
                ).update({models.SymbolMapping.news_tier: tier}, synchronize_session=False)
        db.commit()

        counts = {t: sum(1 for v in tiers.values() if v == t) for t in (1, 2, 3)}
        logger.info(f"news_tier synced: tier1={counts[1]} tier2={counts[2]} tier3={counts[3]} (total {len(tiers)})")
        return 0
    except Exception as e:
        db.rollback()
        logger.error(f"DB error, rolled back, no changes applied: {e}")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
