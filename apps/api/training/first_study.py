"""Which came first, the rise or the fall (owner 2027-01-02): for every stock-day of the walk-forward test years, the card's
two move numbers (rise X% and fall Y% reached at some point in 60 of 100 similar cases, training/move_study.py touch_up /
touch_dn, each predicted only from cases finished before its year) are followed day by day through the period, and the first
one touched is recorded: rise first, fall first, both on the same day (daily bars cannot order them), or neither.

Reported per period (2016-2026): the overall split, the split by the 13 rank groups of the card, by how lopsided the two
numbers are, year by year, and how a "show the side that came first more often" rule compares with today's card rule
(apps/mobile/src/probability/lines.ts moveSide). Nothing is retrained and nothing is written outside --out.

    python -m training.first_study <pilot dir> <train cache.pkl> --out first.json"""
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
EDGES = [0, 1, 2, 5, 10, 20, 40, 60, 80, 90, 95, 98, 99, 100]     # % from the top, as config/probability_groups.json
GROUP_NAMES = ["top 1%", "1-2%", "2-5%", "5-10%", "10-20%", "20-40%", "40-60%", "60-80%", "80-90%", "90-95%", "95-98%",
               "98-99%", "bottom 1%"]
NEITHER, RISE, FALL, SAME = 0, 1, 2, 3


def first_touch(stocks: dict, d: pd.DataFrame, hz: int) -> np.ndarray:
    """Outcome code per row of `d` (sym_id, date, x_up > 0, x_dn < 0)."""
    syms = sorted(stocks)
    out = np.full(len(d), -1, dtype=np.int8)                       # rows of `d` must be numbered 0 .. len-1
    for sid, g in d.groupby("sym_id", sort=False):
        dates, ohlcv = stocks[syms[int(sid)]]
        f = stock_frame(dates, ohlcv)
        h, l, c, n = f.h.to_numpy(), f.l.to_numpy(), f.c.to_numpy(), len(f)
        idx = f.index.get_indexer(pd.DatetimeIndex(g["date"]))
        ok = (idx >= 0) & (idx + hz < n)
        rows = g.index.to_numpy()
        if not ok.any():
            continue
        i = idx[ok]
        steps = i[:, None] + np.arange(1, hz + 1)[None, :]          # bars i+1 .. i+hz (never the signal day)
        c0 = c[i][:, None]
        up_hit = h[steps] / c0 - 1 >= g["x_up"].to_numpy()[ok][:, None]
        dn_hit = l[steps] / c0 - 1 <= g["x_dn"].to_numpy()[ok][:, None]
        big = hz + 10
        up_day = np.where(up_hit.any(1), up_hit.argmax(1), big)
        dn_day = np.where(dn_hit.any(1), dn_hit.argmax(1), big)
        code = np.where((up_day == big) & (dn_day == big), NEITHER,
                        np.where(up_day < dn_day, RISE, np.where(dn_day < up_day, FALL, SAME)))
        out[rows[ok]] = code
    return out


def split(code: np.ndarray) -> dict:
    n = len(code)
    r = {k: round(100 * float((code == v).sum()) / n, 1) for k, v in
         (("rise_first", RISE), ("fall_first", FALL), ("same_day", SAME), ("neither", NEITHER))}
    dec = ((code == RISE) | (code == FALL)).sum()
    r["rise_first_of_decided"] = round(100 * float((code == RISE).sum()) / dec, 1) if dec else None
    r["cases"] = int(n)
    return r


def group_of(top_pct: np.ndarray) -> np.ndarray:
    g = np.searchsorted(np.array(EDGES[1:-1], dtype=float), top_pct, side="left")
    return np.clip(g, 0, len(GROUP_NAMES) - 1)


def card_side(d: pd.DataFrame, hz: int) -> np.ndarray:
    """True where today's card shows the fall (moveSide in lines.ts): share = rank from the top, 0 = the very top."""
    share = d["top"].to_numpy() / 100
    up, dn = d["up_chance"].to_numpy(), d["dn_chance"].to_numpy()
    half_fall = (share > 0.5) & ~((up - dn) >= 7)
    if hz == 30:
        strong = (up != dn) & (np.maximum(up, dn) >= 60)
        return np.where(strong, dn > up, half_fall)
    if hz == 126:
        return np.where(share <= 0.2, False, ~(up >= dn))
    return half_fall


