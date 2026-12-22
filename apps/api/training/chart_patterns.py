"""Classic chart patterns as point-in-time inputs (owner 2026-12-22: "double top, double bottom, support resistance, cup and
handle, triangles up and down, channel breakout, flag and pole, and many more; main criteria spread and accuracy").

Method. Swing points come from a zigzag on highs and lows: a swing high is CONFIRMED only once price has fallen at least
ZIG_ATR x ATR(14) below it (and a swing low once price has risen that much), so on any date only swings that were already
visible are used. Patterns are the textbook rules (Bulkowski, Encyclopedia of Chart Patterns; Lo, Mamaysky and Wang 2000,
"Foundations of Technical Analysis", which defines head-and-shoulders, double, triple, triangle and rectangle tops and
bottoms as sequences of five swing points) applied to those confirmed swings, plus price lines (channels, flags) on
closes. A pattern becomes an input on the day its BREAKOUT happens (the close crosses its line) and stays one while price
holds beyond that line, as "bars since the breakout" (0..BRK_WINDOW, else empty). Setups (pattern formed, no breakout
yet) and continuous readings (distance to support and resistance in ATRs, touches, position in the channel, triangle
narrowing) are inputs too.

Pure numpy/pandas on one stock's OHLCV; no database, no network. Every value on a date uses data up to that date only
(tested by cutting the history, verify_chart_patterns.py)."""
from typing import Dict, List

import numpy as np
import pandas as pd

ZIG_ATR = 2.0            # swing size in ATRs
BRK_WINDOW = 20          # a breakout stays an input this many bars while price holds beyond the line
EQ_TOL = 0.04            # two tops/bottoms "level" when within 4%
LEVEL_TOL = 0.015        # support/resistance: swings within 1.5% are the same level
LOOKBACK_LEVELS = 250    # bars of swings used for support/resistance
MAX_PATTERN_BARS = 150   # a pattern older than this (first swing to breakout) is not used

BREAKOUTS = ("dbot", "dtop", "tbot", "ttop", "ihs", "hs", "asc", "desc", "sym_up", "sym_dn", "wedge_fall", "wedge_rise",
             "rect_up", "rect_dn", "chan_up", "chan_dn", "flag_bull", "flag_bear", "cup", "res", "sup")
BULLISH = ("dbot", "tbot", "ihs", "asc", "sym_up", "wedge_fall", "rect_up", "chan_up", "flag_bull", "cup", "res")


def atr(h: np.ndarray, l: np.ndarray, c: np.ndarray, n: int = 14) -> np.ndarray:
    pc = np.r_[np.nan, c[:-1]]
    tr = np.nanmax(np.c_[h - l, np.abs(h - pc), np.abs(l - pc)], axis=1)
    return pd.Series(tr).ewm(alpha=1 / n, adjust=False, min_periods=n).mean().to_numpy()


def zigzag(h: np.ndarray, l: np.ndarray, a: np.ndarray, k: float = ZIG_ATR) -> List[tuple]:
    """Swings as (bar, price, +1 high / -1 low, bar it became known). Alternating highs and lows."""
    out = []
    n = len(h)
    start = int(np.argmax(~np.isnan(a))) if np.any(~np.isnan(a)) else n
    if start >= n:
        return out
    d, ei, ev = 0, start, None
    hi_i, hi_v, lo_i, lo_v = start, h[start], start, l[start]
    for t in range(start + 1, n):
        at = a[t]
        if d == 0:                                    # first direction: whichever side moves k ATR first
            if h[t] > hi_v:
                hi_i, hi_v = t, h[t]
            if l[t] < lo_v:
                lo_i, lo_v = t, l[t]
            if hi_v - l[t] >= k * at and hi_i < t:
                out.append((hi_i, hi_v, 1, t)); d, ei, ev = -1, t, l[t]
            elif h[t] - lo_v >= k * at and lo_i < t:
                out.append((lo_i, lo_v, -1, t)); d, ei, ev = 1, t, h[t]
            continue
        if d == 1:                                    # tracking a high
            if h[t] >= ev:
                ei, ev = t, h[t]
            elif ev - l[t] >= k * at:
                out.append((ei, ev, 1, t)); d, ei, ev = -1, t, l[t]
        else:                                         # tracking a low
            if l[t] <= ev:
                ei, ev = t, l[t]
            elif h[t] - ev >= k * at:
                out.append((ei, ev, -1, t)); d, ei, ev = 1, t, h[t]
    return out


