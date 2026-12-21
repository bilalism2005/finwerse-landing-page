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
from training.cases import build_cases, feature_columns, rank_features, signal_calendar
from training.evaluate import judge_probability, measure, rank_ic, walk_forward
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
    cases = rank_features(build_cases(data["stocks"], nifty, signal_calendar(nifty)))     # v2: features ranked per date
    cases.to_pickle(built)
    return cases


SAVE_DIR = None


def spec_name(spec) -> str:
    fam = spec["families"] if isinstance(spec["families"], str) else "+".join(spec["families"])
    return f"{fam}__{spec['label']}{spec['horizon']}__{spec['model']}__{spec.get('split') or 'mixed'}" + (f"__{spec['check']}" if spec.get("check") else "")


def run_one(cases, ledger, spec, features):
    trial = ledger.start(spec)
    cond = {"stock": f"cond{spec['horizon']}", "nifty": f"condn{spec['horizon']}", "tier": "tier"}.get(spec.get("split") or "")
    t = walk_forward(cases, features, spec["label"], spec["horizon"], spec["model"], condition=cond,
                     scrambled=spec.get("check") == "scrambled", tune=spec.get("tune", False))
    result = measure(t)
    result.update(rank_ic(t, spec["horizon"]))
    for outcome in ("rise", "fall", "beat", "xs"):          # the chance a user would be shown, built from the track record
        if f"out_{outcome}" in t:
            result[f"shown_{outcome}"] = judge_probability(t, f"out_{outcome}", spec["horizon"])
    if SAVE_DIR:
        os.makedirs(SAVE_DIR, exist_ok=True)
        t.to_pickle(os.path.join(SAVE_DIR, f"{spec_name(spec)}.pkl"))
    ledger.result(trial, result)
    return {**spec, "trial_id": trial, **result}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("--families", default="")
    ap.add_argument("--labels", default="xs,beat")
    ap.add_argument("--horizons", default=",".join(str(h) for h in config.HORIZONS))
    ap.add_argument("--model", default="trees", choices=("trees", "logistic"))
    ap.add_argument("--split", default="", choices=("", "stock", "nifty", "tier"),
                    help="one model per stock condition, per Nifty condition, or per size group")
    ap.add_argument("--save-preds", default=None, help="folder for each run's test-year predictions")
    ap.add_argument("--checks", nargs="?", const="all", default=None, choices=("all", "scrambled"))
    ap.add_argument("--tune", action="store_true", help="choose tree settings on an inner validation year")
    ap.add_argument("--ledger", default=None)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    global SAVE_DIR
    SAVE_DIR = a.save_preds
    cases = load_cases(a.cache)
    fams = [f for f in a.families.split(",") if f]
    feats = feature_columns(cases, fams)
    ledger = Ledger(a.ledger)
    results = []
    for hz in [int(h) for h in a.horizons.split(",")]:
        for label in a.labels.split(","):
            base = {"families": sorted(fams) or "all", "features": feats, "label": label, "horizon": hz, "model": a.model,
                    "split": a.split, "tune": a.tune, "programme": config.PROGRAMME_VERSION, "test_years": list(config.TEST_YEARS), "lock_date": config.LOCK_DATE.isoformat()}
            results.append(run_one(cases, ledger, base, feats))
            print(json.dumps({k: v for k, v in results[-1].items() if k != "features"}), flush=True)
            if a.checks:
                results.append(run_one(cases, ledger, {**base, "check": "scrambled"}, feats))
                if a.checks == "scrambled":
                    print(json.dumps({k: v for k, v in results[-1].items() if k != "features"}), flush=True)
                    continue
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
