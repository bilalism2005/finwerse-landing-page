"""Well-known trading strategies as point-in-time inputs (owner 2026-12-22: "so many popular strats: research what strats
and parameters to use"). Only those not already covered by training/features.py. Every value on a date uses prices up
to that date only. Pure numpy/pandas.

  st_mom_12_1     12-month return skipping the last month (Jegadeesh & Titman 1993; the classic momentum signal)
  st_rev_5        last 5 days' return (short-term reversal, Lehmann 1990 / Jegadeesh 1990)
  st_rsi2         2-day RSI (Connors' short-term mean reversion)
  st_max_ret21    biggest one-day rise in 21 days (the "lottery" effect, Bali, Cakici & Whitelaw 2011)
  st_beta126      beta to the Nifty 50 over 126 days;  st_ivol126  volatility not explained by the Nifty (Ang et al. 2006)
  st_amihud21     average |return| per rupee traded (illiquidity, Amihud 2002)
  st_obv_slope20  20-day slope of on-balance volume over average volume (accumulation)
  st_ma200_dist   close vs its 200-day average;  st_ma50_200  50-day vs 200-day average
  st_minervini    how many of Minervini's 7 trend-template price rules hold (0..7)
  st_low52_dist   close vs its 52-week low
  st_gap1         today's opening gap;  st_gaps20  share of the last 20 days that opened >2% away from the last close
  st_close_loc5   where the close sits in the day's range, 5-day average (0 = at the low, 1 = at the high)
  st_up_streak    up days in a row (negative = down days in a row)
  st_vol_trend    21-day volatility over 126-day volatility (calming down or heating up)
  sea_tom         turn of the month: the last 3 or first 3 trading days (same for every stock: kept raw)
"""
import numpy as np
import pandas as pd


def _streak(r: pd.Series) -> np.ndarray:
    s = np.sign(r.fillna(0).to_numpy())
    out = np.zeros(len(s))
    for i in range(1, len(s)):
        if s[i] > 0:
            out[i] = out[i - 1] + 1 if out[i - 1] > 0 else 1
        elif s[i] < 0:
            out[i] = out[i - 1] - 1 if out[i - 1] < 0 else -1
    return out


def strategy_frame(df: pd.DataFrame, nifty: pd.Series) -> pd.DataFrame:
    c, h, l, o, v = df.c, df.h, df.l, df.o, df.v
    r = c.pct_change()
    nr = nifty.reindex(df.index).ffill().pct_change()
    out = {}
    out["st_mom_12_1"] = c.shift(21) / c.shift(252) - 1
    out["st_rev_5"] = c / c.shift(5) - 1
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / 2, adjust=False, min_periods=2).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / 2, adjust=False, min_periods=2).mean()
    out["st_rsi2"] = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    out["st_max_ret21"] = r.rolling(21).max()
    cov = r.rolling(126).cov(nr)
    var = nr.rolling(126).var()
    beta = cov / var.replace(0, np.nan)
    out["st_beta126"] = beta
    out["st_ivol126"] = (r - beta * nr).rolling(126).std()
    out["st_amihud21"] = (r.abs() / (c * v).replace(0, np.nan)).rolling(21).mean() * 1e9
    obv = (np.sign(d.fillna(0)) * v).cumsum()
    pos = pd.Series(np.arange(len(c), dtype=float), index=c.index)
    slope = obv.rolling(20).cov(pos) / pos.rolling(20).var()
    out["st_obv_slope20"] = slope / v.rolling(20).mean().replace(0, np.nan)
    s50, s150, s200 = c.rolling(50).mean(), c.rolling(150).mean(), c.rolling(200).mean()
    hi52, lo52 = h.rolling(252, min_periods=200).max(), l.rolling(252, min_periods=200).min()
    out["st_ma200_dist"] = c / s200 - 1
    out["st_ma50_200"] = s50 / s200 - 1
    rules = [(c > s150) & (c > s200), s150 > s200, s200 > s200.shift(21), (s50 > s150) & (s50 > s200), c > s50,
             c >= 1.3 * lo52, c >= 0.75 * hi52]
    out["st_minervini"] = sum(x.astype(float) for x in rules).where(s200.notna() & lo52.notna())
    out["st_low52_dist"] = c / lo52 - 1
    gap = o / c.shift(1) - 1
    out["st_gap1"] = gap
    out["st_gaps20"] = (gap.abs() > 0.02).astype(float).rolling(20).mean()
    rng = (h - l).replace(0, np.nan)
    out["st_close_loc5"] = ((c - l) / rng).rolling(5).mean()
    out["st_up_streak"] = pd.Series(_streak(r), index=c.index)
    out["st_vol_trend"] = r.rolling(21).std() / r.rolling(126).std().replace(0, np.nan)
    month = df.index.to_period("M")
    k = pd.Series(1, index=df.index).groupby(month).cumsum()
    # weekdays left in the month from the calendar alone (no future prices; holidays ignored), so live = training
    ends = (df.index + pd.offsets.MonthEnd(0)).to_numpy().astype("datetime64[D]")
    left = pd.Series(np.busday_count(df.index.to_numpy().astype("datetime64[D]"), ends) + 1, index=df.index)
    out["sea_tom"] = ((k <= 3) | (left <= 3)).astype(float)
    return pd.DataFrame(out, index=df.index).replace([np.inf, -np.inf], np.nan)


STRATEGY_COLUMNS = ["st_mom_12_1", "st_rev_5", "st_rsi2", "st_max_ret21", "st_beta126", "st_ivol126", "st_amihud21",
                    "st_obv_slope20", "st_ma200_dist", "st_ma50_200", "st_minervini", "st_low52_dist", "st_gap1", "st_gaps20",
                    "st_close_loc5", "st_up_streak", "st_vol_trend", "sea_tom"]
