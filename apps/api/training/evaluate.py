"""Walk-forward training and the measurements. Train on cases whose label window ended before the test year begins
(purge: a training label never overlaps the test period), test on that year, for each development test year."""
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from . import config


def make_model(kind: str, seed: int = 0, max_depth: int = 3, learning_rate: float = 0.05):
    if kind == "trees":
        from sklearn.ensemble import HistGradientBoostingClassifier
        return HistGradientBoostingClassifier(max_depth=max_depth, learning_rate=learning_rate, max_iter=150, min_samples_leaf=500,
                                              early_stopping=False, random_state=seed)
    if kind == "logistic":
        from sklearn.linear_model import LogisticRegression
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler
        from sklearn.impute import SimpleImputer
        return make_pipeline(SimpleImputer(strategy="median"), StandardScaler(), LogisticRegression(C=0.05, max_iter=400))
    raise ValueError(kind)


def scramble(train: pd.DataFrame, y: pd.Series, seed: int) -> pd.Series:
    """Labels shuffled among stocks of the same date: the day's market move stays, the stock-level information goes."""
    rng = np.random.default_rng(seed)
    return y.groupby(train["date"]).transform(lambda s: pd.Series(rng.permutation(s.to_numpy()), index=s.index))


def walk_forward(cases: pd.DataFrame, features: List[str], label: str, horizon: int, model: str = "trees",
                 condition: Optional[str] = None, scrambled: bool = False, seed: int = 0,
                 years=config.TEST_YEARS, tune: bool = False) -> pd.DataFrame:
    """Out-of-sample predictions for every test year. With `tune`, the tree settings are chosen from config.TUNE_GRID on
    the last year inside each training window (an inner validation year), then refit on the whole window. The rise,
    fall and beat outcomes are carried along so a relative model can also be marked on them (track record)."""
    y_col, ex = f"{label}{horizon}", f"exit{horizon}"
    if cases["date"].max() >= pd.Timestamp(config.LOCK_DATE):
        raise RuntimeError("the locked final-exam years must not be used for development")
    d = cases[cases[y_col].notna()]
    out = []
    for year in years:
        start = pd.Timestamp(year, 1, 1)
        train = d[d[ex] < start]
        test = d[(d["date"] >= start) & (d["date"] < pd.Timestamp(year + 1, 1, 1))]
        if not len(test) or not len(train):
            continue
        if len(train) > config.MAX_TRAIN_ROWS:
            train = train.sample(config.MAX_TRAIN_ROWS, random_state=seed)
        y = scramble(train, train[y_col], seed) if scrambled else train[y_col]
        # inputs that do not exist yet in this window (e.g. a 60-month reading before 2014) are left out of this fold
        usable = [f for f in features if train[f].notna().mean() > 0.01]
        keep = ["sym_id", "date", y_col, f"ret{horizon}"] + [c for c in (f"rise{horizon}", f"fall{horizon}", f"beat{horizon}", f"xs{horizon}") if c != y_col]
        names = {f"rise{horizon}": "out_rise", f"fall{horizon}": "out_fall", f"beat{horizon}": "out_beat", f"xs{horizon}": "out_xs"}
        names.update({y_col: "y", f"ret{horizon}": "ret"})          # the training label is always "y"
        t = test[keep].rename(columns=names).copy()
        if y_col in (f"rise{horizon}", f"fall{horizon}", f"beat{horizon}", f"xs{horizon}"):
            t["out_" + label] = t["y"]
        settings = {}
        if tune and model == "trees" and not condition:
            inner = pd.Timestamp(year - 1, 1, 1)
            fit_part, val_part = train[train[ex] < inner], d[(d["date"] >= inner) & (d["date"] < start) & (d[ex] < start)]
            if len(fit_part) > 20000 and len(val_part) > 2000:
                yv = val_part[y_col].to_numpy()
                inner_usable = [f for f in usable if fit_part[f].notna().mean() > 0.01]
                best = None
                for g in config.TUNE_GRID:
                    pv = np.clip(make_model(model, seed, **g).fit(fit_part[inner_usable], y.loc[fit_part.index]).predict_proba(val_part[inner_usable])[:, 1], 1e-6, 1 - 1e-6)
                    loss = -(yv * np.log(pv) + (1 - yv) * np.log(1 - pv)).mean()
                    if best is None or loss < best[0]:
                        best = (loss, g)
                settings = best[1]
        t["settings"] = str(settings)
        t["base_rate"] = float(y.mean())
        t["year"] = year
        if condition:
            t["p"] = float(y.mean())
            for value in train[condition].dropna().unique():
                a, b = (train[condition] == value).to_numpy(), (test[condition] == value).to_numpy()
                if b.sum() and a.sum() >= 5000:
                    part = [f for f in usable if train.loc[a, f].notna().mean() > 0.01]
                    m = make_model(model, seed).fit(train.loc[a, part], y[a])
                    t.loc[b, "p"] = m.predict_proba(test.loc[b, part])[:, 1]
        else:
            m = make_model(model, seed, **settings).fit(train[usable], y)
            t["p"] = m.predict_proba(test[usable])[:, 1]
        out.append(t)
    return pd.concat(out) if out else pd.DataFrame(columns=["sym_id", "date", "y", "ret", "p", "base_rate", "year"])


