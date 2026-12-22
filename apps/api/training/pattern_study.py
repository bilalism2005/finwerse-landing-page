"""Chart patterns study (owner 2026-12-22): do classic chart patterns widen the spread and improve accuracy?

  1. Event study: for every pattern (training/chart_patterns.py), what happened next in the out-of-sample years
     (2016-2026) when it was active, against all cases: went up, beat most stocks, beat the Nifty 50; with counts and
     how many years the difference kept its sign.
  2. Models: the same walk-forward as the live models (training/evaluate.walk_forward, same folds and settings),
     (B) today's inputs + patterns, (C) patterns only (with the old pat_ flags). Judged against today's models (A,
     preds_p3) on spread (outcome of the top and bottom 1% and 10% of the day's stocks), rank IC and off-by.

    python -m training.pattern_study <cache.pkl> <preds_p3_dir> --out patterns.json [--horizons 10,30,126] [--variants B,C]
"""
import argparse
import json
import os
import pickle
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training.cases import add_horizon, feature_columns, stock_frame
from training.chart_patterns import BREAKOUTS, pattern_columns, pattern_frame
from training.display_study import built_from_past
from training.evaluate import rank_ic, walk_forward
from training.ledger import Ledger
from training import config


def group_of(pct, edges):
    """Rank share in (0, 1] -> group index by `edges` (percent), as in services/probability_scoring.group_of."""
    return np.clip(np.searchsorted(np.array(edges[1:-1]) / 100.0, pct, side="left"), 0, len(edges) - 2)


def pattern_table(stocks, cases, path):
    if os.path.exists(path):
        return pd.read_pickle(path)
    ids = cases.drop_duplicates("symbol").set_index("symbol")["sym_id"]
    want = cases.groupby("symbol")["date"].apply(lambda s: pd.DatetimeIndex(s.unique()))
    parts, t0 = [], time.time()
    for i, (sym, dates) in enumerate(want.items()):
        df = stock_frame(*stocks[sym])
        f = pattern_frame(df).reindex(dates).astype("float32")
        f["sym_id"] = ids[sym]
        f["date"] = dates
        parts.append(f.reset_index(drop=True))
        if i % 200 == 0:
            print(f"patterns {i}/{len(want)} {time.time() - t0:.0f}s", flush=True)
    out = pd.concat(parts, ignore_index=True)
    out.to_pickle(path)
    return out


def spread(t, key="p"):
    g = pd.Series(group_of(t.groupby("date")[key].rank(pct=True).to_numpy(), [0, 1, 10, 90, 99, 100]), index=t.index)
    r = {}
    for col in ("out_rise", "out_xs", "out_beat"):
        if col not in t:
            continue
        m = t.groupby(g)[col].mean()
        r[col] = {"bottom1": round(100 * m.get(0, np.nan), 1), "bottom10": round(100 * t[g <= 1][col].mean(), 1),
                  "top10": round(100 * t[g >= 3][col].mean(), 1), "top1": round(100 * m.get(4, np.nan), 1),
                  "all": round(100 * t[col].mean(), 1)}
        r[col]["spread_1"] = round(r[col]["top1"] - r[col]["bottom1"], 1)
        r[col]["spread_10"] = round(r[col]["top10"] - r[col]["bottom10"], 1)
    return r


def judge(t, hz):
    t = t[t["year"] >= 2016].copy()
    t["g13"] = group_of(t.groupby("date")["p"].rank(pct=True).to_numpy(), [0, 1, 2, 5, 10, 20, 40, 60, 80, 90, 95, 98, 99, 100])
    ic = rank_ic(t, hz)
    return {"ic": ic["ic"], "ic_t": ic["ic_t"], "ic_positive_years": ic["ic_positive_years"], "years": ic["years"],
            "spread": spread(t), "off_by_went_up": built_from_past(t, "out_rise", "g13", hz),
            "off_by_beats_most": built_from_past(t, "out_xs", "g13", hz)}


