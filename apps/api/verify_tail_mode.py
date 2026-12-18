"""Developer probe for Stage B (technical tail mode) of
spec/capabilities/batch-performance.md, rules 7-13.

Run: `venv/Scripts/python verify_tail_mode.py` from apps/api.
Fully offline: NO database, NO network. Synthetic random-walk candles only.

For each synthetic series it computes the technical scores/indicators twice with
the real scoring code (services.scoring.compute_historical_technical_scores):
  FULL: every daily candle, weekly+monthly resampled from them (the old path)
  TAIL: only daily candles >= tail_start, weekly resampled from the tail,
        monthly bars supplied as a Postgres-style per-calendar-month aggregate
        over the full history (emulated here with a pandas groupby on the local
        month; the real SQL is checked by verify_tail_mode_live.py)
and compares the newest 30 daily dates per spec rule 12.
"""
import os
import sys

os.environ.setdefault("DATABASE_URL", "postgresql://probe:probe@localhost:5432/probe")

import numpy as np
import pandas as pd

from services import tail_mode
from services.scoring import compute_historical_technical_scores

NEWEST = 30
TOL_SCORE = 1e-9
TOL_CCI = 1e-9
TOL_RSI = 1e-4
TOL_MACD_REL = 1e-6

failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


def make_series(n_days, seed, tz="UTC", gap=None, start="2005-01-03", keep_frac=None):
    """Business-day random walk. Timestamps are 00:00 IST stored as UTC (as the
    real DB holds Angel One candles) unless tz says otherwise. gap=(start_idx,
    length) removes a run of days."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(start, periods=n_days)
    if gap:
        days = days.delete(range(gap[0], min(gap[0] + gap[1], len(days))))
    if keep_frac is not None:  # sparse: randomly keep only a fraction of the business days
        keep = np.sort(rng.choice(len(days), size=int(len(days) * keep_frac), replace=False))
        days = days[keep]
    n = len(days)
    ret = rng.normal(0.0003, 0.018, n)
    close = 100 * np.exp(np.cumsum(ret))
    open_ = close * np.exp(rng.normal(0, 0.004, n))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.006, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.006, n)))
    vol = rng.integers(10_000, 5_000_000, n).astype(float)
    if tz == "UTC":
        idx = (days.tz_localize("Asia/Kolkata")).tz_convert("UTC")
    elif tz == "IST":
        idx = days.tz_localize("Asia/Kolkata")
    else:
        idx = days
    return [(idx[i].to_pydatetime(), float(open_[i]), float(high[i]), float(low[i]),
             float(close[i]), float(vol[i])) for i in range(n)]


def make_flat_series(n_days, seed, price=1000.0, tick=0.01, p_move=0.4, start="2005-01-03"):
    """Liquid-ETF-like: price quantised to a tick, ~60% of closes unchanged, tiny drift,
    some bars with zero high-low range. This is what made RSI-vs-SMA a +-1e-15 noise sign."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(start, periods=n_days)
    idx = (days.tz_localize("Asia/Kolkata")).tz_convert("UTC")
    steps = np.where(rng.random(n_days) < p_move, rng.integers(-3, 5, n_days), 0) * tick
    close = np.round(price + np.cumsum(steps) * 0.05, 2)
    high = np.round(close + np.where(rng.random(n_days) < 0.5, 0, rng.integers(0, 3, n_days) * tick), 2)
    low = np.round(close - np.where(rng.random(n_days) < 0.5, 0, rng.integers(0, 3, n_days) * tick), 2)
    return [(idx[i].to_pydatetime(), float(close[i]), float(high[i]), float(low[i]), float(close[i]),
             float(rng.integers(1, 5000))) for i in range(n_days)]


