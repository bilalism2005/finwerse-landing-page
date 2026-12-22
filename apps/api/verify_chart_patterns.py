"""Checks for training/chart_patterns.py (offline). Run: python verify_chart_patterns.py [cache.pkl]
(with a cache: point-in-time test on real stocks and speed)."""
import sys, time
import numpy as np
import pandas as pd
from training.chart_patterns import pattern_frame, pattern_columns, zigzag, atr

fails = []
def check(name, ok):
    print(("[PASS] " if ok else "[FAIL] ") + name)
    if not ok:
        fails.append(name)

def frame(closes, spread=0.01):
    c = np.asarray(closes, float)
    idx = pd.bdate_range("2020-01-01", periods=len(c))
    return pd.DataFrame({"o": c, "h": c * (1 + spread), "l": c * (1 - spread), "c": c, "v": 1e6}, index=idx)

# a double bottom: fall to 80, rise to 92, back to 80.5, then rise through 92
seg = lambda a, b, k: list(np.linspace(a, b, k))[1:]
path = [100] + seg(100, 80, 25) + seg(80, 92, 20) + seg(92, 80.5, 20) + seg(80.5, 98, 25) + [98] * 10
df = frame(path)
f = pattern_frame(df)
brk = 65 + int(np.argmax(df.c.to_numpy()[65:] > 92 * 1.01))   # the line is the middle swing HIGH (bar high = close + 1%)
check("double bottom fires on the close through the middle high, not before", f["cp_dbot"].iloc[brk] == 0 and f["cp_dbot"].iloc[:brk].isna().all())
check("...and counts bars since the breakout while price holds above", f["cp_dbot"].iloc[brk + 3] == 3)
check("a double bottom is not a double top", f["cp_dtop"].isna().all())
# the mirror
df2 = frame([200 - x for x in path])
f2 = pattern_frame(df2)
check("the mirror image fires a double top", f2["cp_dtop"].notna().any() and f2["cp_dbot"].isna().all())
check("all listed columns exist", set(pattern_columns()) <= set(f.columns))

# point in time on a random walk: values on date t are the same when the history is cut at t
rng = np.random.default_rng(7)
rw = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, 900)))
dfr = frame(rw, 0.012)
full = pattern_frame(dfr)
ok = True
for cut in (300, 451, 600, 777, 899):
    part = pattern_frame(dfr.iloc[:cut + 1])
    a, b = full.iloc[cut].to_numpy(float), part.iloc[-1].to_numpy(float)
    same = np.allclose(np.nan_to_num(a, nan=-9e9), np.nan_to_num(b, nan=-9e9), rtol=1e-9, atol=1e-9)
    ok &= same
    if not same:
        print("  differs at", cut, [col for col, x, y in zip(full.columns, a, b) if not (x == y or (np.isnan(x) and np.isnan(y)))])
check("point in time: every value on a date is unchanged when later prices are removed (5 cut points)", ok)
check("swings alternate high and low and each is known after it happened", all(s[3] > s[0] for s in zigzag(dfr.h.values, dfr.l.values, atr(dfr.h.values, dfr.l.values, dfr.c.values)))
      and all(a[2] != b[2] for a, b in zip(zigzag(dfr.h.values, dfr.l.values, atr(dfr.h.values, dfr.l.values, dfr.c.values))[:-1], zigzag(dfr.h.values, dfr.l.values, atr(dfr.h.values, dfr.l.values, dfr.c.values))[1:])))

if len(sys.argv) > 1:
    import pickle
    from training.cases import stock_frame
    data = pickle.load(open(sys.argv[1], "rb"))
    syms = sorted(data["stocks"])[::150][:12]
    t0 = time.time()
    worst = 0
    for s in syms:
        d = stock_frame(*data["stocks"][s])
        full = pattern_frame(d)
        for cut in (len(d) // 2, (3 * len(d)) // 4):
            part = pattern_frame(d.iloc[:cut + 1]).iloc[-1].to_numpy(float)
            a = full.iloc[cut].to_numpy(float)
            diff = np.nanmax(np.abs(np.nan_to_num(a, nan=0) - np.nan_to_num(part, nan=0)))
            worst = max(worst, diff)
    per = (time.time() - t0) / (3 * len(syms))
    check(f"point in time on 12 real stocks at 2 cut points (largest difference {worst:.2e})", worst <= 1e-9)
    print(f"speed: about {per:.2f} s per stock history")
print("ALL CHECKS PASSED" if not fails else f"{len(fails)} CHECK(S) FAILED: {fails}")
sys.exit(1 if fails else 0)
