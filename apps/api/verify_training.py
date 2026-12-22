"""Offline checks of the training harness (apps/api/training). No database, no network: synthetic prices.

    cd apps/api && python verify_training.py        (a Python with training/requirements.txt)

Proves: features use no future prices (recomputed on cut history they are identical); weekly and monthly bars are known
only when complete; labels are right; walk-forward training never sees a label that ends inside the test year; the
locked years are refused; the ledger records an attempt before its result; the planted leak is caught and scrambled
labels give about nothing."""
import os
import sys
import tempfile

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from training import config  # noqa: E402
from training.cases import build_cases, feature_columns, signal_calendar  # noqa: E402
from training.evaluate import measure, walk_forward  # noqa: E402
from training.features import bars, stock_features  # noqa: E402
from training.ledger import Ledger  # noqa: E402

failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


rng = np.random.default_rng(7)
days = pd.bdate_range("2009-01-01", "2021-12-31")


def synthetic(n_stocks=40, drift_signal=False):
    stocks = {}
    nifty = 10000 * np.exp(np.cumsum(rng.normal(0.0003, 0.01, len(days))))
    for i in range(n_stocks):
        r = rng.normal(0.0002, 0.02, len(days))
        c = 100 * np.exp(np.cumsum(r))
        o = c * (1 + rng.normal(0, 0.003, len(days)))
        h = np.maximum(o, c) * (1 + abs(rng.normal(0, 0.005, len(days))))
        lo = np.minimum(o, c) * (1 - abs(rng.normal(0, 0.005, len(days))))
        v = rng.integers(200_000, 400_000, len(days)).astype(float)
        stocks[f"S{i:02d}"] = (days.to_numpy().astype("datetime64[D]"), np.column_stack([o, h, lo, c, v]))
    return stocks, pd.Series(nifty, index=days)


stocks, nifty = synthetic()

# ---- 1. point in time: features on a date are the same when computed from history cut at that date
d, a = stocks["S00"]
full = pd.DataFrame(a, columns=list("ohlcv"), index=pd.DatetimeIndex(d))
F = stock_features(full, nifty.reindex(full.index))
worst = 0.0
for cut in (int(len(full) * 0.5), int(len(full) * 0.75)):
    part = full.iloc[:cut]
    Fp = stock_features(part, nifty.reindex(part.index))
    tail = Fp.iloc[-60:]
    diff = (tail - F.loc[tail.index]).abs().max().max()
    worst = max(worst, float(np.nan_to_num(diff)))
check(f"every feature recomputed from cut history equals the full-history value (largest difference {worst:.2e})", worst <= 1e-9)

# ---- 2. weekly and monthly bars become known on their last trading day only
wk = bars(full, "W-FRI")
check("a weekly bar is dated on the last trading day of its week", all(full.loc[:t].index[-1] == t for t in wk.index[:20]))
mo = bars(full, "M")
mid = full.index[(full.index.month == 6) & (full.index.year == 2015)][10]
known = F.loc[mid, "m_rsi"]
prev_month_end = mo.index[mo.index < mid][-1]
check("in the middle of a month the monthly reading is the last completed month's", np.isclose(known, F.loc[prev_month_end, "m_rsi"], equal_nan=True))

# ---- 3. labels
nf = nifty
cases = build_cases(stocks, nf, signal_calendar(nf))
row = cases[cases["rise15"].notna()].iloc[100]
sd, sa = stocks[row["symbol"]]
s = pd.DataFrame(sa, columns=list("ohlcv"), index=pd.DatetimeIndex(sd))
i = s.index.get_loc(row["date"])
raw = s.c.iloc[i + 15] / s.c.iloc[i] - 1
check("rise/fall compare the close 15 trading days later with the signal day's close", row["rise15"] == float(raw > 0) and row["fall15"] == float(raw < 0))
check("big rise uses the stock's usual move known at the signal date", row["big_rise15"] == float(raw >= row["usual15"]))
check("no case is dated at or after the lock date", cases["date"].max() < pd.Timestamp(config.LOCK_DATE))
feats = feature_columns(cases)
check("no label, return, exit date or condition is a feature", not any(f.startswith(("rise", "fall", "beat", "big_", "ret", "exit", "usual", "cond")) for f in feats))

# ---- 4. walk-forward never trains on a label that ends inside the test year
seen = {}
import training.evaluate as ev  # noqa: E402
orig = ev.make_model


