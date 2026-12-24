"""Fill stock_scores.sector from NSE's own classification (spec/data.md, spec/capabilities/portfolio-health.md).

Manual, run after the first fill and then roughly monthly (sectors rarely change) -- NOT part of any cron.

    cd apps/api && python -m scripts.sync_sectors [--dry-run] [--symbols HAL,ETERNAL] [--delay 1.5]

Source: NSE quote data (GetQuoteApi getSymbolData -> equityResponse[0].secInfo.sector), NSE's
four-level classification (macro / sector / industry / basic industry); we store the "sector" level
(about 22 values, e.g. "Capital Goods", "Financial Services"). Only stock_scores.sector is ever
written, only for rows that already exist. No daily job writes this column, so the keyed upserts of
the batch never touch it.

Fails closed: every value is read first; if fewer than MIN_MATCH_RATE of the stocks asked for come
back with a sector, nothing is written. A stock NSE gives no sector for keeps its old value.
--dry-run does everything except the write.
"""
import argparse
import logging
import os
import random
import sys
import time
from typing import Optional

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import httpx
from sqlalchemy import text

logger = logging.getLogger("sync_sectors")
BASE = "https://www.nseindia.in"
QUOTE = BASE + "/api/NextApi/apiClient/GetQuoteApi?functionName=getSymbolData&marketType=N&series=EQ&symbol={sym}"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
           "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9", "Referer": BASE + "/"}
MIN_MATCH_RATE = 0.80
MAX_LEN = 80
# A few stocks still carry NSE's old all-capitals names (seen 2026-12-24): folded into the current names.
OLD_NAMES = {"SERVICES": "Services", "CONSTRUCTION": "Construction", "AUTOMOBILE": "Automobile and Auto Components",
             "HEALTHCARE SERVICES": "Healthcare"}


def sector_from(payload) -> Optional[str]:
    """equityResponse[0].secInfo.sector, cleaned; None when missing, blank or '-'. Pure (tested)."""
    try:
        sec = payload["equityResponse"][0]["secInfo"]["sector"]
    except (KeyError, IndexError, TypeError):
        return None
    if not isinstance(sec, str):
        return None
    sec = " ".join(sec.split())
    if not sec or sec in {"-", "NA", "N/A"} or len(sec) > MAX_LEN:
        return None
    return OLD_NAMES.get(sec.upper(), sec) if sec.isupper() else sec


class Client:
    def __init__(self, delay: float):
        self.delay = delay
        self.client = None
        self.strikes = 0
        self.fresh()

    def fresh(self):
        if self.client is not None:
            self.client.close()
        self.client = httpx.Client(headers=HEADERS, timeout=30, follow_redirects=True)
        self.client.get(BASE + "/")
        time.sleep(self.delay)

    def sector(self, sym: str) -> Optional[str]:
        for attempt in range(3):
            time.sleep(self.delay * random.uniform(0.8, 1.4))
            try:
                r = self.client.get(QUOTE.format(sym=sym))
            except httpx.HTTPError as e:
                logger.warning(f"network {type(e).__name__} on {sym}")
                r = None
            if r is not None and r.status_code == 200:
                self.strikes = 0
                try:
                    return sector_from(r.json())
                except ValueError:
                    return None
            if r is not None and r.status_code == 404:
                return None
            self.strikes += 1
            logger.warning(f"NSE pushed back ({r.status_code if r is not None else 'no answer'}) on {sym}, pausing")
            if self.strikes >= 8:
                raise RuntimeError("NSE keeps refusing: stopping with no writes (re-run later)")
            time.sleep(60 * (attempt + 1))
            self.fresh()
        return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="")
    ap.add_argument("--delay", type=float, default=1.5)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    from dotenv import load_dotenv
    load_dotenv()
    from database import SessionLocal

    db = SessionLocal()
    try:
        if a.symbols:
            symbols = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
        else:
            symbols = [r[0] for r in db.execute(text(
                "select s.stock_symbol from stock_scores s left join symbol_mapping m on m.stock_symbol = s.stock_symbol "
                "where coalesce(m.instrument_type, '') <> 'etf' and s.stock_symbol not ilike '%nsetest%' order by 1")).all()]
        nse = Client(a.delay)
        found = {}
        for i, sym in enumerate(symbols, 1):
            sec = nse.sector(sym)
            if sec:
                found[sym] = sec
            if i % 100 == 0 or i == len(symbols):
                logger.info(f"SECTORS {i}/{len(symbols)} read, {len(found)} with a sector")
        rate = len(found) / len(symbols) if symbols else 0.0
        if rate < MIN_MATCH_RATE:
            logger.error(f"SECTORS_ABORT only {rate:.0%} of stocks came back with a sector (need {MIN_MATCH_RATE:.0%}): no writes")
            return 1
        counts = {}
        for sec in found.values():
            counts[sec] = counts.get(sec, 0) + 1
        logger.info("SECTORS_FOUND " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])))
        if a.dry_run:
            logger.info(f"SECTORS_DRY_RUN would write {len(found)} rows")
            return 0
        stmt = text("update stock_scores set sector = :sec where stock_symbol = :sym and sector is distinct from :sec")
        changed = 0
        for sym, sec in found.items():
            changed += db.execute(stmt, {"sym": sym, "sec": sec}).rowcount or 0
        db.commit()
        logger.info(f"SECTORS_DONE {len(found)} stocks with a sector, {changed} rows changed")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
