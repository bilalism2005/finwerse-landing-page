"""Technical "tail mode" helpers (spec/capabilities/batch-performance.md, Step 3, rules 7-14).

Pure functions (build_frames, compute_tail_start, ...) plus three small SELECT-only
DB helpers. Nothing here writes to the database.

Idea: instead of loading every daily candle of a stock each day, load only the
daily candles from `tail_start` onward (affected_from - BATCH_TAIL_YEARS, snapped
back to a Monday so weekly bars are whole weeks), resample weekly from that tail,
and take MONTHLY bars from a Postgres aggregation over the full history (monthly
RSI/MACD/CCI need far more than the tail to converge/warm up).
"""
import logging
import os

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

DEFAULT_TAIL_YEARS = 4.5
# The warm-up requirement is a BAR COUNT, not calendar time (spec rule 9): the weekly
# timeframe binds (~234 bars for RSI/MACD seed error <= 3e-8). A stock with long data
# gaps can have a 4.5-year window with far fewer bars (NOVARTIND: 109), so tail mode
# is used only if the tail holds at least this many weekly bars; else full history.
# NOTE: a 4.5-year window holds at most ~235 weekly bars, so the floor must sit below
# that (a floor of 260 would disable tail mode for every stock); 220 tolerates a few
# holiday-only weeks yet keeps >= ~14 bars of the 234-bar warm-up margin.
DEFAULT_TAIL_MIN_WEEKLY_BARS = 220
OHLCV = ["open", "high", "low", "close", "volume"]
CANDLE_COLUMNS = ["date"] + OHLCV
_AGG = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}


# ------------------------------------------------------------------ env knobs
def tail_mode_enabled() -> bool:
    """BATCH_TAIL_MODE: `off` forces the full-history path (kill switch). Default on."""
    return os.getenv("BATCH_TAIL_MODE", "on").strip().lower() != "off"


def tail_years() -> float:
    """BATCH_TAIL_YEARS (default 4.5). Invalid / non-positive / non-finite -> default."""
    raw = os.getenv("BATCH_TAIL_YEARS")
    if raw is None:
        return DEFAULT_TAIL_YEARS
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_TAIL_YEARS
    if not (v > 0) or v != v or v == float("inf"):
        return DEFAULT_TAIL_YEARS
    return v


def tail_min_weekly_bars() -> int:
    """TAIL_MIN_WEEKLY_BARS (default 220). Invalid / non-positive -> default."""
    raw = os.getenv("TAIL_MIN_WEEKLY_BARS")
    if raw is None:
        return DEFAULT_TAIL_MIN_WEEKLY_BARS
    try:
        v = int(float(raw))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_TAIL_MIN_WEEKLY_BARS
    return v if v > 0 else DEFAULT_TAIL_MIN_WEEKLY_BARS


# ------------------------------------------------------------------ pure logic
def count_weekly_bars(rows) -> int:
    """Weekly bars the tail slice resamples to (same resample/dropna as build_frames)."""
    if not rows:
        return 0
    return len(candles_to_indexed_df(rows).resample("W").agg(_AGG).dropna())


def tail_has_enough_bars(rows, min_weekly_bars=None) -> bool:
    need = tail_min_weekly_bars() if min_weekly_bars is None else min_weekly_bars
    # Also keep >= 252 daily rows (52W-high window, Part 1 Safety): a pathologically
    # sparse stock can have enough weekly bars but too few daily rows for it.
    if len(rows) < 252:
        return False
    return count_weekly_bars(rows) >= need


# ---- ill-conditioned (near-flat) guard -------------------------------------------------
# A technical score is a function of the SIGN of (indicator - its signal line). On a
# near-flat series (liquid-fund ETFs: closes unchanged for runs of 9+ bars) RSI and its
# 9-SMA are equal up to float rounding, so (rsi - sma) is a +-1e-15 noise value whose
# sign differs between the tail and full-history paths (LIQUIDIETF/LIQUIDETF, 2026-11-28:
# score diff up to 24). The seed error of the two paths is ~1e-8, so any recent
# indicator/signal gap below GUARD_EPS is ill-conditioned: such a stock takes the
# full-history path (spec/capabilities/batch-performance.md rule 11a).
GUARD_EPS = 1e-6            # RSI / CCI points (scale 0-100 / ~+-200)
GUARD_MACD_EPS_REL = 1e-7   # MACD line - signal, relative to the last close
GUARD_BARS = {"D": 60, "W": 30}  # newest 30 daily dates + ~10-bar age horizon, with margin


def _gap_ill_conditioned(gap, eps) -> bool:
    """True if any recent gap value is within eps of zero (infinities are handled by the caller)."""
    v = np.asarray(pd.Series(gap).dropna(), dtype="float64")
    return bool(v.size and (np.abs(v) < eps).any())


