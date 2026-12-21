"""Developer probe for Stage 1 of spec/capabilities/price-adjustment.md.

Run: `venv/Scripts/python verify_price_adjustment.py` from apps/api.
Fully offline: NO database, NO network (the NSE client is stubbed / an httpx MockTransport).
Real fixtures: fixtures/price_adjustment_candles.json (stock_candles rows as stored) and
fixtures/price_adjustment_nse_rows.json (NSE rows), regenerated read-only by
scripts/gen_price_adjustment_fixtures.py.

Labels marked SPEC-DEVIATION pin what the spec'd rules actually produce on the real stored candles
where that differs from the status the revised spec's acceptance list names (reported as a spec
question); the matching `WIDE-TOLERANCE` check shows the gate logic itself on the real pair.
"""
import json
import math
import logging
import os
import sys
import tempfile
from datetime import date, datetime, timedelta
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", "postgresql://probe:probe@localhost:5432/probe")

import httpx
import numpy as np
import pandas as pd

from services import corporate_actions_sync as sync
from services import price_adjustment as pa
from scripts import adjustment_report, classify_instruments

HERE = os.path.dirname(os.path.abspath(__file__))
failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


def close_to(a, b, tol=1e-9):
    return abs(a - b) <= tol * max(1.0, abs(b))


# ---------------------------------------------------------------- helpers
def synth(n=60, seam_idx=30, f=0.1, seed=1, scale_volume=True, revert=False, zero_volume=False, sigma=0.01):
    """Post-seam-basis random walk; candles before seam_idx are on the old basis (price / f,
    volume x f), exactly the raw/adjusted mix the stored series holds."""
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2024-01-01", periods=n)
    base = 100 * np.exp(np.cumsum(rng.normal(0, sigma, n)))
    vol = rng.integers(80_000, 120_000, n).astype(float)
    price_scale = np.ones(n)
    vol_scale = np.ones(n)
    old = np.arange(n) < seam_idx
    price_scale[old] = 1.0 / f
    if scale_volume:
        vol_scale[old] = f
    if revert:   # price falls back to the old level right after the seam candle; volume stays on the new basis
        price_scale[np.arange(n) > seam_idx] = 1.0 / f
    close = base * price_scale
    df = pd.DataFrame({
        "open": close * 1.002, "high": close * 1.01, "low": close * 0.99, "close": close,
        "volume": vol * vol_scale,
    }, index=pd.DatetimeIndex(days, name="date"))
    if zero_volume:
        df["volume"] = 0.0
    return df


def post_basis(df, seam_idx, f):
    out = df.copy()
    for c in ("open", "high", "low", "close"):
        out.loc[out.index[:seam_idx], c] = df[c].iloc[:seam_idx] * f
    out.loc[out.index[:seam_idx], "volume"] = df["volume"].iloc[:seam_idx] / f
    return out


def row(ex_date, subject):
    r = pa.ActionRow.from_subject(ex_date, subject)
    assert r is not None, subject
    return r


def day(df, i):
    return df.index[i].date()


def status_of(ev, i=0):
    return ev.rows[i].status, ev.rows[i].reason


def has_move(df, covered=()):
    return len(pa.find_unexplained_moves(df, list(covered), scan_last=None)) > 0


# --- seam after the ex-date, and near/far price tolerance (calendar-day series so offsets are exact)
def jump_series(ratio, n=70, seam=35):
    days = pd.date_range("2024-01-01", periods=n, freq="D")
    close = np.where(np.arange(n) < seam, 100.0, 100.0 * ratio)
    return pd.DataFrame({"open": close, "high": close * 1.001, "low": close * 0.999, "close": close, "volume": 100_000.0},
                        index=pd.DatetimeIndex(days, name="date")), days[seam].date()


def eval_offset(ratio, offset, subject="Bonus 1:1"):
    d_, seam_d = jump_series(ratio)
    r_ = pa.evaluate_stock(d_, [row(seam_d - timedelta(days=offset), subject)]).rows[0]   # offset = seam - ex
    return r_




def nse_date(s):
    return datetime.strptime(s, "%d-%b-%Y").date()


# ---------------------------------------------------------------- 1. factor parsing
print("== factor parsing ==")
c = pa.classify_subject
check("Bonus 1:1 -> 0.5", close_to(c("Bonus 1:1").expected_factor, 0.5) and c("Bonus 1:1").action_type == "bonus")
check("Bonus 13:10 -> 10/23", close_to(c(" Bonus 13:10").expected_factor, 10 / 23))
check("Bonus 2:1 -> 1/3", close_to(c("Bonus 2:1").expected_factor, 1 / 3))
fv = c("Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share")
check("face value 10 -> 1 gives 0.1 / split", close_to(fv.expected_factor, 0.1) and fv.action_type == "split" and fv.adjusting)
check("face value 5 -> 2 gives 0.4", close_to(c("Face Value Split (Sub-Division) - From Rs 5/- Per Share To Rs 2/- Per Share").expected_factor, 0.4))
check("typo form 'Fv Splt Frm Rs 10 To Rs 2' -> 0.2", close_to(c("Fv Splt Frm Rs 10 To Rs 2").expected_factor, 0.2))
cons = c("Consolidation of Equity Shares From Re 1 Per Share To Rs 10 Per Share")
check("consolidation (new > old) gives a factor above 1", cons.expected_factor is not None and cons.expected_factor > 1 and close_to(cons.expected_factor, 10.0))
check("decimal face value 10 -> 2.5 = 0.25", close_to(c("Face Value Split - From Rs 10/- To Rs 2.5/-").expected_factor, 0.25))
both = c("Bonus 1:1/Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 5/- Per Share")
check("compound subject multiplies (0.5 x 0.5)", both.adjusting and close_to(both.expected_factor, 0.25))
un = c("Face Value Split (Sub-Division)")
check("split-like subject with no ratio -> quarantined unparseable_subject", un.store and un.reason == "unparseable_subject" and un.expected_factor is None)
check("Bonus Ncrps 1:116 (not equity) -> unparseable_subject", c("Bonus Ncrps 1:116").reason == "unparseable_subject")
check("Bonus 0:5 is unparseable", c("Bonus 0:5").reason == "unparseable_subject")
for s in ("Dividend - Rs 1.10 Per Share", "Annual General Meeting", " Interim Dividend - Rs 5 Per Share", "Interest Payment",
          "Annual General Meeing", "Distribution - Rs 2 Per Unit", "Extra Ordinary General Meeting", "Annual General Meeting/Dividend - Rs 3 Per Share"):
    check(f"not stored: {s.strip()!r}", not c(s).store)
for s, label in (("Demerger", "Demerger"), ("Rights 1:1 @ Premium Rs 1/-", "Rights"), ("Buy Back", "Buy Back"),
                 ("Scheme Of Arrangement", "Scheme"), ("Capital Reduction", "Capital reduction"), ("Merger/Demerger", "Merger")):
    k = c(s)
    check(f"{label} -> other / quarantined unsupported_type", k.store and k.action_type == "other" and k.reason == "unsupported_type" and k.expected_factor is None and not k.adjusting)
check("unknown price-looking subject is quarantined, never dropped", c("Something Unheard Of").reason == "unsupported_type")
check("empty subject not stored", not c("   ").store)

# ---------------------------------------------------------------- 2. adjustment math (synthetic, DB-free)
print("== adjustment math ==")
f = 0.1
raw = synth(60, 30, f)
snap = raw.copy(deep=True)
d_seam = day(raw, 30)
adj = pa.adjust_ohlcv(raw, [pa.AppliedGroup(d_seam, f)])
want = post_basis(raw, 30, f)
check("candles before seam: prices x factor, volume / factor; on/after unchanged",
      np.allclose(adj.values, want.values, rtol=1e-12))