def past_group_rate(d: pd.DataFrame, code: np.ndarray) -> np.ndarray:
    """For each row, the rise-first share among decided cases of its rank group over the years before its own."""
    rate = np.full(len(d), np.nan)
    rise, dec, grp, yr = (code == RISE), ((code == RISE) | (code == FALL)), d["group"].to_numpy(), d["year"].to_numpy()
    for year in sorted(np.unique(yr)):
        past = (yr < year) & dec
        if not past.any():
            continue
        r = pd.Series(rise[past]).groupby(grp[past]).mean() * 100
        m = yr == year
        rate[m] = pd.Series(grp[m]).map(r).to_numpy(dtype=float)
    return rate


def judge_rule(d: pd.DataFrame, code: np.ndarray, fall: np.ndarray) -> dict:
    claim = np.where(fall, d["dn_hit"], d["up_hit"])
    came_first = np.where(fall, code == FALL, code == RISE)
    other_first = np.where(fall, code == RISE, code == FALL)
    return {"fall_shown_pct": round(100 * float(fall.mean()), 1), "shown_came_true": round(100 * float(claim.mean()), 1),
            "shown_came_first": round(100 * float(came_first.mean()), 1),
            "other_came_first": round(100 * float(other_first.mean()), 1)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pilot")
    ap.add_argument("cache")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    with open(a.cache, "rb") as fh:
        stocks = pickle.load(fh)["stocks"]
    res = {}
    for hz, label in HORIZONS.items():
        d = load(a.pilot, hz).reset_index(drop=True)
        code = first_touch(stocks, d, hz)
        keep = code >= 0
        d, code = d[keep].reset_index(drop=True), code[keep]
        d["top"] = 100 * (1 - d["share"]) + 1e-9                  # % from the top of the day (share: 1 = highest score)
        d["group"] = group_of(d["top"].to_numpy())
        by_group = []
        for gi, name in enumerate(GROUP_NAMES):
            m = (d["group"] == gi).to_numpy()
            if m.any():
                by_group.append({"group": name, **split(code[m])})
        ratio = d["x_up"] / -d["x_dn"]
        q = pd.qcut(ratio, 5, labels=False, duplicates="drop").to_numpy()
        by_ratio = [{"fifth": int(k) + 1, "rise_to_fall_size": round(float(ratio[q == k].median()), 2), **split(code[q == k])}
                    for k in sorted(np.unique(q))]
        yr = d["year"].to_numpy()
        by_year = {int(y): split(code[yr == y]) for y in sorted(np.unique(yr))}
        top_g, bot_g = (d["group"] <= 1).to_numpy(), (d["group"] >= 11).to_numpy()
        years_top = {int(y): split(code[(yr == y) & top_g])["rise_first_of_decided"] for y in sorted(np.unique(yr)) if ((yr == y) & top_g).any()}
        years_bot = {int(y): split(code[(yr == y) & bot_g])["rise_first_of_decided"] for y in sorted(np.unique(yr)) if ((yr == y) & bot_g).any()}
        # rules: today's card rule vs showing the side that came first more often in the stock's rank group (past years only)
        rate = past_group_rate(d, code)
        have = ~np.isnan(rate)
        today = card_side(d, hz)
        first_rule = rate < 50
        res[str(hz)] = {
            "period": label, "overall": split(code), "by_group": by_group, "by_size_ratio": by_ratio, "by_year": by_year,
            "rise_first_of_decided_by_year": {"top_2pct": years_top, "bottom_2pct": years_bot},
            "rules_2017_on": {"today": judge_rule(d[have], code[have], today[have]),
                              "came_first_more_often": judge_rule(d[have], code[have], first_rule[have])},
        }
        print(hz, json.dumps({k: res[str(hz)][k] for k in ("overall", "rules_2017_on")}), flush=True)
        for row in by_group:
            print("  ", row["group"], row["rise_first"], row["fall_first"], row["same_day"], row["neither"], row["rise_first_of_decided"], flush=True)
        with open(a.out, "w") as fh:
            json.dump(res, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
