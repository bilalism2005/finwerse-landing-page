"""READ-ONLY live equivalence check for Stage B (technical tail mode),
spec/capabilities/batch-performance.md rules 12-13 (sampled variant).

Run: `venv/Scripts/python verify_tail_mode_live.py [N] [--symbols A,B,...]` from apps/api.
Needs DATABASE_URL in apps/api/.env (never printed). Only SELECTs are issued, on a
connection forced to `default_transaction_read_only=on`; nothing is written or
committed. For each sampled stock it loads the real candles, computes technicals
with the full-history path and with the tail-mode path (REAL Postgres monthly
aggregation via services.tail_mode.load_monthly_rows), and compares the newest 30
daily dates per rule 12. Exits non-zero on any FAIL.

Sample (default N=150): RELIANCE, INFY, the most recent listing(s) with enough
bars to compute, plus stocks spread across the history-length distribution.
"""
import os
import sys

from dotenv import load_dotenv

load_dotenv()
if not os.getenv("DATABASE_URL"):
    sys.exit("DATABASE_URL missing in apps/api/.env")

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import models
from services import tail_mode
from services.scoring import compute_historical_technical_scores
from verify_tail_mode import compare, TOL_SCORE, TOL_CCI, TOL_RSI, TOL_MACD_REL

url = os.environ["DATABASE_URL"].replace("postgres://", "postgresql://", 1)
engine = create_engine(url, connect_args={"options": "-c default_transaction_read_only=on"})
Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)