check("candles on/after the seam are bit-identical", (adj.iloc[30:].values == raw.iloc[30:].values).all())
check("input never mutated", raw.equals(snap))
check("high >= low and low <= open/close <= high preserved",
      bool(((adj.high >= adj.low) & (adj.low <= adj.open) & (adj.open <= adj.high) & (adj.low <= adj.close) & (adj.close <= adj.high)).all()))
check("latest adjusted close equals latest stored close", adj.close.iloc[-1] == raw.close.iloc[-1])
check("no groups -> the very same object (identity, no copy)", pa.adjust_ohlcv(raw, []) is raw)
check("deterministic: same inputs, identical output", pa.adjust_ohlcv(raw, [pa.AppliedGroup(d_seam, f)]).equals(adj))
two = pa.adjust_ohlcv(raw, [pa.AppliedGroup(day(raw, 30), 0.1), pa.AppliedGroup(day(raw, 15), 0.5)])
check("two applied groups multiply for candles before both seams",
      close_to(two.close.iloc[0], raw.close.iloc[0] * 0.05) and close_to(two.close.iloc[20], raw.close.iloc[20] * 0.1)
      and two.close.iloc[40] == raw.close.iloc[40] and close_to(two.volume.iloc[0], raw.volume.iloc[0] / 0.05))
up = pa.adjust_ohlcv(raw, [pa.AppliedGroup(d_seam, 2.0)])
check("a factor above 1 works (prices x2, volume / 2 before the seam)",
      close_to(up.close.iloc[0], raw.close.iloc[0] * 2) and close_to(up.volume.iloc[0], raw.volume.iloc[0] / 2))
check("empty frame is handled", len(pa.adjust_ohlcv(raw.iloc[0:0], [pa.AppliedGroup(d_seam, f)])) == 0)

# ---------------------------------------------------------------- 3. evaluation and gates (synthetic)
print("== evaluation and gates ==")
ex = day(raw, 30)
ev = pa.evaluate_stock(raw, [row(ex, "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share")])
res = ev.rows[0]
check("clean split: applied with seam, ratios and factor", res.status == "applied" and res.seam_date == ex and close_to(res.applied_factor, 0.1)
      and abs(res.observed_price_ratio - 0.1) < 0.02 and 8 < res.observed_volume_ratio < 12)
adj = pa.adjust_ohlcv(raw, ev.applied_groups())
check("adjusted series equals the post-seam basis", np.allclose(adj.values, want.values, rtol=1e-12))
ev_again = pa.evaluate_stock(raw, [row(ex, "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share")])
check("idempotent: evaluating twice gives identical results", ev_again.rows == ev.rows)
ev_adj = pa.evaluate_stock(adj, [row(ex, "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share")])
check("evaluating an already-adjusted series gives no_seam", ev_adj.rows[0].status == "no_seam" and ev_adj.rows[0].reason == "no_matching_seam")
check("...and applies nothing (adjustment is the identity, series unchanged)", pa.adjust_ohlcv(adj, ev_adj.applied_groups()) is adj)
check("ex-date offset from the seam by 7 days still anchors on the seam (provider adjusted early)",
      pa.evaluate_stock(raw, [row(day(raw, 37), "Face Value Split - From Rs 10/- To Rs 1/-")]).rows[0].seam_date == ex)
check("seam outside the +-30 day window is not found", pa.evaluate_stock(raw, [row(day(raw, 58), "Face Value Split - From Rs 10/- To Rs 1/-")]).rows[0].status == "no_seam")

nv = synth(60, 30, f, scale_volume=False)
r = pa.evaluate_stock(nv, [row(ex, "Face Value Split - From Rs 10/- To Rs 1/-")]).rows[0]
check("volume does NOT move inversely -> still applied, ratio recorded, flagged volume_inconsistent (evidence, never a gate)",
      r.status == "applied" and r.seam_date == ex and r.volume_inconsistent and 0.5 < r.observed_volume_ratio < 2.0)
rv = synth(60, 30, f, revert=True)
r = pa.evaluate_stock(rv, [row(ex, "Face Value Split - From Rs 10/- To Rs 1/-")]).rows[0]
check("price reverts within PERSIST_CANDLES -> quarantined not_persistent", (r.status, r.reason) == ("quarantined", "not_persistent"))
short = synth(33, 30, f)
r = pa.evaluate_stock(short, [row(day(short, 30), "Face Value Split - From Rs 10/- To Rs 1/-")]).rows[0]
check("fewer than PERSIST_CANDLES candles after the seam -> awaiting_persistence", (r.status, r.reason) == ("quarantined", "awaiting_persistence"))
longer = synth(36, 30, f, seed=1)
r2 = pa.evaluate_stock(longer, [row(day(longer, 30), "Face Value Split - From Rs 10/- To Rs 1/-")]).rows[0]
check("...and becomes applied on a later run once enough candles exist", r2.status == "applied")
z = synth(60, 30, f, zero_volume=True)
evz = pa.evaluate_stock(z, [row(ex, "Face Value Split - From Rs 10/- To Rs 1/-")])
check("zero-volume stock is applied with NULL observed_volume_ratio, counted as volume unusable (not flagged)",
      evz.rows[0].status == "applied" and evz.rows[0].observed_volume_ratio is None and evz.rows[0].volume_unusable
      and not evz.rows[0].volume_inconsistent)
st = pa.AdjustmentStats()
for g in evz.groups:
    st.add_group(g.result)
check("...and the unusable group is counted in the summary", st.volume_unusable == 1 and st.groups_applied == 1)
sv = pa.AdjustmentStats()
sv.add_group(pa.evaluate_stock(nv, [row(ex, "Face Value Split - From Rs 10/- To Rs 1/-")]).rows[0])
check("an applied group with an off-band volume ratio is counted in volume_inconsistent_applied", sv.volume_inconsistent_applied == 1 and sv.groups_applied == 1)

# continuity gate: the seam pair spans a hole in the stored candles
holed = synth(60, 30, f)
holed = holed.drop(holed.index[20:30])   # 10 trading days missing right before the seam candle
rg = pa.evaluate_stock(holed, [row(day(holed, 20), "Face Value Split - From Rs 10/- To Rs 1/-")]).rows[0]
check("matching pair with a calendar gap > SEAM_MAX_GAP_DAYS -> quarantined gap_in_candles, seam_date still recorded",
      (rg.status, rg.reason) == ("quarantined", "gap_in_candles") and rg.seam_date == holed.index[20].date())
off = synth(60, 30, f)
off.loc[off.index[:30], ["open", "high", "low", "close"]] *= 1.15    # pair ratio ~0.115 vs 0.1 = 15% off
off = off.drop(off.index[20:30])
check("a sparse series is not given a wider tolerance: a 15%-off ratio across a hole is no_seam",
      pa.evaluate_stock(off, [row(day(off, 20), "Face Value Split - From Rs 10/- To Rs 1/-")]).rows[0].status == "no_seam")
nh = synth(60, 30, f)
nh = nh.drop(nh.index[28:30])   # 2 missing trading days around a weekend: still <= 5 calendar days is checked below
gap_days = (nh.index[28] - nh.index[27]).days
check("a short hole (gap <= SEAM_MAX_GAP_DAYS calendar days) does not trip the continuity gate",
      gap_days > 5 or pa.evaluate_stock(nh, [row(day(nh, 28), "Face Value Split - From Rs 10/- To Rs 1/-")]).rows[0].status == "applied")


# ambiguous: two day pairs of ~x0.5 inside the window
amb = synth(60, 22, 0.5)
amb.loc[amb.index[28:], ["open", "high", "low", "close"]] *= 0.5
amb.loc[amb.index[28:], "volume"] *= 2
r = pa.evaluate_stock(amb, [row(day(amb, 30), "Bonus 1:1")]).rows[0]
check("two matching day pairs in the window -> quarantined ambiguous_seam", (r.status, r.reason) == ("quarantined", "ambiguous_seam"))

