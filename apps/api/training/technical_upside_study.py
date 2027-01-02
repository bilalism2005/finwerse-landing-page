"""Technical score redo, step 4 (owner 2027-01-02, "do 1"): make +80 stand out the way -80 does. The step-3 score warns of
trouble well but barely separates the top. Here classic UPSIDE chart setups are tested, each a yes/no reading of the
stock's own chart:

  breakout_volume   a new 55-day high on at least 1.5x its 63-day average volume
  near_high_tight   within 5% of the 52-week high after a 60-day range of at most 20%
  golden_cross_new  the 50-day average crossed above the 200-day in the last 20 sessions, price above the 200-day
  squeeze_break     a Bollinger squeeze (width in its lowest fifth) broken upward in the last 5 sessions
  trend_aligned     price above its 9-bar average on the daily, weekly and monthly chart, weekly ADX 25+ with DMI up
  dip_in_uptrend    50-day above 200-day and price above the 200-day, daily RSI below 40
  monthly_macd_new  the monthly MACD crossed above its signal line in the last 2 monthly bars
  weekly_rsi_zone   weekly RSI between 55 and 70 and rising
  flag_up           the existing bull-flag pattern flag
  cup               the existing cup pattern flag

For each setup, on 2016-2021 (chosen there) and 2022-2026 (checked): share of cases, ended higher, median return, big rise
and big fall at some point, against all cases. Setups whose 2016-2021 ended-higher AND big-rise are both at least 2 points
above all cases get points (same formula as the zones: ended-higher lift + big-fall reduction, 2016-2021 only) added to
the step-3 raw value; the score is then put on the same fixed 2016-2021 scale (+-80 = top / bottom 10% of past readings)
and judged as in step 3.

    python -m training.technical_upside_study <train cache.pkl> <raw_all.pkl> <elements.json> --out upside.json"""
import argparse
import json
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training.cases import add_horizon, build_cases, feature_columns, signal_calendar
from training.technical_v3_study import DEV, HOLD, PERIOD, RECIPE, by_range, summary, zone_of
from training.technical_v4_scale import RANGES, yearly

LIFT_MIN = 2.0


def setups(c: pd.DataFrame) -> pd.DataFrame:
    s = pd.DataFrame(index=c.index)
    s["breakout_volume"] = (c["dc_new_high55"] > 0) & (c["brk_volshock"] >= 1.5)
    s["near_high_tight"] = (c["hi_gap52w"] <= 0.05) & (c["brk_base60"] <= 0.20)
    s["golden_cross_new"] = (c["gx_since"] <= 20) & (c["gx_above200"] > 0)
    s["squeeze_break"] = c["bb_squeeze_break"] > 0
    s["trend_aligned"] = (c["d_above_ema9"] > 0) & (c["w_above_ema9"] > 0) & (c["m_above_ema9"] > 0) & (c["w_adx"] >= 25) & (c["w_dmi"] > 0)
    s["dip_in_uptrend"] = (c["gx_gap"] > 0) & (c["gx_above200"] > 0) & (c["d_rsi"] < 40)
    s["monthly_macd_new"] = c["m_macd_since"] <= 2
    s["weekly_rsi_zone"] = c["w_rsi"].between(55, 70) & (c["w_rsi_slope"] > 0)
    s["flag_up"] = c["pat_flag_up"] > 0
    s["cup"] = c["pat_cup"] > 0
    return s.astype(float)


def stats(d: pd.DataFrame, m: np.ndarray, hz: int) -> dict:
    x = d[m]
    return {"share_pct": round(100 * float(m.mean()), 2), "n": int(m.sum()),
            "ended_higher": round(100 * float(x[f"rise{hz}"].mean()), 1), "median_ret": round(100 * float(x[f"raw{hz}"].median()), 2),
            "big_rise": round(100 * float(x["br"].mean()), 1), "big_fall": round(100 * float(x["bf"].mean()), 1)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("raw_all")
    ap.add_argument("elements")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    with open(a.cache, "rb") as fh:
        data = pickle.load(fh)
    nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
    stocks = data["stocks"]
    del data
    if os.path.exists(a.raw_all):
        c = pd.read_pickle(a.raw_all)
    else:
        c = build_cases(stocks, nifty, signal_calendar(nifty))
        c = c[["symbol", "sym_id", "date", "turnover"] + feature_columns(c)]        # features only, NOT ranked
        c.to_pickle(a.raw_all)
        print("raw cases built", len(c), flush=True)
    c["year"] = c["date"].dt.year
    el = json.load(open(a.elements))
    S = setups(c)
    res = {}
    for hz, elems in RECIPE.items():
        add_horizon(c, stocks, nifty, hz, copy=False)
        keep = c[[f"raw{hz}", f"mdn{hz}", f"mup{hz}", f"usual{hz}"]].notna().all(axis=1).to_numpy()
        d, s = c[keep].copy(), S[keep]
        d["bf"] = (d[f"mdn{hz}"] <= -d[f"usual{hz}"]).astype(float)
        d["br"] = (d[f"mup{hz}"] >= d[f"usual{hz}"]).astype(float)
        isdev = d["year"].isin(DEV).to_numpy()
        ishold = d["year"].isin(HOLD).to_numpy()
        dev = d[isdev]
        eh_all, bf_all, br_all = dev[f"rise{hz}"].mean(), dev["bf"].mean(), dev["br"].mean()
        # step-3 raw value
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
        table, chosen, bonus = {}, [], pd.Series(0.0, index=d.index)
        for name in s.columns:
            on = (s[name] > 0).to_numpy()
            dv, hv = stats(d, on & isdev, hz), stats(d, on & ishold, hz)
            table[name] = {"dev": dv, "held_out": hv}
            if dv["n"] >= 500 and dv["ended_higher"] - 100 * eh_all >= LIFT_MIN and dv["big_rise"] - 100 * br_all >= LIFT_MIN:
                pts = 100 * ((dev.loc[on[isdev], f"rise{hz}"].mean() - eh_all) + (bf_all - dev.loc[on[isdev], "bf"].mean()))
                chosen.append({"setup": name, "points": round(float(pts), 2)})
                bonus[on] += pts
        R = {"period": PERIOD[hz], "all_dev": stats(d, isdev, hz), "all_held_out": stats(d, ishold, hz), "setups": table,
             "chosen": chosen}
        for label, r in (("step3", raw), ("with_setups", raw + bonus)):
            ref = np.sort(r[isdev].dropna().to_numpy())
            sc = pd.Series(np.where(r.notna(), 200 * np.searchsorted(ref, r.fillna(0), side="right") / len(ref) - 100, np.nan), index=d.index)
            R[label] = {"held_out": by_range(sc, d, hz, HOLD, RANGES), "dev": by_range(sc, d, hz, DEV, RANGES),
                        "yearly_80_vs_minus80": yearly(sc, d, hz, -80, 80)}
        res[str(hz)] = R
        print(hz, json.dumps({"chosen": chosen, "held_out": R["with_setups"]["held_out"]}), flush=True)
        with open(a.out, "w") as fh:
            json.dump(res, fh, indent=1)
        c.drop(columns=[x for x in c.columns if x.endswith(str(hz)) and x[:-len(str(hz))] in
                        ("rise", "fall", "beat", "big_rise", "big_fall", "usual", "ret", "raw", "exit", "xs", "tup", "tdn", "mup", "mdn")], inplace=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
