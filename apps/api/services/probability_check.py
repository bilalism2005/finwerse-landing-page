"""The live check of the probability scores (spec/capabilities/probability-scores.md rules 43 and 64): for every stored
row of `stock_probability_daily` whose length has passed, what really happened, measured with the SAME outcome code as
training (training.cases.horizon_labels: close of the score date to the close `horizon_days` of the stock's own trading
days later; beat the Nifty after the cost model; liquidity floor and split seams as in training). Then, per timeframe and
score fifth, what the row said against what happened. READ ONLY: it never writes to any table.

    venv/Scripts/python.exe -m scripts.probability_live_check [--out report.md] [--stocks stocks.csv]"""
from typing import Dict, Tuple

import numpy as np
import pandas as pd

# what a stored number claims, and the outcome that must happen for it to come true
CLAIMS = (("beats_most", "o_beat_most"), ("went_up", "o_went_up"), ("went_up_big", "o_up_big"), ("fell_big", "o_fell_big"),
          ("beat_nifty", "o_beat_nifty"))


def outcomes(rows: pd.DataFrame, stocks: Dict[str, Tuple], nifty: pd.Series) -> pd.DataFrame:
    """rows: stored rows (stock_symbol, score_date, timeframe, horizon_days, usual_move_pct, ...). Adds the outcome columns
    for rows whose length has passed; rows still waiting (or not measurable, e.g. under the liquidity floor) get NaN."""
    from training.cases import horizon_labels, stock_frame
    out = rows.copy()
    for c in ("o_raw", "o_went_up", "o_went_down", "o_beat_nifty", "o_up_big", "o_fell_big"):   # outcomes: o_ never clash with the stored numbers
        out[c] = np.nan
    for (sym, hz), g in out.groupby(["stock_symbol", "horizon_days"]):
        if sym not in stocks:
            continue
        df = stock_frame(*stocks[sym])
        idx = df.index.get_indexer(pd.DatetimeIndex(pd.to_datetime(g["score_date"])))
        ok = idx >= 0
        if not ok.any():
            continue
        turnover = (df.c * df.v).rolling(60).median().to_numpy()[np.clip(idx, 0, None)]
        nf = nifty.reindex(df.index, method="ffill")
        lab = horizon_labels(df, nf, np.clip(idx, 0, None), turnover, int(hz))
        sel = g.index[ok]
        h = int(hz)
        out.loc[sel, "o_raw"] = lab[f"raw{h}"][ok]
        out.loc[sel, "o_went_up"] = lab[f"rise{h}"][ok]
        out.loc[sel, "o_went_down"] = lab[f"fall{h}"][ok]
        out.loc[sel, "o_beat_nifty"] = lab[f"beat{h}"][ok]
        usual = g.loc[sel, "usual_move_pct"].to_numpy(dtype=float) / 100
        raw = lab[f"raw{h}"][ok]
        out.loc[sel, "o_up_big"] = np.where(np.isnan(raw) | np.isnan(usual), np.nan, (raw >= usual).astype(float))
        out.loc[sel, "o_fell_big"] = np.where(np.isnan(raw) | np.isnan(usual), np.nan, (raw <= -usual).astype(float))
    med = out.groupby(["score_date", "timeframe"])["o_raw"].transform("median")
    out["o_beat_most"] = np.where(out["o_raw"].notna(), (out["o_raw"] > med).astype(float), np.nan)
    return out


def summary(done: pd.DataFrame) -> dict:
    """Per timeframe: for each stored number, per score fifth, said (average of the stored N in 100) and happened."""
    res = {}
    for tf, g in done.groupby("timeframe"):
        r = {"rows": int(len(g)), "dates": sorted(str(d) for d in g["score_date"].unique())}
        for claim, outcome in CLAIMS:
            key = "nifty_fifth" if claim == "beat_nifty" else "score_fifth"
            h = g[g[claim].notna() & g[outcome].notna()]
            if not len(h):
                continue
            by = h.groupby(key).agg(said=(claim, "mean"), happened=(outcome, "mean"), cases=(outcome, "size"))
            by["happened"] = 100 * by["happened"]
            off = float((abs(by["said"] - by["happened"]) * by["cases"]).sum() / by["cases"].sum())
            r[claim] = {"by_fifth": {int(k): {"said": round(float(v.said), 1), "happened": round(float(v.happened), 1), "cases": int(v.cases)}
                                     for k, v in by.iterrows()}, "off_by_pts": round(off, 1), "cases": int(len(h))}
        res[tf] = r
    return res


def report(res: dict, waiting: dict) -> str:
    lines = ["# Probability scores: live check", ""]
    if not res:
        lines.append("No stored score has reached its length yet.")
    for tf in ("short", "medium", "long"):
        if tf in waiting:
            lines.append(f"- {tf}: {waiting[tf]} rows still waiting for their outcome")
    for tf, r in res.items():
        lines += ["", f"## {tf} ({r['rows']} rows checked; score dates {', '.join(r['dates'][:3])}{' ...' if len(r['dates']) > 3 else ''})", "",
                  "| Number | Off by (points) | Cases | By fifth: said / happened (bottom ... top) |", "|---|---|---|---|"]
        for claim, _ in CLAIMS:
            if claim in r:
                c = r[claim]
                cells = "; ".join(f"{v['said']:.0f} / {v['happened']:.0f}" for _, v in sorted(c["by_fifth"].items()))
                lines.append(f"| {claim} | {c['off_by_pts']} | {c['cases']} | {cells} |")
    return "\n".join(lines) + "\n"