noisy = synth(80, 40, 10 / 11, sigma=0.04, seed=3)
rn = pa.evaluate_stock(noisy, [row(day(noisy, 40), "Bonus 1:10")]).rows[0]
check("Bonus 1:10 (factor 0.909) on an ordinarily noisy series -> quarantined mild_factor (no seam search, no seam fields)",
      (rn.status, rn.reason) == ("quarantined", "mild_factor") and rn.seam_date is None and rn.observed_price_ratio is None
      and rn.applied_factor is None)


def fv(old, new):
    return f"Face Value Split (Sub-Division) - From Rs {old}/- Per Share To Rs {new}/- Per Share"


d86, s86 = jump_series(0.86)
d87, s87 = jump_series(0.87)
check("boundary: factor 0.86 (|ln| = 0.151) is allowed and applied on a clean seam", pa.evaluate_stock(d86, [row(s86, fv(100, 86))]).rows[0].status == "applied")
r87 = pa.evaluate_stock(d87, [row(s87, fv(100, 87))]).rows[0]
check("boundary: factor 0.87 (|ln| = 0.139) -> quarantined mild_factor even on a clean seam", (r87.status, r87.reason) == ("quarantined", "mild_factor"))
d116, s116 = jump_series(1.16)
d117, s117 = jump_series(1.17)
check("a consolidation is judged by |ln factor| too: 1.16 -> mild_factor, 1.17 -> applied",
      pa.evaluate_stock(d116, [row(s116, fv(100, 116))]).rows[0].reason == "mild_factor"
      and pa.evaluate_stock(d117, [row(s117, fv(100, 117))]).rows[0].status == "applied")
check("the mild_factor gate runs before the seam search: even with no seam at all the status is quarantined, not no_seam",
      pa.evaluate_stock(jump_series(1.0)[0], [row(date(2024, 2, 5), "Bonus 1:10")]).rows[0].reason == "mild_factor")

check("seam +2 days after the ex-date (SEAM_AFTER_EX_MAX_DAYS) is still allowed", eval_offset(0.5, 2).status == "applied")
r3 = eval_offset(0.5, 3)
check("seam +3 days after the ex-date -> quarantined seam_after_ex_date, seam_date recorded", (r3.status, r3.reason) == ("quarantined", "seam_after_ex_date") and r3.seam_date is not None)
check("seam -30 days (provider adjusted early) is allowed", eval_offset(0.5, -30).status == "applied")
check("near tolerance: seam on the ex-date and 1 day either side accept a 7% error (8%)",
      all(eval_offset(0.5 * 1.07, o).status == "applied" for o in (0, 1, -1)))
check("far tolerance: the same 7% error at -2 days or +2 days is NO match (3%)", all(eval_offset(0.5 * 1.07, o).status == "no_seam" for o in (-2, 2, -10)))
check("far tolerance accepts 2.5% and rejects 3.5% at -10 days", eval_offset(0.5 * 1.025, -10).status == "applied" and eval_offset(0.5 * 1.035, -10).status == "no_seam")
check("near tolerance rejects 9% at the ex-date", eval_offset(0.5 * 1.09, 0).status == "no_seam")
d2, seam2 = jump_series(0.5)
d2.loc[d2.index[45:], ["open", "high", "low", "close"]] *= 0.5          # a second x0.5 move 10 days AFTER the first
r_ = pa.evaluate_stock(d2, [row(seam2, "Bonus 1:1")]).rows[0]
check("a late lookalike (+10 days) does not hide or spoil a valid seam on the ex-date: the group is applied at the valid seam",
      r_.status == "applied" and r_.seam_date == seam2)

# compound group on one ex-date
comp = synth(60, 30, 0.1 * 10 / 23)
evc = pa.evaluate_stock(comp, [row(ex, "Face Value Split - From Rs 10/- To Re 1/-"), row(ex, "Bonus 13:10")])
check("compound group (face value + Bonus 13:10, one ex-date): one group, product factor, shared status/seam",
      len(evc.groups) == 1 and close_to(evc.groups[0].expected_factor, 0.1 * 10 / 23)
      and evc.rows[0] is evc.rows[1] and evc.rows[0].status == "applied" and evc.rows[0].seam_date == ex
      and len(evc.applied_groups()) == 1 and close_to(evc.applied_groups()[0].factor, 0.1 * 10 / 23))
evc1 = pa.evaluate_stock(comp, [row(ex, "Bonus 13:10")])
check("a duplicated/revised row changing the product no longer matches -> not applied (the gates catch it)", evc1.rows[0].status != "applied")
evp = pa.evaluate_stock(comp, [row(ex, "Bonus 13:10"), row(ex, "Face Value Split (Sub-Division)")])
check("an unparseable split-like row on the same ex-date quarantines the whole group", evp.rows[0].reason == "unparseable_subject" and evp.rows[1].reason == "unparseable_subject")

# two groups, two seams
tw = synth(80, 50, 0.5)
tw.loc[tw.index[:20], ["open", "high", "low", "close"]] *= 1 / 0.1
tw.loc[tw.index[:20], "volume"] *= 0.1
evt = pa.evaluate_stock(tw, [row(day(tw, 20), "Face Value Split - From Rs 10/- To Re 1/-"), row(day(tw, 50), "Bonus 1:1")])
check("two separate groups both apply and their factors multiply on the oldest candles",
      [g.result.status for g in evt.groups] == ["applied", "applied"]
      and close_to(pa.adjust_ohlcv(tw, evt.applied_groups()).close.iloc[0], tw.close.iloc[0] * 0.05))
half, hseam = jump_series(0.5)
sh = pa.evaluate_stock(half, [row(hseam - timedelta(days=2), "Bonus 1:1"), row(hseam + timedelta(days=3), "Bonus 1:1")])
check("two groups resolving to the same seam candle are both quarantined (no double adjustment)",
      [g.result.reason for g in sh.groups] == ["ambiguous_seam", "ambiguous_seam"] and not sh.applied_groups())
dupe = pa.evaluate_stock(raw, [row(ex, "Bonus 1:1"), row(ex, " bonus 1:1 ")])
check("exact duplicate rows: the second is ignored/duplicate", dupe.rows[1].status == "ignored" and dupe.rows[1].reason == "duplicate")
early = pa.evaluate_stock(raw, [row(date(2020, 1, 1), "Bonus 1:1")])
check("ex-date before the first stored candle -> ignored/before_first_candle", early.rows[0].status == "ignored" and early.rows[0].reason == "before_first_candle")
dem = pa.evaluate_stock(raw, [row(ex, "Demerger")])
check("Demerger row -> quarantined unsupported_type, never applied", (dem.rows[0].status, dem.rows[0].reason) == ("quarantined", "unsupported_type") and not dem.applied_groups())
check("empty candle frame -> all rows ignored, nothing raises", pa.evaluate_stock(raw.iloc[0:0], [row(ex, "Bonus 1:1")]).rows[0].status == "ignored")

# ---------------------------------------------------------------- 4. unexplained-move detector and quarantine
print("== detector and quarantine ==")
mv = synth(80, 0, 0.5)   # no seam; plain walk
mv.loc[mv.index[60:], ["open", "high", "low", "close"]] *= 0.25
det = pa.detect_unexplained(mv, [])
check("a -75% one-day move with no row -> one detector row (quarantined, unexplained_move, seam_date = move date)",
      len(det) == 1 and det[0].status == "quarantined" and det[0].reason == "unexplained_move"
      and det[0].action_type == "unexplained" and det[0].seam_date == day(mv, 60) and abs(det[0].observed_price_ratio - 0.25) < 0.05)
