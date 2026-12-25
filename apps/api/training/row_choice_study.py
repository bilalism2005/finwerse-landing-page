"""Which move row the scores card shows, rise or fall, tested per period (owner 2026-12-25: should the 7-point override differ
between 2 weeks, 1.5 months and 6 months, or should any other part of the rule change?).

Input: the walk-forward predictions of 23 Dec (training/move_study.py touch_up / touch_dn and training/horizon_search.py preds),
one row per stock-day, each predicted only from cases finished before its year. Nothing is retrained.

For every stock-day:
  rank share   = its "beats most stocks" score ranked among that day's stocks (as the daily job ranks them)
  rise / fall  = the move the card would claim (reached at some point in 60 of 100 similar cases)
  rise / fall chance = how often a claim of that size came true BEFORE that year (by size band, as the stored came-true is built)
Two ways a shown row can be judged:
  bigger  = the shown side really had the bigger move (the highest rise vs the deepest fall in the period)
  claim   = the shown claim came true (it rose / fell at least the claimed size)
Rules: a stock in the bottom `cut` share of the day shows the fall row unless its rise chance beats its fall chance by `gap`
points or more; everyone else shows the rise row. Settings are chosen on 2016-2021 only and then checked once on 2022-2026.

    python -m training.row_choice_study <pilot dir> --out row_choice.json

Also tested (owner 2026-12-25): "if either side's accuracy is at least B, show the side with the higher accuracy whatever the
rank", for B = 55, 58, 60, 62, 65, and with no bar at all.
"""
import argparse
import json
import os
import sys

import numpy as np
import pandas as pd

BANDS = [(-100, 0), (0, 1), (1, 2), (2, 3), (3, 5), (5, 8), (8, 12), (12, 20), (20, 1000)]
CUTS = [0.3, 0.4, 0.5, 0.6, 0.7]
GAPS = [0, 3, 5, 7, 10, 12, 15, 20, None]            # None = never override
HORIZONS = {10: "2 weeks", 30: "1.5 months", 126: "6 months"}
DEV = range(2016, 2022)
HOLD = range(2022, 2027)


def band_of(pct: np.ndarray) -> np.ndarray:
    out = np.full(len(pct), -1)
    for i, (lo, hi) in enumerate(BANDS):
        out[(pct >= lo) & (pct < hi)] = i
    return out


def past_chance(df: pd.DataFrame, size_col: str, hit_col: str) -> np.ndarray:
    """For each row, the came-true rate of its size band over all years before its own (walk-forward)."""
    chance = np.full(len(df), np.nan)
    df = df.assign(_band=band_of(df[size_col].to_numpy()))
    for year in sorted(df["year"].unique()):
        past = df[df["year"] < year]
        if not len(past):
            continue
        rate = past.groupby("_band")[hit_col].mean() * 100
        m = (df["year"] == year).to_numpy()
        chance[m] = df.loc[m, "_band"].map(rate).to_numpy(dtype=float)
    return chance


def load(pilot: str, hz: int) -> pd.DataFrame:
    up = pd.read_pickle(os.path.join(pilot, f"moves.json.touch_up.h{hz}.pkl")).rename(columns={"y": "y_up", "x": "x_up"})
    dn = pd.read_pickle(os.path.join(pilot, f"moves.json.touch_dn.h{hz}.pkl")).rename(columns={"y": "y_dn", "x": "x_dn"})
    rk = pd.read_pickle(os.path.join(pilot, "preds_p3", f"h{hz}.pkl"))[["sym_id", "date", "p"]]
    d = up.merge(dn[["sym_id", "date", "y_dn", "x_dn"]], on=["sym_id", "date"]).merge(rk, on=["sym_id", "date"])
    d = d.dropna(subset=["y_up", "x_up", "y_dn", "x_dn", "p"])
    d["share"] = d.groupby("date")["p"].rank(pct=True)
    d["n_day"] = d.groupby("date")["p"].transform("size")
    d["up_hit"] = (d["y_up"] >= d["x_up"]).astype(float)
    d["dn_hit"] = (d["y_dn"] <= d["x_dn"]).astype(float)
    d["up_chance"] = past_chance(d.assign(sz=100 * d["x_up"]), "sz", "up_hit")
    d["dn_chance"] = past_chance(d.assign(sz=-100 * d["x_dn"]), "sz", "dn_hit")
    d["rise_bigger"] = (d["y_up"] > -d["y_dn"]).astype(float)
    return d[(d["year"] >= 2016) & (d["n_day"] >= 50)].dropna(subset=["up_chance", "dn_chance"])