def event_study(preds_main, pat, hz):
    t = preds_main[preds_main["year"] >= 2016].merge(pat, on=["sym_id", "date"], how="left")
    base = {c: float(t[c].mean()) for c in ("out_rise", "out_xs", "out_beat")}
    rows = {}
    flags = [f"cp_{k}" for k in BREAKOUTS] + [f"cp_setup_{k}" for k in ("dbot", "dtop", "cup", "tri")]
    for f in flags:
        on = t[f].notna() & (t[f] > 0) if f.startswith("cp_setup") else t[f].notna()
        if on.sum() < 200:
            rows[f] = {"cases": int(on.sum())}
            continue
        s = t[on]
        r = {"cases": int(on.sum()), "share_pct": round(100 * on.mean(), 2)}
        for c in ("out_rise", "out_xs", "out_beat"):
            r[c] = round(100 * float(s[c].mean()), 1)
            r[c + "_vs_all"] = round(100 * (float(s[c].mean()) - base[c]), 1)
            by = s.groupby("year")[c].mean() - t.groupby("year")[c].mean().reindex(s["year"].unique())
            sign = np.sign(r[c + "_vs_all"])
            r[c + "_same_sign_years"] = f"{int((np.sign(by) == sign).sum())}/{int(by.notna().sum())}"
        # does the pattern add anything the model did not already know? its outcome against cases of the same model tenth
        tenth = np.minimum((t.groupby("date")["p"].rank(pct=True) * 10).astype(int), 9)
        exp = t.groupby(tenth)["out_xs"].mean()
        r["out_xs_vs_same_model_tenth"] = round(100 * float((s["out_xs"] - tenth[on].map(exp)).mean()), 1)
        rows[f] = r
    return {"base": {k: round(100 * v, 1) for k, v in base.items()}, "patterns": rows}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("preds")
    ap.add_argument("--out", required=True)
    ap.add_argument("--horizons", default="10,30,126")
    ap.add_argument("--variants", default="B,C")
    a = ap.parse_args(argv)
    from training.run import load_cases
    cases = load_cases(a.cache)
    with open(a.cache, "rb") as fh:
        data = pickle.load(fh)
    nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
    stocks = data["stocks"]
    del data
    pat = pattern_table(stocks, cases, a.out + ".patterns.pkl")
    pcols = pattern_columns()
    base_feats = feature_columns(cases)
    cases = cases.merge(pat, on=["sym_id", "date"], how="left")
    variants = {"B": base_feats + pcols, "C": pcols + [f for f in base_feats if f.startswith("pat_")]}
    results = json.load(open(a.out)) if os.path.exists(a.out) else {}
    ledger = Ledger()
    for hz in [int(h) for h in a.horizons.split(",")]:
        R = results.setdefault(str(hz), {})
        pm = pd.read_pickle(os.path.join(a.preds, f"h{hz}.pkl"))
        if "events" not in R:
            R["events"] = event_study(pm, pat, hz)
            print(hz, "events done", flush=True)
        if "A" not in R:
            R["A"] = judge(pm, hz)
            print(hz, "A", json.dumps(R["A"]), flush=True)
        with open(a.out, "w") as fh:
            json.dump(results, fh, indent=1, default=str)
        added = f"xs{hz}" not in cases
        if added:
            add_horizon(cases, stocks, nifty, hz, copy=False)
        for v in a.variants.split(","):
            if v in R:
                continue
            feats = variants[v]
            saved = a.out + f".{v}.h{hz}.pkl"
            if os.path.exists(saved):
                t = pd.read_pickle(saved)
                R[v] = judge(t, hz)
                print(hz, v, "(saved)", json.dumps(R[v]), flush=True)
                continue
            preds = {}
            for label in ("xs", "beat"):
                trial = ledger.start({"study": "pattern_study", "variant": v, "label": label, "horizon": hz, "features": feats,
                                      "model": "trees", "programme": config.PROGRAMME_VERSION, "test_years": list(config.TEST_YEARS)})
                t = walk_forward(cases, feats, label, hz)
                ledger.result(trial, rank_ic(t, hz))
                preds[label] = t
            t = preds["xs"].merge(preds["beat"][["sym_id", "date", "p"]].rename(columns={"p": "pb"}), on=["sym_id", "date"], how="left")
            t = t.merge(cases[["sym_id", "date", f"exit{hz}"]].rename(columns={f"exit{hz}": "exit"}), on=["sym_id", "date"], how="left")
            t.to_pickle(a.out + f".{v}.h{hz}.pkl")          # saved before judging, so a judging error never wastes the training
            R[v] = judge(t, hz)
            R[v]["beat_model"] = {"ic": rank_ic(preds["beat"], hz)["ic"], "spread": spread(t[t["year"] >= 2016], "pb")}
            print(hz, v, json.dumps(R[v]), flush=True)
            with open(a.out, "w") as fh:
                json.dump(results, fh, indent=1, default=str)
        if added:
            cases.drop(columns=[x for x in cases.columns if x.endswith(str(hz)) and x[:-len(str(hz))] in
                                ("rise", "fall", "beat", "big_rise", "big_fall", "usual", "ret", "raw", "exit", "xs")], inplace=True)
        with open(a.out, "w") as fh:
            json.dump(results, fh, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