class Spy:
    def __init__(self, inner):
        self.inner = inner

    def fit(self, X, y):
        seen.setdefault("train_index", []).append(X.index)
        self.inner.fit(X, y)
        return self

    def predict_proba(self, X):
        return self.inner.predict_proba(X)


ev.make_model = lambda kind, seed=0: Spy(orig(kind, seed))
t = walk_forward(cases, feats, "rise", 15, years=(2019,))
ev.make_model = orig
used = cases.loc[seen["train_index"][0]]
check("training rows all have their exit before the test year starts", (used["exit15"] < pd.Timestamp(2019, 1, 1)).all())
bad = cases.copy()
bad.loc[bad.index[-1], "date"] = pd.Timestamp(config.LOCK_DATE)
try:
    walk_forward(bad, feats, "rise", 15, years=(2019,))
    check("the locked years are refused", False)
except RuntimeError:
    check("the locked years are refused", True)

# ---- 5. ledger: the attempt is recorded before its result; a result without a start is refused
with tempfile.TemporaryDirectory() as tmp:
    led = Ledger(os.path.join(tmp, "l.jsonl"))
    tid = led.start({"label": "rise", "horizon": 15})
    check("starting an attempt writes a row before any result", [r["event"] for r in led.rows()] == ["start"])
    led.result(tid, {"x": 1})
    try:
        led.result("never-started", {})
        check("a result without a started attempt is refused", False)
    except RuntimeError:
        check("a result without a started attempt is refused", True)
    led.start({"label": "rise", "horizon": 15})
    led.start({"label": "fall", "horizon": 15, "check": "scrambled"})
    check("a repeat of the same spec is not a new try, and checks are not tries", led.tries() == 1)

# ---- 6. the planted leak is caught; scrambled labels give about nothing; random features give about nothing
leak = cases.copy()
leak["canary_future"] = leak["rise15"]
mc = measure(walk_forward(leak, feats + ["canary_future"], "rise", 15))
check(f"a planted leak is flagged as too good (accuracy {mc['accuracy_pct']}%)", mc["too_good"])
mr = measure(walk_forward(cases, feats, "rise", 15))
check(f"random-walk prices give no real edge (same-day {mr['same_day_pts']} points, range {mr['same_day_ci']})",
      mr["same_day_ci"][0] <= 0 <= mr["same_day_ci"][1] or abs(mr["same_day_pts"]) < 3)
check("and they are not flagged as too good", not mr["too_good"])

# ---- 7. the recent-winner choice uses only outcomes already known on that date
from datetime import timedelta  # noqa: E402
from training.combine import trailing_best  # noqa: E402
dts = pd.bdate_range("2019-01-01", "2019-12-31")[::5]
skill = {"A": pd.Series(0.01, index=dts), "B": pd.Series(np.where(dts >= pd.Timestamp("2019-07-01"), 0.5, -0.01), index=dts)}
ch = trailing_best(skill, list(dts), 15)
lag = timedelta(days=int(15 * 1.6) + 5)
first_b = min(d for d, f in ch.items() if f == "B")
check(f"a family that only starts winning on 1 Jul is chosen only after its outcomes are known (first chosen {first_b.date()})",
      first_b >= pd.Timestamp("2019-07-01") + lag)

# ---- 8. v2: per-date ranking uses only that date; the track-record chance only uses outcomes known earlier
from training.cases import rank_features  # noqa: E402
from training.evaluate import track_record  # noqa: E402
r1 = rank_features(cases)
later = cases.copy()
last_day = later["date"].max()
later.loc[later["date"] == last_day, "mom_ret63"] = 99.0
r2 = rank_features(later)
early = r1["date"] < last_day
check("changing a later date's values leaves every earlier date's ranks unchanged", np.allclose(r1.loc[early, "mom_ret63"].fillna(9), r2.loc[early, "mom_ret63"].fillna(9)))
check("market-wide features stay raw (not ranked)", (r1["mkt_nifty_ret63"].dropna() == cases["mkt_nifty_ret63"].dropna()).all())
tt = walk_forward(cases, feats, "rise", 15, years=(2017, 2018, 2019))
tt["out_rise"] = tt["y"]
spy = tt.copy()
spy.loc[spy["year"] == 2019, "out_rise"] = 1.0                     # pretend every 2019 case rose
tr_a = track_record(tt, "out_rise", 15, min_cases=500)
tr_b = track_record(spy, "out_rise", 15, min_cases=500)
check("the track record produced chances for 2019", (tr_a["year"] == 2019).any())
check("the 2019 track-record chance does not change when 2019's own outcomes change",
      np.allclose(tr_a.loc[tr_a["year"] == 2019, "p_tr"], tr_b.loc[tr_b["year"] == 2019, "p_tr"]))