check("covered by a quarantined/ignored event date within SEAM_MAX_GAP_DAYS of the move -> no detector row", pa.detect_unexplained(mv, [day(mv, 59)]) == [])
check("an event date 10 calendar days away does NOT cover (rule 20 uses SEAM_MAX_GAP_DAYS, not the 30-day window)", len(pa.detect_unexplained(mv, [day(mv, 50)])) == 1)
check("running again with the detector row's own date as a covering date -> nothing new (idempotent)", pa.detect_unexplained(mv, [det[0].ex_date]) == [])
old = synth(80, 0, 0.5)
old.loc[old.index[10:], ["open", "high", "low", "close"]] *= 0.25
check("daily scan covers only the last 30 candles; a full-history scan (backfill) finds the old move",
      pa.detect_unexplained(old, []) == [] and len(pa.detect_unexplained(old, [], scan_last=None)) == 1)
upm = synth(80, 0, 0.5)
upm.loc[upm.index[70:], ["open", "high", "low", "close"]] *= 1.7
check("a +70% move is flagged, +55% is not", len(pa.detect_unexplained(upm, [])) == 1)
mid = synth(80, 0, 0.5)
mid.loc[mid.index[70:], ["open", "high", "low", "close"]] *= 1.55
check("+55% is below the +60% threshold", pa.detect_unexplained(mid, []) == [])
two_moves = synth(100, 0, 0.5)
two_moves.loc[two_moves.index[85:], ["open", "high", "low", "close"]] *= 0.2
two_moves.loc[two_moves.index[95:], ["open", "high", "low", "close"]] *= 5.0
check("two uncovered moves each get their own detector row", len(pa.detect_unexplained(two_moves, [])) == 2)
rws = [row(ex, "Demerger"), row(date(2024, 1, 2), "Bonus 1:1")]
evq = pa.evaluate_stock(raw, rws)
cov = pa.covering_dates(rws, evq.rows)
check("covering event dates include quarantined rows and never no_seam rows",
      ex in cov and date(2024, 1, 2) not in cov)
evs = pa.evaluate_stock(raw, [row(ex, "Bonus 13:10")])
check("a quarantined row covers by its seam_date when set, else its ex_date",
      pa.covering_dates([row(ex, "Bonus 13:10")], [pa.RowResult("quarantined", "gap_in_candles", date(2024, 2, 1))]) == [date(2024, 2, 1)]
      and pa.covering_dates([row(ex, "Demerger")], evq.rows[:1]) == [ex])
qd = pa.quarantine_event_dates([rws[0]], [evq.rows[0]], det)
check("quarantine event dates feed training exclusion", ex in qd and det[0].seam_date in qd and pa.window_touches_quarantine(qd, day(raw, 29), day(raw, 31)) and not pa.window_touches_quarantine(qd, day(raw, 1), day(raw, 2)))

# ---------------------------------------------------------------- 5. ADJUSTMENT_SUMMARY
print("== ADJUSTMENT_SUMMARY ==")
stats = pa.AdjustmentStats(nse_rows_fetched=900, nse_rows_stored_class=500, nse_rows_new=3, nse_symbols_unmatched=7, volume_unusable=2, stocks_rescored=4)
for rr in (pa.RowResult("applied"), pa.RowResult("no_seam", "no_matching_seam"), pa.RowResult("quarantined", "ambiguous_seam"),
           pa.RowResult("quarantined", "not_persistent"), pa.RowResult("quarantined", "not_persistent"), pa.RowResult("ignored", "duplicate")):
    stats.add_group(rr)
line = pa.format_adjustment_summary(stats)
check("summary line starts with ADJUSTMENT_SUMMARY and carries every rule-25 field",
      line.startswith("ADJUSTMENT_SUMMARY ") and all(k + "=" in line for k in (
          "nse_rows_fetched", "nse_rows_new", "nse_rows_malformed", "nse_symbols_unmatched", "groups_applied", "groups_no_seam",
          "groups_quarantined", "groups_ignored", "volume_unusable", "volume_inconsistent_applied", "unexplained_open", "stocks_rescored")))
check("quarantines are broken down by reason", "groups_quarantined=3" in line and "not_persistent:2" in line and "ambiguous_seam:1" in line)
check("a healthy run has no warnings", pa.adjustment_warnings(stats, stored_nse_rows_in_window=500) == [])
check("stored-class NSE rows below 50% of the stored rows warns",
      len(pa.adjustment_warnings(pa.AdjustmentStats(nse_rows_fetched=100, nse_rows_stored_class=100), 500)) == 1)
check("like with like: a large raw fetch (mostly dividends/AGMs) does not hide a collapse in split/bonus/other rows, and a normal split/bonus/other count does not warn",
      len(pa.adjustment_warnings(pa.AdjustmentStats(nse_rows_fetched=5000, nse_rows_stored_class=100), 500)) == 1
      and pa.adjustment_warnings(pa.AdjustmentStats(nse_rows_fetched=900, nse_rows_stored_class=300), 500) == [])
check("more than QUARANTINE_WARN_NEW new quarantines warns", len(pa.adjustment_warnings(pa.AdjustmentStats(nse_rows_fetched=10, nse_rows_stored_class=10, new_quarantines=26), 10)) == 1
      and pa.adjustment_warnings(pa.AdjustmentStats(nse_rows_fetched=10, nse_rows_stored_class=10, new_quarantines=25), 10) == [])
wv = pa.AdjustmentStats(nse_rows_fetched=10, nse_rows_stored_class=10, groups_applied=4, volume_inconsistent_applied=2)
wv2 = pa.AdjustmentStats(nse_rows_fetched=10, nse_rows_stored_class=10, groups_applied=4, volume_inconsistent_applied=3)
check("volume_inconsistent_applied above VOLUME_INCONSISTENT_WARN_SHARE of applied groups warns, at the share it does not",
      pa.adjustment_warnings(wv, 10) == [] and len(pa.adjustment_warnings(wv2, 10)) == 1)
check("unexplained_open > 0 warns", len(pa.adjustment_warnings(pa.AdjustmentStats(nse_rows_fetched=10, nse_rows_stored_class=10, unexplained_open=1), 10)) == 1)

# ---------------------------------------------------------------- 6. real fixtures
print("== real stored candles (fixtures) ==")
with open(os.path.join(HERE, "fixtures", "price_adjustment_candles.json"), encoding="utf-8") as fh:
    CANDLES = json.load(fh)["candles"]
with open(os.path.join(HERE, "fixtures", "price_adjustment_nse_rows.json"), encoding="utf-8") as fh:
    NSE = json.load(fh)


def case(sym):
    df = pa.candles_to_ist_frame([(r[0], *r[1:]) for r in CANDLES[sym]])
    batch = sync.classify_rows(NSE["rows"][sym], None)
    rows = [pa.ActionRow(a.ex_date, a.action_type, a.subject, a.expected_factor, None if a.expected_factor else a.reason)
            for a in batch.actions]
    ev = pa.evaluate_stock(df, rows)
    adj = pa.adjust_ohlcv(df, ev.applied_groups())
    return df, rows, ev, adj


def invariants(sym, df, rows, ev, adj):
    check(f"{sym}: adjusted series has no one-day move beyond -40%/+60%", not has_move(adj))
    check(f"{sym}: latest adjusted close equals latest stored close", adj.close.iloc[-1] == df.close.iloc[-1])
    again = pa.evaluate_stock(df, rows)
    ev2 = pa.evaluate_stock(adj, rows)
    check(f"{sym}: evaluating twice is identical", again.rows == ev.rows)
    check(f"{sym}: evaluating the already-adjusted series gives no_seam only and changes nothing",
          all(r.status == "no_seam" for r in ev2.rows if r.status != "quarantined") and not ev2.applied_groups()
          and pa.adjust_ohlcv(adj, ev2.applied_groups()) is adj)


