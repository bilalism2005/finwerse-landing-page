"""One table per candidate horizon (owner 2026-12-22): accuracy against plain guessing first, then spread, off by and
the miss score (Brier) against plain guessing, for the three shown numbers. Reads the saved walk-forward predictions
of horizon_search.py; every number for a test year uses only cases finished before it (definition B per tenth).

    python -m training.horizon_table <preds_dir> --out table.json"""
import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training.evaluate import calibration


def per_year_b(t, outcome, key, hz):
    """The shown number per case: the share of earlier finished cases in the same tenth (definition B), and the plain
    guess: the share of ALL earlier finished cases (the same number for everyone)."""
    lag = pd.Timedelta(days=int(hz * 1.6) + 5)
    d = t[t[outcome].notna()]
    rows = []
    for year in sorted(d["year"].unique())[1:]:
        start = pd.Timestamp(int(year), 1, 1)
        past = d[(d["date"] < start - lag) & (d["exit"] < start)]
        now = d[d["year"] == year]
        if len(past) < 2000 or not len(now):
            continue
        rows.append(pd.DataFrame({"y": now[outcome].to_numpy(), "p": now[key].map(past.groupby(key)[outcome].mean()).to_numpy(dtype=float),
                                  "g": float(past[outcome].mean()), "tenth": now[key].to_numpy(), "year": year}))
    return pd.concat(rows)


def score(f):
    y, p, g = f["y"].to_numpy(), np.clip(f["p"].to_numpy(), 0.001, 0.999), f["g"].to_numpy()
    acc = float(((p >= 0.5) == (y == 1)).mean())
    guess = float(((g >= 0.5) == (y == 1)).mean())
    top, bot = f.loc[f["tenth"] == 9, "y"].mean(), f.loc[f["tenth"] == 0, "y"].mean()
    bs, bg = float(((p - y) ** 2).mean()), float(((g - y) ** 2).mean())
    yr = f.groupby("year").apply(lambda x: abs(x["p"].mean() - x["y"].mean()), include_groups=False)
    return {"right_pct": round(100 * acc, 1), "guess_pct": round(100 * guess, 1), "edge_pp": round(100 * (acc - guess), 1),
            "top_tenth_pct": round(100 * float(top), 1), "bottom_tenth_pct": round(100 * float(bot), 1), "spread_pts": round(100 * float(top - bot), 1),
            "off_by_pts": calibration(p, y)["calibration_gap_pts"], "year_off_pts": round(100 * float(yr.mean()), 1),
            "miss_better_than_guess_pct": round(100 * (bg - bs) / bg, 2), "years_better": int(sum(
                (((x["g"] - x["y"]) ** 2).mean() > ((x["p"] - x["y"]) ** 2).mean()) for _, x in f.groupby("year"))), "years": int(f["year"].nunique())}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("preds")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    out = {}
    for path in sorted(glob.glob(os.path.join(a.preds, "h*.pkl")), key=lambda s: int(os.path.basename(s)[1:-4])):
        hz = int(os.path.basename(path)[1:-4])
        t = pd.read_pickle(path)
        t["tenth"] = np.minimum((t.groupby("date")["p"].rank(pct=True) * 10).astype(int), 9)
        t["tenth_b"] = np.minimum((t.groupby("date")["pb"].rank(pct=True) * 10).astype(int), 9)
        r = {"beats_most": score(per_year_b(t, "out_xs", "tenth", hz)),
             "went_up": score(per_year_b(t, "out_rise", "tenth", hz)),
             "beat_nifty": score(per_year_b(t, "out_beat", "tenth_b", hz))}
        out[hz] = r
        print(hz, {k: (v["right_pct"], v["guess_pct"], v["spread_pts"], v["off_by_pts"], v["miss_better_than_guess_pct"], v["years_better"]) for k, v in r.items()}, flush=True)
    with open(a.out, "w") as fh:
        json.dump(out, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
