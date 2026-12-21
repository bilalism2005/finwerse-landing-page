"""Monthly MANUAL listing check (spec/capabilities/data-foundations-for-models.md section 4c): record symbols that
disappear from NSE's EQUITY_L.csv into symbol_listing_events. Run with sync_company_names.py; never in the cron.

    cd apps/api && python -m scripts.sync_listing_status [--dry-run]

Events (append-only; nothing is ever deleted or hidden because of them):
  * symbol_changed  absent, but symbolchange.csv (or another listed stock's stored former-ticker alias) leads to a listed
                    symbol: a rename, not a delisting.
  * not_in_listing  first sighting of an absent symbol, dated that run (`initial_sweep` on the very first run: that date
                    is NOT a delisting date). This row is the memory of the first absence.
  * delisted        still absent in a later run at least 25 days after that first sighting, and no stored candle shows it
                    traded after it; dated at the latest sighting. A symbol that traded after its latest sighting gets a new sighting instead, so it
                    can still be recorded as delisted once it really stops trading.
ETFs (instrument_type = 'etf') and NSE test symbols are never in EQUITY_L and are not assessed.
Fails closed (writes nothing, exit 1): download error, unreadable file, fewer than 1,500 listed rows, a low match rate
or an implausibly large number of absent symbols.
"""
import argparse
import logging
import os
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from dotenv import load_dotenv

from scripts.sync_company_names import (
    EQUITY_L_URL, SYMBOLCHANGE_URL, NameSyncAbort, check_match_rate, decode_aliases, download_csv,
    parse_equity_l, parse_symbolchange, resolve_chains,
)

load_dotenv()
logger = logging.getLogger(__name__)

SOURCE = "nse_equity_l"
CONFIRM_AFTER_DAYS = 25
TRADED_SLACK_DAYS = 5
MAX_ABSENT_SHARE = 0.10
MAX_ABSENT_FLOOR = 200


def assessable(mapping: dict) -> dict:
    """{symbol: aliases_text} of the symbols EQUITY_L can speak about. `mapping` = {symbol: (instrument_type, aliases)}."""
    return {s: v[1] for s, v in mapping.items() if v[0] != "etf" and not s.endswith("NSETEST")}


def decide_events(mapping: dict, equity: dict, changes: list, existing: list, today: date, last_candle: dict):
    """Pure decision. `existing` = [(symbol, event_type, event_date)] already stored. Returns (events, report);
    events are dicts ready to insert."""
    symbols = assessable(mapping)
    listed = set(equity)
    absent = sorted(s for s in symbols if s not in listed)
    check_match_rate(None, equity, list(symbols))       # raises NameSyncAbort on a wrong or partial file
    if len(absent) > max(MAX_ABSENT_FLOOR, int(MAX_ABSENT_SHARE * len(symbols))):
        raise NameSyncAbort(f"{len(absent)} of {len(symbols)} symbols are absent from EQUITY_L: implausible drop")

    terminals = resolve_chains(changes, listed)[0]
    alias_of = {}
    for sym, text_ in symbols.items():
        if sym in listed:
            for alias in decode_aliases(text_):
                alias_of.setdefault(alias, sym)

    latest = {}         # newest stored date per (symbol, event_type): the newest sighting starts the current absence
    for sym, kind, day in existing:
        key = (sym, kind)
        latest[key] = max(day, latest.get(key, day))
    first_ever = not existing

    events = []
    report = {"absent": len(absent), "renamed": [], "new_absent": [], "confirmed": [], "pending": [],
              "traded_since": [], "already_delisted": []}

    def event(sym, kind, day, detail):
        events.append(dict(stock_symbol=sym, event_date=day, event_type=kind, source=SOURCE, detail=detail))

    for sym in absent:
        new_symbol = terminals.get(sym) if terminals.get(sym) in listed else alias_of.get(sym)
        if new_symbol:
            report["renamed"].append(sym)
            if (sym, "symbol_changed") not in latest:
                event(sym, "symbol_changed", today, f"{sym}->{new_symbol}")
            continue
        if (sym, "delisted") in latest:
            report["already_delisted"].append(sym)
            continue
        sighted = latest.get((sym, "not_in_listing"))
        if sighted is None:
            report["new_absent"].append(sym)
            event(sym, "not_in_listing", today, "initial_sweep" if first_ever else "first_absence")
        elif last_candle.get(sym) is not None and last_candle[sym] > sighted + timedelta(days=TRADED_SLACK_DAYS):
            report["traded_since"].append(sym)      # still trading after that sighting: start the count again from today
            if today > sighted:
                event(sym, "not_in_listing", today, "absent_but_traded")
        elif (today - sighted).days < CONFIRM_AFTER_DAYS:
            report["pending"].append(sym)
        else:
            report["confirmed"].append(sym)
            event(sym, "delisted", sighted, f"confirmed_absent_on={today.isoformat()}")
    return events, report


