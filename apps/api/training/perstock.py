"""Group first, single stock only where earned (rule 9). A stock gets its own model only if it has at least 100
independent past cases and, on the year before the test year, its own model beats the group model's log-loss by 1%.
Independent cases = cases spaced at least h trading days apart, so at 60 days no stock has enough history.

    python -m training.perstock <cache.pkl> <preds_dir> --label rise --horizon 15 [--group-run all__rise15__trees__tier]"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training import config
from training.evaluate import make_model, measure

COMPACT = ["hi_fall_1y", "hi_gap52w", "m_rsi", "w_rsi", "m_dmi", "m_cci20", "w_cci60", "brk_volratio", "brk_base60", "brk_low60"]
MIN_INDEPENDENT = 100
MIN_GAIN = 0.01


def logloss(y, p):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("preds")
    ap.add_argument("--label", required=True)
    ap.add_argument("--horizon", type=int, required=True)
    ap.add_argument("--group-run", default=None)
    a = ap.parse_args(argv)
    hz, y_col = a.horizon, f"{a.label}{a.horizon}"
    cases = pd.read_pickle(a.cache + ".cases.pkl")
    cases = cases[cases[y_col].notna()]
    group = pd.read_pickle(os.path.join(a.preds, (a.group_run or f"all__{a.label}{hz}__trees__mixed") + ".pkl"))
    gp = group.set_index(["sym_id", "date"])["p"]
    step = max(1, int(np.ceil(hz / config.SIGNAL_EVERY)))
    out, chosen = [], {}
    for year in config.TEST_YEARS[1:]:                       # the check needs the previous year's group predictions
        check_start, test_start = pd.Timestamp(year - 1, 1, 1), pd.Timestamp(year, 1, 1)
        fit = cases[cases[f"exit{hz}"] < check_start]
        chk = cases[(cases["date"] >= check_start) & (cases["date"] < test_start)]
        test = cases[(cases["date"] >= test_start) & (cases["date"] < pd.Timestamp(year + 1, 1, 1))]
        t = test[["sym_id", "date", y_col, f"ret{hz}"]].rename(columns={y_col: "y", f"ret{hz}": "ret"}).copy()
        t["p"] = gp.reindex(pd.MultiIndex.from_frame(t[["sym_id", "date"]])).to_numpy()
        t["base_rate"] = float(fit[y_col].mean())
        t["year"] = year
        n_own = 0
        for sid, f in fit.groupby("sym_id"):
            if len(f) // step < MIN_INDEPENDENT or f[y_col].nunique() < 2:
                continue
            c = chk[chk["sym_id"] == sid]
            if len(c) < 10:
                continue
            m = make_model("logistic").fit(f[COMPACT], f[y_col])
            own = logloss(c[y_col].to_numpy(), m.predict_proba(c[COMPACT])[:, 1])
            g = gp.reindex(pd.MultiIndex.from_frame(c[["sym_id", "date"]])).to_numpy()
            if np.isnan(g).any():
                continue
            if own < logloss(c[y_col].to_numpy(), g) * (1 - MIN_GAIN):
                rows = t["sym_id"] == sid
                if rows.any():
                    t.loc[rows, "p"] = m.predict_proba(test.loc[test["sym_id"] == sid, COMPACT])[:, 1]
                    n_own += 1
        chosen[year] = n_own
        out.append(t[t["p"].notna()])
    combined_t = pd.concat(out)
    group_only = group[group["year"].isin(config.TEST_YEARS[1:])]
    res = {"label": a.label, "horizon": hz, "stocks_with_own_model": chosen,
           "group_only": measure(group_only), "group_plus_single_stock": measure(combined_t)}
    print(json.dumps(res, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
