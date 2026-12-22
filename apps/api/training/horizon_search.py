"""p3 (owner 2026-12-22): which horizon inside each bucket, and which way of building the shown numbers, makes the
numbers users see come true most closely? Rolling walk-forward over 2015-2026: each test year is trained and its lines
built only from cases whose outcome was known before that year began.

For every candidate horizon (config.HORIZON_CANDIDATES) two models are trained (beats the day's middle stock, beats the
Nifty 50), recorded in the ledger first. The shown numbers judged:
  rise   "went up X in 100"         by the score's tenth that day
  beat   "beat the Nifty 50 X in 100"  by the tenth of the beat score (beat_b) or of the main score (beat_x)
  right  "right N in 10"            the model's lean (score 50+ = beats the middle stock) came true, by tenth
Ways of building each number from earlier years: B all earlier years; R3 the last 3 years; W2 recent years weighted
(half-life 2 years); for rise also LR the Nifty's long-run share of rising h-day windows since 1990 moved by the
tenth, and MIX the average of B and LR.

Choice fixed before the run: per bucket, the horizon with the lowest average "off by" over the three headline numbers
(rise, beat, right; each with its best way), ties (within 0.3 points) to the higher rank IC.

    python -m training.horizon_search <cache.pkl> <nifty_long.pkl> --out horizons.json [--horizons 5,10] [--preds dir]"""
import argparse
import json
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training import config
from training.cases import add_horizon, feature_columns
from training.condition_stats import judge
from training.evaluate import rank_ic, walk_forward
from training.ledger import Ledger


def line_stats(y_parts, p_parts, years):
    y, p = np.concatenate(y_parts), np.concatenate(p_parts)
    r = judge(y, p)
    r.pop("table", None)
    ok = ~np.isnan(p)
    r["brier"] = round(float(((p[ok] - y[ok]) ** 2).mean()), 4)
    r["plain_guess_pct"] = round(100 * float(max(y.mean(), 1 - y.mean())), 1)
    by = {int(yr): {"said": round(100 * float(np.nanmean(pp)), 1), "happened": round(100 * float(yy.mean()), 1)}
          for yr, yy, pp in zip(years, y_parts, p_parts)}
    r["year_error_pts"] = round(float(np.mean([abs(v["said"] - v["happened"]) for v in by.values()])), 1)
    r["by_year"] = by
    return r


