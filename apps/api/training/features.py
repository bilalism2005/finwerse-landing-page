"""Point-in-time features of one stock, by family. Every value on a date uses prices up to and including that date only;
weekly and monthly indicators are built from COMPLETED bars and become known on the bar's last trading day.
Pure pandas/numpy: no database, no network."""
from typing import Dict, List

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view


def ema(x: pd.Series, n: int) -> pd.Series:
    return x.ewm(span=n, adjust=False, min_periods=n).mean()


def rsi(c: pd.Series, n: int = 14) -> pd.Series:
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def cci(df: pd.DataFrame, n: int) -> pd.Series:
    tp = (df.h + df.l + df.c) / 3
    md = np.full(len(tp), np.nan)
    if len(tp) >= n:
        w = sliding_window_view(tp.to_numpy(), n)
        md[n - 1:] = np.abs(w - w.mean(1, keepdims=True)).mean(1)
    return (tp - tp.rolling(n).mean()) / (0.015 * pd.Series(md, index=tp.index).replace(0, np.nan))


def dmi(df: pd.DataFrame, n: int = 14):
    up, dn = df.h.diff(), -df.l.diff()
    pdm = up.where((up > dn) & (up > 0), 0.0)
    mdm = dn.where((dn > up) & (dn > 0), 0.0)
    tr = pd.concat([df.h - df.l, (df.h - df.c.shift()).abs(), (df.l - df.c.shift()).abs()], axis=1).max(axis=1)
    sm = lambda x: x.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()  # noqa: E731
    p, m = 100 * sm(pdm) / sm(tr), 100 * sm(mdm) / sm(tr)
    return p - m, sm(100 * (p - m).abs() / (p + m).replace(0, np.nan))


def since_cross(a: pd.Series, b: pd.Series) -> pd.Series:
    """Bars since `a` last crossed above `b`, while still above; NaN when below (0 = crossed on this bar)."""
    above = a > b
    crossed = above & ~above.shift(fill_value=False) & a.shift().notna() & b.shift().notna()
    pos = pd.Series(np.arange(len(a), dtype=float), index=a.index)
    return (pos - pos.where(crossed).ffill()).where(above)


