"""Train and evaluate one or more specifications on the development years, recording each in the ledger first.

    python -m training.run <cache.pkl> --families crossover,trend --labels rise,fall,beat --horizons 15,60 \
        [--model trees|logistic] [--by-condition] [--checks] [--out results.json]

--checks also runs the scrambled-label run (must be about zero) and the planted-leak canary (must be caught) for each
label; they are written to the ledger as checks, not counted as tries. Run with a Python that has requirements.txt."""
import argparse
import json
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pandas as pd

from training import config
from training.cases import build_cases, feature_columns, signal_calendar
from training.evaluate import measure, walk_forward
from training.ledger import Ledger


def load_cases(cache_path: str) -> pd.DataFrame:
    built = cache_path + ".cases.pkl"
    if os.path.exists(built) and os.path.getmtime(built) >= os.path.getmtime(cache_path):
        return pd.read_pickle(built)
    with open(cache_path, "rb") as fh:
        data = pickle.load(fh)
    if data.get("lock_date") != config.LOCK_DATE.isoformat():
        raise SystemExit("the cache was exported with a different lock date")
    nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
    cases = build_cases(data["stocks"], nifty, signal_calendar(nifty))
    cases.to_pickle(built)
    return cases


def run_one(cases, ledger, spec, features):
    trial = ledger.start(spec)
    t = walk_forward(cases, features, spec["label"], spec["horizon"], spec["model"],
                     condition=f"cond{spec['horizon']}" if spec.get("by_condition") else None,
                     scrambled=spec.get("check") == "scrambled")
    result = measure(t)
    ledger.result(trial, result)
    return {**spec, "trial_id": trial, **result}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("--families", default="")
    ap.add_argument("--labels", default="rise,fall,beat")
    ap.add_argument("--horizons", default=",".join(str(h) for h in config.HORIZONS))
    ap.add_argument("--model", default="trees", choices=("trees", "logistic"))
    ap.add_argument("--by-condition", action="store_true")
    ap.add_argument("--checks", action="store_true")
    ap.add_argument("--ledger", default=None)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    cases = load_cases(a.cache)
    fams = [f for f in a.families.split(",") if f]
    feats = feature_columns(cases, fams)
    ledger = Ledger(a.ledger)
    results = []
    for hz in [int(h) for h in a.horizons.split(",")]:
        for label in a.labels.split(","):
            base = {"families": sorted(fams) or "all", "features": feats, "label": label, "horizon": hz, "model": a.model,
                    "by_condition": a.by_condition, "test_years": list(config.TEST_YEARS), "lock_date": config.LOCK_DATE.isoformat()}
            results.append(run_one(cases, ledger, base, feats))
            print(json.dumps({k: v for k, v in results[-1].items() if k != "features"}), flush=True)
            if a.checks:
                results.append(run_one(cases, ledger, {**base, "check": "scrambled"}, feats))
                leak = cases.copy()
                leak["canary_future"] = leak[f"{label}{hz}"]                 # a planted leak: the answer itself
                results.append(run_one(leak, ledger, {**base, "check": "canary"}, feats + ["canary_future"]))
                for r in results[-2:]:
                    print(json.dumps({k: v for k, v in r.items() if k != "features"}), flush=True)
    print(f"tries counted in the ledger: {ledger.tries()}")
    if a.out:
        with open(a.out, "w") as fh:
            json.dump(results, fh, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