def emulate_sql_monthly(rows, tz_name):
    """What load_monthly_rows' SQL returns: per local calendar month,
    (month_start naive local, first open, max high, min low, last close, sum vol)."""
    df = pd.DataFrame(rows, columns=tail_mode.CANDLE_COLUMNS).sort_values("date")
    d = pd.to_datetime(df["date"])
    local = d.dt.tz_convert(tz_name).dt.tz_localize(None) if d.dt.tz is not None else d
    df["m"] = local.dt.to_period("M").dt.to_timestamp()
    g = df.groupby("m")
    out = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                        "close": g["close"].last(), "volume": g["volume"].sum()}).reset_index()
    return [tuple(r) for r in out.itertuples(index=False, name=None)]


def run_full(rows):
    d, w, m = tail_mode.build_frames(rows)
    return compute_historical_technical_scores(d, w, m), (d, w, m)


def run_tail(rows, affected_from, years, tz_name):
    """Mirror of the batch_processor decision: tail only if candles exist before tail_start."""
    tail_start = tail_mode.compute_tail_start(affected_from, years)
    dates = pd.to_datetime([r[0] for r in rows])
    truncated = bool((dates < tail_start).any())
    sub = [r for r in rows if pd.Timestamp(r[0]) >= tail_start]
    if truncated and (not tail_mode.tail_has_enough_bars(sub) or tail_mode.tail_is_ill_conditioned(sub)):
        truncated = False  # too few weekly bars / near-flat (ill-conditioned) -> full-history fallback
    if not truncated:
        sub, monthly = rows, None  # whole history fits in window, or fallback -> full path
    else:
        monthly = emulate_sql_monthly(rows, tz_name)
    return compute_historical_technical_scores(*tail_mode.build_frames(sub, monthly)), truncated, len(sub)


def _num(x):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else float(x)


def compare(full, tail, newest=NEWEST):
    """Rule 12 over the newest `newest` daily dates. Returns (ok, worst dict, msg)."""
    (hs_f, ind_f), (hs_t, ind_t) = full, tail
    worst = {"score": 0.0, "cci": 0.0, "rsi": 0.0, "macd_rel": 0.0}
    last_dates = [h["date"] for h in hs_f][-newest:]
    first = last_dates[0]

    f_scores = {h["date"]: h for h in hs_f}
    t_scores = {h["date"]: h for h in hs_t}
    for d in last_dates:
        if d not in t_scores:
            return False, worst, f"score row missing in tail for {d}"
        for k in ("short", "medium", "long"):
            a, b = _num(f_scores[d][k]), _num(t_scores[d][k])
            if (a is None) != (b is None):
                return False, worst, f"score None mismatch {k} {d}"
            if a is not None:
                worst["score"] = max(worst["score"], abs(a - b))
    def covering(ind, tf):
        # D: the newest dates; W/M: bars whose label >= first date (they cover the window)
        return {r["date"]: r for r in ind if r["timeframe"] == tf and r["date"] >= first}

    for tf in ("D", "W", "M"):
        f, t = covering(ind_f, tf), covering(ind_t, tf)
        if set(f) != set(t):
            return False, worst, f"indicator row presence differs for {tf}: {len(f)} vs {len(t)}"
        for d in f:
            for k in ("cci_value", "cci_sma", "cci_crossover", "rsi_value", "rsi_sma", "rsi_crossover",
                      "macd_line", "macd_signal", "macd_crossover"):
                a, b = _num(f[d][k]), _num(t[d][k])
                if (a is None) != (b is None):
                    return False, worst, f"{tf} {k} None mismatch at {d}: {a} vs {b}"
                if a is None:
                    continue
                diff = abs(a - b)
                if k.startswith("cci"):
                    worst["cci"] = max(worst["cci"], diff)
                elif k.startswith("rsi"):
                    worst["rsi"] = max(worst["rsi"], diff)
                else:
                    worst["macd_rel"] = max(worst["macd_rel"], diff)  # scaled below
    return True, worst, ""


