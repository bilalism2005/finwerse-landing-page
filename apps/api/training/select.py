"""Owner's selection method (2026-12-22): every family model is trained on all market conditions together; each is then
judged separately on bullish, bearish and sideways cases; for each timeframe and condition (and, in the stock variant,
for each stock and condition) the best-judged model is used. The choice is made on earlier test years only and scored
on a later one (choose on 2019 -> score 2020; choose on 2019-2020 -> score 2021), never on the year it is scored on.

    python -m training.select <cache.pkl> <preds_dir> [--out select.json]"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training import config
from training.combine import FAMILIES
from training.evaluate import measure

MIN_STOCK_CASES = 30        # fewer cases in a stock-and-condition cell: use the condition-level choice


def skill_table(t: pd.DataFrame, by):
    """Points by group: how much more often the family's top fifth (ranked within each day) did what the label says."""
    top = t["r"] > 0.8
    day_mean = t.groupby("date")["y"].transform("mean")
    d = t.assign(gain=(t["y"] - day_mean).where(top))
    return d.groupby(by)["gain"].mean()


def stock_skill(t: pd.DataFrame):
    """Within one stock and condition: how much more often the label came true when the family ranked the stock in the
    top half of that day than when it did not (enough cases per cell; the day's market move removed)."""
    day_mean = t.groupby("date")["y"].transform("mean")
    d = t.assign(x=t["y"] - day_mean, hi=t["r"] > 0.5)
    g = d.groupby(["sym_id", "cond", "hi"])["x"].agg(["mean", "count"]).unstack("hi")
    ok = (g["count"][True] >= MIN_STOCK_CASES / 2) & (g["count"][False] >= MIN_STOCK_CASES / 2)
    return (g["mean"][True] - g["mean"][False]).where(ok)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("preds")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    cases = pd.read_pickle(a.cache + ".cases.pkl")
    results = []
    for hz in config.HORIZONS:
        cond = cases.set_index(["sym_id", "date"])[f"cond{hz}"]
        for label in ("rise", "fall", "beat"):
            preds = {}
            for fam in FAMILIES + ("all",):
                f = os.path.join(a.preds, f"{fam}__{label}{hz}__trees__mixed.pkl")
                if os.path.exists(f):
                    t = pd.read_pickle(f)
                    t["r"] = t.groupby("date")["p"].rank(pct=True)
                    t["cond"] = cond.reindex(pd.MultiIndex.from_frame(t[["sym_id", "date"]])).to_numpy()
                    preds[fam] = t
            fams = list(preds)
            out = {"blend": [], "condition": [], "stock+condition": [], "best overall": []}
            picks = {}
            for year in config.TEST_YEARS[1:]:
                past = {f: t[t["year"] < year] for f, t in preds.items()}
                now = {f: t[t["year"] == year].set_index(["sym_id", "date"]) for f, t in preds.items()}
                base = now[fams[0]][["y", "ret", "base_rate", "year", "cond"]].copy()
                R = pd.DataFrame({f: now[f]["p"] for f in fams}).reindex(base.index)      # each model's own number
                # equal blend of the families' numbers (not of "all")
                b = base.copy(); b["p"] = R[[f for f in fams if f != "all"]].mean(axis=1); out["blend"].append(b.reset_index())
                overall = {f: skill_table(past[f], "year").mean() for f in fams}
                best_all = max(overall, key=overall.get)
                o = base.copy(); o["p"] = R[best_all]; out["best overall"].append(o.reset_index())
                by_cond = pd.DataFrame({f: skill_table(past[f], "cond") for f in fams})
                choice = by_cond.idxmax(axis=1).to_dict()
                picks[year] = {"condition": choice, "best overall": best_all}
                c = base.copy()
                c["p"] = [R.at[i, choice.get(cv, best_all)] for i, cv in zip(c.index, c["cond"])]
                out["condition"].append(c.reset_index())
                st = pd.DataFrame({f: stock_skill(past[f]) for f in fams})
                stock_choice = st.dropna(how="all").idxmax(axis=1).to_dict()
                picks[year]["stock cells chosen"] = len(stock_choice)
                s = base.copy()
                s["p"] = [R.at[i, stock_choice.get((i[0], cv), choice.get(cv, best_all))] for i, cv in zip(s.index, s["cond"])]
                out["stock+condition"].append(s.reset_index())
            for name, parts in out.items():
                r = measure(pd.concat(parts))
                row = {"horizon": hz, "label": label, "method": name, "picks": picks if name != "blend" else None,
                       **{k: r.get(k) for k in ("same_day_pts", "same_day_ci", "by_year_pts", "accuracy_pct")}}
                results.append(row)
                print(json.dumps({k: v for k, v in row.items() if k != "picks"}), flush=True)
            print(json.dumps({"horizon": hz, "label": label, "picks": picks}), flush=True)
    if a.out:
        with open(a.out, "w") as fh:
            json.dump(results, fh, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
