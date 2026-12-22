"""Track record of the "rose / fell X% at some point" models (owner 2026-12-22, rule 70). Walk-forward 2015-2026, judged
2016-2026: per band of what the model said, how often it came true (with the lowest and highest year), plus the spread
within a day. X per length: training/config.TOUCH_PCT.

    python -m training.touch_study <cache.pkl> --out touch.json [--horizons 10,30,126]"""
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

BANDS = [0, 10, 20, 30, 40, 50, 60, 70, 80, 90, 101]


def track(said, happened, years):
    s, h, y = 100 * said, happened, years
    bands = []
    for lo, hi in zip(BANDS[:-1], BANDS[1:]):
        m = (s >= lo) & (s < hi)
        if not m.any():
            bands.append({"from": lo, "to": hi, "cases": 0})
            continue
        by = pd.Series(h[m]).groupby(y[m]).agg(["mean", "size"])
        by = by[by["size"] >= 100]
        bands.append({"from": lo, "to": hi, "cases": int(m.sum()), "share_pct": round(100 * float(m.mean()), 2),
                      "said": round(float(s[m].mean()), 1), "came_true": round(100 * float(h[m].mean()), 1),
                      "lowest_year": round(100 * float(by["mean"].min()), 1) if len(by) else None,
                      "highest_year": round(100 * float(by["mean"].max()), 1) if len(by) else None})
    return bands


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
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
        add_horizon(cases, stocks, nifty, hz, copy=False)
        R = {"touch_pct": config.TOUCH_PCT[hz]}
        for label in ("tup", "tdn"):
            saved = a.out + f".{label}.h{hz}.pkl"
            if os.path.exists(saved):
                t = pd.read_pickle(saved)
            else:
                trial = ledger.start({"study": "touch_study", "label": label, "horizon": hz, "touch_pct": config.TOUCH_PCT[hz], "features": feats,
                                      "model": "trees", "programme": config.PROGRAMME_VERSION, "test_years": list(config.TEST_YEARS)})
                t = walk_forward(cases, feats, label, hz)
                t.to_pickle(saved)
                ledger.result(trial, {"rows": int(len(t))})
            j = t[(t["year"] >= 2016) & t["y"].notna()]
            g = j.groupby("date")["p"]
            ok = ~np.isnan(j["p"].to_numpy())
            p, y = j["p"].to_numpy(), j["y"].to_numpy()
            bins = np.clip((p * 50).astype(int), 0, 49)
            df = pd.DataFrame({"p": p, "y": y, "b": bins, "yr": j["year"].to_numpy()})
            gg = df.groupby("b").agg(n=("y", "size"), p=("p", "mean"), y=("y", "mean"))
            yg = df.groupby(["yr", "b"]).agg(n=("y", "size"), p=("p", "mean"), y=("y", "mean"))
            R[label] = {"bands": track(p, y, j["year"].to_numpy()), "all": round(100 * float(y.mean()), 1),
                        "brier": round(float(((p - y) ** 2).mean()), 5),
                        "plain_brier": round(float(y.mean() * (1 - y.mean())), 5),
                        "off_by_pts": round(100 * float((gg.n * (gg.p - gg.y).abs()).sum() / len(y)), 2),
                        "off_by_within_year_pts": round(100 * float((yg.n * (yg.p - yg.y).abs()).sum() / len(y)), 2),
                        "typical_day_p1_p99": [round(100 * float(g.quantile(0.01).median()), 1), round(100 * float(g.quantile(0.99).median()), 1)],
                        "typical_day_share_45_55_pct": round(100 * float(g.apply(lambda s: ((s >= .45) & (s < .55)).mean()).median()), 1)}
            print(hz, label, json.dumps({k: v for k, v in R[label].items() if k != "bands"}), flush=True)
        res[str(hz)] = R
        with open(a.out, "w") as fh:
            json.dump(res, fh, indent=1)
        cases.drop(columns=[x for x in cases.columns if x.endswith(str(hz)) and x[:-len(str(hz))] in
                            ("rise", "fall", "beat", "big_rise", "big_fall", "usual", "ret", "raw", "exit", "xs", "tup", "tdn")], inplace=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