def _block_ci(per_day: pd.DataFrame, col: str, n: int = 600, seed: int = 1):
    q = per_day.index.to_period("Q").astype(str)
    blocks = [per_day[q == k] for k in sorted(set(q))]
    if len(blocks) < 2:
        return [float("nan"), float("nan")]
    rng = np.random.default_rng(seed)
    s = [pd.concat([blocks[i] for i in rng.integers(0, len(blocks), len(blocks))])[col].mean() for _ in range(n)]
    return [round(100 * float(np.percentile(s, 2.5)), 2), round(100 * float(np.percentile(s, 97.5)), 2)]


def rank_ic(t: pd.DataFrame, horizon: int) -> Dict[str, Any]:
    """Rank IC: the correlation, among stocks of the same date, between the score and the later return after costs;
    averaged over dates. The t-statistic uses only non-overlapping dates (one every `horizon` trading days)."""
    ic = t.groupby("date").apply(lambda g: g["p"].rank().corr(g["ret"].rank()) if len(g) > 20 else np.nan).dropna()
    step = max(1, int(np.ceil(horizon / config.SIGNAL_EVERY)))
    ind = ic.iloc[::step]
    tstat = float(ind.mean() / ind.std(ddof=1) * np.sqrt(len(ind))) if len(ind) > 2 and ind.std(ddof=1) > 0 else float("nan")
    q = t.groupby("date")["p"].rank(pct=True)
    top, bot = t[q > 0.8].groupby("date")["ret"].mean(), t[q <= 0.2].groupby("date")["ret"].mean()
    spread = (top - bot).dropna()
    by_year = ic.groupby(ic.index.year).mean()
    return {"ic": round(float(ic.mean()), 4), "ic_t": round(tstat, 2), "ic_positive_years": int((by_year > 0).sum()), "years": int(len(by_year)),
            "top_minus_bottom_pct": round(100 * float(spread.mean()), 2), "ic_by_year": {int(k): round(float(v), 3) for k, v in by_year.items()}}


def track_record(t: pd.DataFrame, outcome: str, horizon: int, years: int = config.TRACK_RECORD_YEARS, min_cases: int = 5000) -> pd.DataFrame:
    """The chance a user would be shown: for each tenth of the score (ranked within its date), the share of earlier,
    already-finished out-of-sample cases in the same tenth whose outcome came true, over the last `years` years.
    Uses only cases whose outcome was known before the date it is shown for."""
    t = t[t[outcome].notna()].copy()
    t["decile"] = np.minimum((t.groupby("date")["p"].rank(pct=True) * 10).astype(int), 9)
    lag = pd.Timedelta(days=int(horizon * 1.6) + 5)
    out = []
    for year in sorted(t["year"].unique()):
        start = pd.Timestamp(int(year), 1, 1)
        past = t[(t["date"] < start - lag) & (t["date"] >= start - pd.DateOffset(years=years) - lag)]
        if len(past) < min_cases:
            continue
        rate = past.groupby("decile")[outcome].mean()
        now = t[t["year"] == year].copy()
        now["p_tr"] = now["decile"].map(rate)
        now["base_tr"] = float(past[outcome].mean())
        out.append(now)
    return pd.concat(out) if out else pd.DataFrame()


