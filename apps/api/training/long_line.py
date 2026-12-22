"""The Long (170-day) "went up X in 100" line (owner 2026-12-22: make it much better). Over 8 months, whether a stock
rises is mostly whether the whole market rises, so the line is built in three parts, the way market-risk models are:

  1. the market's next-170-day move: a spread of outcomes taken from the Nifty 50's own history since 1990, either
     plain (every earlier window counts the same) or shifted by the market's state that day (trend, distance from the
     high, recent swings), fitted only on windows that finished before the test year;
  2. how the typical stock follows the market: share of stocks that rose ~ Nifty move (fitted on earlier years);
  3. the stock's place: a fixed lift per score tenth, from earlier years' out-of-sample scores.

  chance = average over the market spread of  logistic(a + b * market_move + lift[tenth])

Compared with definition B (rule 58: similar score, all earlier years) and with a ceiling that knows the market's
real move. Every number for a test year uses only data whose outcome was known before that year began.

    python -m training.long_line <cache.pkl> <preds.pkl> <nifty_long.pkl> [--out long_line.json]"""
import argparse
import json
import os
import pickle
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training.condition_stats import judge

HZ = 170
EPS = 0.01


def logit(p):
    p = np.clip(p, EPS, 1 - EPS)
    return np.log(p / (1 - p))


def sig(x):
    return 1 / (1 + np.exp(-x))


def nifty_frame(rows) -> pd.DataFrame:
    s = pd.Series({pd.Timestamp(d): v for d, v in rows}).sort_index()
    f = pd.DataFrame({"c": s})
    f["fwd"] = np.log(s.shift(-HZ) / s)
    f["exit"] = pd.Series(s.index, index=s.index).shift(-HZ)
    f["r126"] = np.log(s / s.shift(126))
    f["r252"] = np.log(s / s.shift(252))
    f["dd"] = np.log(s / s.rolling(252, min_periods=200).max())
    f["sma200"] = np.log(s / s.rolling(200).mean())
    f["vol63"] = np.log(s).diff().rolling(63).std() * np.sqrt(252)
    return f


STATE_SETS = {"momentum": ["r252"], "drawdown": ["dd"], "trend_vol": ["sma200", "vol63"],
              "all": ["r126", "r252", "dd", "sma200", "vol63"]}


def market_spread(nf: pd.DataFrame, start: pd.Timestamp, date: pd.Timestamp, feats):
    """Earlier 170-day Nifty moves (finished before `start`), optionally shifted to the state on `date` (ridge OLS)."""
    past = nf[(nf["exit"] < start)].dropna(subset=["fwd"] + (feats or []))
    past = past.iloc[::5]
    r = past["fwd"].to_numpy()
    if not feats:
        return r
    X = past[feats].to_numpy()
    mu, sd = X.mean(0), X.std(0) + 1e-9
    Z = (X - mu) / sd
    lam = len(Z) * 1.0                                   # strong shrinkage: few independent 8-month periods
    A = np.c_[np.ones(len(Z)), Z]
    reg = np.eye(A.shape[1]) * lam
    reg[0, 0] = 0
    beta = np.linalg.solve(A.T @ A + reg, A.T @ r)
    resid = r - A @ beta
    z = (nf.loc[date, feats].to_numpy(dtype=float) - mu) / sd
    if np.isnan(z).any():
        return r
    return float(beta[0] + z @ beta[1:]) + resid


def fit_link(share: pd.DataFrame):
    """logit(share of stocks that rose in a tenth on a date) = a + b * nifty move + lift[tenth] (weighted least squares)."""
    y = logit(share["s"].to_numpy())
    w = share["n"].to_numpy()
    X = np.c_[np.ones(len(share)), share["m"].to_numpy(), pd.get_dummies(share["tenth"]).to_numpy(dtype=float)[:, 1:]]
    W = np.sqrt(w)[:, None]
    coef, *_ = np.linalg.lstsq(X * W, y * W[:, 0], rcond=None)
    lift = np.r_[0.0, coef[2:]]
    return coef[0], coef[1], lift


