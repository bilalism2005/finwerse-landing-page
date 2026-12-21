"""Golden-fixture check that the existing scoring functions give the SAME numbers after the Data Foundations
change (spec/capabilities/data-foundations-for-models.md section 5: "Golden fixtures prove the existing scores
are unchanged", tolerance 1e-9).

Run from apps/api (through the stub runner where the machine blocks finvader/trafilatura):
    venv/Scripts/python.exe verify_scoring_golden.py            # compare with fixtures/scoring_golden.json
    GOLDEN_RECORD=1 venv/Scripts/python.exe verify_scoring_golden.py   # (re)write the golden file. ONLY ever run this on code
                                                                  that is known to be unchanged; a recorded drift is a
                                                                  deliberate scoring change and needs a SCORING_VERSION bump.

Fully offline: no database, no network. Inputs are synthetic, fixed by a seeded generator; the golden file was recorded
from services/scoring.py and services/batch_processor.assemble_sentiment_scores BEFORE the batch was touched.
Covers technical (today's three scores and the full historical series), overall, safety (banding, combination and the
recombination from stored components) and sentiment (the three windows and the short-to-medium fallback).
"""
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone

os.environ.setdefault("DATABASE_URL", "postgresql://probe:probe@localhost:5432/probe")

import numpy as np
import pandas as pd

from services import scoring

GOLDEN_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "scoring_golden.json")
TOL = 1e-9
failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


def make_frames(seed, n=900, drift=0.0004, vol=0.017, start=100.0):
    rng = np.random.RandomState(seed)
    rets = rng.normal(drift, vol, n)
    close = start * np.exp(np.cumsum(rets))
    open_ = close * (1 + rng.normal(0, 0.004, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, n)))
    volume = rng.randint(50_000, 900_000, n).astype(float)
    idx = pd.bdate_range("2021-01-04", periods=n)
    daily = pd.DataFrame({"date": idx, "open": open_, "high": high, "low": low, "close": close, "volume": volume})

    def resample(rule):
        g = daily.set_index("date").resample(rule)
        out = pd.DataFrame({
            "open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
            "close": g["close"].last(), "volume": g["volume"].sum(),
        }).dropna().reset_index()
        return out

    return daily, resample("W-FRI"), resample("MS")


def r(x):
    """JSON-safe: NaN -> None, numpy -> python."""
    if x is None:
        return None
    if isinstance(x, (str, bool)):
        return x
    x = float(x)
    return None if math.isnan(x) else x


