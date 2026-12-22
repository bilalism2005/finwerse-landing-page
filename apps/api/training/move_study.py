"""The biggest move a stock makes at least 60 times in 100 (owner 2026-12-23): for each stock and length, quantile models
give X such that, in similar past cases, (a) it ENDED at least X% higher, (b) it ENDED at least X% lower, (c) it ROSE at
least X% at some point, (d) it FELL at least X% at some point, 60 times in 100. Walk-forward 2015-2026 (each year trained
only on cases finished before it), judged 2016-2026: how often the claim came true, by size and by year, and how much X
varies between stocks on the same day.

    python -m training.move_study <cache.pkl> --out moves.json [--horizons 10,30,126]"""
import argparse
import json
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from training import config
from training.cases import add_horizon, feature_columns
from training.ledger import Ledger

CONF = 0.60
# name: (target column prefix, quantile, the claim is true when ...)
CLAIMS = {"end_up": ("raw", 1 - CONF, lambda y, x: y >= x), "end_dn": ("raw", CONF, lambda y, x: y <= x),
          "touch_up": ("mup", 1 - CONF, lambda y, x: y >= x), "touch_dn": ("mdn", CONF, lambda y, x: y <= x)}


def walk(cases, feats, col, q, hz):
    ex = f"exit{hz}"
    d = cases[cases[col].notna()]
    out = []
    for year in config.TEST_YEARS:
        start = pd.Timestamp(year, 1, 1)
        train = d[d[ex] < start]
        test = d[(d["date"] >= start) & (d["date"] < pd.Timestamp(year + 1, 1, 1))]
        if not len(test) or not len(train):
            continue
        if len(train) > config.MAX_TRAIN_ROWS:
            train = train.sample(config.MAX_TRAIN_ROWS, random_state=0)
        usable = [f for f in feats if train[f].notna().mean() > 0.01]
        m = HistGradientBoostingRegressor(loss="quantile", quantile=q, max_depth=3, learning_rate=0.05, max_iter=150,
                                          min_samples_leaf=500, early_stopping=False, random_state=0)
        m.fit(train[usable], train[col].clip(-0.9, 3.0))
        t = test[["sym_id", "date", col]].rename(columns={col: "y"}).copy()
        t["x"] = m.predict(test[usable])
        t["year"] = year
        out.append(t)
    return pd.concat(out, ignore_index=True)


def judge(t, true_when, sign):
    j = t[t["year"] >= 2016]
    hit = true_when(j["y"].to_numpy(), j["x"].to_numpy())
    x = 100 * sign * j["x"]                                   # claim size in %, positive = the claimed direction
    g = pd.Series(x.to_numpy(), index=j.index).groupby(j["date"])
    bands = []
    for lo, hi in ((-100, 0), (0, 1), (1, 2), (2, 3), (3, 5), (5, 8), (8, 12), (12, 20), (20, 1000)):
        m = (x >= lo) & (x < hi)
        if m.sum() < 500:
            continue
        by = pd.Series(hit[m.to_numpy()]).groupby(j["year"].to_numpy()[m.to_numpy()]).mean()
        bands.append({"size_from": lo, "size_to": hi, "share_pct": round(100 * float(m.mean()), 1), "came_true": round(100 * float(hit[m.to_numpy()].mean()), 1),
                      "lowest_year": round(100 * float(by.min()), 1), "highest_year": round(100 * float(by.max()), 1)})
    by = pd.Series(hit).groupby(j["year"].to_numpy()).mean()
    return {"came_true": round(100 * float(hit.mean()), 1), "lowest_year": round(100 * float(by.min()), 1), "highest_year": round(100 * float(by.max()), 1),
            "size_typical_day_p10_p50_p90": [round(float(g.quantile(q).median()), 1) for q in (0.1, 0.5, 0.9)],
            "share_meaningful_1pct": round(100 * float((x >= 1).mean()), 1), "by_size": bands}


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
        R = res.setdefault(str(hz), {})
        add_horizon(cases, stocks, nifty, hz, copy=False)
        for name, (prefix, q, true_when) in CLAIMS.items():
            if name in R:
                continue
            trial = ledger.start({"study": "move_study", "claim": name, "quantile": q, "horizon": hz, "features": feats, "model": "trees-quantile",
                                  "programme": config.PROGRAMME_VERSION, "test_years": list(config.TEST_YEARS)})
            t = walk(cases, feats, f"{prefix}{hz}", q, hz)
            t.to_pickle(a.out + f".{name}.h{hz}.pkl")
            R[name] = judge(t, true_when, 1 if name.endswith("up") else -1)
            ledger.result(trial, {k: v for k, v in R[name].items() if k != "by_size"})
            print(hz, name, json.dumps(R[name]), flush=True)
            with open(a.out, "w") as fh:
                json.dump(res, fh, indent=1)
        cases.drop(columns=[x for x in cases.columns if x.endswith(str(hz)) and x[:-len(str(hz))] in
                            ("rise", "fall", "beat", "big_rise", "big_fall", "usual", "ret", "raw", "exit", "xs", "tup", "tdn", "mup", "mdn")], inplace=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
