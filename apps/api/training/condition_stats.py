"""The line the owner wants shown (2026-12-22): "When this stock was previously in this condition, it went up X% of the
time". Which definition of "this condition" gives a figure that comes true on later years?

For each test year the figure is built only from cases whose outcome was known before that year, then compared with what
happened in the year. Definitions:
  A  similar score (same tenth of the model score among stocks that day), last 2 finished years
  B  similar score, all earlier years
  C  similar score and the same own-trend (bullish / bearish / sideways), all earlier years
  D  similar score and the same Nifty trend, all earlier years
  E  this stock's own earlier cases in the same trend, pulled toward C when it has few (shrinkage, k cases of weight)
The floor: even a figure that knew every earlier year's exact share cannot follow how far one year differs from another.

    python -m training.condition_stats <cache.pkl> <preds.pkl> --horizon 15 [--out stats.json]"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training.evaluate import calibration

SHRINK_K = 30


def judge(y: np.ndarray, p: np.ndarray):
    ok = ~np.isnan(p)
    y, p = y[ok], p[ok]
    if not len(y):
        return {}
    acc = float(((p >= 0.5) == (y == 1)).mean())
    cal = calibration(np.clip(p, 1e-6, 1 - 1e-6), y)
    return {"accuracy_pct": round(100 * acc, 1), "calibration_gap_pts": cal["calibration_gap_pts"], "cases": int(len(y)),
            "table": cal["calibration_table"]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("preds")
    ap.add_argument("--horizon", type=int, required=True)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    hz = a.horizon
    cases = pd.read_pickle(a.cache + ".cases.pkl")[["sym_id", "date", f"cond{hz}", f"condn{hz}"]]
    t = pd.read_pickle(a.preds).merge(cases, on=["sym_id", "date"], how="left")
    t["tenth"] = np.minimum((t.groupby("date")["p"].rank(pct=True) * 10).astype(int), 9)
    lag = pd.Timedelta(days=int(hz * 1.6) + 5)
    out = {}
    for outcome in ("out_rise", "out_fall"):
        d = t[t[outcome].notna()]
        cols = {k: [] for k in "ABCDE"}
        ys, floor = [], []
        for year in sorted(d["year"].unique())[1:]:
            start = pd.Timestamp(int(year), 1, 1)
            past = d[d["date"] < start - lag]
            now = d[d["year"] == year]
            ys.append(now[outcome].to_numpy())
            recent = past[past["date"] >= start - pd.DateOffset(years=2) - lag]
            m = lambda frame, keys: frame.groupby(keys)[outcome].mean()  # noqa: E731
            cols["A"].append(now["tenth"].map(m(recent, "tenth")).to_numpy())
            cols["B"].append(now["tenth"].map(m(past, "tenth")).to_numpy())
            c_rate = m(past, ["tenth", f"cond{hz}"])
            pc = pd.Series(list(zip(now["tenth"], now[f"cond{hz}"])), index=now.index).map(c_rate.to_dict()).astype(float)
            cols["C"].append(pc.to_numpy())
            d_rate = m(past, ["tenth", f"condn{hz}"])
            cols["D"].append(pd.Series(list(zip(now["tenth"], now[f"condn{hz}"])), index=now.index).map(d_rate.to_dict()).astype(float).to_numpy())
            own = past.groupby(["sym_id", f"cond{hz}"])[outcome].agg(["sum", "count"])
            key = list(zip(now["sym_id"], now[f"cond{hz}"]))
            s_ = pd.Series(key, index=now.index).map(own["sum"].to_dict()).fillna(0).astype(float)
            n_ = pd.Series(key, index=now.index).map(own["count"].to_dict()).fillna(0).astype(float)
            cols["E"].append(((s_ + SHRINK_K * pc.fillna(past[outcome].mean())) / (n_ + SHRINK_K)).to_numpy())
            # floor: the tenth-by-trend shares of THIS year itself, shifted by how far this year's overall share differs
            this = now.groupby(["tenth", f"cond{hz}"])[outcome].mean()
            floor.append(float(abs(now[outcome].mean() - past[outcome].mean())))
        y = np.concatenate(ys)
        out[outcome] = {k: judge(y, np.concatenate(v)) for k, v in cols.items()}
        out[outcome]["year_to_year_swing_pts"] = round(100 * float(np.mean(floor)), 1)
        out[outcome]["plain_guess_accuracy_pct"] = round(100 * float(max(y.mean(), 1 - y.mean())), 1)
        for k in "ABCDE":
            r = out[outcome][k]
            print(outcome, hz, k, "accuracy", r.get("accuracy_pct"), "gap", r.get("calibration_gap_pts"), flush=True)
        print(outcome, hz, "year-to-year swing", out[outcome]["year_to_year_swing_pts"], "plain guess", out[outcome]["plain_guess_accuracy_pct"], flush=True)
    if a.out:
        with open(a.out, "w") as fh:
            json.dump(out, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
