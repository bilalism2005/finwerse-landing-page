"""Technical score redo, step 2 (owner 2027-01-02): a TECHNICAL chart score of the stock itself, -100 to +100, where high
positive means rises have usually followed and high negative means big falls have usually followed.

Elements: one of each near-duplicate group (research/technical-score-redesign.md, elements study), chosen because their
zones pointed the same way on 2016-2021 and 2022-2026. Each element's value is cut into its ten zones (edges fixed on
2016-2021 by training/technical_elements_study.py). Each zone gets points from 2016-2021 only:
    points = (zone ended-higher share - all cases' share) + (all cases' big-fall share - zone big-fall share)
so a zone after which stocks rose more often AND fell hard less often scores plus, the reverse scores minus. A stock's raw
value is the sum of its elements' points; the score is raw / S x 100, capped at +-100, where S is the 99th percentile of
|raw| on 2016-2021. Nothing is ranked against other stocks: a stock's score depends on its own chart only.

Judged on 2022-2026 (and 2016-2021) by score range: ended higher, mean and median return, big fall and big rise at some
point; the old stored score (2016-2021 only) is shown in the same ranges for comparison.

    python -m training.technical_v3_study <train cache.pkl> <raw_cases.pkl> <elements.json> <old_score.pkl> --out v3.json"""
import argparse
import json
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training.cases import add_horizon

DEV, HOLD = range(2016, 2022), range(2022, 2027)
PERIOD = {10: "short", 30: "medium", 126: "long"}
RECIPE = {
    10: ["bnc_dist20", "bnc_drop5", "w_cci60", "m_cci20", "w_adx", "mom_ret63"],
    30: ["w_cci20_since", "w_cci60", "mom_ret252", "w_adx", "d_dmi", "bnc_dist50"],
    126: ["gx_gap", "w_rsi", "m_macd_gap", "m_cci20_since", "brk_volratio", "hi_fall_1y"],
}
RANGES = [(-101, -60), (-60, -20), (-20, 20), (20, 60), (60, 101)]
APP_BANDS = [("red", -101, 40), ("amber", 40, 65.0001), ("green", 65.0001, 101)]


def zone_of(x: pd.Series, edges: list) -> pd.Series:
    e = [-np.inf if v is None else v for v in edges]
    e[-1] = np.inf
    return pd.cut(x, e, labels=False, include_lowest=True)


def summary(d: pd.DataFrame, hz: int) -> dict:
    return {"share_pct": None, "n": int(len(d)), "ended_higher": round(100 * float(d[f"rise{hz}"].mean()), 1),
            "mean_ret": round(100 * float(d[f"raw{hz}"].mean()), 2), "median_ret": round(100 * float(d[f"raw{hz}"].median()), 2),
            "big_fall": round(100 * float(d["bf"].mean()), 1), "big_rise": round(100 * float(d["br"].mean()), 1)}


def by_range(score: pd.Series, d: pd.DataFrame, hz: int, years, ranges) -> dict:
    m = d["year"].isin(years) & score.notna()
    s, x = score[m], d[m]
    out = {}
    for item in ranges:
        name, lo, hi = item if len(item) == 3 else (f"{item[0]}..{item[1]}", item[0], item[1])
        k = ((s >= lo) & (s < hi)).to_numpy()
        if k.sum() < 200:
            continue
        r = summary(x[k], hz)
        r["share_pct"] = round(100 * float(k.mean()), 1)
        out[name] = r
    return out


