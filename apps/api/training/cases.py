"""Cases and labels. A case is one stock on one signal date D (the close of D is the last information used).

Labels (owner decisions 2026-12-22), measured from the close of D, h trading days later:
  rise  = 1 if the close is above D's close (no costs: the direction score)
  fall  = 1 if the close is below D's close
  beat  = 1 if the stock's return after costs is above the Nifty 50's return over the same dates
  big_rise / big_fall = 1 if the move is at least the stock's usual move over h days
                        (daily volatility of the last 63 sessions x sqrt(h), known at D)
  ret   = the return after costs (money figures only)
"""
import re
from typing import Dict, Iterable, Optional, Tuple

import numpy as np
import pandas as pd

from . import config
from .features import stock_condition, stock_features

LABELS = ("rise", "fall", "beat", "big_rise", "big_fall", "xs", "tup", "tdn")   # tup/tdn: touched +X% / -X% (rule 70)


def cost_of(turnover: np.ndarray) -> np.ndarray:
    out = np.full(len(turnover), config.COST_TIERS[-1][1])
    for floor, cost in reversed(config.COST_TIERS[:-1]):
        out = np.where(turnover > floor, cost, out)
    return out


def stock_frame(dates, ohlcv: np.ndarray) -> pd.DataFrame:
    df = pd.DataFrame(ohlcv, columns=list("ohlcv"), index=pd.DatetimeIndex(dates))
    df = df[(df.c > 0) & (df.h > 0) & (df.l > 0)]
    return df[~df.index.duplicated()].sort_index()


def horizon_labels(df: pd.DataFrame, nf: pd.Series, idx: np.ndarray, turnover: np.ndarray, hz: int) -> Dict[str, np.ndarray]:
    """The labels of one horizon for the cases at rows `idx` of one stock (prices `df`, Nifty `nf` on the same dates)."""
    c, d, n = df.c.to_numpy(), df.index.to_numpy(), len(df)
    seam = (df.c.pct_change().abs() > config.SPLIT_SEAM_MOVE).cumsum().to_numpy()
    vol = df.c.pct_change().rolling(config.USUAL_MOVE_DAYS).std().to_numpy()[idx]
    cost = cost_of(np.nan_to_num(turnover))
    nfa = nf.to_numpy()
    ex = idx + hz
    ok = (turnover >= config.LIQUIDITY_FLOOR_RS) & (ex < n)
    x2 = np.where(ok, ex, 0)
    ok &= (seam[x2] == seam[idx]) & ((d[x2] - d[idx]) <= np.timedelta64(int(hz * 1.6 + 15), "D"))
    raw = c[x2] / c[idx] - 1
    usual = vol * np.sqrt(hz)
    # touched +X% / -X% at some point in the next hz bars (owner 2026-12-22, rule 70): highest high and lowest low of bars
    # idx+1 .. idx+hz, against the close on the signal day. Outcomes only: never inputs.
    th = config.TOUCH_PCT.get(hz, config.TOUCH_PCT_DEFAULT)
    fh = pd.Series(df.h.to_numpy()[::-1]).rolling(hz, min_periods=hz).max().to_numpy()[::-1]
    fl = pd.Series(df.l.to_numpy()[::-1]).rolling(hz, min_periods=hz).min().to_numpy()[::-1]
    fh, fl = np.r_[fh[1:], np.nan], np.r_[fl[1:], np.nan]
    hi_n, lo_n = fh[np.clip(idx, 0, n - 1)], fl[np.clip(idx, 0, n - 1)]
    f = lambda cond: np.where(ok, cond.astype(float), np.nan)  # noqa: E731
    return {f"rise{hz}": f(raw > 0), f"fall{hz}": f(raw < 0), f"beat{hz}": f(raw - cost > nfa[x2] / nfa[idx] - 1),
            f"big_rise{hz}": f(raw >= usual), f"big_fall{hz}": f(raw <= -usual), f"usual{hz}": usual,
            f"tup{hz}": np.where(ok & ~np.isnan(hi_n), (hi_n / c[idx] - 1 >= th).astype(float), np.nan),
            f"tdn{hz}": np.where(ok & ~np.isnan(lo_n), (lo_n / c[idx] - 1 <= -th).astype(float), np.nan),
            f"mup{hz}": np.where(ok & ~np.isnan(hi_n), hi_n / c[idx] - 1, np.nan),
            f"mdn{hz}": np.where(ok & ~np.isnan(lo_n), lo_n / c[idx] - 1, np.nan),
            f"ret{hz}": np.where(ok, raw - cost, np.nan), f"raw{hz}": np.where(ok, raw, np.nan),
            f"exit{hz}": np.where(ok, d[x2], np.datetime64("NaT"))}


