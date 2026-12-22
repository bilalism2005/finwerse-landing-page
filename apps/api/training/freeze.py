"""Freeze a candidate (rule 14): train it on ALL development cases whose outcome is known before the lock date, save the
model file and append a registry row with its exact specification and hash. The exam itself is a separate step that
needs the owner's approval; nothing here reads the locked years.

    python -m training.freeze <cache.pkl> --families momentum --label beat --horizon 60 [--model trees] [--split ""]"""
import argparse
import json
import os
import pickle
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pandas as pd

from training import config
from training.cases import feature_columns
from training.evaluate import make_model
from training.ledger import spec_hash

ARTIFACTS = os.path.join(os.path.dirname(__file__), "artifacts")
REGISTRY = os.path.join(os.path.dirname(__file__), "..", "..", "..", "research", "training-registry.jsonl")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("--families", default="")
    ap.add_argument("--label", required=True)
    ap.add_argument("--horizon", type=int, required=True)
    ap.add_argument("--model", default="trees")
    ap.add_argument("--split", default="")
    ap.add_argument("--note", default="")
    ap.add_argument("--quantile", type=float, default=None, help="train a quantile regressor (mup / mdn labels, rule 71)")
    a = ap.parse_args(argv)
    cases = pd.read_pickle(a.cache + ".cases.pkl")
    if cases["date"].max() >= pd.Timestamp(config.LOCK_DATE):
        raise SystemExit("refusing: the cases include the locked years")
    if f"{a.label}{a.horizon}" not in cases:                      # p3: a horizon outside the built set is added here
        from training.cases import add_horizon
        with open(a.cache, "rb") as fh:
            data = pickle.load(fh)
        nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
        cases = add_horizon(cases, data["stocks"], nifty, a.horizon, copy=False)
    fams = [f for f in a.families.split(",") if f]
    feats = feature_columns(cases, fams)
    y_col = f"{a.label}{a.horizon}"
    d = cases[cases[y_col].notna() & (cases[f"exit{a.horizon}"] < pd.Timestamp(config.LOCK_DATE))]
    col = {"stock": f"cond{a.horizon}", "nifty": f"condn{a.horizon}", "tier": "tier"}.get(a.split)
    models = {}
    if col:
        for value in d[col].dropna().unique():
            part = d[d[col] == value]
            if len(part) >= 5000:
                models[value] = make_model(a.model).fit(part[feats], part[y_col])
    else:
        if a.quantile is not None:
            from sklearn.ensemble import HistGradientBoostingRegressor
            reg = HistGradientBoostingRegressor(loss="quantile", quantile=a.quantile, max_depth=3, learning_rate=0.05, max_iter=150,
                                                min_samples_leaf=500, early_stopping=False, random_state=0)
            models["all"] = reg.fit(d[feats], d[y_col].clip(-0.9, 3.0))
        else:
            models["all"] = make_model(a.model).fit(d[feats], d[y_col])
    spec = {"families": sorted(fams) or "all", "features": feats, "label": a.label, "horizon": a.horizon, "model": a.model,
            "split": a.split, "quantile": a.quantile, "trained_through": str(d[f"exit{a.horizon}"].max().date()), "lock_date": config.LOCK_DATE.isoformat(),
            "programme": config.PROGRAMME_VERSION, "training_cases": int(len(d))}
    h = spec_hash(spec)
    os.makedirs(ARTIFACTS, exist_ok=True)
    path = os.path.join(ARTIFACTS, f"{h}.pkl")
    with open(path, "wb") as fh:
        pickle.dump({"spec": spec, "models": models}, fh)
    os.makedirs(os.path.dirname(os.path.abspath(REGISTRY)), exist_ok=True)
    with open(REGISTRY, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"spec_hash": h, "status": "frozen_candidate", "spec": spec, "note": a.note,
                             "at": datetime.now(timezone.utc).isoformat()}, sort_keys=True) + "\n")
    print(json.dumps({"spec_hash": h, "file": path, "training_cases": spec["training_cases"], "trained_through": spec["trained_through"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