def judge_probability(t: pd.DataFrame, outcome: str, horizon: int) -> Dict[str, Any]:
    """Accuracy and calibration of the track-record chance, against plain guessing with the same trailing share."""
    tr = track_record(t, outcome, horizon)
    if tr.empty:
        return {}
    y, p, g = tr[outcome].to_numpy(), tr["p_tr"].to_numpy(), tr["base_tr"].to_numpy()
    acc = float(((p >= 0.5) == (y == 1)).mean())
    guess = float(((g >= 0.5) == (y == 1)).mean())
    cal = calibration(np.clip(p, 1e-6, 1 - 1e-6), y)
    ll = lambda q: float(-(y * np.log(np.clip(q, 1e-6, 1 - 1e-6)) + (1 - y) * np.log(1 - np.clip(q, 1e-6, 1 - 1e-6))).mean())  # noqa: E731
    return {"accuracy_pct": round(100 * acc, 1), "guess_pct": round(100 * guess, 1), "calibration_gap_pts": cal["calibration_gap_pts"],
            "logloss_gain_pct": round(100 * (ll(g) - ll(p)) / ll(g), 2), "cases": int(len(tr)),
            "lowest_tenth_pct": round(100 * float(tr.loc[tr["decile"] == 0, outcome].mean()), 1),
            "highest_tenth_pct": round(100 * float(tr.loc[tr["decile"] == 9, outcome].mean()), 1)}


def measure(t: pd.DataFrame) -> Dict[str, Any]:
    """Same-day measures (the market's move removed): how much more often the top fifth by score did what the label
    says than all stocks that day, and its extra return; plus log-loss against plain guessing and plain accuracy."""
    if t.empty:
        return {"cases": 0}
    y = t["y"].to_numpy()
    p = np.clip(t["p"].to_numpy(), 1e-6, 1 - 1e-6)
    p0 = np.clip(t["base_rate"].to_numpy(), 1e-6, 1 - 1e-6)
    ll = lambda q: float(-(y * np.log(q) + (1 - y) * np.log(1 - q)).mean())  # noqa: E731
    top = (t.groupby("date")["p"].rank(pct=True) > 0.8).to_numpy()
    day = t.groupby("date")[["y", "ret"]].transform("mean")
    per = pd.DataFrame({"d": t["date"][top], "h": (t["y"] - day["y"])[top], "r": (t["ret"] - day["ret"])[top]}).groupby("d")[["h", "r"]].mean()
    accuracy = float(((p >= 0.5) == (y == 1)).mean())
    return {
        "cases": int(len(t)), "base_pct": round(100 * float(y.mean()), 1), "top_fifth_pct": round(100 * float(y[top].mean()), 1),
        "same_day_pts": round(100 * float(per["h"].mean()), 2), "same_day_ci": _block_ci(per, "h"),
        "extra_return_pct": round(100 * float(per["r"].mean()), 2), "extra_return_ci": _block_ci(per, "r"),
        "logloss_gain_pct": round(100 * (ll(p0) - ll(p)) / ll(p0), 2), "accuracy_pct": round(100 * accuracy, 1),
        "by_year_pts": {int(k): round(100 * float(v), 1) for k, v in per["h"].groupby(per.index.year).mean().items()},
        "too_good": accuracy >= config.TOO_GOOD_ACCURACY,
        "guess_accuracy_pct": round(100 * float(np.maximum(y.mean(), 1 - y.mean())), 1),
        **calibration(p, y),
    }


def calibration(p: np.ndarray, y: np.ndarray, bins: int = 10) -> Dict[str, Any]:
    """When the model says about X in 100, how many really happened? Cases are grouped into 10 equal-sized groups by the
    model's number; the gap is the average distance (in points out of 100) between what it said and what happened,
    weighted by group size. 0 = perfectly calibrated."""
    order = np.argsort(p)
    groups = np.array_split(order, bins)
    rows = [(float(p[g].mean()), float(y[g].mean()), len(g)) for g in groups if len(g)]
    gap = sum(abs(a - b) * n for a, b, n in rows) / sum(n for _, _, n in rows)
    return {"calibration_gap_pts": round(100 * gap, 1),
            "calibration_table": [[round(100 * a, 1), round(100 * b, 1)] for a, b, _ in rows]}


