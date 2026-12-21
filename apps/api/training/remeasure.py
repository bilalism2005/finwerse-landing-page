"""Re-mark every saved run with all three tests (accuracy against plain guessing, calibration, ranking) without
retraining.  python -m training.remeasure <preds_dir> [--out remeasure.json]"""
import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pandas as pd

from training.evaluate import measure


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("preds")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    rows = []
    for f in sorted(glob.glob(os.path.join(a.preds, "*.pkl"))):
        name = os.path.basename(f)[:-4]
        r = measure(pd.read_pickle(f))
        rows.append({"run": name, **{k: r.get(k) for k in ("accuracy_pct", "guess_accuracy_pct", "calibration_gap_pts", "same_day_pts",
                                                           "top_fifth_pct", "base_pct", "logloss_gain_pct", "calibration_table")}})
        print(json.dumps({k: v for k, v in rows[-1].items() if k != "calibration_table"}), flush=True)
    if a.out:
        with open(a.out, "w") as fh:
            json.dump(rows, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
