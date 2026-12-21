"""Walk-forward training and the measurements. Train on cases whose label window ended before the test year begins
(purge: a training label never overlaps the test period), test on that year, for each development test year."""
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from . import config


def make_model(kind: str, seed: int = 0):
    if kind == "trees":
        from sklearn.ensemble import HistGradientBoostingClassifier
        return HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=150, min_samples_leaf=500,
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
                 years=config.TEST_YEARS) -> pd.DataFrame:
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
        t = test[["sym_id", "date", y_col, f"ret{horizon}"]].rename(columns={y_col: "y", f"ret{horizon}": "ret"}).copy()
        t["base_rate"] = float(y.mean())
        t["year"] = year
        if condition:
            t["p"] = float(y.mean())
            for value in train[condition].dropna().unique():
                a, b = (train[condition] == value).to_numpy(), (test[condition] == value).to_numpy()
                if b.sum() and a.sum() >= 5000:
                    m = make_model(model, seed).fit(train.loc[a, features], y[a])
                    t.loc[b, "p"] = m.predict_proba(test.loc[b, features])[:, 1]
        else:
            m = make_model(model, seed).fit(train[features], y)
            t["p"] = m.predict_proba(test[features])[:, 1]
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