def pick_sample(db, n, forced):
    """Forced symbols, EVERY stock with unusually low bars in the last 6 years (data
    gaps / sparse), the most recent listings, then a spread over history length."""
    rows = db.execute(text(
        "SELECT stock_symbol, count(*) AS n, min(\"date\") AS first, max(\"date\") AS last, "
        "count(*) FILTER (WHERE \"date\" >= now() - interval '6 years') AS c6 "
        "FROM stock_candles WHERE timeframe='D' GROUP BY stock_symbol HAVING count(*) >= 60 ORDER BY n"
    )).fetchall()
    info = {r[0]: (r[1], r[2], r[3]) for r in rows}
    chosen = [s for s in forced if s in info]
    # unusually low density: >= 6y of history yet < 85% of the ~1,500 bars 6 years normally hold
    low = [r[0] for r in sorted(rows, key=lambda r: r[4])
           if r[2] < pd.Timestamp.now(tz=r[2].tzinfo) - pd.Timedelta(days=6 * 365) and r[4] < 1275]
    for s in low:
        if s not in chosen:
            chosen.append(s)
    n_low = len(chosen)
    for r in rows[:15]:  # recent listings (shortest histories with >= 60 bars)
        if r[0] not in chosen:
            chosen.append(r[0])
    for r in rows[-15:]:  # longest histories
        if r[0] not in chosen:
            chosen.append(r[0])
    pool = [r[0] for r in rows if r[0] not in chosen]
    remaining = n - len(chosen)
    if remaining > 0 and pool:
        step = max(len(pool) / remaining, 1.0)
        for i in range(remaining):
            idx = min(int(i * step + step / 2), len(pool) - 1)
            if pool[idx] not in chosen:
                chosen.append(pool[idx])
    print(f"sample: {len(forced)} forced, {n_low - len([f for f in forced if f in info])} low-density, rest recent/long/spread")
    return chosen, info


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    n = int(args[0]) if args else 150
    forced = ["RELIANCE", "INFY"]
    for a in sys.argv[1:]:
        if a.startswith("--symbols="):
            forced = a.split("=", 1)[1].split(",")
    years = tail_mode.tail_years()

    db = Session()
    results = []
    syms, info = pick_sample(db, n, forced)
    print(f"Sampled {len(syms)} stocks (tail years={years}); read-only session.\n")
    hdr = f"{'symbol':<14}{'bars':>6}{'yrs':>6} {'path':<6}{'loaded':>7}{'wkly':>6} {'monthly':<8}{'score':>9}{'cci':>10}{'rsi':>10}{'macd/cl':>10}  result"
    print(hdr)
    print("-" * len(hdr))
    fails = 0
    for sym in syms:
        try:
            all_rows = tail_mode.load_candle_rows(db, models, sym)
            nbars = len(all_rows)
            span = (pd.Timestamp(all_rows[-1][0]) - pd.Timestamp(all_rows[0][0])).days / 365.25
            full_frames = tail_mode.build_frames(all_rows)
            full = compute_historical_technical_scores(*full_frames)

            last = pd.Timestamp(all_rows[-1][0])
            affected_from = last - pd.Timedelta(days=5)
            tail_start = tail_mode.compute_tail_start(affected_from, years)
            has_older = tail_mode.has_candles_before(db, models, sym, tail_start)
            sub = tail_mode.load_candle_rows(db, models, sym, since=tail_start) if has_older else None
            wk = tail_mode.count_weekly_bars(sub) if sub else 0
            if has_older and not tail_mode.tail_has_enough_bars(sub):
                path, sub, mon = "FALLB", all_rows, "n/a"  # too few weekly bars -> full history
                tail_frames = tail_mode.build_frames(sub)
            elif has_older and tail_mode.tail_is_ill_conditioned(sub):
                path, sub, mon = "GUARD", all_rows, "n/a"  # near-flat series -> full history (rule 11a)
                tail_frames = tail_mode.build_frames(sub)
            elif has_older:
                path = "TAIL"
                mrows = tail_mode.load_monthly_rows(db, sym)
                tail_frames = tail_mode.build_frames(sub, mrows)
                # monthly bars from SQL must equal resample('ME') on the same data
                try:
                    pd.testing.assert_frame_equal(full_frames[2].reset_index(drop=True),
                                                  tail_frames[2].reset_index(drop=True),
                                                  check_exact=False, rtol=1e-9)
                    mon = "equal"
                except AssertionError as e:
                    mon = "DIFF"
                    print(f"  monthly diff for {sym}: {str(e).splitlines()[0:4]}")
            else:
                path, sub, mon = "FULL", all_rows, "n/a"  # whole history fits in the window
                tail_frames = tail_mode.build_frames(sub)
            tail = compute_historical_technical_scores(*tail_frames)

            ok, worst, msg = compare(full, tail)
            worst["macd_rel"] /= all_rows[-1][4] or 1.0
            ok = ok and worst["score"] <= TOL_SCORE and worst["cci"] <= TOL_CCI \
                and worst["rsi"] <= TOL_RSI and worst["macd_rel"] <= TOL_MACD_REL and mon != "DIFF"
            lf, lt = full[0][-1], tail[0][-1]
            if ok and any(abs((lf[k] or 0) - (lt[k] or 0)) > TOL_SCORE for k in ("short", "medium", "long")):
                ok, msg = False, "latest score differs"
            res = "PASS" if ok else f"FAIL {msg}"
            fails += (not ok)
            results.append((sym, path, ok, worst))
            print(f"{sym:<14}{nbars:>6}{span:>6.1f} {path:<6}{len(sub):>7}{wk:>6} {mon:<8}{worst['score']:>9.1e}"
                  f"{worst['cci']:>10.1e}{worst['rsi']:>10.1e}{worst['macd_rel']:>10.1e}  {res}")
        except Exception as e:  # report, keep going
            db.rollback()
            fails += 1
            print(f"{sym:<14} ERROR {type(e).__name__}: {e}")
    db.rollback()  # end the read-only transaction; nothing to commit
    db.close()
    print(f"\n{len(syms) - fails}/{len(syms)} PASS, {fails} FAIL")
    for pth, nm in (("TAIL", "tail path"), ("FALLB", "weekly-bar fallback (full history)"), ("GUARD", "near-flat guard (full history)"), ("FULL", "whole history fits window")):
        sel = [r for r in results if r[1] == pth]
        print(f"{nm}: {len(sel)} stocks ({sum(1 for r in sel if r[2])} PASS)")
    print("guard-flagged: " + ", ".join(r[0] for r in results if r[1] == "GUARD"))
    tl = [r[3] for r in results if r[1] == "TAIL"]
    if tl:
        print("worst diffs over tail-path stocks: " + " ".join(f"{k}={max(w[k] for w in tl):.1e}" for k in ("score", "cci", "rsi", "macd_rel")))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