def build_lines(t, hz, nf_long):
    """t: walk-forward rows with p (main score), pb (beat score), out_rise, out_beat, out_xs, exit, year."""
    from training import long_line as ll
    ll.HZ = hz
    nf = ll.nifty_frame(nf_long)
    t = t.copy()
    t["tenth"] = np.minimum((t.groupby("date")["p"].rank(pct=True) * 10).astype(int), 9)
    t["tenth_b"] = np.minimum((t.groupby("date")["pb"].rank(pct=True) * 10).astype(int), 9)
    t["out_right"] = np.where(t["out_xs"].notna(), ((t["p"] >= 0.5) == (t["out_xs"] == 1)).astype(float), np.nan)
    t["ndate"] = nf.index[np.clip(nf.index.searchsorted(t["date"], side="right") - 1, 0, None)]
    t["m"] = nf.loc[t["ndate"], "fwd"].to_numpy()
    lag = pd.Timedelta(days=int(hz * 1.6) + 5)
    lines = {"rise": ("out_rise", "tenth"), "beat_b": ("out_beat", "tenth_b"), "beat_x": ("out_beat", "tenth"), "right": ("out_right", "tenth")}
    acc = {}
    for name, (outcome, key) in lines.items():
        d = t[t[outcome].notna()]
        for year in sorted(d["year"].unique())[1:]:
            start = pd.Timestamp(int(year), 1, 1)
            past = d[(d["date"] < start - lag) & (d["exit"] < start)]
            now = d[d["year"] == year]
            if len(past) < 2000 or not len(now):
                continue
            y = now[outcome].to_numpy()
            k = now[key]
            res = {"B": k.map(past.groupby(key)[outcome].mean()).to_numpy(dtype=float)}
            r3 = past[past["date"] >= start - pd.DateOffset(years=3) - lag]
            res["R3"] = k.map(r3.groupby(key)[outcome].mean()).to_numpy(dtype=float)
            w = 0.5 ** (((start - past["date"]).dt.days / 365.25) / 2.0)
            num = (past[outcome] * w).groupby(past[key]).sum()
            den = w.groupby(past[key]).sum()
            res["W2"] = k.map(num / den).to_numpy(dtype=float)
            if name == "rise":
                g = past.dropna(subset=["m"]).groupby(["date", "tenth"]).agg(s=("out_rise", "mean"), n=("out_rise", "size"), m=("m", "first")).reset_index()
                _, _, lift = ll.fit_link(g)
                nr = nf[nf["exit"] < start]["fwd"].dropna().iloc[::5]
                res["LR"] = ll.sig(ll.logit(float((nr > 0).mean())) + lift[now["tenth"].to_numpy()] - lift.mean())
                res["MIX"] = (res["B"] + res["LR"]) / 2
            for meth, p in res.items():
                a = acc.setdefault(name, {}).setdefault(meth, {"y": [], "p": [], "years": []})
                a["y"].append(y)
                a["p"].append(p)
                a["years"].append(year)
    out = {}
    for name, meths in acc.items():
        out[name] = {m: line_stats(v["y"], v["p"], v["years"]) for m, v in meths.items()}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("nifty_long")
    ap.add_argument("--out", required=True)
    ap.add_argument("--horizons", default="")
    ap.add_argument("--preds", default=None)
    a = ap.parse_args(argv)
    from training.run import load_cases
    cases = load_cases(a.cache)
    with open(a.cache, "rb") as fh:
        data = pickle.load(fh)
    nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
    stocks = data["stocks"]
    del data
    with open(a.nifty_long, "rb") as fh:
        nf_long = pickle.load(fh)["nifty"]
    if pd.Timestamp(nf_long[-1][0]) >= pd.Timestamp(config.LOCK_DATE):
        raise SystemExit("the Nifty history reaches the lock date")
    feats = feature_columns(cases)
    wanted = [int(h) for h in a.horizons.split(",") if h] or [h for hs in config.HORIZON_CANDIDATES.values() for h in hs]
    results = json.load(open(a.out)) if os.path.exists(a.out) else {}
    ledger = Ledger()
    for hz in wanted:
        if str(hz) in results:
            print(f"horizon {hz}: already done", flush=True)
            continue
        added = f"xs{hz}" not in cases
        c = add_horizon(cases, stocks, nifty, hz, copy=False) if added else cases
        preds = {}
        for label in ("xs", "beat"):
            spec = {"families": "all", "features": feats, "label": label, "horizon": hz, "model": "trees", "split": "", "tune": False,
                    "programme": config.PROGRAMME_VERSION, "test_years": list(config.TEST_YEARS), "lock_date": config.LOCK_DATE.isoformat(),
                    "study": "horizon_search"}
            trial = ledger.start(spec)
            t = walk_forward(c, feats, label, hz)
            r = rank_ic(t, hz)
            ledger.result(trial, r)
            preds[label] = t
            print(hz, label, "ic", r["ic"], "t", r["ic_t"], "years+", r["ic_positive_years"], "/", r["years"], flush=True)
        t = preds["xs"].merge(preds["beat"][["sym_id", "date", "p"]].rename(columns={"p": "pb"}), on=["sym_id", "date"], how="left")
        t = t.merge(c[["sym_id", "date", f"exit{hz}"]].rename(columns={f"exit{hz}": "exit"}), on=["sym_id", "date"], how="left")
        if a.preds:
            os.makedirs(a.preds, exist_ok=True)
            t.to_pickle(os.path.join(a.preds, f"h{hz}.pkl"))
        lines = build_lines(t, hz, nf_long)
        results[str(hz)] = {"ic_xs": rank_ic(preds["xs"], hz), "ic_beat": rank_ic(preds["beat"], hz), "lines": lines}
        best = {n: min(m.items(), key=lambda kv: kv[1]["calibration_gap_pts"]) for n, m in lines.items()}
        print(hz, "best ways:", {n: (k, v["calibration_gap_pts"], v["year_error_pts"], v["accuracy_pct"], v["plain_guess_pct"]) for n, (k, v) in best.items()}, flush=True)
        with open(a.out, "w") as fh:
            json.dump(results, fh, indent=1, default=str)
        if added:
            cases.drop(columns=[x for x in cases.columns if x.endswith(str(hz)) and x[:-len(str(hz))] in
                                ("rise", "fall", "beat", "big_rise", "big_fall", "usual", "ret", "raw", "exit", "xs")], inplace=True)
        del c, preds, t
    # the choice, by the rule fixed above
    choice = {}
    for bucket, hs in config.HORIZON_CANDIDATES.items():
        rows = []
        for hz in hs:
            r = results.get(str(hz))
            if not r:
                continue
            L = r["lines"]
            off = {n: min(v["calibration_gap_pts"] for v in L[n].values()) for n in ("rise", "right")}
            off["beat"] = min(min(v["calibration_gap_pts"] for v in L[n].values()) for n in ("beat_b", "beat_x"))
            rows.append((round(float(np.mean(list(off.values()))), 2), -r["ic_xs"]["ic"], hz, off))
        if rows:
            rows.sort()
            top = [x for x in rows if x[0] <= rows[0][0] + 0.3]
            top.sort(key=lambda x: x[1])
            choice[bucket] = {"horizon": top[0][2], "ranking": [{"horizon": x[2], "avg_off_by": x[0], "ic": -x[1], "off_by": x[3]} for x in rows]}
    results["_choice"] = choice
    print("choice:", json.dumps(choice), flush=True)
    with open(a.out, "w") as fh:
        json.dump(results, fh, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
