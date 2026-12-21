"""Second trial: rank stocks against each other on common dates. Based on the first trial.
Original header: Trial of strategies S1 (trend/momentum indicators) and S3 (momentum vs Nifty 50) at 15 and 60 trading days.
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


def extra(df):
    c, v, h, l = df.c, df.v, df.h, df.l
    r = c.pct_change()
    tv = c * v
    return pd.DataFrame({
        "x_vol21": r.rolling(21).std(), "x_vol63": r.rolling(63).std(), "x_volratio": v.rolling(21).mean() / v.rolling(252).mean(),
        "x_volshock": v / v.rolling(63).mean(), "x_turnover": np.log(tv.rolling(63).median().replace(0, np.nan)),
        "x_range": ((h - l) / c).rolling(21).mean(), "x_rev5": c / c.shift(5) - 1, "x_dd63": c / c.rolling(63).max() - 1,
        "x_low252": c / c.rolling(252).min() - 1, "x_updays": (r > 0).rolling(63).mean()}, index=df.index)

cal = nifty.index[nifty.index >= pd.Timestamp("2011-01-01")][::5]      # common signal dates
parts = []
for k, (sym, (d, a)) in enumerate(data["stocks"].items()):
    df = pd.DataFrame(a, columns=list("ohlcv"), index=pd.DatetimeIndex(d))
    df = df[(df.c > 0) & (df.h > 0) & (df.l > 0)]
    df = df[~df.index.duplicated()]
    if len(df) < 520: continue
    nf = nifty.reindex(df.index, method="ffill")
    X = pd.concat([features(df, nf), extra(df)], axis=1)
    n = len(df); c = df.c.to_numpy(); dates = df.index.to_numpy()
    med = (df.c * df.v).rolling(60).median().to_numpy()
    jump = (df.c.pct_change().abs() > 0.45).cumsum().to_numpy()
    idx = df.index.get_indexer(cal); idx = idx[idx >= 504]
    if not len(idx): continue
    base = X.iloc[idx].copy(); base["sym"] = k; base["date"] = dates[idx]
    m = med[idx]
    cost = np.where(m > 1e8, 0.0035, np.where(m > 1e7, 0.0055, 0.0105))
    for hz in H:
        ent, ex = idx + 1, idx + 1 + hz
        valid = (m >= 5e6) & (ex < n)
        e2, x2 = np.where(valid, ent, 0), np.where(valid, ex, 0)
        valid &= (jump[x2] == jump[idx - 252]) & ((dates[x2] - dates[e2]) <= np.timedelta64(hz * 2 + 10, "D"))
        base[f"ret{hz}"] = np.where(valid, c[x2] / c[e2] - 1 - cost, np.nan)
        base[f"exit{hz}"] = np.where(valid, dates[x2], np.datetime64("NaT"))
    parts.append(base)
P = pd.concat(parts, ignore_index=True).replace([np.inf, -np.inf], np.nan)
P["date"] = pd.to_datetime(P.date); assert P.date.max() < pd.Timestamp("2022-01-01")
feats = [c for c in P.columns if c[:3] in ("s1_", "s3_") or c.startswith("x_")]
P[feats] = P.groupby("date")[feats].rank(pct=True).astype("float32")      # each reading as its place among stocks that day
for hz in H:
    med_ = P.groupby("date")[f"ret{hz}"].transform("median")
    P[f"y{hz}"] = np.where(P[f"ret{hz}"].notna(), (P[f"ret{hz}"] > med_).astype(float), np.nan)
print("cases", len(P), "stocks", P.sym.nunique(), "dates", P.date.nunique(), flush=True)

def walk(hz, cols, shuffle=False, seed=0):
    d = P[P[f"y{hz}"].notna()]; rng = np.random.default_rng(seed); out = []
    for year in (2019, 2020, 2021):
        tr = d[pd.to_datetime(d[f"exit{hz}"]) < pd.Timestamp(year, 1, 1)]
        te = d[(d.date.dt.year == year)]
        if len(tr) > 300_000: tr = tr.sample(300_000, random_state=seed)
        ytr = tr[f"y{hz}"]
        if shuffle: ytr = tr.groupby("date")[f"y{hz}"].transform(lambda s: rng.permutation(s.to_numpy()))
        m = HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=150, min_samples_leaf=1000, early_stopping=False, random_state=seed)
        m.fit(tr[cols], ytr)
        t = te[["sym", "date", f"y{hz}", f"ret{hz}"]].rename(columns={f"y{hz}": "y", f"ret{hz}": "ret"})
        t["p"] = m.predict_proba(te[cols])[:, 1]; out.append(t)
    return pd.concat(out)

def measure(t):
    t = t.copy()
    t["rank"] = t.groupby("date").p.rank(pct=True)
    rows = []
    for day, g in t.groupby("date"):
        top, bot = g[g["rank"] > 0.8], g[g["rank"] <= 0.2]
        rows.append((day, top.y.mean() - g.y.mean(), top.ret.mean() - g.ret.mean(), bot.y.mean() - g.y.mean(), g.p.rank().corr(g.ret.rank())))
    r = pd.DataFrame(rows, columns=["date", "hit", "ret", "bot_hit", "ic"])
    q = r.date.dt.to_period("Q").astype(str)
    blocks = [r[q == k] for k in sorted(q.unique())]
    rng = np.random.default_rng(1)
    def ci(col):
        s = [pd.concat([blocks[i] for i in rng.integers(0, len(blocks), len(blocks))])[col].mean() for _ in range(1000)]
        return [float(np.percentile(s, 2.5)), float(np.percentile(s, 97.5))]
    by = r.groupby(r.date.dt.year).hit.mean()
    return {"top_hit_pts": 100 * r.hit.mean(), "top_hit_ci": [100 * x for x in ci("hit")], "top_ret_pct": 100 * r.ret.mean(), "top_ret_ci": [100 * x for x in ci("ret")],
            "bottom_hit_pts": 100 * r.bot_hit.mean(), "rank_ic": float(r.ic.mean()), "by_year": {int(k): round(100 * v, 1) for k, v in by.items()}}

price = [c for c in feats if not c.startswith("x_")]
results = []
for hz in H:
    mom = P[P[f"y{hz}"].notna() & (P.date.dt.year >= 2019)][["sym", "date", f"y{hz}", f"ret{hz}", "s3_ret126"]].rename(columns={f"y{hz}": "y", f"ret{hz}": "ret", "s3_ret126": "p"}).dropna(subset=["p"])
    for name, t in (("one-line rule: 6-month momentum", mom), ("model: price signals", walk(hz, price)), ("model: price, volume and risk", walk(hz, feats))):
        r = measure(t); r.update(horizon=hz, name=name); results.append(r); print(json.dumps(r), flush=True)
    for seed in (0, 1, 2):
        r = measure(walk(hz, feats, shuffle=True, seed=seed)); r.update(horizon=hz, name=f"scrambled {seed}"); results.append(r); print(json.dumps(r), flush=True)
json.dump(results, open(sys.argv[2], "w"), indent=1)
print("DONE")