def tail_is_ill_conditioned(rows) -> bool:
    """Cheap deterministic near-flat detector over the tail candles already loaded.

    For the daily and weekly frames (resampled exactly as build_frames does) look at
    the newest GUARD_BARS bars and flag the stock if RSI-vs-SMA, CCI-vs-SMA or
    MACD-vs-signal is within GUARD_EPS of zero (sign not robust) or CCI is non-finite
    (zero mean deviation). Only a few vectorised EWM/rolling calls on the last ~100
    bars; the real scoring math is untouched."""
    from services import scoring as sc
    df = candles_to_indexed_df(rows)
    frames = {"D": df, "W": df.resample("W").agg(_AGG).dropna()}
    cci_len = {"D": 30, "W": 60}
    for tf, f in frames.items():
        if len(f) < 20:
            continue
        n = GUARD_BARS[tf]
        close = f["close"].astype("float64")
        rsi_v = sc.rsi(close, 14)
        if _gap_ill_conditioned((rsi_v - sc.sma(rsi_v, 9)).iloc[-n:], GUARD_EPS):
            return True
        ml, ms, _ = sc.macd(close, 12, 26, 9)
        scale = abs(float(close.iloc[-1])) or 1.0
        if _gap_ill_conditioned((ml - ms).iloc[-n:], GUARD_MACD_EPS_REL * scale):
            return True
        tail_rows = n + cci_len[tf] + 9
        g = f.iloc[-tail_rows:]
        c = sc.cci(g["high"].astype("float64"), g["low"].astype("float64"), close.loc[g.index], cci_len[tf])
        if len(g) >= cci_len[tf] + 9:
            cv = c.iloc[cci_len[tf] - 1:]
            if not np.isfinite(cv.to_numpy(dtype="float64")).all():
                return True
            if _gap_ill_conditioned((cv - sc.sma(cv, 9)).iloc[-n:], GUARD_EPS):
                return True
    return False


def compute_tail_start(affected_from, years: float = DEFAULT_TAIL_YEARS):
    """tail_start = affected_from - years, snapped back to the preceding Monday
    00:00 (in the timestamp's own timezone) so every weekly bar in the window is
    a complete week (rule 8)."""
    ts = pd.Timestamp(affected_from) - pd.Timedelta(days=int(round(years * 365.25)))
    ts = ts.normalize()
    ts = ts - pd.Timedelta(days=ts.weekday())  # Monday == 0
    return ts


def candles_to_indexed_df(rows) -> pd.DataFrame:
    """rows: iterable of (date, open, high, low, close, volume). Returns the
    date-indexed, sorted, numeric frame (same cleaning the full path always did)."""
    df = pd.DataFrame(list(rows), columns=CANDLE_COLUMNS)
    for col in OHLCV:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["date"] = pd.to_datetime(df["date"])
    return df.set_index("date").sort_index()


def monthly_from_sql_rows(sql_rows, tz) -> pd.DataFrame:
    """Turn the Postgres monthly aggregate into the frame resample('ME') yields.

    sql_rows: iterable of (month_start_naive_local, open, high, low, close, volume).
    Label = month-end midnight in the same timezone as the daily index (what
    resample('ME') produces); `tz` is that index's tz (None for naive)."""
    df = pd.DataFrame(list(sql_rows), columns=["date"] + OHLCV)
    if df.empty:
        return df.assign(date=pd.to_datetime(df["date"]))
    for col in OHLCV:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    starts = pd.to_datetime(df["date"])
    if getattr(starts.dt, "tz", None) is not None:
        starts = starts.dt.tz_localize(None)
    labels = starts + pd.offsets.MonthEnd(0)
    if tz is not None:
        labels = labels.dt.tz_localize(tz)
    df["date"] = labels
    return df.dropna().sort_values("date").reset_index(drop=True)


def build_frames(rows, monthly_rows=None, tz=None):
    """Returns (df_daily, df_weekly, df_monthly), each with a plain 'date' column,
    ready for compute_historical_technical_scores.

    monthly_rows None -> full-history path: weekly AND monthly resampled from the
    daily rows (identical to the pre-tail-mode code). Otherwise `rows` is the tail
    and monthly bars come from the SQL aggregate over the full history."""
    df = candles_to_indexed_df(rows)
    df_weekly = df.resample("W").agg(_AGG).dropna()
    if monthly_rows is None:
        df_monthly = df.resample("ME").agg(_AGG).dropna().reset_index()
    else:
        df_monthly = monthly_from_sql_rows(monthly_rows, df.index.tz)
    return df.reset_index(), df_weekly.reset_index(), df_monthly


# ------------------------------------------------------------------ DB helpers (SELECT only)
def _candle_cols(models):
    c = models.StockCandle
    return [c.date, c.open, c.high, c.low, c.close, c.volume]


def load_candle_rows(db, models, symbol, since=None):
    """Daily candles as lightweight column tuples (no ORM objects), oldest first."""
    c = models.StockCandle
    q = db.query(*_candle_cols(models)).filter(c.stock_symbol == symbol, c.timeframe == "D")
    if since is not None:
        q = q.filter(c.date >= since)
    return [tuple(r) for r in q.order_by(c.date.asc()).all()]


def has_candles_before(db, models, symbol, since) -> bool:
    c = models.StockCandle
    row = db.query(c.id).filter(c.stock_symbol == symbol, c.timeframe == "D", c.date < since).first()
    return row is not None


_MONTHLY_SQL = """
SELECT date_trunc('month', "date" AT TIME ZONE current_setting('TimeZone')) AS month_start,
       (array_agg(open ORDER BY "date" ASC) FILTER (WHERE open IS NOT NULL))[1] AS open,
       max(high) AS high,
       min(low) AS low,
       (array_agg(close ORDER BY "date" DESC) FILTER (WHERE close IS NOT NULL))[1] AS close,
       sum(volume) AS volume
FROM stock_candles
WHERE stock_symbol = :symbol AND timeframe = 'D'
GROUP BY 1
ORDER BY 1
"""


def load_monthly_rows(db, symbol):
    """One row per calendar month over the stock's ENTIRE daily history, aggregated
    in Postgres (month bucketed in the session timezone, i.e. the tz the driver
    renders timestamptz values in -- what resample('ME') sees on the same data)."""
    from sqlalchemy import text
    res = db.execute(text(_MONTHLY_SQL), {"symbol": symbol})
    return [tuple(r) for r in res.fetchall()]
