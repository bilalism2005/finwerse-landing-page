"""Point-in-time check for training/strategy_features.py (offline). Run: python verify_strategy_features.py"""
import sys
import numpy as np
import pandas as pd
from training.strategy_features import STRATEGY_COLUMNS, strategy_frame

fails = []
def check(name, ok):
    print(("[PASS] " if ok else "[FAIL] ") + name)
    if not ok:
        fails.append(name)

rng = np.random.default_rng(3)
idx = pd.bdate_range("2015-01-01", periods=800)
c = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, 800)))
o = c * np.exp(rng.normal(0, 0.01, 800))
df = pd.DataFrame({"o": o, "h": np.maximum(o, c) * 1.01, "l": np.minimum(o, c) * 0.99, "c": c, "v": rng.integers(1e5, 1e6, 800).astype(float)}, index=idx)
nifty = pd.Series(10000 * np.exp(np.cumsum(rng.normal(0, 0.01, 800))), index=idx)
full = strategy_frame(df, nifty)
check("all listed columns exist", set(STRATEGY_COLUMNS) <= set(full.columns))
ok = True
for cut in (300, 455, 640, 799):
    part = strategy_frame(df.iloc[:cut + 1], nifty.iloc[:cut + 1]).iloc[-1]
    a, b = full.iloc[cut].to_numpy(float), part.to_numpy(float)
    same = np.allclose(np.nan_to_num(a, nan=-9e9), np.nan_to_num(b, nan=-9e9), rtol=1e-7, atol=1e-9)
    if not same:
        print("  differs at", cut, [k for k, x, y in zip(full.columns, a, b) if not np.isclose(np.nan_to_num(x, nan=-9e9), np.nan_to_num(y, nan=-9e9))])
    ok &= same
check("point in time: values unchanged when later prices are removed (4 cut points)", ok)
check("turn of month marks the first and last 3 weekdays", full["sea_tom"].loc["2015-03-02"] == 1 and full["sea_tom"].loc["2015-03-16"] == 0 and full["sea_tom"].loc["2015-03-31"] == 1)
check("Minervini count is 0..7", full["st_minervini"].dropna().between(0, 7).all())
print("ALL CHECKS PASSED" if not fails else f"{len(fails)} CHECK(S) FAILED: {fails}")
sys.exit(1 if fails else 0)
