"""Can the technical score be rebuilt so it really separates stocks? (owner 2027-01-02)

Today's technical score (services/scoring.py compute_technical_scores): nine cells (CCI, MACD, RSI on the Daily, Weekly and
Monthly chart). Each cell is +100 on the day its indicator crosses above its signal line (-100 below), losing 10 points per
candle down to +-10; the cells are averaged with fixed chart weights per period. It looks only at WHEN a line last crossed,
never at levels, trend, distance from the high or swings.

Candidates, all plain and explainable (no black box), scored on the same point-in-time cases as the probability models
(features ranked among the day's stocks, every 5 trading days, liquid stocks only), outcome = beat the day's middle stock
over 10 / 30 / 126 trading days:
  now      the stored technical score (stock_historical_scores, Short and Medium only: Long history is not stored)
  levels   the same nine indicators, but their LEVEL (RSI, CCI, MACD gap) instead of crossover age, same chart weights
  trend    a fixed recipe from the models' strongest direction inputs (monthly RSI, 6/12-month relative return, distance
           from the 52-week high, above the 200-day average, weekly DMI), equal weights, signs fixed in advance
  picked   inputs chosen on the development years only (2016-2021): the top inputs by rank IC whose sign held in at
           least 5 of the 6 years, equal weights with that sign; then judged on 2022-2026 once
  model    the live main model's walk-forward score (the ceiling: what a trained model gets on the same cases)

Judged by: mean rank IC per date (and how many years it was above zero), the beat-the-middle rate of the top and bottom
fifth, on 2016-2021 (development) and 2022-2026 (held out).

    python -m training.technical_study <pilot dir> <train cache.pkl> <old_score.pkl> --out technical.json"""
import argparse
import json
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training.cases import add_horizon, feature_columns
from training.run import load_cases

HZ = {10: "short", 30: "medium", 126: "long"}
DEV, HOLD = range(2016, 2022), range(2022, 2027)
CHART_W = {"short": {"d": 1.0, "w": 1.0, "m": 0.25}, "medium": {"d": 1 / 3, "w": 1.0, "m": 1.0},
           "long": {"d": 0.25, "w": 1.0, "m": 1.0}}                       # services/scoring.py TECHNICAL_CHART_DIVISORS
TREND = {"m_rsi": 1, "mom_rel126": 1, "mom_rel252": 1, "hi_gap52w": 1, "gx_above200": 1, "w_dmi": 1}


def ic_by_date(score: pd.Series, ret: pd.Series, date: pd.Series) -> pd.Series:
    d = pd.DataFrame({"s": score, "r": ret, "date": date}).dropna()
    d = d[d.groupby("date")["s"].transform("size") >= 50]
    if d.empty:
        return pd.Series(dtype=float)
    d = d.assign(s=d.groupby("date")["s"].rank(), r=d.groupby("date")["r"].rank())
    out = {k: g["s"].corr(g["r"]) for k, g in d.groupby("date")}
    return pd.Series(out, dtype=float).dropna()


def judge(score: pd.Series, c: pd.DataFrame, hz: int, years) -> dict:
    m = c["year"].isin(years) & score.notna() & c[f"raw{hz}"].notna()
    s, d = score[m], c[m]
    ic = ic_by_date(s, d[f"raw{hz}"], d["date"])
    if ic.empty:
        return {"cases": int(m.sum()), "note": "no data for these years"}
    ic.index = pd.DatetimeIndex(ic.index)
    iy = ic.groupby(ic.index.year).mean()
    q = s.groupby(d["date"]).rank(pct=True)
    top, bot = d.loc[q > 0.8, f"xs{hz}"].mean(), d.loc[q <= 0.2, f"xs{hz}"].mean()
    return {"ic": round(float(ic.mean()), 4), "ic_years_above_0": f"{int((iy > 0).sum())}/{len(iy)}",
            "ic_lowest_year": round(float(iy.min()), 3), "top_fifth_beats_middle": round(100 * float(top), 1),
            "bottom_fifth_beats_middle": round(100 * float(bot), 1), "gap": round(100 * float(top - bot), 1),
            "cases": int(m.sum())}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pilot")
    ap.add_argument("cache")
    ap.add_argument("old_score")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    cases = load_cases(a.cache)
    with open(a.cache, "rb") as fh:
        data = pickle.load(fh)
    nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
    stocks = data["stocks"]
    del data
    feats = feature_columns(cases)
    keep = ["symbol", "sym_id", "date"] + feats
    c = cases[keep + ["turnover"]].copy()
    del cases
    for hz in HZ:
        add_horizon(c, stocks, nifty, hz, copy=False)
    c["year"] = c["date"].dt.year
    with open(a.old_score, "rb") as fh:
        old = pickle.load(fh)["rows"]
    old = pd.DataFrame(old, columns=["symbol", "date", "tech_short", "tech_medium"])
    old["date"] = pd.to_datetime(old["date"])
    c = c.merge(old, on=["symbol", "date"], how="left")
    res = {}
    for hz, period in HZ.items():
        cand = {}
        if f"tech_{period}" in c:
            cand["now"] = c[f"tech_{period}"]
        w = CHART_W[period]
        lv = sum(w[k] * (c[f"{k}_rsi"] + c[f"{k}_cci20"] + c[f"{k}_macd_gap"]) for k in "dwm") / (3 * sum(w.values()))
        cand["levels"] = lv
        cand["trend"] = sum(sgn * c[f] for f, sgn in TREND.items()) / len(TREND)
        # picked on development years only
        dev = c[c["year"].isin(DEV)]
        stats = []
        for f in feats:
            if f.startswith(("mkt_", "sea_")):
                continue                                   # the same for every stock on a day: cannot order stocks
            ic = ic_by_date(dev[f], dev[f"raw{hz}"], dev["date"])
            if ic.empty:
                continue
            ic.index = pd.DatetimeIndex(ic.index)
            iy = ic.groupby(ic.index.year).mean()
            sign = 1 if ic.mean() > 0 else -1
            stats.append((f, float(ic.mean()), int((np.sign(iy) == sign).sum())))
        stable = sorted([s for s in stats if s[2] >= 5], key=lambda s: -abs(s[1]))[:8]
        cand["picked"] = sum(np.sign(icm) * c[f] for f, icm, _ in stable) / len(stable)
        try:
            p = pd.read_pickle(os.path.join(a.pilot, "preds_p3", f"h{hz}.pkl"))[["sym_id", "date", "p"]]
            c2 = c[["sym_id", "date"]].merge(p, on=["sym_id", "date"], how="left")
            cand["model"] = pd.Series(c2["p"].to_numpy(), index=c.index)
        except FileNotFoundError:
            pass
        R = {"period": period, "horizon_days": hz,
             "picked_inputs": [{"input": f, "dev_ic": round(icm, 4), "sign_held_years": n} for f, icm, n in stable],
             "candidates": {}}
        for name, s in cand.items():
            R["candidates"][name] = {"dev_2016_2021": judge(s, c, hz, DEV), "held_out_2022_2026": judge(s, c, hz, HOLD)}
            print(hz, name, json.dumps(R["candidates"][name]), flush=True)
        # per-input IC on the development years, for the write-up (strongest 15 by size)
        R["top_inputs_dev"] = [{"input": f, "dev_ic": round(icm, 4), "sign_held_years": n}
                               for f, icm, n in sorted(stats, key=lambda s: -abs(s[1]))[:15]]
        res[str(hz)] = R
        with open(a.out, "w") as fh:
            json.dump(res, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