def build_cases():
    out = {}

    # --- technical: today's three scores for three different series, and the historical series ---
    for name, seed, drift in (("up", 1, 0.0009), ("down", 2, -0.0008), ("flat", 3, 0.0)):
        d, w, m = make_frames(seed, drift=drift)
        out[f"technical_{name}"] = {k: r(v) for k, v in scoring.compute_technical_scores(d.copy(), w.copy(), m.copy()).items()}
    d, w, m = make_frames(4, n=700)
    hist, inds = scoring.compute_historical_technical_scores(d.copy(), w.copy(), m.copy())
    out["historical_n"] = len(hist)
    out["historical_tail"] = [{"date": str(h["date"]), "short": r(h["short"]), "medium": r(h["medium"]), "long": r(h["long"])}
                              for h in hist[-40:]]
    out["historical_sum"] = {k: r(sum(h[k] for h in hist if h[k] is not None)) for k in ("short", "medium", "long")}
    out["indicator_rows"] = len(inds)

    # --- overall: a grid of technical x safety x sentiment, with and without sentiment ---
    grid = []
    for tf in ("short", "medium", "long"):
        for t in (-100, -37.5, 0, 12.25, 66, 100):
            for s in (-80, 0, 41.5, 100):
                for se in (None, "Not Available", -55.5, 0, 77.7):
                    grid.append(r(scoring.compute_overall_score(t, s, se, tf)))
    out["overall_grid"] = grid

    # --- safety: banding, combination, and recombination from stored components ---
    out["bands"] = {
        "rvol": [scoring.band_rvol(x) for x in (0.0, 0.2, 0.5, 1.0, 1.5, 2.0, 2.5)],
        "gap": [scoring.band_52w_gap(x) for x in (0, 3, 7, 15, 25, 40, 60, 90)],
        "pe": [scoring.band_pe(x) for x in (-5, 5, 15, 30, 45, 70, 120)],
        "mcap": [scoring.band_market_cap(x) for x in (50, 150, 300, 700, 3000, 7000, 20000)],
    }
    comps_full = {"OPM": 75, "ROCE": 100, "ROE": 50, "EPS 3Y CAGR": 25, "Revenue Growth YoY": -25,
                  "Debt to Equity": 100, "FII Activity": 50, "Market Cap": 75, "RVOL": 50, "52W High Gap": 75, "PE Ratio": 100}
    comps_part = {"OPM": 75, "ROCE": -50, "FII Activity": 100}
    out["safety_combine_full"] = {k: r(v) for k, v in scoring.combine_safety_scores(comps_full).items()}
    out["safety_combine_partial"] = {k: r(v) for k, v in scoring.combine_safety_scores(comps_part).items()}
    out["safety_combine_empty"] = {k: r(v) for k, v in scoring.combine_safety_scores({}).items()}
    d, _, _ = make_frames(5, n=400)
    rec = scoring.recombine_safety_scores(
        {k: v for k, v in comps_full.items() if k in scoring.NON_PRICE_COMPONENT_KEYS}, 28.0, 110.0, d.copy())
    out["safety_recombine"] = {"scores": {k: r(v) for k, v in rec["scores"].items()},
                               "components": {k: r(v) for k, v in rec["components"].items()}}
    full = scoring.compute_safety_scores({}, {}, {}, {}, {}, {}, df_daily=d.copy())
    out["safety_compute_empty_payloads"] = {k: r(v) for k, v in full["scores"].items()}

    # --- sentiment: the three windows and the short -> medium fallback ---
    now = datetime(2026, 12, 18, 10, 15, tzinfo=timezone.utc)

    def art(days_ago, pol):
        return {"date": (now - timedelta(days=days_ago)).isoformat(), "sentiment": {"polarity": pol}}

    sets = {
        "fresh": [art(0.5, 0.6), art(1.2, -0.2), art(2.5, 0.35), art(10, -0.4), art(20, 0.9)],
        "medium_only": [art(8, 0.5), art(12, -0.1)],
        "long_only": [art(25, 0.2)],
        "none": [],
        "old": [art(45, 0.9)],
    }
    sent = {}
    for k, arts in sets.items():
        sent[k] = {tf: (r(v) if not isinstance(v, str) else v)
                   for tf, v in {"short": scoring.compute_timeframe_sentiment(arts, 3, now),
                                 "medium": scoring.compute_timeframe_sentiment(arts, 15, now),
                                 "long": scoring.compute_timeframe_sentiment(arts, 30, now)}.items()}
    out["sentiment_windows"] = sent
    from services.batch_processor import assemble_sentiment_scores
    out["sentiment_assembled"] = {k: {tf: (r(v) if not isinstance(v, str) else v)
                                      for tf, v in assemble_sentiment_scores(arts, now).items()}
                                  for k, arts in sets.items()}
    return out


def close(a, b):
    if a is None or b is None or isinstance(a, str) or isinstance(b, str):
        return a == b
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    return abs(a - b) <= TOL


def diff(a, b, path=""):
    """List of differing leaf paths between two JSON-like trees."""
    bad = []
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                bad.append(f"{path}/{k} (missing)")
            else:
                bad += diff(a[k], b[k], f"{path}/{k}")
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            bad.append(f"{path} (length {len(a)} vs {len(b)})")
        else:
            for i, (x, y) in enumerate(zip(a, b)):
                bad += diff(x, y, f"{path}[{i}]")
    elif isinstance(a, (int, float)) and isinstance(b, (int, float)) or a is None or b is None or isinstance(a, str):
        if not close(a, b):
            bad.append(f"{path}: {a!r} vs {b!r}")
    else:
        if a != b:
            bad.append(f"{path}: {a!r} vs {b!r}")
    return bad


def main():
    cases = build_cases()
    if "--record" in sys.argv or os.environ.get("GOLDEN_RECORD") == "1":
        os.makedirs(os.path.dirname(GOLDEN_PATH), exist_ok=True)
        with open(GOLDEN_PATH, "w", encoding="utf-8") as f:
            json.dump(cases, f, indent=1, sort_keys=True)
        print(f"recorded {len(cases)} golden groups to {GOLDEN_PATH}")
        return 0
    with open(GOLDEN_PATH, encoding="utf-8") as f:
        golden = json.load(f)
    cases = json.loads(json.dumps(cases))  # same JSON round trip as the stored file
    for key in sorted(golden):
        bad = diff(cases.get(key), golden[key], key)
        check(f"golden {key} unchanged (tolerance {TOL})", not bad)
        for b in bad[:5]:
            print("   ", b)
    check("no new, unrecorded golden groups", set(cases) == set(golden))
    check("golden file covers technical, overall, safety and sentiment",
          all(any(k.startswith(p) for k in golden) for p in ("technical_", "overall_", "safety_", "sentiment_")))
    check("SCORING_VERSION constant exists and is 'scoring-v1' (spec rule 11)",
          getattr(scoring, "SCORING_VERSION", None) == "scoring-v1")
    print("\nALL CHECKS PASSED" if not failures else f"\n{len(failures)} CHECK(S) FAILED: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