def evaluate(label, rows, affected_back=0, years=tail_mode.DEFAULT_TAIL_YEARS, tz_name="UTC",
             expect_truncated=None):
    full = run_full(rows)[0]
    last_candle = pd.Timestamp(rows[-1][0])
    affected_from = last_candle - pd.Timedelta(days=5 + affected_back)
    tail, truncated, n_loaded = run_tail(rows, affected_from, years, tz_name)
    close = rows[-1][4]
    ok, worst, msg = compare(full, tail)
    worst["macd_rel"] = worst["macd_rel"] / close
    if ok:
        ok = (worst["score"] <= TOL_SCORE and worst["cci"] <= TOL_CCI and worst["rsi"] <= TOL_RSI
              and worst["macd_rel"] <= TOL_MACD_REL)
        if not ok:
            msg = "tolerance exceeded"
    # latest score that Job A writes to stock_stores
    lf, lt = full[0][-1], tail[0][-1]
    if ok and any(abs(lf[k] - lt[k]) > TOL_SCORE for k in ("short", "medium", "long")):
        ok, msg = False, "latest stock_scores technicals differ"
    if expect_truncated is not None and truncated != expect_truncated:
        ok, msg = False, f"expected truncated={expect_truncated}, got {truncated}"
    print(f"[{'PASS' if ok else 'FAIL'}] {label:<52} path={'TAIL' if truncated else 'FULL'} "
          f"loaded={n_loaded:>5}/{len(rows):<5} score={worst['score']:.1e} cci={worst['cci']:.1e} "
          f"rsi={worst['rsi']:.1e} macd/close={worst['macd_rel']:.1e} {msg}")
    if not ok:
        failures.append(label)
    return worst, truncated