def yearly_order(score: pd.Series, d: pd.DataFrame, hz: int) -> dict:
    """Per year: did the top range (>= 60... falls back to >= 20) end higher more often and fall hard less often than the
    bottom range (<= -20)?"""
    res = {}
    for y in sorted(d["year"].unique()):
        m = (d["year"] == y).to_numpy() & score.notna().to_numpy()
        s, x = score[m], d[m]
        top, bot = x[(s >= 20).to_numpy()], x[(s < -20).to_numpy()]
        if len(top) < 100 or len(bot) < 100:
            continue
        res[int(y)] = {"top_ended_higher": round(100 * float(top[f"rise{hz}"].mean()), 1),
                       "bottom_ended_higher": round(100 * float(bot[f"rise{hz}"].mean()), 1),
                       "top_big_fall": round(100 * float(top["bf"].mean()), 1),
                       "bottom_big_fall": round(100 * float(bot["bf"].mean()), 1)}
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("raw")
    ap.add_argument("elements")
    ap.add_argument("old_score")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    with open(a.cache, "rb") as fh:
        data = pickle.load(fh)
    nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
    stocks = data["stocks"]
    del data
    el = json.load(open(a.elements))
    c = pd.read_pickle(a.raw)
    c["year"] = c["date"].dt.year
    with open(a.old_score, "rb") as fh:
        old = pd.DataFrame(pickle.load(fh)["rows"], columns=["symbol", "date", "tech_short", "tech_medium"])
    old["date"] = pd.to_datetime(old["date"])
    c = c.merge(old, on=["symbol", "date"], how="left")
    res = {}
    for hz, elems in RECIPE.items():
        add_horizon(c, stocks, nifty, hz, copy=False)
        d = c.dropna(subset=[f"raw{hz}", f"mdn{hz}", f"mup{hz}", f"usual{hz}"]).copy()
        d["bf"] = (d[f"mdn{hz}"] <= -d[f"usual{hz}"]).astype(float)
        d["br"] = (d[f"mup{hz}"] >= d[f"usual{hz}"]).astype(float)
        dev = d[d["year"].isin(DEV)]
        eh_all, bf_all = dev[f"rise{hz}"].mean(), dev["bf"].mean()
        raw = pd.Series(0.0, index=d.index)
        have = pd.Series(True, index=d.index)
        tables = {}
        for e in elems:
            edges = el[str(hz)]["elements"][e]["edges"]
            z = zone_of(d[e], edges)
            zd = z[d["year"].isin(DEV)]
            g = dev.groupby(zd)
            pts = 100 * ((g[f"rise{hz}"].mean() - eh_all) + (bf_all - g["bf"].mean()))
            tables[e] = {"edges": edges, "points": {int(k): round(float(v), 2) for k, v in pts.items()}}
            p = z.map(pts)
            have &= p.notna()
            raw = raw + p.fillna(0)
        raw[~have] = np.nan
        S = float(np.nanquantile(np.abs(raw[d["year"].isin(DEV)]), 0.99))
        score = (100 * raw / S).clip(-100, 100)
        R = {"period": PERIOD[hz], "elements": elems, "scale_S": round(S, 3), "zone_points": tables,
             "all_dev": summary(dev, hz), "all_held_out": summary(d[d["year"].isin(HOLD)], hz),
             "v3_dev": by_range(score, d, hz, DEV, RANGES), "v3_held_out": by_range(score, d, hz, HOLD, RANGES),
             "v3_app_bands_held_out": by_range(score, d, hz, HOLD, APP_BANDS),
             "v3_yearly_top_vs_bottom": yearly_order(score, d, hz)}
        oc = f"tech_{PERIOD[hz]}"
        if oc in d:
            R["old_dev"] = by_range(d[oc], d, hz, DEV, RANGES)
            R["old_app_bands_dev"] = by_range(d[oc], d, hz, DEV, APP_BANDS)
        res[str(hz)] = R
        print(hz, json.dumps({k: R[k] for k in ("v3_held_out", "v3_app_bands_held_out")}), flush=True)
        with open(a.out, "w") as fh:
            json.dump(res, fh, indent=1)
        c.drop(columns=[x for x in c.columns if x.endswith(str(hz)) and x[:-len(str(hz))] in
                        ("rise", "fall", "beat", "big_rise", "big_fall", "usual", "ret", "raw", "exit", "xs", "tup", "tdn", "mup", "mdn")], inplace=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