def fit_link_beta(share: pd.DataFrame):
    """As fit_link, but each tenth follows the market with its own strength (its own b); also returns the date-level
    wander of the typical stock away from the Nifty (residuals of the date-level fit), used as extra uncertainty."""
    y = logit(share["s"].to_numpy())
    w = share["n"].to_numpy()
    D = pd.get_dummies(share["tenth"]).reindex(columns=range(10), fill_value=0).to_numpy(dtype=float)
    m = share["m"].to_numpy()
    X = np.c_[D, D * m[:, None]]
    W = np.sqrt(w)[:, None]
    coef, *_ = np.linalg.lstsq(X * W, y * W[:, 0], rcond=None)
    alpha, beta = coef[:10], coef[10:]
    fitted = X @ coef
    r = pd.DataFrame({"date": share["date"], "e": y - fitted, "w": w}).groupby("date").apply(
        lambda f: np.average(f["e"], weights=f["w"]), include_groups=False)
    return alpha, beta, r.to_numpy()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cache")
    ap.add_argument("preds")
    ap.add_argument("nifty")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    with open(a.nifty, "rb") as fh:
        nf = nifty_frame(pickle.load(fh)["nifty"])
    t = pd.read_pickle(a.preds)
    t = t[t["out_rise"].notna()].copy()
    t["tenth"] = np.minimum((t.groupby("date")["p"].rank(pct=True) * 10).astype(int), 9)
    t["ndate"] = nf.index[nf.index.searchsorted(t["date"], side="right") - 1]
    t["m"] = nf.loc[t["ndate"], "fwd"].to_numpy()
    t["exit"] = nf.loc[t["ndate"], "exit"].to_numpy()
    lag = pd.Timedelta(days=int(HZ * 1.6) + 5)
    methods = ["B", "plain"] + [f"state_{k}" for k in STATE_SETS] + ["wander", "wander_beta", "wander_beta_momentum", "steady", "longrun", "ceiling"]
    rng = np.random.default_rng(7)
    ranges = {}
    cols = {k: [] for k in methods}
    ys, years, per_year = [], [], {k: {} for k in methods}
    for year in sorted(t["year"].unique())[1:]:
        start = pd.Timestamp(int(year), 1, 1)
        past = t[t["date"] < start - lag]
        past = past[past["exit"] < start]
        now = t[t["year"] == year]
        g = past.groupby(["date", "tenth"]).agg(s=("out_rise", "mean"), n=("out_rise", "size"), m=("m", "first")).reset_index()
        a0, b0, lift = fit_link(g)
        res = {"B": now["tenth"].map(past.groupby("tenth")["out_rise"].mean()).to_numpy()}
        L = lift[now["tenth"].to_numpy()]
        res["ceiling"] = sig(a0 + b0 * now["m"].to_numpy() + L)
        for name, feats in [("plain", None)] + [(f"state_{k}", v) for k, v in STATE_SETS.items()]:
            p = np.empty(len(now))
            for d, idx in now.groupby("ndate").indices.items():
                spread = market_spread(nf, start, d, feats)
                p[idx] = sig(a0 + b0 * spread[None, :] + L[idx][:, None]).mean(1)
            res[name] = p
        # wander: the typical stock's own drift away from the Nifty, drawn from earlier dates, added to every market draw
        al, be, wand = fit_link_beta(g)
        k = now["tenth"].to_numpy()
        _, _, wand1 = fit_link_beta(g.assign(tenth=0))           # date-level wander for the one-strength model
        for name, feats, per_tenth in (("wander", None, False), ("wander_beta", None, True), ("wander_beta_momentum", ["r252"], True)):
            p = np.empty(len(now))
            ws = wand if per_tenth else wand1
            for d, idx in now.groupby("ndate").indices.items():
                spread = market_spread(nf, start, d, feats)
                ms = rng.choice(spread, 2000)
                es = rng.choice(ws, 2000)
                if per_tenth:
                    x = al[k[idx]][:, None] + be[k[idx]][:, None] * ms[None, :] + es[None, :]
                else:
                    x = a0 + b0 * ms[None, :] + L[idx][:, None] + es[None, :]
                p[idx] = sig(x).mean(1)
            res[name] = p
        # steady: one level for every date of the year (the long-run average of wander_beta), only the tenth moves it
        res["steady"] = now.assign(q=res["wander_beta"]).groupby("tenth")["q"].transform("mean").to_numpy()
        # range: the 10th-90th spread of the long-run chance over market draws (Nifty windows since 1990 + the typical
        # stock's wander); does the real share of similar stocks that rose (same date, same tenth) land inside it?
        nr_all = nf[(nf["exit"] < start)]["fwd"].dropna().iloc[::5].to_numpy()
        ms, es = rng.choice(nr_all, 4000), rng.choice(wand, 4000)
        q = sig(al[:, None] + be[:, None] * ms[None, :] + es[None, :])           # tenth x draws
        lo, hi = np.percentile(q, 10, axis=1), np.percentile(q, 90, axis=1)
        real = now.groupby(["date", "tenth"])["out_rise"].mean().reset_index()
        inside = ((real["out_rise"] >= lo[real["tenth"]]) & (real["out_rise"] <= hi[real["tenth"]])).to_numpy()
        ranges.setdefault("inside", []).extend(inside.tolist())
        ranges.setdefault("width", []).append(float(np.mean(hi - lo)))
        ranges.setdefault("by_year", {})[int(year)] = {"inside_pct": round(100 * float(inside.mean()), 1),
                                                       "range_mid_tenth": [round(100 * lo[5], 0), round(100 * hi[5], 0)]}
        # longrun: the level is the Nifty's own share of rising 170-day windows since 1990 (finished before the year);
        # the tenth lifts move each stock around it (lifts centred so their average is zero)
        nr = nf[(nf["exit"] < start)]["fwd"].dropna().iloc[::5]
        base = float((nr > 0).mean())
        res["longrun"] = sig(logit(base) + lift[k] - lift.mean())
        y = now["out_rise"].to_numpy()
        ys.append(y)
        years.append(np.full(len(y), year))
        for k in methods:
            cols[k].append(res[k])
            per_year[k][int(year)] = {"said": round(100 * float(np.nanmean(res[k])), 1), "happened": round(100 * float(y.mean()), 1)}
        print(year, {k: per_year[k][int(year)]["said"] for k in methods}, "happened", per_year["B"][int(year)]["happened"], flush=True)
    y = np.concatenate(ys)
    out = {}
    for k in methods:
        p = np.concatenate(cols[k])
        r = judge(y, p)
        ok = ~np.isnan(p)
        r["brier"] = round(float(((p[ok] - y[ok]) ** 2).mean()), 4)
        r["year_error_pts"] = round(float(np.mean([abs(v["said"] - v["happened"]) for v in per_year[k].values()])), 1)
        r["by_year"] = per_year[k]
        out[k] = r
        print(f"{k:16s} accuracy {r['accuracy_pct']}  off by {r['calibration_gap_pts']}  year error {r['year_error_pts']}  brier {r['brier']}", flush=True)
    print("plain guess (most common outcome)", round(100 * max(y.mean(), 1 - y.mean()), 1))
    out["range_10_90"] = {"inside_pct": round(100 * float(np.mean(ranges["inside"])), 1),
                          "avg_width_pts": round(100 * float(np.mean(ranges["width"])), 1), "by_year": ranges["by_year"]}
    print("range 10-90:", out["range_10_90"])
    if a.out:
        with open(a.out, "w") as fh:
            json.dump(out, fh, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