def apply(d: pd.DataFrame, cut: float, gap) -> np.ndarray:
    """True where the fall row is shown."""
    low = (d["share"] <= cut).to_numpy()
    if gap is None:
        return low
    override = (d["up_chance"] - d["dn_chance"]).to_numpy() >= gap
    return low & ~override


def apply_accuracy(d: pd.DataFrame, bar: float) -> np.ndarray:
    """Owner 2026-12-25: when either side's accuracy is at least `bar`, show the side with the higher accuracy whatever the rank;
    otherwise (and on a tie) today's rule."""
    fall = apply(d, 0.5, 7)
    up, dn = d["up_chance"].to_numpy(), d["dn_chance"].to_numpy()
    strong = (np.maximum(up, dn) >= bar) & (up != dn)
    fall[strong] = dn[strong] > up[strong]
    return fall


def score(d: pd.DataFrame, fall: np.ndarray) -> dict:
    bigger = np.where(fall, 1 - d["rise_bigger"], d["rise_bigger"])
    claim = np.where(fall, d["dn_hit"], d["up_hit"])
    by_year = pd.Series(bigger).groupby(d["year"].to_numpy()).mean() * 100
    return {"bigger": round(100 * float(bigger.mean()), 1), "claim": round(100 * float(claim.mean()), 1),
            "fall_shown_pct": round(100 * float(fall.mean()), 1),
            "bigger_when_fall_shown": round(100 * float(bigger[fall].mean()), 1) if fall.any() else None,
            "bigger_when_rise_shown": round(100 * float(bigger[~fall].mean()), 1) if (~fall).any() else None,
            "lowest_year": round(float(by_year.min()), 1), "highest_year": round(float(by_year.max()), 1)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pilot")
    ap.add_argument("--out", required=True)
    ap.add_argument("--grid", action="store_true", help="the full split x bottom-switch x top-switch grid, judged by came true")
    a = ap.parse_args(argv)
    if a.grid:
        res = grid_came_true(a.pilot)
        with open(a.out, "w") as fh:
            json.dump(res, fh, indent=1)
        for v in res.values():
            print(v["period"], json.dumps({k: v[k] for k in ("today", "best")}), flush=True)
        return 0
    res = {}
    for hz, label in HORIZONS.items():
        d = load(a.pilot, hz)
        dev, hold = d[d["year"].isin(DEV)], d[d["year"].isin(HOLD)]
        grid = []
        for cut in CUTS:
            for gap in GAPS:
                grid.append({"cut": cut, "gap": gap, "dev": score(dev, apply(dev, cut, gap))})
        current = {"cut": 0.5, "gap": 7}
        always_rise = {"dev": score(dev, np.zeros(len(dev), bool)), "hold": score(hold, np.zeros(len(hold), bool))}
        # The honest-default constraint: keep the fall row for about as many stock-days as the current rule does on the
        # development years (within 5 points), then take the most accurate (bigger) setting; ties go to the current rule.
        cur_dev = score(dev, apply(dev, 0.5, 7))
        ok = [g for g in grid if abs(g["dev"]["fall_shown_pct"] - cur_dev["fall_shown_pct"]) <= 5]
        best = max(ok, key=lambda g: (g["dev"]["bigger"], g["cut"] == 0.5 and g["gap"] == 7))
        # the best gap with the half-way cut kept (the question as asked: only the 7 changes)
        same_cut = [g for g in grid if g["cut"] == 0.5]
        best_gap = max(same_cut, key=lambda g: (g["dev"]["bigger"] if abs(g["dev"]["fall_shown_pct"] - cur_dev["fall_shown_pct"]) <= 5 else -1, g["gap"] == 7))
        res[str(hz)] = {
            "period": label, "stock_days_dev": int(len(dev)), "stock_days_hold": int(len(hold)),
            "current_rule": {**current, "dev": cur_dev, "hold": score(hold, apply(hold, 0.5, 7))},
            "always_rise": always_rise,
            "best_gap_half_cut": {"cut": 0.5, "gap": best_gap["gap"], "dev": best_gap["dev"],
                                  "hold": score(hold, apply(hold, 0.5, best_gap["gap"]))},
            "best_any": {"cut": best["cut"], "gap": best["gap"], "dev": best["dev"], "hold": score(hold, apply(hold, best["cut"], best["gap"]))},
            "accuracy_rule": {str(bar): {"dev": score(dev, apply_accuracy(dev, bar)), "hold": score(hold, apply_accuracy(hold, bar)),
                                         "switched_pct_hold": round(100 * float((apply_accuracy(hold, bar) != apply(hold, 0.5, 7)).mean()), 1)}
                              for bar in (55, 58, 60, 62, 65)},
            "higher_accuracy_always": {"dev": score(dev, apply_accuracy(dev, 0)), "hold": score(hold, apply_accuracy(hold, 0))},
            "grid_dev": grid,
        }
        print(label, json.dumps({k: v for k, v in res[str(hz)].items() if k != "grid_dev"}), flush=True)
    with open(a.out, "w") as fh:
        json.dump(res, fh, indent=1)
    return 0


# ---------------------------------------------------------------------------------------------- full grid, judged by "came true"
# Owner 2026-12-25: judge only by whether the shown claim came true; try every split, a bottom switch (fall -> rise) and a top
# switch (rise -> fall), each at several gaps. Chosen on 2016-2021, checked once on 2022-2026.
SPLITS = [0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8]
SWITCH_GAPS = [0, 3, 5, 7, 10, 12, 15, 20, None]


def apply_two_sided(d: pd.DataFrame, split: float, gap_bottom, gap_top) -> np.ndarray:
    low = (d["share"] <= split).to_numpy()
    diff = (d["up_chance"] - d["dn_chance"]).to_numpy()
    fall = low.copy()
    if gap_bottom is not None:
        fall[low & (diff >= gap_bottom)] = False          # a bottom stock whose rise reading is clearly stronger shows the rise
    if gap_top is not None:
        fall[~low & (-diff >= gap_top)] = True            # a top stock whose fall reading is clearly stronger shows the fall
    return fall


def came_true(d: pd.DataFrame, fall: np.ndarray) -> dict:
    said = np.where(fall, d["dn_chance"], d["up_chance"])
    real = np.where(fall, d["dn_hit"], d["up_hit"]) * 100
    by = pd.Series(real).groupby(d["year"].to_numpy()).mean()
    return {"came_true": round(float(real.mean()), 2), "card_said": round(float(said.mean()), 2),
            "worst_year": round(float(by.min()), 1), "fall_shown_pct": round(100 * float(fall.mean()), 1)}


def grid_came_true(pilot: str) -> dict:
    out = {}
    for hz, label in HORIZONS.items():
        d = load(pilot, hz)
        dev, hold = d[d["year"].isin(DEV)], d[d["year"].isin(HOLD)]
        rows = []
        for sp in SPLITS:
            for gb in SWITCH_GAPS:
                for gt in SWITCH_GAPS:
                    rows.append({"split": sp, "gap_bottom": gb, "gap_top": gt, "dev": came_true(dev, apply_two_sided(dev, sp, gb, gt))})
        today = {"split": 0.5, "gap_bottom": 7, "gap_top": None}
        # pick on 2016-2021 only: highest came-true, with the card honest (said within 2 points of real) and no worse worst year
        t_dev = came_true(dev, apply_two_sided(dev, 0.5, 7, None))
        ok = [r for r in rows if abs(r["dev"]["card_said"] - r["dev"]["came_true"]) <= 2 and r["dev"]["worst_year"] >= t_dev["worst_year"] - 1]
        best = max(ok or rows, key=lambda r: r["dev"]["came_true"])
        top5 = sorted(ok or rows, key=lambda r: -r["dev"]["came_true"])[:5]
        out[str(hz)] = {"period": label,
                        "today": {**today, "dev": t_dev, "hold": came_true(hold, apply_two_sided(hold, 0.5, 7, None))},
                        "best": {**{k: best[k] for k in ("split", "gap_bottom", "gap_top")}, "dev": best["dev"],
                                 "hold": came_true(hold, apply_two_sided(hold, best["split"], best["gap_bottom"], best["gap_top"])),
                                 "changed_pct_hold": round(100 * float((apply_two_sided(hold, best["split"], best["gap_bottom"], best["gap_top"])
                                                                         != apply_two_sided(hold, 0.5, 7, None)).mean()), 1)},
                        "next_best": [{**{k: r[k] for k in ("split", "gap_bottom", "gap_top")}, "dev": r["dev"],
                                       "hold": came_true(hold, apply_two_sided(hold, r["split"], r["gap_bottom"], r["gap_top"]))} for r in top5],
                        "grid_dev": rows}
    return out


if __name__ == "__main__":
    sys.exit(main())
