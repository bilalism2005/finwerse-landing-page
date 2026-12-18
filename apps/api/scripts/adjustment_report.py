"""Read-only report on corporate-action adjustment (spec/capabilities/price-adjustment.md rule 26).

    cd apps/api && python -m scripts.adjustment_report [--skip-unexplained-scan]

Prints counts by status and reason, the quarantine list with its evidence, and the stocks whose
adjusted series still has a one-day move beyond -40%/+60% that no quarantine/ignored row covers
(`unexplained_open`, must be 0). Writes nothing (the session is a READ ONLY transaction) and no
step of the batch depends on anyone running it. The unexplained scan reads every stock's full
daily history, so it takes a while; --skip-unexplained-scan omits it.
"""
import argparse
import logging
import os
import sys
from collections import Counter, defaultdict

# Ensure the parent directory (apps/api) is on the path when run as a plain script.
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from services import price_adjustment as pa

logger = logging.getLogger(__name__)


def summarize(actions) -> dict:
    """actions: iterable of objects with status, reason, source. Pure."""
    by_status = Counter()
    by_reason = Counter()
    for a in actions:
        by_status[a.status] += 1
        if a.reason:
            by_reason[(a.status, a.reason)] += 1
    return {"by_status": dict(by_status), "by_reason": dict(by_reason)}


def quarantine_lines(actions) -> list:
    out = []
    for a in sorted((x for x in actions if x.status == pa.QUARANTINED), key=lambda x: (x.stock_symbol, x.ex_date)):
        out.append(
            f"{a.stock_symbol:<14} ex={a.ex_date} type={a.action_type} reason={a.reason} "
            f"seam={a.seam_date} price_ratio={_fmt(a.observed_price_ratio)} "
            f"volume_ratio={_fmt(a.observed_volume_ratio)} expected={_fmt(a.expected_factor)} "
            f"subject={a.subject!r}"
        )
    return out


def _fmt(v) -> str:
    return "-" if v is None else f"{v:.4g}"


def find_unexplained_open(candles, actions) -> list:
    """Uncovered full-history moves of one stock's adjusted series, from its stored action rows."""
    applied = [pa.AppliedGroup(a.seam_date, a.applied_factor) for a in actions
               if a.status == pa.APPLIED and a.seam_date is not None and a.applied_factor is not None]
    # one group per seam: rows of a compound group share seam and factor
    unique = {(g.seam_date, g.factor): g for g in applied}
    adjusted = pa.adjust_ohlcv(candles, list(unique.values()))
    covered = [a.seam_date or a.ex_date for a in actions if a.status in pa.COVERING_STATUSES]
    return pa.find_unexplained_moves(adjusted, covered, scan_last=None)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-unexplained-scan", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    from sqlalchemy import text
    from database import SessionLocal
    import models

    db = SessionLocal()
    try:
        db.execute(text("SET TRANSACTION READ ONLY"))
        actions = db.query(models.CorporateAction).all()
        by_symbol = defaultdict(list)
        for a in actions:
            by_symbol[a.stock_symbol].append(a)

        s = summarize(actions)
        print(f"corporate_actions rows: {len(actions)}")
        print("by status: " + ", ".join(f"{k}={v}" for k, v in sorted(s['by_status'].items())))
        print("by reason: " + ", ".join(f"{k[0]}/{k[1]}={v}" for k, v in sorted(s['by_reason'].items())))
        print("quarantine list:")
        for line in quarantine_lines(actions):
            print("  " + line)

        if args.skip_unexplained_scan:
            print("unexplained_open: skipped")
            return 0
        symbols = [r[0] for r in db.query(models.SymbolMapping.stock_symbol).all()]
        open_stocks = {}
        for sym in symbols:
            rows = (db.query(models.StockCandle.date, models.StockCandle.open, models.StockCandle.high,
                             models.StockCandle.low, models.StockCandle.close, models.StockCandle.volume)
                    .filter(models.StockCandle.stock_symbol == sym, models.StockCandle.timeframe == "D")
                    .order_by(models.StockCandle.date).all())
            if len(rows) < 2:
                continue
            moves = find_unexplained_open(pa.candles_to_ist_frame(rows), by_symbol.get(sym, []))
            if moves:
                open_stocks[sym] = moves
        print(f"unexplained_open={len(open_stocks)}")
        for sym, moves in sorted(open_stocks.items()):
            print(f"  {sym}: " + ", ".join(f"{m.move_date} x{m.price_ratio:.3f}" for m in moves))
        return 0
    finally:
        db.rollback()
        db.close()


if __name__ == "__main__":
    sys.exit(main())
