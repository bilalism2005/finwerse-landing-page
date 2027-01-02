"""Home screen top 10, three filters (owner 2027-01-02), tested before building:
  1. highest rise %            (the card's "rose at some point" number)
  2. highest rise came true    (the past accuracy of a rise number of that size, as the card shows it)
  3. highest (rise came true - fall came true)
ties broken by the stock's rank (the main model's score). Plus two references: the top 10 by rank alone, and all stocks.

Input: the walk-forward predictions of 23 Dec (move models and main model, each predicted only from cases finished before
its year; came-true rates built only from earlier years, as training/row_choice_study.load does). Every signal date (every
5 trading days) 2017-2026 gets its own top 10 per filter and period (10 / 30 / 126 trading days); outcomes of those 10:
return close to close (no costs), ended higher, beat the Nifty 50, reached its rise number, reached its fall number.
Nothing is retrained.

    python -m training.top10_study <pilot dir> <train cache.pkl> <raw_all.pkl> --out top10.json"""
import argparse
import json
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training.cases import stock_frame
from training.row_choice_study import load

HORIZONS = {10: "2 weeks", 30: "1.5 months", 126: "6 months"}
TOP = 10


def outcomes(stocks: dict, nifty: pd.Series, d: pd.DataFrame, hz: int) -> pd.DataFrame:
    """Close-to-close return, and the Nifty's, for rows (symbol, date)."""
    ret = np.full(len(d), np.nan)
    nret = np.full(len(d), np.nan)
    nidx = nifty.index
    for sym, g in d.groupby("symbol", sort=False):
        f = stock_frame(*stocks[sym])
        c = f.c.to_numpy()
        idx = f.index.get_indexer(pd.DatetimeIndex(g["date"]))
        ok = (idx >= 0) & (idx + hz < len(f))
        pos = g.index.to_numpy()
        ret[pos[ok]] = c[idx[ok] + hz] / c[idx[ok]] - 1
        ex = f.index[np.clip(idx + hz, 0, len(f) - 1)]
        n0 = nifty.reindex(pd.DatetimeIndex(g["date"]), method="ffill").to_numpy()
        n1 = nifty.reindex(ex, method="ffill").to_numpy()
        nret[pos[ok]] = (n1 / n0 - 1)[ok]
    return pd.DataFrame({"ret": ret, "nret": nret}, index=d.index)


def summarise(x: pd.DataFrame) -> dict:
    per_date = x.groupby("date").agg(ret=("ret", "mean"), up=("up", "mean"), beat=("beat", "mean"),
                                     rise_hit=("up_hit", "mean"), fall_hit=("dn_hit", "mean"), nret=("nret", "first"))
    by_year = per_date.groupby(per_date.index.year)
    yr = by_year["ret"].mean() - by_year["nret"].mean()
    return {"dates": int(len(per_date)), "avg_return_pct": round(100 * float(per_date["ret"].mean()), 2),
            "median_return_pct": round(100 * float(x["ret"].median()), 2),
            "ended_higher": round(100 * float(x["up"].mean()), 1), "beat_nifty": round(100 * float(x["beat"].mean()), 1),
            "reached_rise_number": round(100 * float(x["up_hit"].mean()), 1),
            "reached_fall_number": round(100 * float(x["dn_hit"].mean()), 1),
            "nifty_avg_return_pct": round(100 * float(per_date["nret"].mean()), 2),
            "years_beating_nifty_on_avg_return": f"{int((yr > 0).sum())}/{len(yr)}",
            "worst_year_vs_nifty_pct": round(100 * float(yr.min()), 2), "best_year_vs_nifty_pct": round(100 * float(yr.max()), 2),
            "by_year_return_pct": {int(k): round(100 * float(v), 2) for k, v in by_year["ret"].mean().items()}}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pilot")
    ap.add_argument("cache")
    ap.add_argument("raw_all")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    with open(a.cache, "rb") as fh:
        data = pickle.load(fh)
    nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
    stocks = data["stocks"]
    del data
    syms = sorted(stocks)
    res = {}
    for hz, label in HORIZONS.items():
        d = load(a.pilot, hz).reset_index(drop=True)
        d = d[d["year"] >= 2017].reset_index(drop=True)          # came-true rates need at least one earlier year
        d["symbol"] = [syms[int(i)] for i in d["sym_id"]]
        d["rise_pct"] = 100 * d["x_up"]
        d["gap"] = d["up_chance"] - d["dn_chance"]
        o = outcomes(stocks, nifty, d, hz)
        d = d.join(o).dropna(subset=["ret", "nret"])
        d["up"] = (d["ret"] > 0).astype(float)
        d["beat"] = (d["ret"] > d["nret"]).astype(float)
        R = {"period": label, "all_stocks": summarise(d)}
        sets = {"1_highest_rise_pct": "rise_pct", "2_highest_rise_came_true": "up_chance", "3_highest_came_true_gap": "gap",
                "ref_top10_by_rank": "p"}
        for name, col in sets.items():
            srt = d.sort_values(["date", col, "p"], ascending=[True, False, False])
            top = srt.groupby("date").head(TOP)
            R[name] = summarise(top)
            R[name]["avg_rise_pct_shown"] = round(float(top["rise_pct"].mean()), 1)
            R[name]["avg_rise_came_true_shown"] = round(float(top["up_chance"].mean()), 1)
            R[name]["avg_fall_came_true_shown"] = round(float(top["dn_chance"].mean()), 1)
            R[name]["avg_rank_share_from_top_pct"] = round(float(100 * (1 - top["share"]).mean()), 1)
            R[name]["ties_broken_by_rank_share_of_dates"] = round(100 * float(
                srt.groupby("date").apply(lambda g: g[col].iloc[TOP - 1] == g[col].iloc[TOP] if len(g) > TOP else False).mean()), 1)
        res[str(hz)] = R
        print(hz, json.dumps({k: {kk: v[kk] for kk in ("avg_return_pct", "ended_higher", "beat_nifty", "reached_rise_number",
                                                        "reached_fall_number", "years_beating_nifty_on_avg_return")}
                              for k, v in R.items() if isinstance(v, dict) and "avg_return_pct" in v}), flush=True)
        with open(a.out, "w") as fh:
            json.dump(res, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
