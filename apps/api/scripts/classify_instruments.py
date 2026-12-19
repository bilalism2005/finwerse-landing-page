"""Classify symbol_mapping rows as equity / etf and set training_eligible
(spec/capabilities/price-adjustment.md rules 35-38).

Manual, roughly monthly after sync_company_names.py -- NEVER part of a cron, no approval step.

    cd apps/api && python -m scripts.classify_instruments [--dry-run]

Heuristic (symbol, plus company_name when present): a symbol ending ETF / BEES / IETF / BETA, or
containing LOWVOL / MOMENT; or a name containing ETF, BEES or "exchange traded". The checked-in
config/instrument_overrides.json ({"SYMBOL": "equity"|"etf"|"other"}, optional) wins in both
directions. training_eligible is false exactly for `etf`. Idempotent: only rows whose values
differ are written.

Automatic trust gate: nothing is written, and the exit code is non-zero, if the number of
proposed ETFs falls outside ETF_COUNT_BAND (a plausibility band around the rough count of
84-94 of 2,440), if the overrides file is malformed, or if the symbol table cannot be read.
--dry-run prints the proposals and writes nothing (it applies the same gate and exit code).
"""
import argparse
import json
import logging
import os
import re
import sys

# Ensure the parent directory (apps/api) is on the path when run as a plain script.
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

logger = logging.getLogger(__name__)

OVERRIDES_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', 'config', 'instrument_overrides.json')
)
ETF_COUNT_BAND = (100, 300)     # plausibility band (spec rule 37); 198 measured 2026-12-19 (105 by name pattern + overrides for symbols with no company_name)
VALID_TYPES = ("equity", "etf", "other")

_ETF_SYMBOL_RE = re.compile(r"(ETF|BEES|IETF)$|.BETA$|LOWVOL|MOMENT")
_ETF_NAME_RE = re.compile(r"\bETF\b|\bBEES\b|EXCHANGE[\s-]+TRADED", re.I)


class ClassifyAbort(Exception):
    """Any condition that must abort with no DB writes (non-zero exit)."""


def classify_symbol(symbol: str, company_name=None) -> str:
    """Heuristic classification: 'etf' or 'equity'."""
    if _ETF_SYMBOL_RE.search((symbol or "").upper()):
        return "etf"
    if company_name and _ETF_NAME_RE.search(company_name):
        return "etf"
    return "equity"


def load_overrides(path: str = OVERRIDES_PATH) -> dict:
    """{SYMBOL: type}. A missing file means no overrides; a malformed one aborts."""
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise ClassifyAbort(f"overrides file unreadable: {type(e).__name__}")
    if not isinstance(data, dict):
        raise ClassifyAbort("overrides file must be a JSON object")
    out = {}
    for sym, kind in data.items():
        if kind not in VALID_TYPES:
            raise ClassifyAbort(f"override for {sym} has invalid type {kind!r}")
        out[str(sym).upper()] = kind
    return out


def propose(rows, overrides: dict) -> dict:
    """rows: iterable of (symbol, company_name). Returns {symbol: instrument_type}; overrides win."""
    proposal = {sym: classify_symbol(sym, name) for sym, name in rows}
    for sym, kind in overrides.items():
        if sym in proposal:
            proposal[sym] = kind
    return proposal


def check_band(proposal: dict, band=ETF_COUNT_BAND) -> int:
    n = sum(1 for kind in proposal.values() if kind == "etf")
    if not band[0] <= n <= band[1]:
        raise ClassifyAbort(f"proposed ETF count {n} is outside the plausibility band {band[0]}-{band[1]}; nothing written")
    return n


def plan_changes(current: dict, proposal: dict) -> list:
    """current: {symbol: (instrument_type, training_eligible)}. Returns [(symbol, type, eligible)]
    for rows whose stored values differ from the proposal."""
    changes = []
    for sym, kind in proposal.items():
        eligible = kind != "etf"
        if current.get(sym) != (kind, eligible):
            changes.append((sym, kind, eligible))
    return changes


def run(dry_run: bool) -> int:
    from sqlalchemy import update
    from database import SessionLocal
    import models

    overrides = load_overrides()
    db = SessionLocal()
    try:
        try:
            rows = db.query(
                models.SymbolMapping.stock_symbol, models.SymbolMapping.company_name,
                models.SymbolMapping.instrument_type, models.SymbolMapping.training_eligible,
            ).all()
        except Exception as e:
            raise ClassifyAbort(f"symbol_mapping unreadable: {type(e).__name__}")
        if not rows:
            raise ClassifyAbort("symbol_mapping is empty")
        proposal = propose([(r[0], r[1]) for r in rows], overrides)
        etfs = check_band(proposal)
        current = {r[0]: (r[2], r[3]) for r in rows}
        changes = plan_changes(current, proposal)
        unknown_overrides = sorted(set(overrides) - set(proposal))
        logger.info("classify_instruments: %d symbols, %d proposed ETFs, %d rows to change, %d overrides for unknown symbols",
                    len(rows), etfs, len(changes), len(unknown_overrides))
        logger.info("proposed ETFs: %s", ", ".join(sorted(s for s, k in proposal.items() if k == "etf")))
        if dry_run:
            logger.info("--dry-run: nothing written")
            return 0
        for sym, kind, eligible in changes:
            db.execute(update(models.SymbolMapping)
                       .where(models.SymbolMapping.stock_symbol == sym)
                       .values(instrument_type=kind, training_eligible=eligible))
        db.commit()
        logger.info("classify_instruments: wrote %d rows", len(changes))
        return 0
    except ClassifyAbort as e:
        db.rollback()
        logger.error("classify_instruments aborted, nothing written: %s", e)
        return 1
    finally:
        db.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    return run(args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