# conversion pin: stored UTC timestamp of IST midnight -> IST date
techm_raw = CANDLES["TECHM"]
df, rows, ev, adj = case("TECHM")
seam_stored = [r[0] for r in techm_raw if pd.Timestamp(r[0]).tz_convert("Asia/Kolkata").date() == date(2026, 11, 30)][0]
check("pin: stored TECHM candle for IST 2026-11-30 carries a UTC timestamp on 2026-11-29 (the brief's Sunday date)",
      pd.Timestamp(seam_stored).tz_convert("UTC").date() == date(2026, 11, 29) and date(2026, 11, 29).weekday() == 6)
check("TECHM: Bonus 1:1 applied, seam on the ex-date 2026-11-30, factor 0.5",
      ev.rows[0].status == "applied" and ev.rows[0].seam_date == date(2026, 11, 30) and ev.rows[0].applied_factor == 0.5)
check("TECHM: only the Bonus row is stored from NSE (dividends/AGMs are not)", len(rows) == 1)
invariants("TECHM", df, rows, ev, adj)

df, rows, ev, adj = case("TDPOWERSYS")
check("TDPOWERSYS: split 2:1 applied, seam 2026-08-18 (6 days before ex 2026-08-24)",
      ev.rows[0].status == "applied" and ev.rows[0].seam_date == date(2026, 8, 18) and close_to(ev.rows[0].applied_factor, 0.5))
check("TDPOWERSYS: already-adjusted recent candles (on/after the seam) unchanged",
      (adj.loc["2026-08-18":].values == df.loc["2026-08-18":].values).all())
invariants("TDPOWERSYS", df, rows, ev, adj)

df, rows, ev, adj = case("ARTEMISMED")
check("ARTEMISMED: split 10:1 applied at the ex-date 2021-09-23", ev.rows[0].status == "applied" and ev.rows[0].seam_date == date(2021, 9, 23) and close_to(ev.rows[0].applied_factor, 0.1))
invariants("ARTEMISMED", df, rows, ev, adj)

df, rows, ev, adj = case("CORDELIA")
r0 = ev.rows[0]
check("CORDELIA: applied, seam 7 days before the NSE ex-date 2026-08-25 (at 2026-08-18), ratio ~0.1",
      r0.status == "applied" and r0.seam_date == date(2026, 8, 18) and close_to(r0.observed_price_ratio, 0.1, 0.02))
check("CORDELIA: observed volume ratio ~61 vs expected 10 is recorded and flagged, yet applied (evidence only)",
      40 < r0.observed_volume_ratio < 80 and r0.volume_inconsistent)
check("CORDELIA: already-adjusted recent candles (on/after the seam) unchanged: no double adjustment",
      (adj.loc["2026-08-18":].values == df.loc["2026-08-18":].values).all())
invariants("CORDELIA", df, rows, ev, adj)

df, rows, ev, adj = case("KRITIKA")
r0 = ev.rows[0]
check("KRITIKA: applied at the ex-date 2023-12-19 (ratio ~0.338 vs 1/3)", r0.status == "applied" and r0.seam_date == date(2023, 12, 19) and close_to(r0.observed_price_ratio, 1 / 3, 0.02))
check("KRITIKA: volume went the OPPOSITE way (x0.16 vs expected 3): recorded and flagged, still applied", r0.observed_volume_ratio < 0.5 and r0.volume_inconsistent)
invariants("KRITIKA", df, rows, ev, adj)

df, rows, ev, adj = case("SHRADHA")
check("SHRADHA: the NSE row for 2024-12-10 is a 5 -> 2 split (factor 0.4), not a consolidation", any(close_to(r.expected_factor, 0.4) and r.ex_date == date(2024, 12, 10) for r in rows if r.expected_factor))
check("SHRADHA: its NSE split row ends no_seam/no_matching_seam (the +102% jump across the 15-month hole does not match 0.4)",
      ev.rows[[i for i, r in enumerate(rows) if r.ex_date == date(2024, 12, 10)][0]].status == "no_seam")
det = pa.detect_unexplained(adj, pa.covering_dates(rows, ev.rows), scan_last=None)
check("SHRADHA: the +102% jump 2024-12-10 is quarantined unexplained_move (a no_seam row does not cover it)",
      len(det) == 1 and det[0].ex_date == date(2024, 12, 10) and 2.0 < det[0].observed_price_ratio < 2.05)

df, rows, ev, adj = case("VINNY")
grp = [g for g in ev.groups if g.ex_date == date(2023, 2, 24)]
check("VINNY: both NSE rows (face value 10 -> 1 and Bonus 13:10) form ONE group with the product factor",
      len(rows) == 2 and len(ev.groups) == 1 and len(grp) == 1 and close_to(grp[0].expected_factor, 0.1 * 10 / 23))
check("VINNY: SPEC-DEVIATION: group is no_seam, not gap_in_candles: the -93.7% pair (2023-02-14 -> 2023-02-27, 8 trading days missing) has ratio 0.0632 vs expected 0.0435, outside the 8% tolerance",
      grp[0].result.status == "no_seam")
det = pa.detect_unexplained(adj, pa.covering_dates(rows, ev.rows), scan_last=None)
check("VINNY: the +2458% jump on 2023-02-09 is detected -> quarantined unexplained_move",
      any(d.ex_date == date(2023, 2, 9) and d.reason == "unexplained_move" for d in det))
check("VINNY: the unmatched -93.7% on 2023-02-27 is detected too (no covering row)", any(d.ex_date == date(2023, 2, 27) for d in det))
check("VINNY: both event dates are flagged for training exclusion",
      {date(2023, 2, 9), date(2023, 2, 27)} <= set(pa.quarantine_event_dates(rows, ev.rows, det)))
# VINNY with the tolerance widened, to show the continuity gate on the real pair
saved_tol = (pa.SEAM_TOLERANCE, pa.SEAM_TOLERANCE_FAR, pa.SEAM_AFTER_EX_MAX_DAYS)
pa.SEAM_TOLERANCE, pa.SEAM_TOLERANCE_FAR, pa.SEAM_AFTER_EX_MAX_DAYS = 0.5, 0.5, 5   # the pair is +3 days after the ex-date
evw = pa.evaluate_stock(df, rows)
pa.SEAM_TOLERANCE, pa.SEAM_TOLERANCE_FAR, pa.SEAM_AFTER_EX_MAX_DAYS = saved_tol
evl = pa.evaluate_stock(df, rows)
check("VINNY WIDE-TOLERANCE (0.5/0.5 and SEAM_AFTER_EX_MAX_DAYS=5, test only): the same pair would be quarantined gap_in_candles at seam 2023-02-27",
      (evw.groups[0].result.status, evw.groups[0].result.reason, evw.groups[0].result.seam_date) == ("quarantined", "gap_in_candles", date(2023, 2, 27))
      and evl.groups[0].result.status == "no_seam")

df, rows, ev, adj = case("INDIAGLYCO")
check("INDIAGLYCO: Demerger -> quarantined unsupported_type", len(rows) == 1 and (ev.rows[0].status, ev.rows[0].reason) == ("quarantined", "unsupported_type"))
check("INDIAGLYCO: scoring unchanged (adjusted IS stored), the -78.8% is covered, event date flagged",
      adj is df and pa.detect_unexplained(adj, pa.covering_dates(rows, ev.rows), scan_last=None) == [] and date(2026, 9, 2) in pa.quarantine_event_dates(rows, ev.rows))

for sym, when in (("HPAL", date(2024, 2, 5)), ("SIGMA", date(2022, 10, 7))):
    df, rows, ev, adj = case(sym)
    det = pa.detect_unexplained(adj, pa.covering_dates(rows, ev.rows), scan_last=None)
    check(f"{sym}: no NSE split row near the date -> detector quarantines the move (unexplained_move)",
          len([r for r in rows if r.adjusting]) == 0 and len(det) == 1 and det[0].ex_date == when and det[0].reason == "unexplained_move")
    check(f"{sym}: scoring unchanged (adjusted IS stored) and event date flagged", adj is df and when in pa.quarantine_event_dates(rows, ev.rows, det))

