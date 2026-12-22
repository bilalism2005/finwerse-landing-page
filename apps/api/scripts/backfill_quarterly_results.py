"""Backfill quarterly company results from NSE's free filings into `quarterly_results` (owner 2026-12-22,
spec/capabilities/probability-scores.md rule 66).

For each company stock (ETFs excluded) it reads two NSE lists:
  * /api/corporates-financial-results  (results filed up to about Feb 2025, XBRL ~20 KB each)
  * /api/integrated-filing-results     (SEBI "Integrated Filing - Financials", 2025 onward, XBRL ~230 KB each)
then downloads each filing's XBRL file, takes the quarter's numbers out IN MEMORY (sales, other income, total income,
expenses, profit before tax, profit, basic EPS) and stores one small row. Raw files are never kept. Each row keeps the
time the result went public (filed_at), so a model can use a result only from the day it was known; a restated filing
is a new row, never an overwrite.

Resumable: a filing whose source_url is already stored is skipped. Polite: about one request a second, with a long
pause and a fresh session when NSE pushes back. Safe XML: a file that declares a DOCTYPE or entities is refused.

    python -m scripts.backfill_quarterly_results [--symbols A,B] [--limit N] [--delay 1.2]
"""
import argparse
import logging
import os
import random
import sys
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import httpx
from sqlalchemy import text

logger = logging.getLogger("quarterly_results")
IST = ZoneInfo("Asia/Kolkata")
BASE = "https://www.nseindia.in"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
           "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9", "Referer": BASE + "/"}
MAX_BYTES = 40_000_000           # most results files are 20-300 KB; some large groups file several MB (seen 2026-12-22)

# XBRL element (local name) -> column. First match wins for EPS.
FIELDS = {
    "RevenueFromOperations": "revenue",
    "OtherIncome": "other_income",
    "Income": "total_income",
    "Expenses": "total_expenses",
    "ProfitBeforeTax": "profit_before_tax",
    "ProfitLossForPeriod": "profit",
    "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations": "eps_basic",
    "BasicEarningsLossPerShareFromContinuingOperations": "eps_basic",
    # Banks file under the banking layout: interest earned is their sales line.
    "InterestEarned": "revenue",
    "ProfitLossFromOrdinaryActivitiesBeforeTax": "profit_before_tax",
    "ProfitLossForThePeriod": "profit",
    "BasicEarningsPerShareAfterExtraordinaryItems": "eps_basic",
}
NUMBER_COLUMNS = ("revenue", "other_income", "total_income", "total_expenses", "profit_before_tax", "profit", "eps_basic")