# ---------------------------------------------------------------- unit checks
def unit_checks():
    # compute_tail_start: Monday 00:00 snap
    ts = tail_mode.compute_tail_start(pd.Timestamp("2026-11-25 18:30", tz="UTC"), 4.5)
    check("tail_start is a Monday at 00:00", ts.weekday() == 0 and ts == ts.normalize())
    check("tail_start <= affected_from - 4.5y", ts <= pd.Timestamp("2026-11-25 18:30", tz="UTC") - pd.Timedelta(days=int(round(4.5 * 365.25))))
    check("tail_start within 7 days of exact window",
          (pd.Timestamp("2026-11-25 18:30", tz="UTC") - pd.Timedelta(days=int(round(4.5 * 365.25))) - ts) < pd.Timedelta(days=7))

    # env knobs
    for k in ("BATCH_TAIL_MODE", "BATCH_TAIL_YEARS"):
        os.environ.pop(k, None)
    check("BATCH_TAIL_MODE unset -> on", tail_mode.tail_mode_enabled() is True)
    for v, exp in (("off", False), ("OFF", False), (" off ", False), ("on", True), ("junk", True)):
        os.environ["BATCH_TAIL_MODE"] = v
        check(f"BATCH_TAIL_MODE={v!r} -> {exp}", tail_mode.tail_mode_enabled() is exp)
    os.environ.pop("BATCH_TAIL_MODE")
    check("BATCH_TAIL_YEARS unset -> 4.5", tail_mode.tail_years() == 4.5)
    for v, exp in (("4", 4.0), ("0", 4.5), ("-1", 4.5), ("abc", 4.5), ("nan", 4.5), ("inf", 4.5)):
        os.environ["BATCH_TAIL_YEARS"] = v
        check(f"BATCH_TAIL_YEARS={v!r} -> {exp}", tail_mode.tail_years() == exp)
    os.environ.pop("BATCH_TAIL_YEARS")
    os.environ.pop("TAIL_MIN_WEEKLY_BARS", None)
    check("TAIL_MIN_WEEKLY_BARS unset -> 220", tail_mode.tail_min_weekly_bars() == 220)
    for v, exp in (("300", 300), ("0", 220), ("-5", 220), ("abc", 220), ("nan", 220), ("inf", 220)):
        os.environ["TAIL_MIN_WEEKLY_BARS"] = v
        check(f"TAIL_MIN_WEEKLY_BARS={v!r} -> {exp}", tail_mode.tail_min_weekly_bars() == exp)
    os.environ.pop("TAIL_MIN_WEEKLY_BARS")

    # monthly bars: SQL-style aggregate == resample('ME'), labels incl. partial month
    for tz in ("UTC", "IST", "naive"):
        rows = make_series(900, seed=7, tz=tz, gap=(300, 25))
        d, w, m_full = tail_mode.build_frames(rows)
        tzn = "Asia/Kolkata" if tz == "IST" else "UTC"
        if tz == "naive":
            tzn = None
        sql = emulate_sql_monthly(rows, tzn) if tzn else None
        if sql is None:  # naive: emulate with naive grouping
            df = pd.DataFrame(rows, columns=tail_mode.CANDLE_COLUMNS)
            df["m"] = pd.to_datetime(df["date"]).dt.to_period("M").dt.to_timestamp()
            g = df.groupby("m")
            sql = [tuple(r) for r in pd.DataFrame({"open": g.open.first(), "high": g.high.max(), "low": g.low.min(),
                                                  "close": g.close.last(), "volume": g.volume.sum()}).reset_index().itertuples(index=False, name=None)]
        m_sql = tail_mode.monthly_from_sql_rows(sql, d["date"].dt.tz)
        try:
            pd.testing.assert_frame_equal(m_full, m_sql, check_exact=False, rtol=1e-12)
            ok = True
        except AssertionError as e:
            ok = False
            print(e)
        check(f"monthly SQL-style bars == resample('ME') (tz={tz}, incl. labels, partial month, gap)", ok)

    # weekly from the tail: first weekly bar complete because tail_start is a Monday
    rows = make_series(2500, seed=3)
    last = pd.Timestamp(rows[-1][0])
    ts = tail_mode.compute_tail_start(last - pd.Timedelta(days=5), 4.5)
    sub = [r for r in rows if pd.Timestamp(r[0]) >= ts]
    _, w_tail, _ = tail_mode.build_frames(sub, emulate_sql_monthly(rows, "UTC"))
    _, w_full, _ = tail_mode.build_frames(rows)
    common = w_tail.merge(w_full, on="date", suffixes=("_t", "_f"))
    check("weekly bars from tail identical to full (all OHLCV, every overlapping week)",
          len(common) == len(w_tail) and all(np.allclose(common[c + "_t"], common[c + "_f"]) for c in tail_mode.OHLCV))
    # IST-labelled series: Monday candle stays in its own week
    rows_i = make_series(2500, seed=3, tz="IST")
    last_i = pd.Timestamp(rows_i[-1][0])
    ts_i = tail_mode.compute_tail_start(last_i - pd.Timedelta(days=5), 4.5)
    sub_i = [r for r in rows_i if pd.Timestamp(r[0]) >= ts_i]
    _, w_tail_i, _ = tail_mode.build_frames(sub_i, emulate_sql_monthly(rows_i, "Asia/Kolkata"))
    _, w_full_i, _ = tail_mode.build_frames(rows_i)
    common_i = w_tail_i.merge(w_full_i, on="date", suffixes=("_t", "_f"))
    check("weekly bars from tail identical to full (IST tz)",
          len(common_i) == len(w_tail_i) and all(np.allclose(common_i[c + "_t"], common_i[c + "_f"]) for c in tail_mode.OHLCV))