def add_horizon(cases: pd.DataFrame, stocks: Dict[str, Tuple], nifty: pd.Series, hz: int, copy: bool = True) -> pd.DataFrame:
    """Add one horizon's labels (and its relative label xs{hz}) to built cases, matched on symbol and date
    (in place when copy is False)."""
    cols = {}
    for sym, g in cases.groupby("symbol", sort=False):
        dates, ohlcv = stocks[sym]
        df = stock_frame(dates, ohlcv)
        idx = df.index.get_indexer(pd.DatetimeIndex(g["date"]))
        nf = nifty.reindex(df.index, method="ffill")
        lab = horizon_labels(df, nf, idx, g["turnover"].to_numpy(), hz)
        for k, v in lab.items():
            cols.setdefault(k, []).append(pd.Series(v, index=g.index))
    out = cases.copy() if copy else cases
    for k, parts in cols.items():
        out[k] = pd.concat(parts).reindex(cases.index)
    out[f"exit{hz}"] = pd.to_datetime(out[f"exit{hz}"])
    med = out.groupby("date")[f"raw{hz}"].transform("median")
    out[f"xs{hz}"] = np.where(out[f"raw{hz}"].notna(), (out[f"raw{hz}"] > med).astype(float), np.nan)
    return out


def build_cases(stocks: Dict[str, Tuple], nifty: pd.Series, calendar: pd.DatetimeIndex) -> pd.DataFrame:
    """One row per (stock, signal date on `calendar`) with all features and labels. Rows that cannot be labelled
    (window not finished, below the liquidity floor, an unadjusted split inside) keep NaN labels."""
    return finish_cases(stock_rows(stocks, nifty, calendar), nifty)


def stock_rows(stocks: Dict[str, Tuple], nifty: pd.Series, calendar: pd.DatetimeIndex, first_id: int = 0,
               min_sessions: Optional[int] = None) -> list:
    """The per-stock part of build_cases (each stock's own features and labels). The daily stage calls it on chunks
    of stocks so it never holds every stock's history at once; finish_cases then adds the cross-stock columns.
    `min_sessions` (default MIN_SESSIONS, as in training) lets the daily stage also score newer stocks (limited history)."""
    ms = config.MIN_SESSIONS if min_sessions is None else min_sessions
    parts = []
    for k, (sym, (dates, ohlcv)) in enumerate(sorted(stocks.items()), start=first_id):
        df = stock_frame(dates, ohlcv)
        if len(df) < ms + 20:
            continue
        idx = df.index.get_indexer(calendar)
        idx = idx[idx >= ms]
        if not len(idx):
            continue
        nf = nifty.reindex(df.index, method="ffill")
        X = stock_features(df, nf).iloc[idx].astype("float32")
        d = df.index.to_numpy()
        turnover = (df.c * df.v).rolling(60).median().to_numpy()[idx]
        X["symbol"] = sym
        X["sym_id"] = k
        X["date"] = d[idx]
        X["turnover"] = turnover
        for hz in config.HORIZONS:
            X[f"cond{hz}"] = stock_condition(df.c, hz)[idx]
        for hz in config.HORIZONS:
            for name, v in horizon_labels(df, nf, idx, turnover, hz).items():
                X[name] = v
        parts.append(X)
    return parts