# ---------------------------------------------------------------- parsing (pure, tested in verify_quarterly_results.py)

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_xbrl(content: bytes, start: date, end: date) -> Tuple[Dict[str, float], str]:
    """Numbers of the quarter start..end from one XBRL file: only facts whose context is exactly that period and has no
    dimension (segment). Returns (numbers, status) with status ok | no_numbers | failed."""
    head = content[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in content.lower():
        return {}, "failed"
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return {}, "failed"
    want = (start.isoformat(), end.isoformat())
    contexts = set()
    for ctx in root.iter():
        if _local(ctx.tag) != "context":
            continue
        if any(_local(e.tag) in ("segment", "scenario") for e in ctx.iter()):
            continue
        s = e_ = None
        for e in ctx.iter():
            n = _local(e.tag)
            if n == "startDate":
                s = (e.text or "").strip()
            elif n == "endDate":
                e_ = (e.text or "").strip()
        if (s, e_) == want and ctx.get("id"):
            contexts.add(ctx.get("id"))
    out: Dict[str, float] = {}
    if not contexts:
        # Older NSE files (to about early 2022) reference "OneD" (the quarter; "FourD" is year to date) without
        # defining it; their only defined contexts carry a dimension. Use OneD only when the file defines no plain one.
        contexts = {"OneD"}
    for el in root.iter():
        col = FIELDS.get(_local(el.tag))
        if col is None or col in out or el.get("contextRef") not in contexts:
            continue
        try:
            out[col] = float((el.text or "").strip())
        except ValueError:
            continue
    return out, ("ok" if out else "no_numbers")


def _d(s: str) -> date:
    return datetime.strptime(s.strip().title(), "%d-%b-%Y").date()


def _ts(s: str) -> datetime:
    return datetime.strptime(s.strip().title(), "%d-%b-%Y %H:%M:%S").replace(tzinfo=IST)


def quarter_start(end: date) -> date:
    m = end.month - 2
    y = end.year
    if m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


def filings_from_lists(symbol: str, old_rows: List[dict], new_rows: List[dict]) -> List[dict]:
    """Both NSE lists -> one list of filings to fetch (quarterly, with an XBRL link and a public time)."""
    out = []
    for r in old_rows:
        url = (r.get("xbrl") or "").strip()
        if not url.lower().endswith(".xml") or (r.get("period") or "").lower() != "quarterly":
            continue
        try:
            out.append({"stock_symbol": symbol, "period_start": _d(r["fromDate"]), "period_end": _d(r["toDate"]),
                        "statement": "consolidated" if (r.get("consolidated") or "").lower().startswith("consolidated") else "standalone",
                        "filed_at": _ts(r.get("broadCastDate") or r.get("exchdisstime")), "audited": (r.get("audited") or "").lower() == "audited",
                        "source": "nse_results", "source_url": url})
        except (KeyError, ValueError, AttributeError, TypeError):
            continue
    for r in new_rows:
        url = (r.get("xbrl") or "").strip()
        if not url.lower().endswith(".xml") or "financ" not in (r.get("type") or "").lower():
            continue
        try:
            end = _d(r["qe_Date"])
            out.append({"stock_symbol": symbol, "period_start": quarter_start(end), "period_end": end,
                        "statement": "consolidated" if (r.get("consolidated") or "").lower().startswith("consolidated") else "standalone",
                        "filed_at": _ts(r.get("broadcast_Date") or r.get("creation_Date")), "audited": (r.get("audited") or "").lower() == "audited",
                        "source": "nse_integrated", "source_url": url})
        except (KeyError, ValueError, AttributeError, TypeError):
            continue
    return out


# ---------------------------------------------------------------- fetching

class NSE:
    def __init__(self, delay: float):
        self.delay = delay
        self.client = None
        self.strikes = 0
        self.fresh()

    def fresh(self):
        if self.client is not None:
            self.client.close()
        self.client = httpx.Client(headers=HEADERS, timeout=45, follow_redirects=True)
        self.client.get(BASE + "/")
        time.sleep(self.delay)

    def get(self, url: str) -> Optional[httpx.Response]:
        for attempt in range(3):
            time.sleep(self.delay * random.uniform(0.8, 1.4))
            try:
                r = self.client.get(url)
            except httpx.HTTPError as e:
                logger.warning(f"network {type(e).__name__} on {url[:90]}")
                r = None
            if r is not None and r.status_code == 200 and len(r.content) <= MAX_BYTES:
                self.strikes = 0
                return r
            if r is not None and r.status_code == 404:
                return None
            if r is not None and r.status_code == 200:          # too big to be a results file: skip it, it is not NSE refusing
                logger.warning(f"skipped a {len(r.content) / 1e6:.0f} MB file: {url[:90]}")
                return None
            self.strikes += 1
            logger.warning(f"NSE pushed back ({r.status_code if r is not None else 'no answer'}), pausing")
            if self.strikes >= 8:
                raise RuntimeError("NSE keeps refusing: stopping (re-run later, it resumes)")
            time.sleep(60 * (attempt + 1))
            self.fresh()
        return None

    def rows(self, path: str) -> List[dict]:
        r = self.get(BASE + path)
        if r is None:
            return []
        try:
            d = r.json()
        except ValueError:
            return []
        return d if isinstance(d, list) else (d.get("data") or [])


INSERT = text("""
insert into quarterly_results (stock_symbol, period_start, period_end, statement, filed_at, audited, revenue, other_income,
  total_income, total_expenses, profit_before_tax, profit, eps_basic, source, source_url, parse_status)
values (:stock_symbol, :period_start, :period_end, :statement, :filed_at, :audited, :revenue, :other_income,
  :total_income, :total_expenses, :profit_before_tax, :profit, :eps_basic, :source, :source_url, :parse_status)
on conflict do nothing
""")


def universe(db, only: Optional[List[str]]) -> List[str]:
    if only:
        return only
    rows = db.execute(text("select stock_symbol from symbol_mapping where coalesce(instrument_type, '') <> 'etf' "
                           "and stock_symbol not ilike '%nsetest%' order by stock_symbol")).all()
    return [r[0] for r in rows]


def run(db, nse: NSE, symbols: List[str]) -> dict:
    totals = {"stocks": 0, "filings": 0, "ok": 0, "no_numbers": 0, "failed": 0, "skipped": 0}
    for i, sym in enumerate(symbols, 1):
        try:
            have = {r[0] for r in db.execute(text("select source_url from quarterly_results where stock_symbol = :s"), {"s": sym}).all()}
            old = nse.rows(f"/api/corporates-financial-results?index=equities&period=Quarterly&symbol={sym}")
            new = nse.rows(f"/api/integrated-filing-results?index=equities&type=Integrated%20Filing-%20Financials&symbol={sym}")
            todo = [f for f in filings_from_lists(sym, old, new) if f["source_url"] not in have]
            totals["skipped"] += len(have)
            for f in todo:
                r = nse.get(f["source_url"])
                nums, status = parse_xbrl(r.content, f["period_start"], f["period_end"]) if r is not None else ({}, "failed")
                row = {**f, **{c: nums.get(c) for c in NUMBER_COLUMNS}, "parse_status": status}
                db.execute(INSERT, row)
                db.commit()
                totals["filings"] += 1
                totals[status] += 1
        except RuntimeError:
            raise                                   # NSE keeps refusing: stop the whole run (it resumes)
        except Exception as e:  # noqa: BLE001 - one bad stock must not stop the backfill
            db.rollback()
            totals["stock_errors"] = totals.get("stock_errors", 0) + 1
            logger.error(f"QUARTERLY_RESULTS_STOCK_FAILED {sym}: {type(e).__name__}: {str(e)[:200]}")
            continue
        totals["stocks"] += 1
        logger.info(f"QUARTERLY_RESULTS {i}/{len(symbols)} {sym}: {len(todo)} new filings (had {len(have)}) totals={totals}")
    return totals


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--start-after", default="", help="skip symbols up to and including this one")
    ap.add_argument("--delay", type=float, default=1.2)
    ap.add_argument("--redo-no-numbers", action="store_true", help="delete and re-read rows stored as no_numbers")
    ap.add_argument("--redo-all", action="store_true", help="with --symbols: delete and re-read every row of those stocks")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))
    from database import SessionLocal
    db = SessionLocal()
    try:
        syms = universe(db, [s.strip().upper() for s in a.symbols.split(",") if s.strip()] or None)
        if a.start_after:
            syms = [s for s in syms if s > a.start_after.upper()]
        if a.limit:
            syms = syms[: a.limit]
        if a.redo_all and a.symbols:
            db.execute(text("delete from quarterly_results where stock_symbol = any(:s)"), {"s": syms})
            db.commit()
        if a.redo_no_numbers:
            db.execute(text("delete from quarterly_results where parse_status <> 'ok' and stock_symbol = any(:s)"), {"s": syms})
            db.commit()
        totals = run(db, NSE(a.delay), syms)
        logger.info(f"QUARTERLY_RESULTS_DONE {totals}")
        return 0
    except RuntimeError as e:
        logger.error(f"QUARTERLY_RESULTS_STOPPED {e}")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
