"""What the shown lines say in FINER groups than fifths (owner 2026-12-22: "show the real extremes"), with the
average-stock baseline next to each. Same out-of-sample walk-forward scores as display_study.py (2016-2026), grouped by
the stock's rank among that day's stocks. Also, per number, how far off it is when built only from earlier years.

    python -m training.group_study <cache.pkl> <preds_dir> --horizons 10,30,126 --out groups.json"""
import argparse
import json
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training.cases import add_horizon
from training.display_study import built_from_past

# Group edges by rank percentile among the day's stocks (0 = lowest score, 100 = highest). Symmetric, finer at the
# ends, so the most extreme stocks show their own past results instead of a fifth's average.
EDGES = [0, 1, 2, 5, 10, 20, 40, 60, 80, 90, 95, 98, 99, 100]


def group_of(pct: np.ndarray) -> np.ndarray:
    """pct in (0, 1] (rank among the day's stocks) -> group index 0 .. len(EDGES) - 2."""
    return np.clip(np.searchsorted(np.array(EDGES[1:-1]) / 100.0, pct, side="left"), 0, len(EDGES) - 2)


def r1(v) -> float:
    return round(100 * float(v), 1)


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
    out = {"edges": EDGES}
    for hz in [int(h) for h in a.horizons.split(",")]:
        if f"raw{hz}" not in cases:
            add_horizon(cases, data["stocks"], nifty, hz, copy=False)
        t = pd.read_pickle(os.path.join(a.preds, f"h{hz}.pkl"))
        t = t.merge(cases[["sym_id", "date", f"raw{hz}", f"usual{hz}"]].rename(columns={f"raw{hz}": "raw", f"usual{hz}": "usual"}), on=["sym_id", "date"], how="left")
        t["g"] = group_of(t.groupby("date")["p"].rank(pct=True).to_numpy())
        t["gb"] = group_of(t.groupby("date")["pb"].rank(pct=True).to_numpy())
        t = t[t["year"] >= 2016].copy()
        t["up_usual"] = np.where(t["raw"].notna(), (t["raw"] >= t["usual"]).astype(float), np.nan)
        t["down_usual"] = np.where(t["raw"].notna(), (t["raw"] <= -t["usual"]).astype(float), np.nan)
        G = range(len(EDGES) - 1)
        by = lambda col, key="g": [r1(t[t[key] == g][col].mean()) for g in G]
        fallers = t[t["raw"] < 0]
        r = {
            "cases": int(len(t)), "cases_by_group": [int((t["g"] == g).sum()) for g in G],
            "beats_most": by("out_xs"), "beats_most_all": r1(t["out_xs"].mean()),
            "went_up": by("out_rise"), "went_up_all": r1(t["out_rise"].mean()),
            "up_usual": by("up_usual"), "up_usual_all": r1(t["up_usual"].mean()),
            "down_usual": by("down_usual"), "down_usual_all": r1(t["down_usual"].mean()),
            "beat_nifty": by("out_beat", "gb"), "beat_nifty_all": r1(t["out_beat"].mean()),
            "usual_loss_pct": [r1(fallers[fallers["g"] == g]["raw"].median()) for g in G],
            "usual_loss_all_pct": r1(fallers["raw"].median()),
            "off_by": {"beats_most": built_from_past(t, "out_xs", "g", hz), "went_up": built_from_past(t, "out_rise", "g", hz),
                       "up_usual": built_from_past(t, "up_usual", "g", hz), "beat_nifty": built_from_past(t, "out_beat", "gb", hz)},
        }
        out[str(hz)] = r
        print(hz, json.dumps(r), flush=True)
    with open(a.out, "w") as fh:
        json.dump(out, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