def finish_cases(parts: list, nifty: pd.Series) -> pd.DataFrame:
    """The cross-stock part of build_cases: size group, market inputs, breadth, the relative label and conditions."""
    cases = pd.concat(parts, ignore_index=True).replace([np.inf, -np.inf], np.nan)
    cases["date"] = pd.to_datetime(cases["date"])
    # size group by traded value among the stocks of the same date (no market-cap history is stored)
    r = cases.groupby("date")["turnover"].rank(pct=True)
    cases["tier"] = np.where(r >= 0.8, "large", np.where(r >= 0.4, "mid", "small"))
    # market trend as INPUTS (owner 2026-12-22): the Nifty's moves and swings, and how many stocks are rising that day
    nr = nifty.pct_change()
    mk = pd.DataFrame({f"mkt_nifty_ret{n}": nifty / nifty.shift(n) - 1 for n in (21, 63, 126, 252)})
    mk["mkt_nifty_vol21"] = nr.rolling(21).std()
    mk["mkt_nifty_from_high"] = 1 - nifty / nifty.rolling(252, min_periods=200).max()
    cases = cases.join(mk.reindex(cases["date"]).reset_index(drop=True))
    by_day = cases.groupby("date")
    cases["mkt_breadth_63"] = by_day["mom_ret63"].transform(lambda s: (s > 0).mean())
    cases["mkt_breadth_ema"] = by_day["d_above_ema9"].transform("mean")
    cases["mkt_median_ret126"] = by_day["mom_ret126"].transform("median")
    for hz in config.HORIZONS:          # v2 relative label: beats the middle stock of the same date (the market's move removed)
        med = cases.groupby("date")[f"raw{hz}"].transform("median")
        cases[f"xs{hz}"] = np.where(cases[f"raw{hz}"].notna(), (cases[f"raw{hz}"] > med).astype(float), np.nan)
    for hz in config.HORIZONS:                                    # the Nifty 50's own condition over the same look-back
        cn = pd.Series(stock_condition(nifty, hz), index=nifty.index)
        cases[f"condn{hz}"] = cn.reindex(cases["date"]).to_numpy()
    for hz in config.HORIZONS:
        cases[f"exit{hz}"] = pd.to_datetime(cases[f"exit{hz}"])
    return cases


META_PREFIXES = LABELS + ("usual", "ret", "raw", "exit", "cond", "condn", "mup", "mdn")   # mup/mdn: biggest rise / fall in the period (rule 71)
META_PATTERN = re.compile(r"^(" + "|".join(sorted(META_PREFIXES, key=len, reverse=True)) + r")\d+$")


def meta_columns(columns=()) -> set:
    """Identity, labels and outcomes: never inputs. Matches the labels of ANY horizon (p3 adds horizons later)."""
    m = {"symbol", "sym_id", "date", "turnover", "tier"}
    for hz in config.HORIZONS:
        m |= {f"{x}{hz}" for x in META_PREFIXES}
    return m | {c for c in columns if META_PATTERN.match(c)}


def rank_features(cases: pd.DataFrame) -> pd.DataFrame:
    """v2: each stock feature becomes its place among all stocks of the same date, scaled -1..1 (same-date data only,
    so still point in time). Market-wide features keep their raw value."""
    cols = [c for c in feature_columns(cases) if not c.startswith(config.RAW_FEATURE_PREFIXES)]
    out = cases.copy()
    out[cols] = (cases.groupby("date")[cols].rank(pct=True) * 2 - 1).astype("float32")
    return out


def feature_columns(cases: pd.DataFrame, families: Iterable[str] = ()) -> list:
    from .features import family_of
    fam = set(families)
    meta = meta_columns(cases.columns)
    return [c for c in cases.columns if c not in meta and (not fam or family_of(c) in fam)]


def signal_calendar(nifty: pd.Series) -> pd.DatetimeIndex:
    idx = nifty.index[nifty.index >= pd.Timestamp(config.SIGNALS_FROM)]
    return idx[::config.SIGNAL_EVERY]