class DbStore:
    """The only DB code."""

    def __init__(self):
        import models
        from database import SessionLocal
        self.models = models
        self.db = SessionLocal()

    def mapping(self) -> dict:
        M = self.models.SymbolMapping
        return {r[0]: (r[1], r[2]) for r in self.db.query(M.stock_symbol, M.instrument_type, M.aliases).all()}

    def events(self) -> list:
        E = self.models.SymbolListingEvent
        return [tuple(r) for r in self.db.query(E.stock_symbol, E.event_type, E.event_date).all()]

    def last_candle_dates(self, symbols: list) -> dict:
        if not symbols:
            return {}
        from sqlalchemy import func
        C = self.models.StockCandle
        rows = self.db.query(C.stock_symbol, func.max(C.date)).filter(
            C.timeframe == 'D', C.stock_symbol.in_(symbols)).group_by(C.stock_symbol).all()
        ist = timezone(timedelta(hours=5, minutes=30))
        return {s: d.astimezone(ist).date() for s, d in rows if d is not None}

    def insert(self, events: list) -> None:
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        try:
            self.db.execute(pg_insert(self.models.SymbolListingEvent).values(events).on_conflict_do_nothing(
                index_elements=["stock_symbol", "event_type", "event_date"]))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def rollback(self):
        self.db.rollback()

    def close(self):
        self.db.close()


def main(argv=None, *, download=download_csv, store_factory=DbStore, today=None) -> int:
    ap = argparse.ArgumentParser(description="Record symbols that disappear from NSE's EQUITY_L.csv.")
    ap.add_argument("--dry-run", action="store_true", help="list the proposals, write nothing")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    today = today or datetime.now(timezone(timedelta(hours=5, minutes=30))).date()

    try:
        equity = parse_equity_l(download(EQUITY_L_URL))
        changes = parse_symbolchange(download(SYMBOLCHANGE_URL))
    except NameSyncAbort as e:
        logger.error(f"LISTING_SYNC_FAILED aborting with no DB changes: {e}")
        return 1
    store = None
    try:
        store = store_factory()
        mapping = store.mapping()
        try:
            existing = store.events()
        except Exception:
            if not args.dry_run:
                raise
            store.rollback()
            logger.warning("symbol_listing_events cannot be read (DDL not applied?): treating it as empty (dry run)")
            existing = []
        absent = [s for s in assessable(mapping) if s not in equity]
        events, report = decide_events(mapping, equity, changes, existing, today, store.last_candle_dates(absent))
        for key, value in report.items():
            if isinstance(value, list):
                logger.info(f"{key}: {len(value)} {value[:15]}")
        logger.info(f"LISTING_SYNC date={today} listed={len(equity)} absent={report['absent']} events={len(events)}"
                    + (" dry_run" if args.dry_run else ""))
        if args.dry_run:
            for e in events[:20]:
                logger.info(f"[dry-run] {e['stock_symbol']} {e['event_type']} {e['event_date']} {e['detail']}")
            logger.info("Dry run: no DB writes performed.")
        elif events:
            store.insert(events)
        return 0
    except NameSyncAbort as e:
        logger.error(f"LISTING_SYNC_FAILED aborting with no DB changes: {e}")
        return 1
    except Exception as e:  # noqa: BLE001
        logger.error(f"LISTING_SYNC_FAILED no changes applied: {type(e).__name__}: {str(e)[:200]}")
        return 1
    finally:
        if store is not None:
            store.close()


if __name__ == "__main__":
    sys.exit(main())
