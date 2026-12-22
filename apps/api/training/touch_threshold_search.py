"""Which X makes "rose / fell X% at some point" spread widest while staying accurate? (owner 2026-12-22, rule 70)
Rule fixed BEFORE the run: per length, the X with the highest combined Brier skill (1 - Brier / plain-average Brier,
summed over rose and fell; skill only grows when the numbers spread AND come true), ties within 0.002 to the wider
spread within a day. Same walk-forward as every study, judged 2016-2026.

    python -m training.touch_threshold_search <cache.pkl> --out thresholds.json --horizon 10 --pcts 0.02,0.03,..."""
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


def judge(t):
    j = t[(t["year"] >= 2016) & t["y"].notna()]
    p, y = j["p"].to_numpy(), j["y"].to_numpy()
    brier, plain = float(((p - y) ** 2).mean()), float(y.mean() * (1 - y.mean()))
    bins = np.clip((p * 50).astype(int), 0, 49)
    df = pd.DataFrame({"p": p, "y": y, "b": bins})
    gg = df.groupby("b").agg(n=("y", "size"), p=("p", "mean"), y=("y", "mean"))
    g = j.groupby("date")["p"]
    return {"base_rate": round(100 * float(y.mean()), 1), "skill": round(1 - brier / plain, 4), "brier": round(brier, 5),
            "off_by_pts": round(100 * float((gg.n * (gg.p - gg.y).abs()).sum() / len(y)), 2),
            "day_p1_p99": [round(100 * float(g.quantile(0.01).median()), 1), round(100 * float(g.quantile(0.99).median()), 1)],
            "day_share_45_55_pct": round(100 * float(g.apply(lambda s: ((s >= .45) & (s < .55)).mean()).median()), 1),
            "day_share_outside_40_60_pct": round(100 * float(g.apply(lambda s: ((s < .40) | (s >= .60)).mean()).median()), 1)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("--out", required=True)
    ap.add_argument("--horizon", type=int, required=True)
    ap.add_argument("--pcts", required=True)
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
    R = res.setdefault(str(a.horizon), {})
    ledger = Ledger()
    hz = a.horizon
    for pct in [float(x) for x in a.pcts.split(",")]:
        key = f"{pct:.2f}"
        if key in R:
            continue
        config.TOUCH_PCT[hz] = pct
        cases.drop(columns=[c for c in (f"tup{hz}", f"tdn{hz}") if c in cases], inplace=True)
        add_horizon(cases, stocks, nifty, hz, copy=False)
        out = {}
        for label in ("tup", "tdn"):
            trial = ledger.start({"study": "touch_threshold_search", "label": label, "horizon": hz, "touch_pct": pct, "features": feats,
                                  "model": "trees", "programme": config.PROGRAMME_VERSION, "test_years": list(config.TEST_YEARS)})
            t = walk_forward(cases, feats, label, hz)
            out[label] = judge(t)
            ledger.result(trial, out[label])
        out["skill_sum"] = round(out["tup"]["skill"] + out["tdn"]["skill"], 4)
        R[key] = out
        print(hz, key, json.dumps(out), flush=True)
        with open(a.out, "w") as fh:
            json.dump(res, fh, indent=1)
    rows = sorted(((v["skill_sum"], -(v["tup"]["day_share_45_55_pct"] + v["tdn"]["day_share_45_55_pct"]), k) for k, v in R.items() if k[0].isdigit()), reverse=True)
    best = rows[0]
    near = [r for r in rows if r[0] >= best[0] - 0.002]
    near.sort(key=lambda r: r[1], reverse=True)
    R["_choice"] = {"pct": float(near[0][2]), "rule": "highest summed Brier skill; ties within 0.002 to less clustering"}
    print(hz, "choice", R["_choice"], flush=True)
    with open(a.out, "w") as fh:
        json.dump(res, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
