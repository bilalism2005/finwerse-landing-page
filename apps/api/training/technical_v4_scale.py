"""Technical score redo, step 3 (owner 2027-01-02): the ends of the scale must stand out. "60 does not sound nice, 80+ does",
and -80 the same.

Same elements and zone points as training/technical_v3_study.py. Only the last step changes: instead of raw / S, a stock's
raw value is placed on the FIXED distribution of all raw values of 2016-2021 (a lookup table, not a ranking against the
day's stocks):
    score = 200 x (share of 2016-2021 readings at or below this raw value) - 100
so +80 and above = the top 10% of all past chart readings, -80 and below = the bottom 10%, whatever the market does today.
The 0-100 version is the same score as (score + 100) / 2.

Judged on 2022-2026 (and 2016-2021) in the ranges -100..-80, -80..-40, -40..0, 0..40, 40..80, 80..100; and year by year,
the top range against the bottom range.

    python -m training.technical_v4_scale <train cache.pkl> <raw_cases.pkl> <elements.json> --out v4.json"""
import argparse
import json
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training.cases import add_horizon
from training.technical_v3_study import DEV, HOLD, PERIOD, RECIPE, by_range, summary, zone_of

RANGES = [(-100.001, -80), (-80, -40), (-40, 0), (0, 40), (40, 80), (80, 100.001)]


def yearly(score, d, hz, lo_cut, hi_cut):
    out = {}
    for y in sorted(d["year"].unique()):
        if y < 2016:
            continue
        m = (d["year"] == y).to_numpy()
        s, x = score[m], d[m]
        top, bot = x[(s >= hi_cut).to_numpy()], x[(s <= lo_cut).to_numpy()]
        if len(top) < 100 or len(bot) < 100:
            continue
        out[int(y)] = [round(100 * float(top[f"rise{hz}"].mean()), 1), round(100 * float(bot[f"rise{hz}"].mean()), 1),
                       round(100 * float(top["bf"].mean()), 1), round(100 * float(bot["bf"].mean()), 1),
                       round(100 * float(top[f"raw{hz}"].median()), 2), round(100 * float(bot[f"raw{hz}"].median()), 2)]
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("raw")
    ap.add_argument("elements")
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
    res = {}
    for hz, elems in RECIPE.items():
        add_horizon(c, stocks, nifty, hz, copy=False)
        d = c.dropna(subset=[f"raw{hz}", f"mdn{hz}", f"mup{hz}", f"usual{hz}"]).copy()
        d["bf"] = (d[f"mdn{hz}"] <= -d[f"usual{hz}"]).astype(float)
        d["br"] = (d[f"mup{hz}"] >= d[f"usual{hz}"]).astype(float)
        isdev = d["year"].isin(DEV)
        dev = d[isdev]
        eh_all, bf_all = dev[f"rise{hz}"].mean(), dev["bf"].mean()
        raw = pd.Series(0.0, index=d.index)
        have = pd.Series(True, index=d.index)
        for e in elems:
            z = zone_of(d[e], el[str(hz)]["elements"][e]["edges"])
            g = dev.groupby(z[isdev])
            pts = 100 * ((g[f"rise{hz}"].mean() - eh_all) + (bf_all - g["bf"].mean()))
            p = z.map(pts)
            have &= p.notna()
            raw = raw + p.fillna(0)
        raw[~have] = np.nan
        ref = np.sort(raw[isdev].dropna().to_numpy())
        score = pd.Series(np.where(raw.notna(), 200 * np.searchsorted(ref, raw.fillna(0), side="right") / len(ref) - 100, np.nan),
                          index=d.index)
        R = {"period": PERIOD[hz], "elements": elems,
             "raw_at_score": {str(p): round(float(np.quantile(ref, (p + 100) / 200)), 2) for p in (-80, -40, 0, 40, 80)},
             "all_held_out": summary(d[d["year"].isin(HOLD)], hz),
             "dev": by_range(score, d, hz, DEV, RANGES), "held_out": by_range(score, d, hz, HOLD, RANGES),
             "yearly_80_vs_minus80": yearly(score, d, hz, -80, 80),
             "yearly_60_vs_minus60": yearly(score, d, hz, -60, 60)}
        res[str(hz)] = R
        print(hz, json.dumps(R["held_out"]), flush=True)
        with open(a.out, "w") as fh:
            json.dump(res, fh, indent=1)
        c.drop(columns=[x for x in c.columns if x.endswith(str(hz)) and x[:-len(str(hz))] in
                        ("rise", "fall", "beat", "big_rise", "big_fall", "usual", "ret", "raw", "exit", "xs", "tup", "tdn", "mup", "mdn")], inplace=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