def bars(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    """Completed weekly ('W-FRI') or monthly ('M') bars, indexed by the bar's LAST trading day (when it becomes known).
    The last bar is dropped while its week or month is not over (a week or month ending on a holiday is then known one
    day late), so a reading taken mid-week or mid-month is the same live as in training."""
    key = df.index.to_period(rule)
    out = df.groupby(key).agg({"o": "first", "h": "max", "l": "min", "c": "last", "v": "sum"})
    out.index = pd.DatetimeIndex(pd.Series(df.index, index=df.index).groupby(key).max().to_numpy())
    if len(out) and df.index[-1].normalize() < key[-1].end_time.normalize():
        out = out.iloc[:-1]
    return out


def _crossovers(df: pd.DataFrame, p: str) -> Dict[str, pd.Series]:
    """S1: the crossover family (owner's strategies): MACD over its signal, CCI and RSI over their averages,
    how many bars ago, the gap, and where the oscillators sit."""
    c = df.c
    macd = ema(c, 12) - ema(c, 26)
    sig = ema(macd, 9)
    r = rsi(c)
    c20, c60 = cci(df, 20), cci(df, 60)
    return {
        f"{p}_macd_since": since_cross(macd, sig), f"{p}_macd_gap": (macd - sig) / c,
        f"{p}_rsi": r, f"{p}_rsi_slope": r.diff(), f"{p}_rsi_since": since_cross(r, r.rolling(14).mean()),
        f"{p}_cci20": c20, f"{p}_cci20_slope": c20.diff(), f"{p}_cci20_since": since_cross(c20, c20.rolling(7).mean()),
        f"{p}_cci60": c60, f"{p}_cci60_since": since_cross(c60, c60.rolling(9).mean()),
    }


def _trend(df: pd.DataFrame, p: str) -> Dict[str, pd.Series]:
    c = df.c
    d, adx = dmi(df)
    return {f"{p}_dmi": d, f"{p}_adx": adx, f"{p}_adx_slope": adx.diff(),
            f"{p}_above_ema7": (c > ema(c, 7)).astype(float), f"{p}_above_ema9": (c > ema(c, 9)).astype(float)}


def stock_features(df: pd.DataFrame, nifty: pd.Series) -> pd.DataFrame:
    """All families for one stock. `df` has columns o,h,l,c,v on trading dates; `nifty` is the index close, reindexed."""
    c, h, v = df.c, df.h, df.v
    cols: Dict[str, pd.Series] = {}
    cols.update(_crossovers(df, "d"))
    cols.update(_trend(df, "d"))
    for rule, p in (("W-FRI", "w"), ("M", "m")):
        b = bars(df, rule)
        tf = pd.DataFrame({**_crossovers(b, p), **_trend(b, p)}, index=b.index)
        for k, s in tf.items():
            cols[k] = s.reindex(df.index, method="ffill")
    for n in (21, 63, 126, 252):                                                   # S3 momentum and relative strength
        r = c / c.shift(n) - 1
        cols[f"mom_ret{n}"] = r
        cols[f"mom_rel{n}"] = r - (nifty / nifty.shift(n) - 1)
    cols["hi_gap52w"] = 1 - c / h.rolling(252, min_periods=200).max()               # S4 52-week high and the size of the fall
    cols["hi_fall_1y"] = (1 - c / h.rolling(756, min_periods=250).max()).rolling(252, min_periods=100).max()
    ret = c.pct_change()
    cols["vol_21"] = ret.rolling(21).std()                                          # S5 volatility
    cols["vol_63"] = ret.rolling(63).std()
    cols["vol_updays63"] = (ret > 0).astype(float).rolling(63).mean()
    cols["brk_high60"] = (c > c.shift().rolling(60).max()).astype(float)            # S6 breakouts and volume
    cols["brk_low60"] = (c < c.shift().rolling(60).min()).astype(float)
    cols["brk_base60"] = c.rolling(60).max() / c.rolling(60).min() - 1
    cols["brk_volratio"] = v.rolling(21).mean() / v.rolling(252).mean()
    cols["brk_volshock"] = v / v.rolling(63).mean()
    cols["liq_turnover"] = np.log((c * v).rolling(63).median().replace(0, np.nan))
    o_, l_ = df.o, df.l                                                             # S7 candle patterns (fixed definitions)
    body, rng_ = (c - o_).abs(), (h - l_).replace(0, np.nan)
    upper, lower = h - np.maximum(c, o_), np.minimum(c, o_) - l_
    pc, po = c.shift(), o_.shift()
    flags = {
        "cdl_marubozu_up": (body / rng_ > 0.9) & (c > o_), "cdl_marubozu_down": (body / rng_ > 0.9) & (c < o_),
        "cdl_engulf_up": (c > o_) & (pc < po) & (c >= po) & (o_ <= pc), "cdl_engulf_down": (c < o_) & (pc > po) & (c <= po) & (o_ >= pc),
        "cdl_hammer": (lower >= 2 * body) & (upper <= 0.3 * body.clip(lower=1e-12) + 0.1 * rng_), "cdl_star": (upper >= 2 * body) & (lower <= 0.1 * rng_),
        "cdl_doji": body / rng_ < 0.1,
    }
    for k, f in flags.items():
        cols[k] = f.astype(float).rolling(3).max()                                    # seen in the last 3 sessions
    sma20, sma50 = c.rolling(20).mean(), c.rolling(50).mean()                         # S2 bounce back (oversold)
    cols["bnc_dist20"] = c / sma20 - 1
    cols["bnc_dist50"] = c / sma50 - 1
    cols["bnc_drop5"] = c / c.shift(5) - 1
    cols["bnc_rsi_low"] = (cols["d_rsi"] < 30).astype(float)
    cols["bnc_down_streak"] = (ret < 0).astype(float).groupby((ret >= 0).cumsum()).cumsum()
    out = pd.DataFrame(cols, index=df.index)
    return out


def stock_condition(close: pd.Series, look: int) -> np.ndarray:
    """Owner decision (rule 46): bullish / bearish / sideways from the stock's own price slope over the look-back."""
    r = np.log(close).diff()
    z = (np.log(close) - np.log(close.shift(look))) / (r.rolling(max(look, 20)).std() * np.sqrt(look))
    return np.where(z > 0.5, "bullish", np.where(z < -0.5, "bearish", np.where(z.notna(), "sideways", None)))


def family_of(col: str) -> str:
    if col[:2] in ("d_", "w_", "m_"):
        name = col[2:]
        if name.startswith(("dmi", "adx", "above_")):
            return "trend"
        return "crossover"
    return {"mom": "momentum", "hi": "high52w", "vol": "volatility", "brk": "breakout", "liq": "liquidity",
            "cdl": "candles", "bnc": "bounce"}[col.split("_")[0]]