# ---- 8b. p3: labels added later for another horizon are identical to the labels built with the cases
from training.cases import add_horizon  # noqa: E402
base = cases.drop(columns=[c for c in cases.columns if c.endswith("15") and not c.startswith(("cond", "condn"))])
again = add_horizon(base, stocks, nifty, 15)
same = all(np.allclose(np.nan_to_num(again[c].astype(float)), np.nan_to_num(cases[c].astype(float)))
           for c in ("rise15", "fall15", "beat15", "ret15", "raw15", "xs15"))
more = add_horizon(cases, stocks, nifty, 10)
check("adding a horizon's labels later never turns them into inputs (the input list is unchanged)", feature_columns(more) == feats)
check("labels added later for a horizon equal those built with the cases",same and (again["exit15"].fillna(pd.Timestamp(0)) == cases["exit15"].fillna(pd.Timestamp(0))).all())

# ---- 9. the final exam: refuses unknown, altered or already examined candidates and runs without approval; its shown
#         lines use only outcomes known before each exam year
import json  # noqa: E402
import pickle  # noqa: E402
from training import exam  # noqa: E402
with tempfile.TemporaryDirectory() as tmp:
    art = os.path.join(tmp, "artifacts")
    os.makedirs(art)
    reg = os.path.join(tmp, "registry.jsonl")
    spec = {"features": feats, "label": "rise", "horizon": 15, "model": "trees", "split": "", "lock_date": "2019-01-01"}
    h = exam.spec_hash(spec)
    with open(os.path.join(art, f"{h}.pkl"), "wb") as fh:
        pickle.dump({"spec": spec, "models": {"all": None}}, fh)
    with open(reg, "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"spec_hash": h, "status": "frozen_candidate", "spec": spec}) + "\n")

    def refused(fn):
        try:
            fn()
            return False
        except SystemExit:
            return True
    check("a frozen, intact candidate loads", exam.load_frozen(h, reg, art)[0] == spec)
    check("an unfrozen candidate is refused", refused(lambda: exam.load_frozen("0" * 16, reg, art)))
    bad = {**spec, "horizon": 60}
    with open(os.path.join(art, "f" * 16 + ".pkl"), "wb") as fh:
        pickle.dump({"spec": bad, "models": {}}, fh)
    with open(reg, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"spec_hash": "f" * 16, "status": "frozen_candidate", "spec": bad}) + "\n")
    check("a model file that does not match its frozen hash is refused", refused(lambda: exam.load_frozen("f" * 16, reg, art)))
    led = Ledger(os.path.join(tmp, "ledger.jsonl"))
    tid = led.start({"check": "final_exam", "exam_of": h})
    check("an exam started but never finished is refused unless resumed after a crash",
          refused(lambda: exam.examine(cases, None, None, "2019-01-01", "2020-01-01", {h: (spec, None)}, led, reg, "test")))
    led.result(tid, {"done": True})
    check("a second exam of the same candidate is refused (ledger)",
          refused(lambda: exam.examine(cases, None, None, "2019-01-01", "2020-01-01", {h: (spec, None)}, led, reg, "test", resume=True)))
    with open(reg, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"spec_hash": h, "status": "final_exam"}) + "\n")
    check("an examined candidate is refused (registry)", refused(lambda: exam.load_frozen(h, reg, art)))
    check("the exam run is refused without the owner's approval", refused(lambda: exam.main(["run", os.path.join(tmp, "x.pkl")])))
    check("the exam export is refused without the owner's approval", refused(lambda: exam.main(["export", os.path.join(tmp, "x.pkl")])))
tl = tt.merge(cases[["sym_id", "date", "exit15"]].rename(columns={"exit15": "exit"}), on=["sym_id", "date"])
for c in ("out_fall", "out_beat", "out_xs"):
    tl[c] = tl["out_rise"]
la = exam.shown_lines(tl, [2019], 15, None)
spy2 = tl.copy()
spy2.loc[spy2["year"] == 2019, "out_rise"] = 1.0
lb = exam.shown_lines(spy2, [2019], 15, None)
check("the exam's shown line for 2019 does not change when 2019's own outcomes change",
      la["rise"]["by_year"][2019]["said"] == lb["rise"]["by_year"][2019]["said"])

print()
if failures:
    print(f"{len(failures)} CHECK(S) FAILED: {failures}")
    sys.exit(1)
print("ALL CHECKS PASSED")
