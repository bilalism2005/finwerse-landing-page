"""Trial of strategies S1 (trend/momentum indicators) and S3 (momentum vs Nifty 50) at 15 and 60 trading days.
Walk-forward on 2019-2021 only; 2022 onwards is never loaded (locked final exam)."""
import pickle, sys, json, numpy as np, pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score

data = pickle.load(open(sys.argv[1], "rb"))
nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
H = (15, 60)

def rsi(c, n):
    d = c.diff(); up = d.clip(lower=0).ewm(alpha=1/n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1/n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))

def cci(h, l, c, n):
    tp = (h + l + c) / 3; ma = tp.rolling(n).mean()
    from numpy.lib.stride_tricks import sliding_window_view
    md = np.full(len(tp), np.nan)
    if len(tp) >= n:
        w = sliding_window_view(tp.to_numpy(), n); md[n-1:] = np.abs(w - w.mean(1, keepdims=True)).mean(1)
    return (tp - ma) / (0.015 * pd.Series(md, index=tp.index).replace(0, np.nan))

def features(df, nf):
    c, h, l = df.c, df.h, df.l
    f = {}
    for n in (7, 14, 28, 70): f[f"s1_rsi{n}"] = rsi(c, n)
    for n in (14, 20, 50, 100): f[f"s1_cci{n}"] = cci(h, l, c, n)
    for a, b, s in ((12, 26, 9), (5, 35, 5), (60, 130, 45)):
        m = c.ewm(span=a, adjust=False).mean() - c.ewm(span=b, adjust=False).mean()
        f[f"s1_macd{a}"] = m / c; f[f"s1_gap{a}"] = (m - m.ewm(span=s, adjust=False).mean()) / c
    for n in (21, 63, 126, 252):
        r = c / c.shift(n) - 1; f[f"s3_ret{n}"] = r; f[f"s3_rel{n}"] = r - (nf / nf.shift(n) - 1)
    f["s3_high252"] = c / c.rolling(252).max() - 1
    return pd.DataFrame(f, index=df.index)

parts = []
for k, (sym, (d, a)) in enumerate(data["stocks"].items()):
    df = pd.DataFrame(a, columns=list("ohlcv"), index=pd.DatetimeIndex(d))
    df = df[(df.c > 0) & (df.h > 0) & (df.l > 0)]
    df = df[~df.index.duplicated()]
    if len(df) < 520: continue
    nf = nifty.reindex(df.index, method="ffill")
    X = features(df, nf)
    n = len(df); c = df.c.to_numpy(); dates = df.index.to_numpy()
    med = (df.c * df.v).rolling(60).median().to_numpy()
    jump = (df.c.pct_change().abs() > 0.45).cumsum().to_numpy()       # an unadjusted split inside a window
    idx = np.arange(504, n, 5)
    base = X.iloc[idx].copy()
    base["sym"] = k; base["date"] = dates[idx]; base["pos"] = idx
    m = med[idx]
    cost = np.where(m > 1e8, 0.0035, np.where(m > 1e7, 0.0055, 0.0105))
    ok_liq = m >= 5e6
    for hz in H:
        ent, ex = idx + 1, idx + 1 + hz
        valid = ok_liq & (ex < n)
        e2, x2 = np.where(valid, ent, 0), np.where(valid, ex, 0)
        valid &= (jump[x2] == jump[idx - 252]) & ((dates[x2] - dates[e2]) <= np.timedelta64(hz * 2 + 10, "D"))
        net = c[x2] / c[e2] - 1 - cost
        bench = nf.to_numpy()[x2] / nf.to_numpy()[e2] - 1
        base[f"profit{hz}"] = np.where(valid, (net > 0).astype(float), np.nan)
        base[f"beat{hz}"] = np.where(valid, (net > bench).astype(float), np.nan)
        base[f"exit{hz}"] = np.where(valid, dates[x2], np.datetime64("NaT"))
        base[f"canary{hz}"] = np.where(valid, c[x2] / c[e2] - 1, np.nan)
    parts.append(base)
P = pd.concat(parts, ignore_index=True).replace([np.inf, -np.inf], np.nan)
P["date"] = pd.to_datetime(P.date)
assert P.date.max() < pd.Timestamp("2022-01-01")
print("cases", len(P), "stocks", P.sym.nunique(), flush=True)

def ll(y, p):
    p = np.clip(p, 1e-6, 1 - 1e-6); return -(y * np.log(p) + (1 - y) * np.log(1 - p))

