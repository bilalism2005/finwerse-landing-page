"""Combine strategy families three ways (rule 11) and compare with the best single family, the one-line 52-week-high
rule and the old technical score, on the same test cases; then apply the luck bar (rule 15).

    python -m training.combine <cache.pkl> <preds_dir> [--old-score old_score.pkl] [--out combine.json]

No choice looks at the year it is scored on: the "best family" for a date is the one that did best on cases whose
outcome was already known (exit before that date)."""
import argparse
import glob
import json
import os
import pickle
import sys
from datetime import timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training import config
from training.evaluate import measure

FAMILIES = ("crossover", "trend", "momentum", "high52w", "volatility", "breakout", "candles", "bounce",
            "golden", "bollinger", "donchian", "season", "pattern", "market")


def load_preds(folder, label, hz):
    out = {}
    for fam in FAMILIES:
        f = os.path.join(folder, f"{fam}__{label}{hz}__trees__mixed.pkl")
        if os.path.exists(f):
            t = pd.read_pickle(f)
            t["r"] = t.groupby("date")["p"].rank(pct=True)
            out[fam] = t.set_index(["sym_id", "date"])
    return out


def daily_skill(t: pd.DataFrame) -> pd.Series:
    """Per date: how much more often the top fifth did what the label says than all stocks that day."""
    t = t.reset_index()
    top = t["r"] > 0.8
    return (t[top].groupby("date")["y"].mean() - t.groupby("date")["y"].mean()).dropna()


def trailing_best(skill: dict, dates, hz, window_days=365, by=None):
    """For each date, the family with the best average skill over matured signal dates in the trailing window."""
    lag = timedelta(days=int(hz * 1.6) + 5)          # a signal date's outcome is known about h trading days later
    choice = {}
    frame = pd.DataFrame(skill)
    for d in dates:
        past = frame[(frame.index <= d - lag) & (frame.index > d - lag - timedelta(days=window_days))]
        choice[d] = past.mean().idxmax() if len(past) >= 4 else None
    return choice


def combined(preds: dict, how: str, hz: int, cond: pd.Series = None):
    fams = list(preds)
    base = preds[fams[0]][["y", "ret", "base_rate", "year"]].copy()
    R = pd.DataFrame({f: preds[f]["r"] for f in fams}).reindex(base.index)
    if how == "fixed blend":
        base["p"] = R.mean(axis=1)
        return base.reset_index()
    skill = {f: daily_skill(preds[f]) for f in fams}
    dates = sorted(base.index.get_level_values("date").unique())
    if how == "recent winner":
        ch = trailing_best(skill, dates, hz)
        pick = pd.Series([ch.get(d) for d in base.index.get_level_values("date")], index=base.index)
    else:                                               # by condition: the best family within each stock condition
        c = cond.reindex(base.index)
        per = {}
        for value in c.dropna().unique():
            sub = {}
            for f in fams:
                t = preds[f].reset_index()
                t = t[c.reindex(pd.MultiIndex.from_frame(t[["sym_id", "date"]])).to_numpy() == value]
                t = t.set_index(["sym_id", "date"])
                sub[f] = daily_skill(t)
            per[value] = trailing_best(sub, dates, hz)
        pick = pd.Series([per.get(cv, {}).get(d) for cv, d in zip(c.to_numpy(), base.index.get_level_values("date"))], index=base.index)
    blend = R.mean(axis=1)
    vals = np.array([R.at[i, f] if isinstance(f, str) else blend.at[i] for i, f in zip(base.index, pick.to_numpy())])
    base["p"] = vals
    return base.reset_index()


def rule_frame(ref: pd.DataFrame, cases: pd.DataFrame, col: str, sign: float):
    m = ref.merge(cases[["sym_id", "date", col]], on=["sym_id", "date"], how="left")
    m["p"] = sign * m[col]
    m = m[m["p"].notna()]
    m["p"] = m.groupby("date")["p"].rank(pct=True) * 0.2 + 0.4
    return m


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("preds")
    ap.add_argument("--old-score", default=None)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    cases = pd.read_pickle(a.cache + ".cases.pkl")
    old = None
    if a.old_score:
        with open(a.old_score, "rb") as fh:
            rows = pickle.load(fh)["rows"]
        old = pd.DataFrame(rows, columns=["symbol", "d", "old_short", "old_medium"])
        old["date"] = pd.to_datetime(old["d"])
        cases = cases.merge(old[["symbol", "date", "old_short", "old_medium"]], on=["symbol", "date"], how="left")
    results = []
    for hz in config.HORIZONS:
        cond = cases.set_index(["sym_id", "date"])[f"cond{hz}"]
        for label in ("rise", "fall", "beat"):
            preds = load_preds(a.preds, label, hz)
            if len(preds) < 2:
                continue
            fall = label == "fall"
            ref = next(iter(preds.values()))[["y", "ret", "base_rate", "year"]].reset_index()
            rows = {f"single: {f}": measure(t.reset_index()) for f, t in preds.items()}
            for how in ("fixed blend", "recent winner", "by condition"):
                rows[f"combined: {how}"] = measure(combined(preds, how, hz, cond))
            rows["one-line rule: 52-week high"] = measure(rule_frame(ref, cases, "hi_gap52w", 1.0 if fall else -1.0))
            if old is not None:
                col = "old_short" if hz == 15 else "old_medium"
                rows["old technical score"] = measure(rule_frame(ref, cases, col, -1.0 if fall else 1.0))
            allf = os.path.join(a.preds, f"all__{label}{hz}__trees__mixed.pkl")
            if os.path.exists(allf):
                rows["all families in one model"] = measure(pd.read_pickle(allf))
            nulls = [measure(pd.read_pickle(f))["same_day_pts"] for f in glob.glob(os.path.join(a.preds, f"*__{label}{hz}__trees__mixed__scrambled.pkl"))]
            luck_bar = max(nulls) if nulls else None
            for name, r in rows.items():
                results.append({"horizon": hz, "label": label, "method": name, "luck_bar": luck_bar,
                                "beats_luck": luck_bar is not None and r.get("same_day_pts") is not None and r["same_day_pts"] > luck_bar,
                                **{k: r.get(k) for k in ("same_day_pts", "same_day_ci", "extra_return_pct", "by_year_pts", "cases")}})
                print(json.dumps(results[-1]), flush=True)
    if a.out:
        with open(a.out, "w") as fh:
            json.dump(results, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
