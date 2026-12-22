"""Went-up study (owner 2026-12-22): make "in similar past situations it went up N in 100 times" the primary number, and
find the way of recognising the situation that makes N come true most closely while spreading as far as is real.

Judged by the Brier score (mean squared gap between the N said and what happened, 0/1), which is exactly the owner's
two criteria together: reliability (when we say 60, about 60 in 100 go up = accuracy) and resolution (how far the said
numbers move away from the plain average, correctly = spread). Lower Brier is better; "skill" is the improvement over
saying the plain past share of rises for everyone (the climatology).

Every N for a test year is built only from cases whose outcome was known before that year began (walk-forward
2015-2026, judged on 2016-2026):
  A  today's card: the past went-up share of the stock's group (13 rank groups of the beats-most model)
  B  a direct went-up model (today's inputs), its raw output
  C  B corrected by its own record in earlier years (isotonic: said vs happened)
  D  like C with the strategy inputs added (training/strategy_features.py)
  F  like D with the tree settings tuned on an inner validation year

    python -m training.rise_study <cache.pkl> <preds_p3_dir> --out rise.json [--horizons 10,30,126] [--methods B,C,D,F]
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
from sklearn.isotonic import IsotonicRegression

from training import config
from training.cases import add_horizon, feature_columns, stock_frame
from training.evaluate import walk_forward
from training.ledger import Ledger
from training.strategy_features import STRATEGY_COLUMNS, strategy_frame

EDGES13 = [0, 1, 2, 5, 10, 20, 40, 60, 80, 90, 95, 98, 99, 100]


def group_of(pct, edges):
    return np.clip(np.searchsorted(np.array(edges[1:-1]) / 100.0, pct, side="left"), 0, len(edges) - 2)


def strategy_table(stocks, cases, nifty, path):
    if os.path.exists(path):
        return pd.read_pickle(path)
    ids = cases.drop_duplicates("symbol").set_index("symbol")["sym_id"]
    want = cases.groupby("symbol")["date"].apply(lambda s: pd.DatetimeIndex(s.unique()))
    parts, t0 = [], time.time()
    for i, (sym, dates) in enumerate(want.items()):
        df = stock_frame(*stocks[sym])
        f = strategy_frame(df, nifty).reindex(dates).astype("float32")
        f["sym_id"] = ids[sym]
        f["date"] = dates
        parts.append(f.reset_index(drop=True))
        if i % 300 == 0:
            print(f"strategies {i}/{len(want)} {time.time() - t0:.0f}s", flush=True)
    out = pd.concat(parts, ignore_index=True)
    out.to_pickle(path)
    return out


def from_past(t, said_col, how, hz):
    """For each test year, N built only from cases finished before the year: 'group' = past share of rises of the same
    group; 'iso' = isotonic map from the raw score to the past share; 'clim' = the plain past share of rises."""
    lag = pd.Timedelta(days=int(hz * 1.6) + 5)
    out = pd.Series(np.nan, index=t.index)
    for year in sorted(t["year"].unique()):
        start = pd.Timestamp(int(year), 1, 1)
        past = t[(t["date"] < start - lag) & (t["exit"] < start) & t["out_rise"].notna()]
        now = t["year"] == year
        if len(past) < 5000:
            continue
        if how == "clim":
            out[now] = past["out_rise"].mean()
        elif how == "group":
            out[now] = t.loc[now, said_col].map(past.groupby(said_col)["out_rise"].mean()).to_numpy()
        elif how == "iso":
            iso = IsotonicRegression(out_of_bounds="clip", y_min=0.0, y_max=1.0).fit(past[said_col], past["out_rise"])
            out[now] = iso.predict(t.loc[now, said_col])
    return out


def score(p, y, years):
    ok = ~np.isnan(p) & ~np.isnan(y)
    p, y, years = p[ok], y[ok], years[ok]
    brier = float(((p - y) ** 2).mean())
    bins = np.clip((p * 50).astype(int), 0, 49)                    # 2-point bins
    df = pd.DataFrame({"p": p, "y": y, "b": bins, "yr": years})
    g = df.groupby("b").agg(n=("y", "size"), p=("p", "mean"), y=("y", "mean"))
    ybar = y.mean()
    rel = float((g.n * (g.p - g.y) ** 2).sum() / len(y))
    res = float((g.n * (g.y - ybar) ** 2).sum() / len(y))
    gap = float((g.n * (g.p - g.y).abs()).sum() / len(y))
    yg = df.groupby(["yr", "b"]).agg(n=("y", "size"), p=("p", "mean"), y=("y", "mean")).reset_index()
    year_gap = float((yg.n * (yg.p - yg.y).abs()).sum() / len(y))
    q = np.percentile(p, [1, 10, 50, 90, 99])
    tails = {}
    for lo, hi, name in ((0.60, 1.01, "said_60_plus"), (0.0, 0.40, "said_40_or_less"), (0.65, 1.01, "said_65_plus"), (0.0, 0.35, "said_35_or_less")):
        m = (p >= lo) & (p < hi)
        tails[name] = {"share_pct": round(100 * float(m.mean()), 2), "said": round(100 * float(p[m].mean()), 1) if m.any() else None,
                       "happened": round(100 * float(y[m].mean()), 1) if m.any() else None}
    return {"cases": int(len(y)), "brier": round(brier, 5), "reliability": round(rel, 5), "resolution": round(res, 5),
            "off_by_pts": round(100 * gap, 2), "off_by_within_year_pts": round(100 * year_gap, 2),
            "said_percentiles_1_10_50_90_99": [round(100 * float(x), 1) for x in q], "tails": tails}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("preds")
    ap.add_argument("--out", required=True)
    ap.add_argument("--horizons", default="10,30,126")
    ap.add_argument("--methods", default="B,C,D,F")
    a = ap.parse_args(argv)
    from training.run import load_cases
    cases = load_cases(a.cache)
    with open(a.cache, "rb") as fh:
        data = pickle.load(fh)
    nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
    stocks = data["stocks"]
    del data
    st = strategy_table(stocks, cases, nifty, a.out + ".strategies.pkl")
    base = feature_columns(cases)
    cases = cases.merge(st, on=["sym_id", "date"], how="left")
    results = json.load(open(a.out)) if os.path.exists(a.out) else {}
    ledger = Ledger()
    methods = a.methods.split(",")
    for hz in [int(x) for x in a.horizons.split(",")]:
        R = results.setdefault(str(hz), {})
        added = f"rise{hz}" not in cases
        if added:
            add_horizon(cases, stocks, nifty, hz, copy=False)
        ex = cases[["sym_id", "date", f"exit{hz}"]].rename(columns={f"exit{hz}": "exit"})
        # A: today's card
        pm = pd.read_pickle(os.path.join(a.preds, f"h{hz}.pkl"))
        if "exit" not in pm:
            pm = pm.merge(ex, on=["sym_id", "date"], how="left")
        pm["g13"] = group_of(pm.groupby("date")["p"].rank(pct=True).to_numpy(), EDGES13)
        pm["nA"] = from_past(pm, "g13", "group", hz)
        pm["nclim"] = from_past(pm, "p", "clim", hz)
        j = pm[pm["year"] >= 2016]
        R["climatology"] = score(j["nclim"].to_numpy(float), j["out_rise"].to_numpy(float), j["year"].to_numpy())
        R["A"] = score(j["nA"].to_numpy(float), j["out_rise"].to_numpy(float), j["year"].to_numpy())
        print(hz, "clim", json.dumps(R["climatology"]), "\n", hz, "A", json.dumps(R["A"]), flush=True)
        runs = {"B": (base, False), "D": (base + STRATEGY_COLUMNS, False), "F": (base + STRATEGY_COLUMNS, True)}
        for m in methods:
            if m in R:
                continue
            key = "B" if m == "C" else m
            saved = a.out + f".{key}.h{hz}.pkl"
            if os.path.exists(saved):
                t = pd.read_pickle(saved)
            else:
                feats, tune = runs[key]
                trial = ledger.start({"study": "rise_study", "method": key, "label": "rise", "horizon": hz, "features": feats, "tune": tune,
                                      "model": "trees", "programme": config.PROGRAMME_VERSION, "test_years": list(config.TEST_YEARS)})
                t = walk_forward(cases, feats, "rise", hz, tune=tune)
                t = t.merge(ex, on=["sym_id", "date"], how="left")
                t.to_pickle(saved)
                ledger.result(trial, {"rows": int(len(t))})
            if m == "B":
                said = t["p"]
            else:
                said = from_past(t, "p", "iso", hz)
            jj = t["year"] >= 2016
            R[m] = score(said[jj].to_numpy(float), t.loc[jj, "out_rise"].to_numpy(float), t.loc[jj, "year"].to_numpy())
            print(hz, m, json.dumps(R[m]), flush=True)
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