def run(strategy, target, hz, est, shuffle=False, canary=False, seed=0):
    cols = [c for c in P.columns if c.startswith(strategy.lower() + "_")]
    if canary: cols = cols + [f"canary{hz}"]
    y_col, ex = f"{target}{hz}", f"exit{hz}"
    d = P[P[y_col].notna()]
    rng = np.random.default_rng(seed); out = []
    for year in (2019, 2020, 2021):
        start, end = pd.Timestamp(year, 1, 1), pd.Timestamp(year + 1, 1, 1)
        tr = d[pd.to_datetime(d[ex]) < start]
        te = d[(d.date >= start) & (d.date < end)]
        if len(tr) > 300_000: tr = tr.sample(300_000, random_state=seed)
        ytr = tr[y_col].to_numpy()
        if shuffle:
            ytr = tr.groupby("date")[y_col].transform(lambda s: rng.permutation(s.to_numpy())).to_numpy()
        lo, hi = tr[cols].quantile(0.005), tr[cols].quantile(0.995)
        Xtr, Xte = tr[cols].clip(lo, hi, axis=1), te[cols].clip(lo, hi, axis=1)
        if est == "trees":
            m = HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=150, min_samples_leaf=1000, early_stopping=False, random_state=seed)
        else:
            med, sd = Xtr.median(), Xtr.std().replace(0, 1)
            Xtr, Xte = (Xtr.fillna(med) - med) / sd, (Xte.fillna(med) - med) / sd
            m = LogisticRegression(C=0.05, max_iter=400)
        m.fit(Xtr, ytr)
        t = te[["sym", "date", "pos", y_col]].rename(columns={y_col: "y"})
        t["p"] = m.predict_proba(Xte)[:, 1]; t["p0"] = ytr.mean(); t["year"] = year
        out.append(t)
    t = pd.concat(out)
    t = t[((t.pos - 504) // 5) % int(np.ceil(hz / 5)) == 0]      # one case per stock per horizon
    return t

def measure(t, boot=True):
    y, p, p0 = t.y.to_numpy(), t.p.to_numpy(), t.p0.to_numpy()
    a, b = ll(y, p), ll(y, p0)
    r = {"n": len(t), "all_rate": 100 * y.mean(), "gain_pct": 100 * (b.mean() - a.mean()) / b.mean(), "auc": roc_auc_score(y, p),
         "accuracy": 100 * ((p >= 0.5) == y).mean(), "always_guess": 100 * max(y.mean(), 1 - y.mean())}
    month = t.date.dt.to_period("M")
    rank = t.groupby(month).p.rank(pct=True)
    top = t[rank > 0.8]
    r["top_fifth"] = 100 * top.y.mean(); r["top_minus_all"] = r["top_fifth"] - r["all_rate"]
    r["by_year"] = {int(k): round(100 * (top[top.year == k].y.mean() - t[t.year == k].y.mean()), 1) for k in (2019, 2020, 2021)}
    if boot:
        g = pd.DataFrame({"m": month.astype(str).to_numpy(), "d": b - a, "b": b}).groupby("m")[["d", "b"]].sum().to_numpy()
        rng = np.random.default_rng(1)
        s = [100 * g[i, 0].sum() / g[i, 1].sum() for i in (rng.integers(0, len(g), (1000, len(g))))]
        r["gain_ci"] = [float(np.percentile(s, 2.5)), float(np.percentile(s, 97.5))]
    return r

results = []
for hz in H:
    for target in ("profit", "beat"):
        for strategy in ("S1", "S3"):
            for est in ("logistic", "trees"):
                r = measure(run(strategy, target, hz, est)); r.update(strategy=strategy, target=target, horizon=hz, model=est)
                results.append(r); print(json.dumps(r, default=float), flush=True)
checks = []
for hz in H:
    for target in ("profit", "beat"):
        sh = measure(run("S3", target, hz, "trees", shuffle=True))
        ca = measure(run("S3", target, hz, "trees", canary=True), boot=False)
        checks.append({"horizon": hz, "target": target, "shuffled_gain": sh["gain_pct"], "shuffled_ci": sh["gain_ci"], "shuffled_auc": sh["auc"], "canary_gain": ca["gain_pct"], "canary_auc": ca["auc"]})
        print("CHECK", json.dumps(checks[-1], default=float), flush=True)
json.dump({"results": results, "checks": checks, "cases": len(P), "stocks": int(P.sym.nunique())}, open(sys.argv[2], "w"), default=float, indent=1)
print("DONE")