def _line(i1, p1, i2, p2):
    s = (p2 - p1) / (i2 - i1)
    return lambda t: p1 + s * (t - i1), s


def pattern_frame(df: pd.DataFrame) -> pd.DataFrame:
    """All cp_ inputs for one stock (index = df.index)."""
    h, l, c = df.h.to_numpy(float), df.l.to_numpy(float), df.c.to_numpy(float)
    n = len(c)
    a = atr(h, l, c)
    sw = zigzag(h, l, a)
    known = np.array([s[3] for s in sw], dtype=int) if sw else np.zeros(0, int)
    since = {k: np.full(n, np.nan) for k in BREAKOUTS}
    last = {k: None for k in BREAKOUTS}             # (bar, level, +1 above / -1 below) of the latest breakout
    setup = {k: np.zeros(n) for k in ("dbot", "dtop", "cup", "tri")}
    res_d, res_t, sup_d, sup_t = (np.full(n, np.nan) for _ in range(4))
    tri_comp = np.full(n, np.nan)
    p = 0                                            # swings known so far: sw[:p]
    q = 0                                            # first swing inside the support/resistance look-back
    sw_bar = np.array([x[0] for x in sw], dtype=int)
    sw_px = np.array([x[1] for x in sw], dtype=float)

    def fire(name, t, level, side):
        last[name] = (t, level, side)

    for t in range(1, n):
        while p < len(sw) and known[p] <= t:
            p += 1
        at = a[t]
        if np.isnan(at) or at <= 0:
            continue
        ct, cp_ = c[t], c[t - 1]
        S = sw[max(0, p - 7):p]                     # the last few known swings
        # ---- double / triple bottoms and tops, head and shoulders (five-swing rules)
        if len(S) >= 3:
            x1, x2, x3 = S[-3], S[-2], S[-1]
            if x1[2] == -1 and x3[2] == -1 and t - x1[0] <= MAX_PATTERN_BARS:           # L H L: double bottom
                lo = min(x1[1], x3[1])
                if abs(x3[1] - x1[1]) / lo <= EQ_TOL and x2[1] >= lo * 1.08 and x3[0] - x1[0] >= 10:
                    setup["dbot"][t] = 1.0 if ct < x2[1] else 0.0
                    if cp_ <= x2[1] < ct:
                        fire("dbot", t, x2[1], 1)
            if x1[2] == 1 and x3[2] == 1 and t - x1[0] <= MAX_PATTERN_BARS:             # H L H: double top
                hi = max(x1[1], x3[1])
                if abs(x3[1] - x1[1]) / hi <= EQ_TOL and x2[1] <= hi / 1.08 and x3[0] - x1[0] >= 10:
                    setup["dtop"][t] = 1.0 if ct > x2[1] else 0.0
                    if cp_ >= x2[1] > ct:
                        fire("dtop", t, x2[1], -1)
        if len(S) >= 5:
            y1, y2, y3, y4, y5 = S[-5:]
            if t - y1[0] <= MAX_PATTERN_BARS:
                if y1[2] == -1:                                                         # L H L H L
                    lows, highs = (y1[1], y3[1], y5[1]), (y2[1], y4[1])
                    if max(lows) / min(lows) - 1 <= EQ_TOL and cp_ <= max(highs) < ct:
                        fire("tbot", t, max(highs), 1)
                    if y3[1] < min(y1[1], y5[1]) * 0.97 and abs(y1[1] - y5[1]) / y3[1] <= 0.06:   # inverse head and shoulders
                        f, _ = _line(y2[0], y2[1], y4[0], y4[1])
                        if cp_ <= f(t - 1) and ct > f(t):
                            fire("ihs", t, f(t), 1)
                else:                                                                   # H L H L H
                    highs, lows = (y1[1], y3[1], y5[1]), (y2[1], y4[1])
                    if max(highs) / min(highs) - 1 <= EQ_TOL and cp_ >= min(lows) > ct:
                        fire("ttop", t, min(lows), -1)
                    if y3[1] > max(y1[1], y5[1]) * 1.03 and abs(y1[1] - y5[1]) / y3[1] <= 0.06:   # head and shoulders
                        f, _ = _line(y2[0], y2[1], y4[0], y4[1])
                        if cp_ >= f(t - 1) and ct < f(t):
                            fire("hs", t, f(t), -1)
        # ---- triangles, wedges and rectangles: lines through the last two swing highs and the last two swing lows
        H = [s for s in S if s[2] == 1][-2:]
        L = [s for s in S if s[2] == -1][-2:]
        if len(H) == 2 and len(L) == 2 and t - min(H[0][0], L[0][0]) <= MAX_PATTERN_BARS and min(H[1][0], L[1][0]) - max(H[0][0], L[0][0]) > -60:
            fu, su = _line(H[0][0], H[0][1], H[1][0], H[1][1])
            fl, sl = _line(L[0][0], L[0][1], L[1][0], L[1][1])
            up, dn, upp, dnp = fu(t), fl(t), fu(t - 1), fl(t - 1)
            ref = c[max(H[0][0], L[0][0])]
            flat = 0.0006 * ref                      # a line moving under 0.06% a bar counts as flat
            if up > dn:
                start_w = fu(min(H[0][0], L[0][0])) - fl(min(H[0][0], L[0][0]))
                if start_w > 0:
                    tri_comp[t] = (up - dn) / start_w
                    if su < 0 < sl or (abs(su) <= flat < sl) or (su < -flat and abs(sl) <= flat):
                        setup["tri"][t] = 1.0 if dn <= ct <= up else 0.0
                brk_up, brk_dn = cp_ <= upp and ct > up, cp_ >= dnp and ct < dn
                if abs(su) <= flat and sl > flat and brk_up:
                    fire("asc", t, up, 1)
                elif su < -flat and abs(sl) <= flat and brk_dn:
                    fire("desc", t, dn, -1)
                elif su < -flat and sl > flat:
                    if brk_up:
                        fire("sym_up", t, up, 1)
                    elif brk_dn:
                        fire("sym_dn", t, dn, -1)
                elif su < 0 and sl < su and brk_up:          # falling wedge (both down, narrowing), breaks up
                    fire("wedge_fall", t, up, 1)
                elif sl > 0 and su < sl and su > 0 and brk_dn:   # rising wedge, breaks down
                    fire("wedge_rise", t, dn, -1)
                elif abs(su) <= flat and abs(sl) <= flat:
                    if brk_up:
                        fire("rect_up", t, up, 1)
                    elif brk_dn:
                        fire("rect_dn", t, dn, -1)
        # ---- cup and handle: H0 (left rim) L (cup) H1 (right rim near H0), a shallow handle, then a close above the rim
        if len(S) >= 3 and S[-1][2] == 1 and S[-2][2] == -1 and S[-3][2] == 1:
            h0, lc, h1 = S[-3], S[-2], S[-1]
            depth = 1 - lc[1] / h0[1]
            if 0.12 <= depth <= 0.40 and h1[1] >= 0.95 * h0[1] and 30 <= h1[0] - h0[0] <= 200 and t - h1[0] >= 5:
                handle_low = l[h1[0]:t + 1].min()
                if handle_low >= h1[1] - 0.5 * (h1[1] - lc[1]) and handle_low >= 0.85 * h1[1] and t - h1[0] <= 40:
                    rim = max(h0[1], h1[1])
                    setup["cup"][t] = 1.0 if ct <= rim else 0.0
                    if cp_ <= rim < ct:
                        fire("cup", t, rim, 1)
        # ---- support and resistance from the swings of the last year, with touch counts
        while q < p and t - sw_bar[q] > LOOKBACK_LEVELS:
            q += 1
        if p > q:
            arr = sw_px[q:p]
            above, below = arr[arr > ct], arr[arr <= ct]
            if len(above):
                r = above.min()
                res_d[t] = (r - ct) / at
                res_t[t] = float((np.abs(arr / r - 1) <= LEVEL_TOL).sum())
            if len(below):
                s_ = below.max()
                sup_d[t] = (ct - s_) / at
                sup_t[t] = float((np.abs(arr / s_ - 1) <= LEVEL_TOL).sum())
            prev_above = arr[arr >= cp_]
            if len(prev_above):
                r0 = prev_above.min()
                if ct > r0 and (np.abs(arr / r0 - 1) <= LEVEL_TOL).sum() >= 2:
                    fire("res", t, r0, 1)
            prev_below = arr[arr <= cp_]
            if len(prev_below):
                s0 = prev_below.max()
                if ct < s0 and (np.abs(arr / s0 - 1) <= LEVEL_TOL).sum() >= 2:
                    fire("sup", t, s0, -1)
        # ---- days since each breakout, while price holds beyond its line
        for k, ev in last.items():
            if ev is None:
                continue
            b, lev, side = ev
            if t - b <= BRK_WINDOW and (ct - lev) * side >= 0:
                since[k][t] = float(t - b)

    out = {f"cp_{k}": since[k] for k in BREAKOUTS}
    out.update({f"cp_setup_{k}": v for k, v in setup.items()})
    out.update({"cp_res_dist": res_d, "cp_res_touch": res_t, "cp_sup_dist": sup_d, "cp_sup_touch": sup_t, "cp_tri_narrow": tri_comp})
    # ---- channels on closes: 60-bar regression of log close; flags: a strong pole then a tight pause, then a break
    lc_ = np.log(df.c)
    pos = pd.Series(np.arange(n, dtype=float), index=df.index)
    w = 60
    slope = lc_.rolling(w).cov(pos) / pos.rolling(w).var()
    fit = lc_.rolling(w).mean() + slope * (pos - pos.rolling(w).mean())
    resid = lc_ - fit
    sd = resid.rolling(w).std()
    r2 = 1 - resid.rolling(w).var() / lc_.rolling(w).var()
    z = (resid / sd).shift(0)
    zp = z.shift(1)
    chan = (r2.shift(1) >= 0.5)
    out["cp_chan_z"] = z.to_numpy()
    out["cp_chan_slope"] = (slope * 252).to_numpy()
    out["cp_chan_r2"] = r2.to_numpy()
    up_ev = (chan & (zp <= 2) & (z > 2)).to_numpy()
    dn_ev = (chan & (zp >= -2) & (z < -2)).to_numpy()
    vol = df.c.pct_change().rolling(63).std().to_numpy()
    pole = (df.c.shift(8) / df.c.shift(18) - 1).to_numpy()               # a 10-bar pole that ended 8 bars ago
    fh = df.h.rolling(7).max().shift(1).to_numpy()                       # the pause: the 7 bars before today
    fl = df.l.rolling(7).min().shift(1).to_numpy()
    strong = np.abs(pole) >= np.maximum(0.10, 3 * vol * np.sqrt(10))
    tight = (fh / fl - 1) <= 0.5 * np.abs(pole)
    bull_ev = strong & tight & (pole > 0) & (c > fh) & (np.r_[np.nan, c[:-1]] <= fh)
    bear_ev = strong & tight & (pole < 0) & (c < fl) & (np.r_[np.nan, c[:-1]] >= fl)
    for name, ev, lvl, side in (("chan_up", up_ev, None, 1), ("chan_dn", dn_ev, None, -1),
                                ("flag_bull", bull_ev, fh, 1), ("flag_bear", bear_ev, fl, -1)):
        arr = np.full(n, np.nan)
        lb, lv_ = None, None
        for t in range(n):
            if ev[t]:
                lb, lv_ = t, (lvl[t] if lvl is not None else np.exp(fit.iloc[t] + (2 if side > 0 else -2) * sd.iloc[t]))
            if lb is not None and t - lb <= BRK_WINDOW and (c[t] - lv_) * side >= 0:
                arr[t] = float(t - lb)
        out[f"cp_{name}"] = arr
    frame = pd.DataFrame(out, index=df.index)
    bull = [f"cp_{k}" for k in BULLISH]
    bear = [f"cp_{k}" for k in BREAKOUTS if k not in BULLISH]
    frame["cp_any_bull"] = frame[bull].notna().sum(axis=1).astype(float)
    frame["cp_any_bear"] = frame[bear].notna().sum(axis=1).astype(float)
    return frame


def pattern_columns() -> List[str]:
    return ([f"cp_{k}" for k in BREAKOUTS] + [f"cp_setup_{k}" for k in ("dbot", "dtop", "cup", "tri")]
            + ["cp_res_dist", "cp_res_touch", "cp_sup_dist", "cp_sup_touch", "cp_tri_narrow", "cp_chan_z", "cp_chan_slope",
               "cp_chan_r2", "cp_any_bull", "cp_any_bear"])
