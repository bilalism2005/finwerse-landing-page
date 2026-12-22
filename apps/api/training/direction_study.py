"""Track record of the direct went-up and went-down models (owner 2026-12-22: "use it for all cases, show the accuracy
alongside, train it for loss as well and show the more probable number"). Walk-forward 2015-2026 (same folds as every
study), judged on 2016-2026: for each band of what the model said, how often it really came true, with counts and the
lowest and highest year.

    python -m training.direction_study <cache.pkl> --rise-preds <dir with rise.json.B.h{hz}.pkl> --out direction.json"""
import argparse
import json
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training import config
from training.cases import add_horizon, feature_columns
from training.evaluate import walk_forward
from training.ledger import Ledger

BANDS = [0, 30, 40, 45, 50, 55, 60, 65, 70, 75, 101]


def band_table(said: np.ndarray, happened: np.ndarray, years: np.ndarray) -> dict:
    ok = ~np.isnan(said) & ~np.isnan(happened)
    s, h, y = 100 * said[ok], happened[ok], years[ok]
    out = []
    for lo, hi in zip(BANDS[:-1], BANDS[1:]):
        m = (s >= lo) & (s < hi)
        if m.sum() == 0:
            out.append({"from": lo, "to": hi, "cases": 0})
            continue
        by = pd.Series(h[m]).groupby(y[m]).agg(["mean", "size"])
        by = by[by["size"] >= 100]
        out.append({"from": lo, "to": hi, "cases": int(m.sum()), "share_pct": round(100 * float(m.mean()), 2),
                    "said": round(float(s[m].mean()), 1), "came_true": round(100 * float(h[m].mean()), 1),
                    "lowest_year": round(100 * float(by["mean"].min()), 1) if len(by) else None,
                    "highest_year": round(100 * float(by["mean"].max()), 1) if len(by) else None,
                    "years": int(len(by))})
    return {"bands": out, "all": round(100 * float(h.mean()), 1)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("--rise-preds", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--horizons", default="10,30,126")
    a = ap.parse_args(argv)
    from training.run import load_cases
    cases = load_cases(a.cache)
    with open(a.cache, "rb") as fh:
        data = pickle.load(fh)
    nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
    stocks = data["stocks"]
    del data
    feats = feature_columns(cases)
    res = json.load(open(a.out)) if os.path.exists(a.out) else {}
    ledger = Ledger()
    for hz in [int(x) for x in a.horizons.split(",")]:
        if str(hz) in res:
            continue
        added = f"fall{hz}" not in cases
        if added:
            add_horizon(cases, stocks, nifty, hz, copy=False)
        saved = a.out + f".fall.h{hz}.pkl"
        if os.path.exists(saved):
            tf = pd.read_pickle(saved)
        else:
            trial = ledger.start({"study": "direction_study", "label": "fall", "horizon": hz, "features": feats, "model": "trees",
                                  "programme": config.PROGRAMME_VERSION, "test_years": list(config.TEST_YEARS)})
            tf = walk_forward(cases, feats, "fall", hz)
            tf.to_pickle(saved)
            ledger.result(trial, {"rows": int(len(tf))})
        tr = pd.read_pickle(os.path.join(a.rise_preds, f"rise.json.B.h{hz}.pkl"))
        m = tr[["sym_id", "date", "year", "p", "out_rise"]].merge(tf[["sym_id", "date", "p", "out_fall"]].rename(columns={"p": "pf"}),
                                                                  on=["sym_id", "date"], how="inner")
        m = m[m["year"] >= 2016]
        up_shown = m["p"] >= m["pf"]                       # the more probable direction is the one shown
        shown = {"up": band_table(m.loc[up_shown, "p"].to_numpy(float), m.loc[up_shown, "out_rise"].to_numpy(float), m.loc[up_shown, "year"].to_numpy()),
                 "down": band_table(m.loc[~up_shown, "pf"].to_numpy(float), m.loc[~up_shown, "out_fall"].to_numpy(float), m.loc[~up_shown, "year"].to_numpy())}
        res[str(hz)] = {"rise_model": band_table(m["p"].to_numpy(float), m["out_rise"].to_numpy(float), m["year"].to_numpy()),
                        "fall_model": band_table(m["pf"].to_numpy(float), m["out_fall"].to_numpy(float), m["year"].to_numpy()),
                        "shown": shown, "share_shown_up_pct": round(100 * float(up_shown.mean()), 1),
                        "rise_plus_fall_median": round(float((m["p"] + m["pf"]).median()), 3)}
        print(hz, json.dumps(res[str(hz)]["shown"]), flush=True)
        with open(a.out, "w") as fh:
            json.dump(res, fh, indent=1)
        if added:
            cases.drop(columns=[x for x in cases.columns if x.endswith(str(hz)) and x[:-len(str(hz))] in
                                ("rise", "fall", "beat", "big_rise", "big_fall", "usual", "ret", "raw", "exit", "xs")], inplace=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
