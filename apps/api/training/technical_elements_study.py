"""Technical score redo, step 1 (owner 2027-01-02): the score must stay a TECHNICAL chart reading of the stock itself (not a
rank against other stocks and not a model): high positive = the chart points to rises from here, high negative = big
falls are likely from here. So each technical element is tested on its own RAW value (not ranked per day), against what
the stock itself did next.

For every element (RSI, CCI, MACD, DMI/ADX, averages, 52-week high, stretch, Bollinger, Donchian, breakouts, volume,
rate of change, swings, and the Nifty's own chart), on the development years 2016-2021: its value is cut into ten zones
(edges fixed on those years) and each zone's outcomes are counted; the same edges are then applied to 2022-2026. Outcomes
per period (10 / 30 / 126 trading days): ended higher, mean and median return, a big fall at some point (the lowest low
at least one usual move below the start), a big rise at some point (the highest high at least one usual move above),
and beat the middle stock. Plus a Spearman correlation table so near-duplicates can be dropped.

    python -m training.technical_elements_study <train cache.pkl> --out elements.json [--raw raw_cases.pkl]"""
import argparse
import json
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training.cases import add_horizon, build_cases, signal_calendar

HZ = {10: "short", 30: "medium", 126: "long"}
DEV, HOLD = range(2016, 2022), range(2022, 2027)
CHART = ["rsi", "rsi_slope", "rsi_since", "cci20", "cci20_slope", "cci20_since", "cci60", "cci60_since", "macd_gap",
         "macd_since", "dmi", "adx", "adx_slope", "above_ema7", "above_ema9"]
ELEMENTS = [f"{p}_{x}" for p in "dwm" for x in CHART] + [
    "gx_gap", "gx_above200", "gx_since", "hi_gap52w", "hi_fall_1y", "bnc_dist20", "bnc_dist50", "bnc_drop5",
    "bnc_down_streak", "bb_pctb", "bb_width_rank", "dc_pos20", "dc_pos55", "brk_high60", "brk_low60", "brk_base60",
    "brk_volratio", "brk_volshock", "mom_ret21", "mom_ret63", "mom_ret126", "mom_ret252", "vol_21", "vol_63",
    "mkt_nifty_ret21", "mkt_nifty_ret63", "mkt_nifty_ret126", "mkt_nifty_from_high", "mkt_nifty_vol21", "mkt_breadth_63"]


def outcomes(d: pd.DataFrame, hz: int) -> dict:
    return {"n": int(len(d)), "ended_higher": round(100 * float(d[f"rise{hz}"].mean()), 1),
            "mean_ret": round(100 * float(d[f"raw{hz}"].mean()), 2), "median_ret": round(100 * float(d[f"raw{hz}"].median()), 2),
            "big_fall": round(100 * float(d["big_fall_any"].mean()), 1), "big_rise": round(100 * float(d["big_rise_any"].mean()), 1),
            "beats_middle": round(100 * float(d[f"xs{hz}"].mean()), 1)}


def zones(c: pd.DataFrame, col: str, hz: int) -> dict:
    dev = c[c["year"].isin(DEV)]
    v = dev[col].dropna()
    if v.nunique() <= 2:
        edges = sorted(v.unique().tolist())
        cut = lambda x: x  # noqa: E731
        labels = edges
    else:
        q = np.unique(np.nanquantile(v, np.linspace(0, 1, 11)))
        q[0], q[-1] = -np.inf, np.inf
        edges = q.tolist()
        cut = lambda x: pd.cut(x, q, labels=False, include_lowest=True)  # noqa: E731
        labels = list(range(len(q) - 1))
    out = {"edges": [None if not np.isfinite(e) else round(float(e), 4) for e in edges], "zones": []}
    for yrs, key in ((DEV, "dev"), (HOLD, "held_out")):
        s = c[c["year"].isin(yrs)]
        z = cut(s[col])
        rows = []
        for lab in labels:
            m = (z == lab).to_numpy()
            if m.sum() >= 300:
                rows.append({"zone": lab if not isinstance(lab, float) else round(lab, 3), **outcomes(s[m], hz)})
        out[key] = rows
    for key in ("dev", "held_out"):
        r = out[key]
        if len(r) >= 2:
            eh = [x["ended_higher"] for x in r]
            bf = [x["big_fall"] for x in r]
            idx = np.arange(len(r))
            out[f"{key}_summary"] = {
                "ended_higher_spread": round(max(eh) - min(eh), 1), "ended_higher_lowest_to_highest_zone": [eh[0], eh[-1]],
                "ended_higher_trend": round(float(np.corrcoef(idx, eh)[0, 1]), 2) if np.std(eh) > 0 else 0.0,
                "big_fall_spread": round(max(bf) - min(bf), 1), "big_fall_lowest_to_highest_zone": [bf[0], bf[-1]],
                "big_fall_trend": round(float(np.corrcoef(idx, bf)[0, 1]), 2) if np.std(bf) > 0 else 0.0}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("--out", required=True)
    ap.add_argument("--raw", required=True, help="where the unranked cases are kept (built once)")
    a = ap.parse_args(argv)
    with open(a.cache, "rb") as fh:
        data = pickle.load(fh)
    nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
    stocks = data["stocks"]
    del data
    if os.path.exists(a.raw):
        c = pd.read_pickle(a.raw)
    else:
        c = build_cases(stocks, nifty, signal_calendar(nifty))        # NOT ranked: each stock's own values
        c = c[["symbol", "sym_id", "date", "turnover"] + [e for e in ELEMENTS if e in c.columns]]
        c.to_pickle(a.raw)
        print("raw cases built", len(c), flush=True)
    c["year"] = c["date"].dt.year
    corr = c[c["year"].isin(DEV)][[e for e in ELEMENTS if e in c.columns]].sample(200_000, random_state=0).corr(method="spearman")
    pairs = [{"a": x, "b": y, "rho": round(float(corr.loc[x, y]), 2)} for i, x in enumerate(corr.columns)
             for y in corr.columns[i + 1:] if abs(corr.loc[x, y]) >= 0.7]
    res = {"near_duplicates_rho_0_7": sorted(pairs, key=lambda p: -abs(p["rho"]))}
    for hz, period in HZ.items():
        add_horizon(c, stocks, nifty, hz, copy=False)
        c["big_fall_any"] = np.where(c[f"mdn{hz}"].notna(), (c[f"mdn{hz}"] <= -c[f"usual{hz}"]).astype(float), np.nan)
        c["big_rise_any"] = np.where(c[f"mup{hz}"].notna(), (c[f"mup{hz}"] >= c[f"usual{hz}"]).astype(float), np.nan)
        lab = c.dropna(subset=[f"raw{hz}", "big_fall_any"])
        R = {"period": period, "all_dev": outcomes(lab[lab["year"].isin(DEV)], hz),
             "all_held_out": outcomes(lab[lab["year"].isin(HOLD)], hz), "elements": {}}
        for e in ELEMENTS:
            if e in lab.columns:
                R["elements"][e] = zones(lab, e, hz)
        res[str(hz)] = R
        print(hz, "done", flush=True)
        with open(a.out, "w") as fh:
            json.dump(res, fh, indent=1)
        c.drop(columns=[x for x in c.columns if x.endswith(str(hz)) and not x.startswith(("d_", "w_", "m_", "mom_", "vol_",
                        "mkt_", "bnc_", "brk_", "dc_", "bb_", "gx_", "hi_"))] + ["big_fall_any", "big_rise_any"], inplace=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