# the seam-after-ex-date and near/far tolerance gates on real stored candles
def seam_offset_and_error(sym):
    df_, rows_, ev_, _ = case(sym)
    g = [g_ for g_ in ev_.groups if g_.result.seam_date][0]
    return g, (g.result.seam_date - g.ex_date).days, g.result.observed_price_ratio / g.expected_factor - 1


gR, offR, errR = seam_offset_and_error("RADIOCITY")
check("RADIOCITY (bonus 1:4 = 0.8, ex 2020-03-12): the March-2020 crash pair 2020-03-19 (+7 days, 7.1% off) is quarantined seam_after_ex_date, never applied",
      gR.result.status == "quarantined" and gR.result.reason == "seam_after_ex_date" and offR == 7 and abs(errR - 0.0706) < 0.002
      and gR.result.applied_factor is None and not case("RADIOCITY")[2].applied_groups())
dfR, rowsR, evR, adjR = case("RADIOCITY")
check("RADIOCITY: adjusted series is the stored series, event date 2020-03-19 flagged",
      adjR is dfR and date(2020, 3, 19) in pa.quarantine_event_dates(rowsR, evR.rows))
for sym, exp_off, exp_err, label in (("TDPOWERSYS", -6, 0.0244, "-6 days, 2.4%"), ("CORDELIA", -7, 0.0083, "-7 days, 0.8%"),
                                     ("ANUP", -22, 0.0005, "-22 days, 0.0%"), ("TECHM", 0, 0.048, "same day, 4.8%"),
                                     ("KRITIKA", 0, 0.0154, "same day, 1.5%"), ("ARTEMISMED", 0, -0.0492, "same day, -4.9%")):
    g_, off_, err_ = seam_offset_and_error(sym)
    check(f"{sym} stays applied ({label}): offset {off_}d, error {err_:+.4f}", g_.result.status == "applied" and off_ == exp_off and abs(err_ - exp_err) < 0.002)
mh = [g_ for g_ in case("MHRIL")[2].groups if g_.ex_date == date(2021, 9, 8)][0]
check("MHRIL (bonus 1:2, ex 2021-09-08) stays applied: same day, 5.1% off, inside the near tolerance (8%)",
      mh.result.status == "applied" and mh.result.seam_date == date(2021, 9, 8) and abs(mh.result.observed_price_ratio / mh.expected_factor - 1 - 0.0506) < 0.002)

for sym in ("CUB", "RUCHIRA"):
    g_ = case(sym)[2].groups
    g_ = [x for x in g_ if x.ex_date in (date(2017, 7, 13), date(2022, 10, 10))][0]
    check(f"{sym} (factor {g_.expected_factor:.3f}) ends quarantined mild_factor with no seam fields, never applied",
          (g_.result.status, g_.result.reason) == ("quarantined", "mild_factor") and g_.result.seam_date is None
          and g_.result.applied_factor is None and abs(abs(math.log(g_.expected_factor)) - 0.0953) < 0.001)
check("previously applied real cases all have |ln factor| >= 0.15 (MHRIL 0.667, ANUP 0.5, KRITIKA 0.333, TDPOWERSYS 0.5, ...)",
      all(abs(math.log(g_.expected_factor)) >= pa.MIN_ADJUST_IMPACT_LN
          for sym in ("TECHM", "TDPOWERSYS", "CORDELIA", "ARTEMISMED", "KRITIKA", "ANUP", "MHRIL")
          for g_ in case(sym)[2].groups if g_.result.status == "applied"))
check("RADIOCITY stays quarantined seam_after_ex_date (factor 0.8 passes the mild gate)",
      case("RADIOCITY")[2].groups[0].result.reason == "seam_after_ex_date")

# truncated real series: persistence gate re-evaluation on real data
df, rows, ev, adj = case("TECHM")
cut = df.loc[:"2026-12-02"]
evc = pa.evaluate_stock(cut, rows)
check("TECHM truncated to 3 candles after the seam -> awaiting_persistence; the full series -> applied", evc.rows[0].reason == "awaiting_persistence" and ev.rows[0].status == "applied")

# parser over every distinct split-like subject of the real NSE file
print("== parser over real NSE subjects ==")
subjects = NSE["subjects"]
cls = [(s, pa.classify_subject(s)) for s in subjects]
check(f"all {len(subjects)} distinct split/bonus/face-value subjects of the real NSE file are stored", all(k.store for _, k in cls))
bad = [s for s, k in cls if k.reason == "unparseable_subject"]
check("only the known non-equity 'Bonus Ncrps' subject is unparseable", bad == ["Bonus Ncrps 1:116"])
adj_cls = [k for _, k in cls if k.adjusting]
check("every adjusting subject has a positive factor != 1", all(k.expected_factor > 0 and k.expected_factor != 1 for k in adj_cls))

# ---------------------------------------------------------------- 7. NSE sync with a stubbed client
print("== NSE sync (stubbed client, no network) ==")


class Resp:
    def __init__(self, status=200, payload=None, bad_json=False):
        self.status_code, self._p, self._bad = status, payload, bad_json

    def json(self):
        if self._bad:
            raise ValueError("not json")
        return self._p


class FakeClient:
    """Homepage always answers 403 (as the real one does); API answers come from `script`."""
    def __init__(self, script):
        self.script, self.calls, self.home_calls = list(script), [], 0

    def get(self, url, params=None, headers=None):
        if url == sync.NSE_HOME_URL:
            self.home_calls += 1
            return Resp(403)
        self.calls.append((url, params, headers))
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        return item


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


cap = Capture()
logging.getLogger("services.corporate_actions_sync").addHandler(cap)
logging.getLogger("services.corporate_actions_sync").setLevel(logging.DEBUG)
nosleep = lambda s: None
good_rows = NSE["rows"]["TECHM"] + NSE["rows"]["VINNY"] + NSE["rows"]["INDIAGLYCO"]

fc = FakeClient([Resp(200, good_rows)])
got = sync.fetch_nse_actions(date(2026, 10, 1), date(2026, 12, 31), client=fc, sleep=nosleep)
url, params, headers = fc.calls[0]
check("success: rows returned, homepage bootstrap done first", len(got) == len(good_rows) and fc.home_calls == 1)
check("success: GET corporates-corporateActions with index=equities and DD-MM-YYYY dates",
      url == "https://www.nseindia.com/api/corporates-corporateActions" and params == {"index": "equities", "from_date": "01-10-2026", "to_date": "31-12-2026"})
check("success: browser-like User-Agent and Referer sent", "Mozilla" in headers["User-Agent"] and headers["Referer"].startswith("https://www.nseindia.com"))
check("half-year chunking for the 2016 backfill (>= 21 requests, contiguous, no gaps)",
      len(sync.date_chunks(date(2016, 1, 1), date(2026, 12, 18))) >= 21
      and all(b[0] == a[1] + pd.Timedelta(days=1).to_pytimedelta() for a, b in zip(sync.date_chunks(date(2016, 1, 1), date(2026, 12, 18)), sync.date_chunks(date(2016, 1, 1), date(2026, 12, 18))[1:])))
dc = sync.make_client()
check("default client follows redirects with a short explicit timeout", dc.follow_redirects is True and dc.timeout.read == 20.0 and dc.timeout.connect == 10.0)
dc.close()


def handler(request: httpx.Request) -> httpx.Response:
    if request.url.host == "www.nseindia.com" and request.url.path == "/":
        return httpx.Response(403, headers={"set-cookie": "nsit=abc; Domain=.nseindia.com; Path=/"})
    if request.url.host == "www.nseindia.com":
        return httpx.Response(302, headers={"location": str(request.url.copy_with(host="www.nseindia.in"))})
    if request.url.host == "www.nseindia.in" and request.headers.get("referer") and "Mozilla" in request.headers.get("user-agent", ""):
        return httpx.Response(200, json=good_rows)
    return httpx.Response(403)


