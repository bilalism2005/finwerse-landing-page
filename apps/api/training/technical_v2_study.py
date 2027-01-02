"""The final technical score v2 recipe (owner 2027-01-02: "keep -100 to +100, just make it reliable").

Per period, about six ingredients from research/technical-score-redesign.md ("picked"), one of each near-duplicate pair
kept (the one with the larger development-years IC). Each ingredient is ranked among the day's stocks (0 = lowest,
1 = highest); ingredients where lower is better use 1 - rank. The recipe value is the plain average. The score is the
stock's place among the day's stocks by that value, put on -100 (the lowest) to +100 (the highest):
    score = 200 * rank_pct - 100
So +60 means "ranked above 80% of stocks today on these ingredients". Bands stay as platform rule 2 (Red < 40,
Amber 40-65, Green > 65), which on this scale are the bottom 70%, the next 12.5% and the top 17.5%.

Judged on the held-out years 2022-2026 (development years in the output too): band by band, how often the stock beat the
day's middle stock and how often it ended higher; years where Green beat Red; rank IC; and how closely v2 follows the
probability scores' main model (rank correlation per day).

    python -m training.technical_v2_study <pilot dir> <train cache.pkl> --out technical_v2.json"""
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
from training.technical_study import DEV, HOLD, ic_by_date

RECIPE = {
    10: {"vol_21": -1, "hi_fall_1y": -1, "hi_gap52w": -1, "bnc_dist20": -1, "bnc_drop5": -1, "m_rsi": 1},
    30: {"hi_gap52w": -1, "vol_63": -1, "mom_rel252": 1, "m_rsi": 1, "gx_gap": 1},
    126: {"hi_gap52w": -1, "gx_gap": 1, "mom_rel126": 1, "w_rsi": 1, "m_macd_gap": 1, "mom_rel252": 1},
}
PERIOD = {10: "short", 30: "medium", 126: "long"}


def v2_score(c: pd.DataFrame, recipe: dict) -> pd.Series:
    parts = [(c[f] if s > 0 else 1 - c[f]) for f, s in recipe.items()]
    raw = pd.concat(parts, axis=1).mean(axis=1, skipna=False)
    return 200 * raw.groupby(c["date"]).rank(pct=True) - 100


def bands(score: pd.Series, c: pd.DataFrame, hz: int, years) -> dict:
    m = c["year"].isin(years) & score.notna() & c[f"raw{hz}"].notna()
    s, d = score[m], c[m]
    b = np.where(s < 40, "red", np.where(s <= 65, "amber", "green"))
    out = {}
    for name in ("red", "amber", "green"):
        k = b == name
        out[name] = {"share_pct": round(100 * float(k.mean()), 1),
                     "beats_middle": round(100 * float(d.loc[k, f"xs{hz}"].mean()), 1),
                     "ended_higher": round(100 * float(d.loc[k, f"rise{hz}"].mean()), 1)}
    out["all"] = {"beats_middle": round(100 * float(d[f"xs{hz}"].mean()), 1),
                  "ended_higher": round(100 * float(d[f"rise{hz}"].mean()), 1)}
    g = pd.DataFrame({"y": d["year"].to_numpy(), "b": b, "x": d[f"xs{hz}"].to_numpy()})
    per = g.groupby(["y", "b"])["x"].mean().unstack()
    out["years_green_beats_red"] = f"{int((per['green'] > per['red']).sum())}/{len(per)}"
    out["years_green_gt_amber_gt_red"] = f"{int(((per['green'] > per['amber']) & (per['amber'] > per['red'])).sum())}/{len(per)}"
    ic = ic_by_date(s, d[f"raw{hz}"], d["date"])
    out["rank_ic"] = round(float(ic.mean()), 4)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pilot")
    ap.add_argument("cache")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    cases = load_cases(a.cache)
    with open(a.cache, "rb") as fh:
        data = pickle.load(fh)
    nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
    stocks = data["stocks"]
    del data
    feats = feature_columns(cases)
    c = cases[["symbol", "sym_id", "date", "turnover"] + feats].copy()
    del cases
    for hz in RECIPE:
        add_horizon(c, stocks, nifty, hz, copy=False)
    c["year"] = c["date"].dt.year
    res = {}
    for hz, recipe in RECIPE.items():
        s = v2_score(c, recipe)
        r = {"period": PERIOD[hz], "horizon_days": hz, "recipe": recipe,
             "dev_2016_2021": bands(s, c, hz, DEV), "held_out_2022_2026": bands(s, c, hz, HOLD)}
        p = pd.read_pickle(os.path.join(a.pilot, "preds_p3", f"h{hz}.pkl"))[["sym_id", "date", "p"]]
        m = c[["sym_id", "date"]].assign(v2=s).merge(p, on=["sym_id", "date"], how="inner").dropna()
        m = m[m["date"].dt.year >= 2016]
        rho = [g["v2"].corr(g["p"], method="spearman") for _, g in m.groupby("date") if len(g) >= 50]
        r["rank_corr_with_model"] = round(float(np.nanmean(rho)), 3)
        res[str(hz)] = r
        print(hz, json.dumps(r), flush=True)
        with open(a.out, "w") as fh:
            json.dump(res, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