def main():
    print("== unit checks ==")
    unit_checks()

    print("\n== equivalence: tail vs full, newest 30 dates ==")
    cases = []
    # (label, n_days, seed, kwargs)
    for n in (60, 250, 800, 1100):
        cases.append((f"short n={n} (< window, expect FULL path)", n, 11, dict(expect_truncated=False)))
    for n, seeds in ((1500, (1, 2, 3)), (2500, (4, 5, 6)), (3500, (7, 8)), (4500, (9,))):
        for s in seeds:
            cases.append((f"long n={n} seed={s}", n, s, dict(expect_truncated=True)))
    cases.append(("long n=3000 gap 40 days mid-series", 3000, 21, dict(gap=(1500, 40), expect_truncated=True)))
    cases.append(("long n=3000 gap 15 days inside tail", 3000, 22, dict(gap=(2700, 15), expect_truncated=True)))
    cases.append(("long n=2500 caught up after 20 missed days", 2500, 23, dict(affected_back=20, expect_truncated=True)))
    cases.append(("long n=2500 IST tz", 2500, 24, dict(tz="IST", expect_truncated=True)))
    # NOVARTIND-like: ~900-day hole, few bars after it -> window has < 260 weekly bars -> FULL fallback
    cases.append(("LONG GAP 900d, 500 bars after (fallback)", 4300, 31, dict(gap=(2900, 900), expect_truncated=False)))
    cases.append(("LONG GAP 900d, 900 bars after (fallback)", 4700, 32, dict(gap=(2900, 900), expect_truncated=False)))
    cases.append(("LONG GAP 900d, 2000 bars after (tail ok)", 5800, 33, dict(gap=(2900, 900), expect_truncated=True)))
    cases.append(("sparse 35% of days, 6000 raw days (fallback)", 6000, 34, dict(keep_frac=0.35, expect_truncated=False)))
    cases.append(("sparse 60% of days, 6000 raw days (tail ok)", 6000, 35, dict(keep_frac=0.6, expect_truncated=True)))
    cases.append(("long n=2500 BATCH_TAIL_YEARS=4.0 (~208 wk < 220 floor -> fallback)", 2500, 25, dict(years=4.0, expect_truncated=False)))

    for label, n, seed, kw in cases:
        gap = kw.pop("gap", None)
        keep_frac = kw.pop("keep_frac", None)
        tz = kw.get("tz", "UTC")
        rows = make_series(n, seed, tz=tz, gap=gap, keep_frac=keep_frac)
        kw2 = dict(kw)
        kw2["tz_name"] = "Asia/Kolkata" if tz == "IST" else "UTC"
        kw2.pop("tz", None)
        evaluate(label, rows, **kw2)

    # Price adjustment (spec/capabilities/price-adjustment.md rules 16-17): a stock with an applied
    # corporate-action group is scored on the ADJUSTED series. Tail and full paths agree on that
    # series (so the full-history switch is only needed because tail mode's monthly SQL aggregation
    # reads STORED candles), and the stored (raw/adjusted mix) tail path really does differ.
    print("\n== applied stocks: adjusted series, tail vs full ==")
    from services import price_adjustment as pa_
    for n, seed, f_ in ((2500, 41, 0.1), (3500, 42, 0.5), (2500, 43, 2.0)):
        raw = make_series(n, seed)
        seam_i = n - 40
        stored = [(r[0], r[1] / f_ if i < seam_i else r[1], r[2] / f_ if i < seam_i else r[2],
                   r[3] / f_ if i < seam_i else r[3], r[4] / f_ if i < seam_i else r[4],
                   r[5] * f_ if i < seam_i else r[5]) for i, r in enumerate(raw)]   # old-basis candles before the seam
        seam_date = pd.Timestamp(stored[seam_i][0]).tz_convert("Asia/Kolkata").date()
        adjusted = pa_.adjust_candle_rows(stored, [pa_.AppliedGroup(seam_date, f_)])
        check(f"applied f={f_}: adjusted rows reproduce the always-post-basis series",
              all(abs(a_[4] - r[4]) <= 1e-9 * abs(r[4]) for a_, r in zip(adjusted, raw)))
        evaluate(f"applied stock f={f_} n={n}: adjusted series, tail == full", adjusted, expect_truncated=True)
        full_adj = run_full(adjusted)[0]
        tail_raw, _, _ = run_tail(stored, pd.Timestamp(stored[-1][0]) - pd.Timedelta(days=5), 4.5, "UTC")
        ok_raw, worst_raw, _m = compare(full_adj, tail_raw)
        check(f"applied f={f_}: the STORED-candle tail path differs from the adjusted full path (why rule 17 forces full history)",
              (not ok_raw) or worst_raw["score"] > TOL_SCORE or worst_raw["rsi"] > TOL_RSI or worst_raw["macd_rel"] > 0)

    # near-flat (liquid-ETF-like) series: tail vs full diverged before the guard (rule 11a).
    print("\n== near-flat series: must be flagged, fall back, and match exactly ==")
    n_flag = 0
    n_diverge_without_guard = 0
    for seed in range(200, 212):
        rows = make_flat_series(3000, seed, p_move=(0.15, 0.4, 0.7)[seed % 3])
        flagged = tail_mode.tail_is_ill_conditioned(
            [r for r in rows if pd.Timestamp(r[0]) >= tail_mode.compute_tail_start(pd.Timestamp(rows[-1][0]) - pd.Timedelta(days=5), 4.5)])
        n_flag += flagged
        label = f"near-flat seed={seed} p_move={(0.15, 0.4, 0.7)[seed % 3]}"
        evaluate(label, rows, expect_truncated=False if flagged else None)
        if flagged:
            continue
        check(f"{label} not flagged -> still matches (tail path)", True)
        # no-guard comparison: would the tail path have diverged?
    check(f"near-flat: guard flagged {n_flag}/12 flat series", n_flag >= 10)
    # Proof the guard is what saves them: with the guard disabled at least one flat series diverges.
    orig = tail_mode.tail_is_ill_conditioned
    tail_mode.tail_is_ill_conditioned = lambda rows: False
    try:
        for seed in range(200, 212):
            rows = make_flat_series(3000, seed, p_move=(0.15, 0.4, 0.7)[seed % 3])
            full = run_full(rows)[0]
            tail, trunc, _ = run_tail(rows, pd.Timestamp(rows[-1][0]) - pd.Timedelta(days=5), 4.5, "UTC")
            ok, worst, _m = compare(full, tail)
            if (not ok) or worst["score"] > TOL_SCORE:
                n_diverge_without_guard += 1
    finally:
        tail_mode.tail_is_ill_conditioned = orig
    check(f"near-flat: {n_diverge_without_guard}/12 series diverge WITHOUT the guard (test is meaningful)",
          n_diverge_without_guard >= 1)

    # many random series, including random lengths straddling the window
    print("\n== bulk random series (seeds 100..139, random lengths 700..3600) ==")
    rng = np.random.default_rng(2024)
    n_fail_before = len(failures)
    worst_all = {"score": 0.0, "cci": 0.0, "rsi": 0.0, "macd_rel": 0.0}
    n_tail = n_full = 0
    for s in range(100, 140):
        n = int(rng.integers(700, 3600))
        gap = (int(rng.integers(200, n - 300)), int(rng.integers(3, 40))) if s % 3 == 0 else None
        rows = make_series(n, s, gap=gap)
        full = run_full(rows)[0]
        last_candle = pd.Timestamp(rows[-1][0])
        back = int(rng.integers(0, 30))
        tail, trunc, _ = run_tail(rows, last_candle - pd.Timedelta(days=5 + back), 4.5, "UTC")
        ok, worst, msg = compare(full, tail)
        worst["macd_rel"] /= rows[-1][4]
        ok = ok and worst["score"] <= TOL_SCORE and worst["cci"] <= TOL_CCI and worst["rsi"] <= TOL_RSI \
            and worst["macd_rel"] <= TOL_MACD_REL
        for k in worst_all:
            worst_all[k] = max(worst_all[k], worst[k])
        n_tail += trunc
        n_full += (not trunc)
        if not ok:
            failures.append(f"bulk seed={s} n={n}: {msg or worst}")
            print(f"[FAIL] bulk seed={s} n={n} {msg} {worst}")
    check(f"bulk: 40 random series all within rule-12 tolerances (tail={n_tail}, full={n_full}); "
          f"worst score={worst_all['score']:.1e} cci={worst_all['cci']:.1e} rsi={worst_all['rsi']:.1e} "
          f"macd/close={worst_all['macd_rel']:.1e}", len(failures) == n_fail_before)

    print()
    if failures:
        print(f"FAILED ({len(failures)}):")
        for f in failures:
            print("  -", f)
        sys.exit(1)
    print("ALL PASS")


if __name__ == "__main__":
    main()