with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as mc:
    got = sync.fetch_nse_actions(date(2026, 10, 1), date(2026, 12, 31), client=mc, sleep=nosleep)
check("redirect nseindia.com -> nseindia.in is followed and a 200 body parsed (MockTransport)", len(got) == len(good_rows))


def fails(script, reason, label):
    c = FakeClient(script)
    try:
        sync.fetch_nse_actions(date(2026, 10, 1), date(2026, 12, 31), client=c, sleep=nosleep)
    except sync.NseSyncError as e:
        check(label, e.reason == reason)
        return c
    check(label + " (no error raised!)", False)
    return c


c403 = fails([Resp(403)], "http_403", "persistent 403 after retries -> NseSyncError http_403")
check("403 is retried NSE_MAX_ATTEMPTS times with a fresh cookie bootstrap each time", len(c403.calls) == sync.NSE_MAX_ATTEMPTS and c403.home_calls == sync.NSE_MAX_ATTEMPTS)
fails([Resp(200, bad_json=True)], "malformed_json", "malformed JSON -> NseSyncError malformed_json")
fails([Resp(200, {"data": []})], "unexpected_shape", "non-list payload -> NseSyncError unexpected_shape")
fails([Resp(200, [{"symbol": "X", "subject": "Bonus 1:1"}])], "unexpected_shape", "row missing exDate -> unexpected_shape")
fails([Resp(200, [{"symbol": "X", "exDate": "01-Jan-2026"}])], "unexpected_shape", "row missing subject -> unexpected_shape")
fails([Resp(200, [])], "zero_rows", "zero rows for the window -> NseSyncError zero_rows")
# malformed-row tolerance (NSE_MALFORMED_MAX_SHARE = 1%)
many = [dict(r) for r in good_rows] * 500                      # a few thousand well-formed rows
check("NSE_MALFORMED_MAX_SHARE is 1%", pa.NSE_MALFORMED_MAX_SHARE == 0.01 and len(many) >= 2500)
one_bad = many + [{"symbol": "X", "exDate": "01-Jan-2026"}]
rep1 = {}
m1 = len(cap.records)
got = sync.fetch_nse_actions(date(2026, 10, 1), date(2026, 12, 31), client=FakeClient([Resp(200, one_bad)]), sleep=nosleep, report=rep1)
check("one malformed row among thousands does NOT fail the sync: skipped, counted, WARNING logged",
      len(got) == len(many) and rep1["malformed"] == 1 and len([r for r in cap.records[m1:] if r.levelno == logging.WARNING and "skipped 1 of" in r.getMessage()]) == 1)
