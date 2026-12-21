"""Exhaustive-but-honest model search (owner, 2026-12-22): which inputs, which weights, which settings.

Nested walk-forward: for each outer test year Y, everything is chosen inside the training window, using the year before
Y as the practice (inner validation) year, then the chosen model is refit on the whole window and scored once on Y.
  1. Every input's weight on the practice year: permutation importance (how much the practice-year rank IC drops when
     that input is shuffled), and the same for groups of inputs that say the same thing (|rank correlation| >= 0.8).
  2. Backward elimination by group: drop the weakest group while the practice-year IC does not fall.
  3. Settings search on the practice year (depth, learning rate, leaf size, L2 smoothing, number of trees).
  4. Refit on the whole window, score year Y (rank IC, top-minus-bottom, and the shown chance's accuracy/calibration).
With --scrambled the whole search runs on labels shuffled within each date: the real result must clearly beat it.

    python -m training.search <cache.pkl> --label xs --horizon 15 [--scrambled] [--out search.json]"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training import config
from training.cases import feature_columns
from training.evaluate import judge_probability, measure, rank_ic, scramble
from training.ledger import Ledger

SEARCH_ROWS = 100_000
VAL_ROWS = 40_000          # practice-year sample for weights and IC
MAX_DROP_TRIES = 25        # weakest groups tried for removal per year
SETTINGS = [
    {"max_depth": 3, "learning_rate": 0.05, "min_samples_leaf": 500, "l2_regularization": 0.0, "max_iter": 150},
    {"max_depth": 3, "learning_rate": 0.1, "min_samples_leaf": 1000, "l2_regularization": 1.0, "max_iter": 150},
    {"max_depth": 4, "learning_rate": 0.05, "min_samples_leaf": 1000, "l2_regularization": 1.0, "max_iter": 250},
    {"max_depth": 5, "learning_rate": 0.03, "min_samples_leaf": 2000, "l2_regularization": 5.0, "max_iter": 300},
    {"max_depth": 6, "learning_rate": 0.05, "min_samples_leaf": 500, "l2_regularization": 1.0, "max_iter": 150},
    {"max_depth": 2, "learning_rate": 0.1, "min_samples_leaf": 2000, "l2_regularization": 0.0, "max_iter": 300},
    {"max_depth": 8, "learning_rate": 0.03, "min_samples_leaf": 3000, "l2_regularization": 10.0, "max_iter": 200},
    {"max_depth": 4, "learning_rate": 0.1, "min_samples_leaf": 500, "l2_regularization": 0.0, "max_iter": 100},
]


def model(s, seed=0):
    from sklearn.ensemble import HistGradientBoostingClassifier
    return HistGradientBoostingClassifier(early_stopping=False, random_state=seed, **s)


def daily_ic(dates, p, ret) -> float:
    d = pd.DataFrame({"d": dates, "p": p, "r": ret})
    ic = d.groupby("d").apply(lambda g: g["p"].rank().corr(g["r"].rank()) if len(g) > 20 else np.nan)
    return float(ic.mean())


def groups_of(frame: pd.DataFrame, feats):
    """Inputs that say the same thing: connected groups of |rank correlation| >= 0.8."""
    c = frame[feats].sample(min(40000, len(frame)), random_state=0).rank().corr().abs().fillna(0)
    parent = {f: f for f in feats}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for i, a in enumerate(feats):
        for b in feats[i + 1:]:
            if c.at[a, b] >= 0.8:
                parent[find(a)] = find(b)
    out = {}
    for f in feats:
        out.setdefault(find(f), []).append(f)
    return list(out.values())


def permutation_weight(m, val, feats, cols, base_ic, ret_col, rng):
    X = val[feats].copy()
    Xs = X.copy()
    for c in cols:
        Xs[c] = rng.permutation(X[c].to_numpy())
    return base_ic - daily_ic(val["date"], m.predict_proba(Xs)[:, 1], val[ret_col].to_numpy())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("--label", required=True)
    ap.add_argument("--horizon", type=int, required=True)
    ap.add_argument("--scrambled", action="store_true")
    ap.add_argument("--out", default=None)
    ap.add_argument("--ledger", default=None)
    a = ap.parse_args(argv)
    hz, y_col, ex, ret_col = a.horizon, f"{a.label}{a.horizon}", f"exit{a.horizon}", f"ret{a.horizon}"
    cases = pd.read_pickle(a.cache + ".cases.pkl")
    if cases["date"].max() >= pd.Timestamp(config.LOCK_DATE):
        raise SystemExit("refusing: locked years present")
    d = cases[cases[y_col].notna()].copy()
    all_feats = feature_columns(cases)
    ledger = Ledger(a.ledger)
    spec = {"search": "nested-backward-elimination", "label": a.label, "horizon": hz, "settings_grid": SETTINGS,
            "features_offered": all_feats, "programme": config.PROGRAMME_VERSION, "check": "scrambled" if a.scrambled else None,
            "test_years": list(config.TEST_YEARS[1:])}
    trial = ledger.start(spec)
    rng = np.random.default_rng(0)
    preds, folds = [], []
    for year in config.TEST_YEARS[1:]:
        start, inner = pd.Timestamp(year, 1, 1), pd.Timestamp(year - 1, 1, 1)
        window = d[d[ex] < start]
        fit = window[window[ex] < inner]
        val = d[(d["date"] >= inner) & (d["date"] < start) & (d[ex] < start)]
        val = val[val["date"].isin(val["date"].drop_duplicates().sample(frac=1.0, random_state=0))]
        if len(val) > VAL_ROWS:                     # whole dates are kept together so the daily IC stays meaningful
            keep_dates = val["date"].drop_duplicates().sample(frac=VAL_ROWS / len(val), random_state=0)
            val = val[val["date"].isin(keep_dates)]
        test = d[(d["date"] >= start) & (d["date"] < pd.Timestamp(year + 1, 1, 1))]
        if len(fit) < 20000 or len(val) < 2000 or not len(test):
            continue
        if a.scrambled:
            window = window.assign(**{y_col: scramble(window, window[y_col], 0)})
            fit = window[window[ex] < inner]
            val = val.assign(**{y_col: scramble(val, val[y_col], 0)})
        fit_s = fit.sample(min(SEARCH_ROWS, len(fit)), random_state=0)
        feats = [f for f in all_feats if fit_s[f].notna().mean() > 0.01 and val[f].notna().mean() > 0.01]
        base_set = SETTINGS[0]
        m = model(base_set).fit(fit_s[feats], fit_s[y_col])
        base_ic = daily_ic(val["date"], m.predict_proba(val[feats])[:, 1], val[ret_col].to_numpy())
        weights = {f: permutation_weight(m, val, feats, [f], base_ic, ret_col, rng) for f in feats}
        groups = groups_of(fit_s, feats)
        gw = sorted(((permutation_weight(m, val, feats, g, base_ic, ret_col, rng), g) for g in groups), key=lambda x: x[0])
        # backward elimination: drop the weakest group while the practice-year IC does not fall
        kept, cur_ic, dropped = list(feats), base_ic, []
        for w, g in gw[:MAX_DROP_TRIES]:
            if len(kept) - len(g) < 3:
                break
            trial_feats = [f for f in kept if f not in g]
            mm = model(base_set).fit(fit_s[trial_feats], fit_s[y_col])
            ic = daily_ic(val["date"], mm.predict_proba(val[trial_feats])[:, 1], val[ret_col].to_numpy())
            if ic >= cur_ic:
                kept, cur_ic = trial_feats, ic
                dropped.append(g)
        # settings on the kept inputs
        best = (cur_ic, base_set)
        for s in SETTINGS[1:]:
            mm = model(s).fit(fit_s[kept], fit_s[y_col])
            ic = daily_ic(val["date"], mm.predict_proba(val[kept])[:, 1], val[ret_col].to_numpy())
            if ic > best[0]:
                best = (ic, s)
        full = window.sample(min(config.MAX_TRAIN_ROWS, len(window)), random_state=0)
        final = model(best[1]).fit(full[kept], full[y_col])
        names = {f"rise{hz}": "out_rise", f"fall{hz}": "out_fall", f"beat{hz}": "out_beat", f"xs{hz}": "out_xs"}
        names.update({y_col: "y", ret_col: "ret"})
        t = test[["sym_id", "date", y_col, ret_col] + [c for c in names if c not in (y_col, ret_col)]].rename(columns=names)
        t["out_" + a.label] = t["y"]
        t["p"] = final.predict_proba(test[kept])[:, 1]
        t["base_rate"] = float(full[y_col].mean())
        t["year"] = year
        preds.append(t)
        folds.append({"year": year, "practice_ic_all_inputs": round(base_ic, 4), "practice_ic_after_search": round(best[0], 4),
                      "inputs_offered": len(feats), "inputs_kept": len(kept), "kept": kept, "settings": best[1],
                      "weights": {f: round(float(v), 5) for f, v in sorted(weights.items(), key=lambda x: -x[1])},
                      "groups": [g for g in groups if len(g) > 1]})
        print(json.dumps({k: v for k, v in folds[-1].items() if k not in ("kept", "weights", "groups")}), flush=True)
    t = pd.concat(preds)
    result = measure(t)
    result.update(rank_ic(t, hz))
    for o in ("xs", "beat", "rise", "fall"):
        if f"out_{o}" in t:
            result[f"shown_{o}"] = judge_probability(t, f"out_{o}", hz)
    ledger.result(trial, {k: v for k, v in result.items() if k != "calibration_table"})
    summary = {"label": a.label, "horizon": hz, "scrambled": a.scrambled, **{k: result.get(k) for k in ("ic", "ic_t", "ic_positive_years", "years", "top_minus_bottom_pct", "ic_by_year")},
               **{f"shown_{o}": result.get(f"shown_{o}") for o in ("xs", "beat", "rise", "fall")}}
    print("RESULT", json.dumps(summary), flush=True)
    if a.out:
        with open(a.out, "w") as fh:
            json.dump({"summary": summary, "folds": folds}, fh, indent=1)
        t.to_pickle(a.out + ".preds.pkl")
    return 0


if __name__ == "__main__":
    sys.exit(main())
