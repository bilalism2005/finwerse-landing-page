"""Option B probe for "which came first" (owner 2027-01-02): can a model on the usual inputs tell, stock by stock, whether the
rise or the fall number is touched first, better than the rank groups alone? Walk-forward exactly as the live models (each test
year trained only on cases finished before it, same tree settings), label = rise touched first, among cases where one side came
first (same-day and neither cases left out). Research only: nothing is frozen or shown.

    python -m training.first_probe <pilot dir> <train cache.pkl> --out first_probe.json"""
import argparse
import json
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import roc_auc_score

from training import config
from training.cases import feature_columns
from training.first_study import FALL, HORIZONS, RISE, first_touch
from training.ledger import Ledger
from training.row_choice_study import load
from training.run import load_cases


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pilot")
    ap.add_argument("cache")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    with open(a.cache, "rb") as fh:
        stocks = pickle.load(fh)["stocks"]
    cases = load_cases(a.cache)
    feats = feature_columns(cases)
    base = cases[["sym_id", "date"] + feats]
    del cases
    ledger = Ledger()
    res = {}
    for hz, label in HORIZONS.items():
        d = load(a.pilot, hz).reset_index(drop=True)
        code = first_touch(stocks, d, hz)
        d = d.assign(code=code)
        d = d[(d["code"] == RISE) | (d["code"] == FALL)].copy()
        d["y"] = (d["code"] == RISE).astype(int)
        d["ratio"] = np.log(d["x_up"] / -d["x_dn"])             # how lopsided the two card numbers are (both known today)
        m = d.merge(base, on=["sym_id", "date"], how="inner")
        # a case may be trained on only once its period has surely ended: hz trading days is at most hz * 1.6 + 15 calendar
        # days (the same bound horizon_labels uses), so this purge is never shorter than the real one
        m["exit"] = m["date"] + pd.Timedelta(days=int(hz * 1.6 + 15))
        cols = feats + ["ratio", "p"]
        trial = ledger.start({"study": "first_probe", "label": "rise_touched_first", "horizon": hz, "features": cols,
                              "model": "trees", "programme": config.PROGRAMME_VERSION, "test_years": list(config.TEST_YEARS)})
        preds = []
        for year in config.TEST_YEARS:
            start = pd.Timestamp(year, 1, 1)
            train = m[m["exit"] < start]
            test = m[(m["date"] >= start) & (m["date"] < pd.Timestamp(year + 1, 1, 1))]
            if len(train) < 5000 or not len(test):
                continue
            if len(train) > config.MAX_TRAIN_ROWS:
                train = train.sample(config.MAX_TRAIN_ROWS, random_state=0)
            usable = [c for c in cols if train[c].notna().mean() > 0.01]
            clf = HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=150, min_samples_leaf=500,
                                                 early_stopping=False, random_state=0)
            clf.fit(train[usable], train["y"])
            t = test[["date", "year", "y"]].copy()
            t["q"] = clf.predict_proba(test[usable])[:, 1]
            preds.append(t)
        t = pd.concat(preds, ignore_index=True)
        t = t[t["year"] >= 2016]
        t["dec"] = t.groupby("date")["q"].rank(pct=True)
        tenth = lambda lo, hi: round(100 * float(t.loc[(t["dec"] > lo) & (t["dec"] <= hi), "y"].mean()), 1)  # noqa: E731
        by_year = t.groupby("year").apply(lambda g: roc_auc_score(g["y"], g["q"]) if g["y"].nunique() == 2 else np.nan)
        top_by_year = t[t["dec"] > 0.9].groupby("year")["y"].mean() * 100
        bot_by_year = t[t["dec"] <= 0.1].groupby("year")["y"].mean() * 100
        r = {"period": label, "cases": int(len(t)), "rise_first_all": round(100 * float(t["y"].mean()), 1),
             "auc": round(float(roc_auc_score(t["y"], t["q"])), 3),
             "auc_lowest_year": round(float(by_year.min()), 3), "auc_highest_year": round(float(by_year.max()), 3),
             "top_tenth_rise_first": tenth(0.9, 1.0), "bottom_tenth_rise_first": tenth(0.0, 0.1),
             "top_tenth_years": [round(float(top_by_year.min()), 1), round(float(top_by_year.max()), 1)],
             "bottom_tenth_years": [round(float(bot_by_year.min()), 1), round(float(bot_by_year.max()), 1)],
             "said_vs_happened_top_tenth": [round(100 * float(t.loc[t["dec"] > 0.9, "q"].mean()), 1), tenth(0.9, 1.0)],
             "said_vs_happened_bottom_tenth": [round(100 * float(t.loc[t["dec"] <= 0.1, "q"].mean()), 1), tenth(0.0, 0.1)]}
        ledger.result(trial, r)
        res[str(hz)] = r
        print(hz, json.dumps(r), flush=True)
        with open(a.out, "w") as fh:
            json.dump(res, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