bad5 = many + [{"symbol": "X"}] * (len(many) // 19)             # ~5% malformed
fails([Resp(200, bad5)], "unexpected_shape", "5% malformed rows -> NseSyncError unexpected_shape")
edge = many[:99] + [{"symbol": "X"}]                           # exactly 1% is tolerated, just above is not
check("exactly 1% malformed is tolerated", len(sync.fetch_nse_actions(date(2026, 10, 1), date(2026, 12, 31), client=FakeClient([Resp(200, edge)]), sleep=nosleep)) == 99)
fails([Resp(200, [{"symbol": "X"}, "junk", None])], "unexpected_shape", "a response with zero usable rows -> unexpected_shape")
fails([httpx.ConnectError("boom")], "network_error", "transport failure -> NseSyncError network_error")
rec = FakeClient([Resp(403), Resp(503), Resp(200, good_rows)])
check("403 then 503 then 200 succeeds within the retry budget", len(sync.fetch_nse_actions(date(2026, 10, 1), date(2026, 12, 31), client=rec, sleep=nosleep)) == len(good_rows))

# sync_corporate_actions: loud failure, never raises, never touches the DB insert
calls = {"insert": 0}
sync.count_stored_nse_rows = lambda db, a, b: 800
sync.load_known_symbols = lambda db: {"TECHM", "VINNY", "INDIAGLYCO"}


def fake_insert(db, actions, now):
    calls["insert"] += 1
    calls["actions"] = list(actions)
    return len(actions)


sync.insert_new_actions = fake_insert
sync.load_first_candle_dates = lambda db, syms: {}
orig_fetch = sync.fetch_nse_actions
for label, script, reason in (("403", [Resp(403)], "http_403"), ("malformed JSON", [Resp(200, bad_json=True)], "malformed_json"),
                              ("zero rows", [Resp(200, [])], "zero_rows"), ("wrong shape", [Resp(200, {"x": 1})], "unexpected_shape")):
    cap.records.clear()
    out = sync.sync_corporate_actions(None, today=date(2026, 12, 18), client=FakeClient(script), sleep=nosleep)
    errs = [r for r in cap.records if r.levelno == logging.ERROR and r.getMessage().startswith("CORPORATE_ACTIONS_SYNC_FAILED reason=" + reason)]
    check(f"NSE {label}: failed result + ERROR 'CORPORATE_ACTIONS_SYNC_FAILED reason={reason}', no insert, nothing raised",
          out.failed and out.reason == reason and len(errs) == 1 and calls["insert"] == 0)


def exploding(*a, **k):
    raise RuntimeError("surprise")


sync.fetch_nse_actions = exploding
cap.records.clear()
out = sync.sync_corporate_actions(None, today=date(2026, 12, 18), sleep=nosleep)
check("an unforeseen error in the fetch is also loud, never success", out.failed and any(r.levelno == logging.ERROR and "CORPORATE_ACTIONS_SYNC_FAILED" in r.getMessage() for r in cap.records))
sync.fetch_nse_actions = orig_fetch

out = sync.sync_corporate_actions(None, today=date(2026, 12, 18), client=FakeClient([Resp(200, good_rows + [
    {"symbol": "NOTINMAP", "exDate": "01-Dec-2026", "subject": "Bonus 1:1", "isin": "X"},
    {"symbol": "TECHM", "exDate": "01-Dec-2026", "subject": "Dividend - Rs 5 Per Share", "isin": "Y"},
    {"symbol": "TECHM", "exDate": "30-Nov-2026", "subject": " Bonus 1:1 ", "isin": "INE669C01028"}])]), sleep=nosleep)
kinds = sorted((a.stock_symbol, a.action_type, a.status, a.reason) for a in calls["actions"])
out_m = sync.sync_corporate_actions(None, today=date(2026, 12, 18), client=FakeClient([Resp(200, many + [{"symbol": "X"}])]), sleep=nosleep)
check("sync_corporate_actions: one malformed row among thousands -> not failed, nse_rows_malformed=1 in the result",
      not out_m.failed and out_m.nse_rows_malformed == 1)
check("sync result carries the malformed count and the like-for-like stored-class count",
      out.nse_rows_malformed == 0 and out.nse_rows_stored_class == len(calls["actions"]))
check("success path: fetched/new/unmatched counts, dividend not stored, unknown symbol counted not stored, duplicates collapsed",
      not out.failed and out.nse_rows_fetched == len(good_rows) + 3 and out.nse_rows_new == len(calls["actions"]) and out.nse_symbols_unmatched == 1
      and out.stored_rows_in_window == 800 and len(calls["actions"]) == 4)
check("inserted rows: adjusting ones provisional no_seam (never applied), others final quarantined",
      ("TECHM", "bonus", "no_seam", "no_matching_seam") in kinds and ("INDIAGLYCO", "other", "quarantined", "unsupported_type") in kinds
      and not any(k[2] == "applied" for k in kinds))
first = {"TECHM": date(2026, 12, 1), "VINNY": date(2000, 1, 1)}
fb = sync.classify_rows(good_rows, None, first)
by = {(a.stock_symbol, a.ex_date): a for a in fb.actions}
check("insertion state: a row with ex-date before the stock's first stored candle is inserted directly as ignored/before_first_candle",
      (by[("TECHM", date(2026, 11, 30))].status, by[("TECHM", date(2026, 11, 30))].reason) == ("ignored", "before_first_candle")
      and by[("VINNY", date(2023, 2, 24))].status == "no_seam" and by[("VINNY", date(2023, 2, 24))].reason == "no_matching_seam")
check("insertion state: never-applicable rows are inserted with their final quarantined status",
      all(a.status == "quarantined" and a.reason in ("unsupported_type", "unparseable_subject") for a in fb.actions if a.action_type == "other"))
check("default window is today-90d .. today+30d", sync.lookback_window(date(2026, 12, 18)) == (date(2026, 9, 19), date(2027, 1, 17)))

# ---------------------------------------------------------------- 8. models match spec/data.md
print("== models ==")
import models

ca = models.CorporateAction.__table__
check("corporate_actions columns exactly as spec/data.md", [c.name for c in ca.columns] == [
    "id", "stock_symbol", "ex_date", "action_type", "subject", "expected_factor", "status", "reason", "source", "isin",
    "seam_date", "observed_price_ratio", "observed_volume_ratio", "applied_factor", "evaluated_at", "status_changed_at",
    "rescored_at", "created_at", "updated_at"])
notnull = {c.name for c in ca.columns if not c.nullable}
check("corporate_actions NOT NULL set matches the DDL", notnull == {"id", "stock_symbol", "ex_date", "action_type", "subject", "status", "source",
                                                                     "evaluated_at", "status_changed_at", "created_at", "updated_at"})
names = {c.name for c in ca.constraints if c.name}
check("corporate_actions constraints and index named as in the DDL",
      {"corporate_actions_uq", "corporate_actions_factor_chk", "corporate_actions_type_chk", "corporate_actions_status_chk",
       "corporate_actions_source_chk"} <= names and "corporate_actions_status_idx" in {i.name for i in ca.indexes})
hr = models.HistoricalScoreRestatement.__table__
check("historical_score_restatements columns as in the DDL (date is timestamptz)",
      [c.name for c in hr.columns] == ["id", "stock_symbol", "date", "technical_score_short", "technical_score_medium", "technical_score_long",
                                       "corporate_action_id", "restated_at"]
      and hr.c.date.type.timezone is True and "historical_score_restatements_sym_date_idx" in {i.name for i in hr.indexes})
sm = models.SymbolMapping.__table__
check("symbol_mapping has instrument_type (text, nullable) and training_eligible (boolean, NOT NULL, default true)",
      sm.c.instrument_type.nullable and not sm.c.training_eligible.nullable and "true" in str(sm.c.training_eligible.server_default.arg).lower())

# ---------------------------------------------------------------- 9. ETF classifier
print("== ETF classifier ==")
cl = classify_instruments.classify_symbol
for s in ("NIFTYBETA", "HDFCLOWVOL", "HDFCMOMENT", "MOM30IETF", "LIQUIDIETF", "LIQUIDETF", "LIQUIDBEES", "GOLDBEES", "NIFTYBEES", "ITBETA"):
    check(f"{s} -> etf", cl(s) == "etf")
ordinary = ("RELIANCE INFY TCS HDFCBANK ICICIBANK SBIN TATASTEEL TATAMOTORS ITC LT AXISBANK KOTAKBANK MARUTI HINDUNILVR BAJFINANCE WIPRO "
            "ONGC NTPC POWERGRID COALINDIA ADANIPORTS ASIANPAINT BHARTIARTL TECHM CORDELIA VINNY HPAL SIGMA BEL BETA2 DIVISLAB ZOMATO").split()
check(f"{len(ordinary)} ordinary company symbols are NOT etf", all(cl(s) == "equity" for s in ordinary) and len(ordinary) >= 30)
check("company name containing ETF / Exchange Traded Fund classifies as etf", cl("XYZ", "Foo Nifty ETF") == "etf" and cl("XYZ", "Bar Exchange Traded Fund") == "etf")
check("company name 'Bharat Forge Limited' is equity", cl("BHARATFORG", "BHARAT FORGE LIMITED") == "equity")
syms = [(s, None) for s in ordinary] + [(f"E{i}ETF", None) for i in range(150)]
prop = classify_instruments.propose(syms, {})
check("override to equity wins over the heuristic", classify_instruments.propose([("NIFTYBETA", None)], {"NIFTYBETA": "equity"})["NIFTYBETA"] == "equity")
check("override to etf wins over the heuristic", classify_instruments.propose([("HDFCBANK", None)], {"HDFCBANK": "etf"})["HDFCBANK"] == "etf")
check("proposed ETF count inside 100-450 passes the gate", classify_instruments.check_band(prop) == 150)
for n in (99, 451):
    try:
        classify_instruments.check_band({f"S{i}": "etf" for i in range(n)})
        check(f"{n} proposed ETFs is outside the band and aborts", False)
    except classify_instruments.ClassifyAbort:
        check(f"{n} proposed ETFs is outside the band and aborts", True)
cur = {s: (k, k != "etf") for s, k in prop.items()}
check("training_eligible false exactly for etf; a second plan is empty (idempotent)",
      classify_instruments.plan_changes(cur, prop) == [] and all(e == (k != "etf") for _, k, e in classify_instruments.plan_changes({}, prop)))
check("NULL (not yet classified) rows are planned for update, never left ambiguous",
      len(classify_instruments.plan_changes({s: (None, True) for s in prop}, prop)) == len(prop))
check("instrument_type 'other' stays eligible", [e for _, k, e in classify_instruments.plan_changes({}, {"X": "other"})] == [True])
with tempfile.TemporaryDirectory() as td:
    p = os.path.join(td, "o.json")
    for body, label in (("{not json", "malformed JSON"), ('["a"]', "non-object"), ('{"A": "fund"}', "invalid type")):
        open(p, "w").write(body)
        try:
            classify_instruments.load_overrides(p)
            check(f"overrides file {label} aborts", False)
        except classify_instruments.ClassifyAbort:
            check(f"overrides file {label} aborts", True)
    open(p, "w").write('{"abc": "etf"}')
    check("valid overrides load (symbols upper-cased); a missing file means none",
          classify_instruments.load_overrides(p) == {"ABC": "etf"} and classify_instruments.load_overrides(os.path.join(td, "none.json")) == {})

# ---------------------------------------------------------------- 10. report helpers
print("== report helpers ==")
A = lambda **k: SimpleNamespace(**{**dict(stock_symbol="X", ex_date=date(2024, 1, 2), action_type="split", subject="s", expected_factor=0.1,
                                          status="applied", reason=None, source="nse", seam_date=None, applied_factor=None,
                                          observed_price_ratio=None, observed_volume_ratio=None), **k})
acts = [A(), A(status="quarantined", reason="volume_inconsistent", seam_date=date(2024, 1, 2), observed_price_ratio=0.1, observed_volume_ratio=60.0),
        A(status="no_seam", reason="no_matching_seam")]
s = adjustment_report.summarize(acts)
check("report: counts by status and reason", s["by_status"] == {"applied": 1, "quarantined": 1, "no_seam": 1} and s["by_reason"][("quarantined", "volume_inconsistent")] == 1)
check("report: quarantine list carries the evidence", "volume_inconsistent" in adjustment_report.quarantine_lines(acts)[0] and "volume_ratio=60" in adjustment_report.quarantine_lines(acts)[0])
mvs = synth(80, 0, 0.5)
mvs.loc[mvs.index[60:], ["open", "high", "low", "close"]] *= 0.25
check("report: unexplained_open finds an uncovered move and respects a covering quarantined row",
      len(adjustment_report.find_unexplained_open(mvs, [])) == 1
      and adjustment_report.find_unexplained_open(mvs, [A(status="quarantined", ex_date=day(mvs, 59))]) == [])

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f_ in failures:
        print("  -", f_)
    sys.exit(1)
print("ALL CHECKS PASSED")
