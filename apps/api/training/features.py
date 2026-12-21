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
    sma50, sma200 = c.rolling(50).mean(), c.rolling(200).mean()                    # golden cross (50 over 200 days)
    cols["gx_since"] = since_cross(sma50, sma200)
    cols["gx_gap"] = sma50 / sma200 - 1
    cols["gx_above200"] = (c > sma200).astype(float)
    mid, sd = c.rolling(20).mean(), c.rolling(20).std()                             # Bollinger squeeze
    width = (4 * sd / mid)
    cols["bb_width_rank"] = width.rolling(120, min_periods=60).rank(pct=True)
    cols["bb_pctb"] = (c - (mid - 2 * sd)) / (4 * sd).replace(0, np.nan)
    cols["bb_squeeze_break"] = ((cols["bb_width_rank"].shift() < 0.2) & (c > mid + 2 * sd)).astype(float).rolling(5).max()
    for n in (20, 55):                                                              # Donchian / turtle breakouts
        hi, lo = h.shift().rolling(n).max(), df.l.shift().rolling(n).min()
        cols[f"dc_pos{n}"] = (c - lo) / (hi - lo).replace(0, np.nan)
        cols[f"dc_new_high{n}"] = (c > hi).astype(float).rolling(5).max()
        cols[f"dc_new_low{n}"] = (c < lo).astype(float).rolling(5).max()
    month = pd.Series(df.index.month, index=df.index).astype(float)                 # seasonality
    cols["sea_month_sin"] = np.sin(2 * np.pi * month / 12)
    cols["sea_month_cos"] = np.cos(2 * np.pi * month / 12)
    cols["sea_sep_oct"] = month.isin([9.0, 10.0]).astype(float)
    cols.update(_patterns(df))
    out = pd.DataFrame(cols, index=df.index)
    return out


def _patterns(df: pd.DataFrame) -> Dict[str, pd.Series]:
    """Chart patterns found by fixed, written rules on prices up to the date (no hand-drawing):
    double bottom / top, cup, narrowing triangle, flag after a strong move."""
    c, h, l = df.c, df.h, df.l
    out: Dict[str, pd.Series] = {}
    lo1, lo2 = l.rolling(30).min().shift(30), l.rolling(30).min()                  # two lows in the last 60 days
    peak = h.rolling(60).max()
    out["pat_double_bottom"] = (((lo2 - lo1).abs() / lo1 <= 0.03) & (peak >= 1.05 * np.maximum(lo1, lo2))
                                & (c >= 0.97 * h.rolling(30).max())).astype(float)
    hi1, hi2 = h.rolling(30).max().shift(30), h.rolling(30).max()
    trough = l.rolling(60).min()
    out["pat_double_top"] = (((hi2 - hi1).abs() / hi1 <= 0.03) & (trough <= 0.95 * np.minimum(hi1, hi2))
                             & (c <= 1.03 * l.rolling(30).min())).astype(float)
    old_hi = h.rolling(60).max().shift(60)                                           # cup: a 12-35% dip over ~4 months, back near the old high
    dip = 1 - l.rolling(120).min() / old_hi
    out["pat_cup"] = ((dip.between(0.12, 0.35)) & (c >= 0.95 * old_hi)).astype(float)
    pos = pd.Series(np.arange(len(c), dtype=float), index=c.index)
    slope = lambda s: s.rolling(40).cov(pos) / pos.rolling(40).var()  # noqa: E731  -- least-squares slope over 40 days
    hs, ls = slope(np.log(h)), slope(np.log(l))
    out["pat_triangle"] = ((hs < 0) & (ls > 0)).astype(float)
    out["pat_range_tight"] = (h.rolling(40).max() / l.rolling(40).min() - 1) / (h.rolling(120).max() / l.rolling(120).min() - 1).replace(0, np.nan)
    move = c.shift(10) / c.shift(30) - 1
    flag_range = h.rolling(10).max() / l.rolling(10).min() - 1
    out["pat_flag_up"] = ((move > 0.15) & (flag_range < 0.5 * move)).astype(float)
    out["pat_flag_down"] = ((move < -0.15) & (flag_range < 0.5 * move.abs())).astype(float)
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
            "cdl": "candles", "bnc": "bounce", "gx": "golden", "bb": "bollinger", "dc": "donchian", "sea": "season",
            "pat": "pattern", "mkt": "market"}[col.split("_")[0]]
