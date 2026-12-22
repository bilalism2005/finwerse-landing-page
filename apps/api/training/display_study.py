"""What the shown lines would say, by fifth of the score, at the proposed lengths (owner questions 2026-12-22):
beat the Nifty 50 by rank, beats most stocks, and "of those that rose, how many rose a lot". Out-of-sample walk-forward
scores of horizon_search.py (2015-2026). Also, for each number, how far off it is when built only from earlier years.

    python -m training.display_study <cache.pkl> <preds_dir> --horizons 10,30,126 --out display.json"""
import argparse
import json
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training.cases import add_horizon
from training.evaluate import calibration

THRESH = {10: (0.03, 0.05, 0.10), 30: (0.05, 0.10, 0.20), 126: (0.10, 0.20, 0.40)}


def built_from_past(t, outcome, key, hz):
    """Off by: each year's number per fifth from cases finished before the year (definition B)."""
    lag = pd.Timedelta(days=int(hz * 1.6) + 5)
    d = t[t[outcome].notna()]
    ys, ps = [], []
    for year in sorted(d["year"].unique())[1:]:
        start = pd.Timestamp(int(year), 1, 1)
        past = d[(d["date"] < start - lag) & (d["exit"] < start)]
        now = d[d["year"] == year]
        if len(past) < 2000 or not len(now):
            continue
        ys.append(now[outcome].to_numpy())
        ps.append(now[key].map(past.groupby(key)[outcome].mean()).to_numpy(dtype=float))
    y, p = np.concatenate(ys), np.concatenate(ps)
    ok = ~np.isnan(p)
    return calibration(np.clip(p[ok], 1e-6, 1 - 1e-6), y[ok])["calibration_gap_pts"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("preds")
    ap.add_argument("--horizons", default="10,30,126")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    from training.run import load_cases
    cases = load_cases(a.cache)
    with open(a.cache, "rb") as fh:
        data = pickle.load(fh)
    nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
    out = {}
    for hz in [int(h) for h in a.horizons.split(",")]:
        if f"raw{hz}" not in cases:
            add_horizon(cases, data["stocks"], nifty, hz, copy=False)
        t = pd.read_pickle(os.path.join(a.preds, f"h{hz}.pkl"))
        t = t.merge(cases[["sym_id", "date", f"raw{hz}", f"usual{hz}"]].rename(columns={f"raw{hz}": "raw", f"usual{hz}": "usual"}), on=["sym_id", "date"], how="left")
        t["fifth"] = np.minimum((t.groupby("date")["p"].rank(pct=True) * 5).astype(int), 4)
        t["fifth_b"] = np.minimum((t.groupby("date")["pb"].rank(pct=True) * 5).astype(int), 4)
        t = t[t["year"] >= 2016]
        r = {"cases": int(len(t)), "usual_move_median_pct": round(100 * float(t["usual"].median()), 1)}
        r["beat_nifty_by_beat_fifth"] = [round(100 * float(v), 1) for v in t.groupby("fifth_b")["out_beat"].mean()]
        r["beat_nifty_by_main_fifth"] = [round(100 * float(v), 1) for v in t.groupby("fifth")["out_beat"].mean()]
        r["beat_nifty_all"] = round(100 * float(t["out_beat"].mean()), 1)
        r["beats_most_by_fifth"] = [round(100 * float(v), 1) for v in t.groupby("fifth")["out_xs"].mean()]
        r["went_up_by_fifth"] = [round(100 * float(v), 1) for v in t.groupby("fifth")["out_rise"].mean()]
        r["off_by"] = {"beat_nifty_fifth": built_from_past(t, "out_beat", "fifth_b", hz), "beats_most_fifth": built_from_past(t, "out_xs", "fifth", hz),
                       "went_up_fifth": built_from_past(t, "out_rise", "fifth", hz)}
        up = t[t["raw"] > 0]
        big = {}
        for th in THRESH[hz]:
            col = f"up_{int(round(100 * th))}"
            t[col] = np.where(t["raw"].notna(), (t["raw"] >= th).astype(float), np.nan)
            big[f"{int(round(100 * th))}pct"] = {"of_risers_by_fifth": [round(100 * float(v), 1) for v in up.groupby("fifth")["raw"].apply(lambda s: (s >= th).mean())],
                                                 "of_all_by_fifth": [round(100 * float(v), 1) for v in t.groupby("fifth")[col].mean()],
                                                 "off_by_of_all": built_from_past(t, col, "fifth", hz)}
        t["up_usual"] = np.where(t["raw"].notna(), (t["raw"] >= t["usual"]).astype(float), np.nan)
        t["down_usual"] = np.where(t["raw"].notna(), (t["raw"] <= -t["usual"]).astype(float), np.nan)
        big["usual_move"] = {"of_risers_by_fifth": [round(100 * float(v), 1) for v in up.assign(u=up["raw"] >= up["usual"]).groupby("fifth")["u"].mean()],
                             "of_all_by_fifth": [round(100 * float(v), 1) for v in t.groupby("fifth")["up_usual"].mean()],
                             "fell_usual_of_all_by_fifth": [round(100 * float(v), 1) for v in t.groupby("fifth")["down_usual"].mean()],
                             "off_by_of_all": built_from_past(t, "up_usual", "fifth", hz)}
        r["rose_a_lot"] = big
        r["median_gain_of_risers_by_fifth_pct"] = [round(100 * float(v), 1) for v in up.groupby("fifth")["raw"].median()]
        r["median_loss_of_fallers_by_fifth_pct"] = [round(100 * float(v), 1) for v in t[t["raw"] < 0].groupby("fifth")["raw"].median()]
        out[hz] = r
        print(hz, json.dumps(r), flush=True)
    with open(a.out, "w") as fh:
        json.dump(out, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
