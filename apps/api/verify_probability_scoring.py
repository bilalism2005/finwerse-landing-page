"""Checks of the daily `probability_scores` stage (services/probability_scoring.py, spec rule 62).

    cd apps/api && python verify_probability_scoring.py [--real <exam_cache.pkl> <cases.pkl>]

Part A needs nothing (fakes): switch default off, never raises, a changed model file is refused, rows follow rule 62
(no went-up or beat-Nifty number at Long), fifths 1-5. Part B (--real, local training data) proves the stage rebuilds the
training inputs exactly from 8 years of candles and scores a real date with the pinned models."""
import hashlib
import os
import pickle
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from services import probability_scoring as ps  # noqa: E402

failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


class FakeSession:
    def __init__(self):
        self.rolled = False

    def rollback(self):
        self.rolled = True


# ---- A1. switch and safety
check("the stage is off unless PROBABILITY_SCORES_ENABLED is on", ps.run_probability_stage(FakeSession(), environ={}).reason == "switched_off")
check("'false' keeps it off", not ps.switch_enabled({"PROBABILITY_SCORES_ENABLED": "false"}))


def boom(session, pinned):
    raise RuntimeError("database down")


s = FakeSession()
out = ps.run_probability_stage(s, environ={"PROBABILITY_SCORES_ENABLED": "true"}, runner=boom)
check("a failure never raises: it returns failed and rolls back", out.failed and out.ran and s.rolled)
blob = pickle.dumps({"models": {"all": "x"}})
try:
    ps.safe_unpickle(blob, "0" * 64)
    check("model bytes that do not match the pinned SHA-256 are refused", False)
except ValueError:
    check("model bytes that do not match the pinned SHA-256 are refused", True)
check("matching bytes load", ps.safe_unpickle(blob, hashlib.sha256(blob).hexdigest())["models"]["all"] == "x")

# ---- A2. rows follow rule 62
pinned = ps.load_pinned()
check("the pinned file names Short 10, Medium 30, Long 126 trading days",
      [pinned["timeframes"][t]["horizon_days"] for t in ps.TIMEFRAMES] == [10, 30, 126])
check("rules 69-70: the pinned file names went-up, went-down and rose/fell-X% models for every timeframe (version p3-4, with the move models)",
      pinned["version"] == "p3-4" and all({"rise", "fall", "tup", "tdn", "touch_pct", "mup", "mdn", "move_conf"} <= set(pinned["timeframes"][t]) for t in ps.TIMEFRAMES)
      and [pinned["timeframes"][t]["touch_pct"] for t in ps.TIMEFRAMES] == [0.05, 0.10, 0.20])
import copy as _copy0  # noqa: E402
pinned = _copy0.deepcopy(pinned)            # the checks below use the beats-most / beat-Nifty pair only
for _tf in pinned["timeframes"].values():
    for _k in ("rise", "fall", "tup", "tdn", "touch_pct", "mup", "mdn", "move_conf"):
        _tf.pop(_k, None)


class Const:
    def __init__(self, k):
        self.k = k

    def predict_proba(self, X):
        p = (np.arange(len(X)) + self.k) / (len(X) + 2)
        return np.c_[1 - p, p]


feats = ["f1", "f2"]
L = {"beats_most_by_fifth": [43.3, 47.8, 50.5, 52.6, 55.7], "went_up_by_fifth": [44.6, 48.2, 49.9, 51.3, 53.8],
     "up_usual_by_fifth": [13.6, 15.7, 16.6, 17.3, 18.6], "down_usual_by_fifth": [12.1, 12.6, 12.5, 12.2, 11.8],
     "usual_loss_by_fifth": [-5.2, -4.6, -4.2, -3.9, -3.5]}
LB = {"beat_nifty_by_fifth": [39.0, 41.5, 43.0, 44.5, 46.5], "beat_nifty_all": 42.9}
models = {}
for tf in pinned["timeframes"].values():
    models[tf["main"]["model_id"]] = {"model": Const(1), "spec": {"features": feats}, "line_table": L}
    models[tf["beat"]["model_id"]] = {"model": Const(1), "spec": {"features": feats}, "line_table": LB}
cases = pd.DataFrame({"symbol": [f"S{i}" for i in range(50)], "f1": 0.0, "f2": 0.0})
for tf in pinned["timeframes"].values():
    cases[f"usual_now{tf['horizon_days']}"] = 0.08
rows = ps.build_rows(cases, models, pinned, pd.Timestamp("2026-12-21").date(), groups={})   # fifth tables only
by = {t: [r for r in rows if r["timeframe"] == t] for t in ps.TIMEFRAMES}
check("three rows per stock", all(len(v) == 50 for v in by.values()))
check("fifths run 1..5 with equal shares", sorted(set(r["score_fifth"] for r in by["short"])) == [1, 2, 3, 4, 5])
top = max(by["short"], key=lambda r: r["model_score"])
check("the top-scored stock shows the top fifth's numbers", top["score_fifth"] == 5 and top["beats_most"] == 56 and top["went_up"] == 54
      and top["went_up_big"] == 19 and top["usual_loss_pct"] == 3.5 and top["usual_move_pct"] == 8.0)
check("Long shows no went-up and no beat-Nifty number, only ranks and beats-most",
      all(r["went_up"] is None and r["beat_nifty"] is None and r["beats_most"] is not None and r["nifty_fifth"] in (1, 2, 3, 4, 5) for r in by["long"]))
check("halves round up (46.5 shows as 47, 50.5 as 51)", ps.half_up(46.5) == 47 and ps.half_up(50.5) == 51 and ps.half_up(43.3) == 43)
check("every row is Low and marked as the live trial (shadow)", all(r["confidence"] == "low" and r["shadow"] for r in rows))

# ---- A1b. rule 65 (owner 2026-12-22): rank first, finer groups, the average stock next to each number
G = ps.load_groups()
check("the committed group table loads, with 13 groups per length", G is not None and len(G["edges"]) == 14
      and all(len(G["horizons"][h]["went_up"]) == 13 for h in ("10", "30", "126")))
grows = ps.build_rows(cases, models, pinned, pd.Timestamp("2026-12-21").date(), groups=G)
gby = {t: [r for r in grows if r["timeframe"] == t] for t in ps.TIMEFRAMES}
gs = sorted(gby["short"], key=lambda r: -r["model_score"])
H = G["horizons"]["10"]
check("ranks run 1..N with the highest score first, out of N", [r["score_rank"] for r in gs] == list(range(1, 51)) and all(r["rank_total"] == 50 for r in gs))
check("the top-scored stock is in the top 1% group and shows that group's numbers with the averages",
      gs[0]["score_group"] == 12 and gs[0]["went_up"] == ps.half_up(H["went_up"][12]) and gs[0]["went_up_avg"] == ps.half_up(H["went_up_all"])
      and gs[0]["beats_most"] == ps.half_up(H["beats_most"][12]) and gs[0]["beats_most_avg"] == 50
      and gs[0]["usual_loss_avg_pct"] == round(abs(H["usual_loss_all_pct"]), 1) and gs[0]["groups_version"] == G["version"])
check("the lowest of 50 stocks (rank share 1/50 = 2%) is in the bottom-2% group", gs[-1]["score_group"] == 1 and gs[-1]["went_up"] == ps.half_up(H["went_up"][1]))
check("group of a rank share matches training/group_study.py", list(ps.group_of(np.array([0.005, 0.01, 0.011, 0.5, 0.99, 0.991, 1.0]), G["edges"])) == [0, 0, 1, 6, 11, 12, 12])
check("the fell-more-than-usual number is no longer stored (no spread)", all(r["fell_big"] is None for r in grows))
check("Long rows keep no went-up and no beat-Nifty number with groups too",
      all(r["went_up"] is None and r["beat_nifty"] is None and r["went_up_avg"] is None and r["score_group"] is not None for r in gby["long"]))

# ---- A1c. rule 69 (owner 2026-12-22): the direct went-up / went-down models, the more probable shown, with its track record
class Fixed:
    def __init__(self, p):
        self.p = np.asarray(p, float)

    def predict_proba(self, X):
        return np.c_[1 - self.p[:len(X)], self.p[:len(X)]]


import copy as _copy  # noqa: E402
pin2 = _copy.deepcopy(pinned)
for tfn, tf in pin2["timeframes"].items():
    tf["rise"] = {"model_id": f"r_{tfn}", "sha256": "x"}
    tf["fall"] = {"model_id": f"f_{tfn}", "sha256": "x"}
TR = {"bands": [{"from": 0, "to": 50, "cases": 0}, {"from": 50, "to": 70, "cases": 9000, "came_true": 54.6, "lowest_year": 40.2, "highest_year": 66.0},
                {"from": 70, "to": 101, "cases": 3000, "came_true": 67.2, "lowest_year": 33.0, "highest_year": 89.4}], "all": 51.0}
TF = {"bands": [{"from": 0, "to": 50, "cases": 0}, {"from": 50, "to": 101, "cases": 5000, "came_true": 51.5, "lowest_year": 45.0, "highest_year": 60.0}], "all": 48.0}
m2 = dict(models)
rise_p = np.r_[np.full(25, 0.75), np.full(25, 0.40)]
fall_p = np.r_[np.full(25, 0.24), np.full(25, 0.58)]
for tfn in pin2["timeframes"]:
    m2[f"r_{tfn}"] = {"model": Fixed(rise_p), "spec": {"features": feats}, "line_table": TR}
    m2[f"f_{tfn}"] = {"model": Fixed(fall_p), "spec": {"features": feats}, "line_table": TF}
drows = ps.build_rows(cases, m2, pin2, pd.Timestamp("2026-12-21").date(), groups={})
d0 = [r for r in drows if r["timeframe"] == "long"]
check("every timeframe (Long too) gets the direct numbers", all(r["dir_n"] is not None for r in drows))
check("the more probable direction is shown: up 75 (track record 67, years 33-89) / down 58 (track record 52, years 45-60)",
      (d0[0]["dir_shown"], d0[0]["dir_n"], d0[0]["dir_came_true"], d0[0]["dir_lowest_year"], d0[0]["dir_highest_year"], d0[0]["up_model"], d0[0]["down_model"]) == ("up", 75, 67, 33, 89, 75, 24)
      and (d0[-1]["dir_shown"], d0[-1]["dir_n"], d0[-1]["dir_came_true"]) == ("down", 58, 52))
check("without pinned direct models the new columns stay empty", all(r["dir_n"] is None and r["up_model"] is None for r in rows))
check("band lookup: a band with no cases gives no track record", ps.band_of(TR, 30) is None and ps.band_of(TR, 70)["came_true"] == 67.2)
pin3 = _copy.deepcopy(pin2)
for tfn, tf in pin3["timeframes"].items():
    tf["tup"] = {"model_id": f"tu_{tfn}", "sha256": "x"}
    tf["tdn"] = {"model_id": f"td_{tfn}", "sha256": "x"}
    tf["touch_pct"] = {"short": 0.05, "medium": 0.10, "long": 0.20}[tfn]
TT = {"bands": [{"from": 0, "to": 30, "cases": 800, "came_true": 26.8, "lowest_year": 18.2, "highest_year": 39.0},
                {"from": 30, "to": 60, "cases": 0}, {"from": 60, "to": 101, "cases": 900, "came_true": 70.6, "lowest_year": 55.0, "highest_year": 80.4}]}
m3 = dict(m2)
for tfn in pin3["timeframes"]:
    m3[f"tu_{tfn}"] = {"model": Fixed(np.full(50, 0.68)), "spec": {"features": feats}, "line_table": TT}
    m3[f"td_{tfn}"] = {"model": Fixed(np.full(50, 0.25)), "spec": {"features": feats}, "line_table": TT}
trows = ps.build_rows(cases, m3, pin3, pd.Timestamp("2026-12-21").date(), groups={})
r0 = [r for r in trows if r["timeframe"] == "medium"][0]
check("rule 70: rose / fell X% at some point for every stock and timeframe, each with its band's track record",
      all(r["tup_n"] == 68 and r["tdn_n"] == 25 for r in trows)
      and (r0["touch_pct"], r0["tup_came_true"], r0["tup_lowest_year"], r0["tup_highest_year"], r0["tdn_came_true"], r0["tdn_lowest_year"]) == (0.10, 71, 55, 80, 27, 18))
check("without pinned touch models the touch columns stay empty", all(r["tup_n"] is None and r["touch_pct"] is None for r in drows))


class Reg:
    def __init__(self, v):
        self.v = v

    def predict(self, X):
        return np.full(len(X), self.v)


pin4 = _copy.deepcopy(pin3)
for tfn, tf in pin4["timeframes"].items():
    tf["mup"] = {"model_id": f"mu_{tfn}", "sha256": "x"}
    tf["mdn"] = {"model_id": f"md_{tfn}", "sha256": "x"}
    tf["move_conf"] = 60
MT = {"by_size": [{"size_from": 5, "size_to": 8, "share_pct": 45.9, "came_true": 57.8, "lowest_year": 38.4, "highest_year": 72.4},
                  {"size_from": 8, "size_to": 12, "share_pct": 40.4, "came_true": 52.7, "lowest_year": 31.1, "highest_year": 83.0}]}
m4 = dict(m3)
for tfn in pin4["timeframes"]:
    m4[f"mu_{tfn}"] = {"model": Reg(0.079), "spec": {"features": feats}, "line_table": MT}
    m4[f"md_{tfn}"] = {"model": Reg(-0.092), "spec": {"features": feats}, "line_table": MT}
mrows = ps.build_rows(cases, m4, pin4, pd.Timestamp("2026-12-21").date(), groups={})
q0 = mrows[0]
check("rule 71: the rise / fall reached in 60 of 100 cases, as sizes in %, with the track record of their size band",
      (q0["mv_conf"], q0["mv_up_pct"], q0["mv_up_came_true"], q0["mv_up_lowest_year"], q0["mv_dn_pct"], q0["mv_dn_came_true"], q0["mv_dn_highest_year"])
      == (60, 7.9, 58, 38, 9.2, 53, 83) and all(r["mv_up_pct"] == 7.9 for r in mrows))
check("without pinned move models the move columns stay empty", all(r["mv_up_pct"] is None for r in trows))

# ---- A2a. newer stocks (owner 2026-12-22): scored, flagged limited history, without moving the established stocks
rng = np.random.default_rng(3)
p_est = rng.random(200)
p_new = rng.random(30)
both = np.r_[p_est, p_new]
lim = np.r_[np.zeros(200, bool), np.ones(30, bool)]
f_both = ps.fifths_with_limited(both, lim)
check("established stocks keep exactly the fifths they get without the newer stocks", np.array_equal(f_both[:200], ps.fifth_of(p_est)))
check("newer stocks get a fifth on the established stocks' scale (1..5)", set(f_both[200:]) <= {1, 2, 3, 4, 5})
check("a newer stock above every established score is in the top fifth, below every one in the bottom",
      ps.fifths_with_limited(np.r_[p_est, [2.0, -1.0]], np.r_[np.zeros(200, bool), [True, True]])[-2:].tolist() == [5, 1])
_ref = np.array([0.1, 0.3, 0.7, 0.9])
check("place_in equals pandas' rank of the value had it joined the established stocks (also with a tie)",
      all(abs(ps.place_in(np.array([v]), _ref)[0] - pd.Series(np.r_[_ref, v]).rank(pct=True).iloc[-1]) < 1e-9 for v in (0.5, 0.3, 0.05, 0.95)))
cases_l = cases.copy()
cases_l["limited"] = [i % 10 == 0 for i in range(len(cases_l))]
rows_l = ps.build_rows(cases_l, models, pinned, pd.Timestamp("2026-12-22").date())
check("rows of newer stocks carry limited_history = true, the rest false",
      sum(r["limited_history"] for r in rows_l) == 3 * int(cases_l["limited"].sum()) and not rows_l[1]["limited_history"])

# ---- A2b. both batch entry points run the stage (staging runs the single job, scripts.run_daily_batch)
here = os.path.dirname(os.path.abspath(__file__))
for script in ("run_daily_batch.py", "run_batch_prices_technical.py"):
    with open(os.path.join(here, "scripts", script), encoding="utf-8") as fh:
        src = fh.read()
    tail = src[src.rindex("hand_over("):] if "hand_over(" in src else ""
    check(f"{script} hands over to the probability stage as its LAST step (fresh process, after alerts and filings)",
          "from scripts.run_probability_stage import hand_over" in src and "run_probability_stage(db)" not in src
          and tail.count("\n") <= 6)
with open(os.path.join(here, "scripts", "run_probability_stage.py"), encoding="utf-8") as fh:
    st = fh.read()
check("the stage script replaces the batch process (execv) and keeps the batch's exit code, failing visibly on its own failure",
      "os.execv(" in st and "--prior-exit" in st and "PROBABILITY_SCORES_FAILED" in st)

# ---- A3. the live check: summary and report (outcome columns never overwrite the stored numbers)
from services import probability_check as pc  # noqa: E402
fake = pd.DataFrame({"timeframe": "short", "score_date": pd.Timestamp("2026-01-05"), "score_fifth": [1, 1, 5, 5], "nifty_fifth": [1, 1, 5, 5],
                     "beats_most": [43, 43, 56, 56], "went_up": [45, 45, 54, 54], "went_up_big": [14, 14, 19, 19], "fell_big": [12, 12, 12, 12],
                     "beat_nifty": [39, 39, 47, 47], "o_beat_most": [0.0, 1.0, 1.0, 1.0], "o_went_up": [0.0, 0.0, 1.0, 1.0],
                     "o_up_big": [0.0, 0.0, 1.0, 0.0], "o_fell_big": [1.0, 0.0, 0.0, 0.0], "o_beat_nifty": [0.0, 0.0, 1.0, 0.0]})
res = pc.summary(fake)
check("live check: by fifth it compares what was said with what happened",
      res["short"]["beats_most"]["by_fifth"][5] == {"said": 56.0, "happened": 100.0, "cases": 2} and res["short"]["went_up"]["by_fifth"][1]["happened"] == 0.0
      and res["short"]["went_up"]["by_fifth"][1]["said"] == 45.0)
check("live check report renders", "beats_most" in pc.report(res, {"medium": 3}) and "3 rows still waiting" in pc.report(res, {"medium": 3}))

# ---- B. real data (optional): the stage's own chunked path, from full history, against the training table
if "--real" in sys.argv:
    cache, cases_path = sys.argv[sys.argv.index("--real") + 1:sys.argv.index("--real") + 3]
    from training.cases import feature_columns
    from training.publish import line_tables
    with open(cache, "rb") as fh:
        data = pickle.load(fh)
    built = pd.read_pickle(cases_path)
    on = built["date"].max()
    day = np.datetime64(on.date())
    chunks_seen = []

    def reader(until, on_chunk, min_sessions=None):
        nifty_rows = [r for r in data["nifty"] if pd.Timestamp(r[0]) <= on]
        syms = sorted(data["stocks"])
        for i in range(0, len(syms), 100):
            chunk = {s: (data["stocks"][s][0][data["stocks"][s][0] <= day], data["stocks"][s][1][data["stocks"][s][0] <= day]) for s in syms[i:i + 100]}
            chunks_seen.append(len(chunk))
            on_chunk({s: v for s, v in chunk.items() if len(v[0])}, nifty_rows)
        return {"stocks": {}, "nifty": nifty_rows}

    live, vols, got = ps.collect_cases(reader, on.date())
    ref = built[built["date"] == on]
    fc = feature_columns(ref)
    m = ref.set_index("symbol")[fc].join(live.set_index("symbol")[fc], rsuffix="_live", how="inner")
    dev = pd.concat([(m[c] - m[c + "_live"]).abs() for c in fc], axis=1).max(axis=1)
    off = dev[dev > 0.01]          # one stock moving shifts the others' ranks by about 1/1757; that is not a difference
    # Known: a stock with no candle on the last day(s) of a week had that week's bar dated on its last trading day in
    # training (built later); live, mid-week, the week is correctly not finished. Allowed for at most 0.5% of stocks.
    check(f"read in {len(chunks_seen)} chunks: {len(m) - len(off)} of {len(ref)} stocks on {on.date()} get exactly the training inputs; "
          f"different: {list(off.index)}", got == on and len(m) == len(ref) and len(off) <= 0.005 * len(ref))
    real = {}
    art = os.path.join(os.path.dirname(os.path.abspath(__file__)), "training", "artifacts")
    for tf in pinned["timeframes"].values():
        lt = line_tables(tf["horizon_days"])
        for role in ("main", "beat"):
            with open(os.path.join(art, f"{tf[role]['model_id']}.pkl"), "rb") as fh:
                obj = ps.safe_unpickle(fh.read(), tf[role]["sha256"])
            real[tf[role]["model_id"]] = {"model": obj["models"]["all"], "spec": obj["spec"], "line_table": lt[role]}

    class Capture:
        def __init__(self):
            self.rows = []

        def execute(self, stmt, rows):
            self.rows.extend(rows)

        def commit(self):
            pass

    cap = Capture()
    res = ps.run_scoring(cap, pinned, market_reader=reader, today=on.date(), models=real)
    sh = pd.DataFrame([r for r in cap.rows if r["timeframe"] == "short"])
    print(sh[["model_score", "score_fifth", "beats_most", "nifty_fifth", "beat_nifty", "went_up", "went_up_big", "usual_move_pct"]].describe().round(1).to_string())
    check(f"real run: {res.stocks} stocks, {res.rows} rows written, fifths balanced, usual moves all at or under 100%",
          res.rows == 3 * res.stocks and sh["score_fifth"].value_counts().min() >= 0.18 * len(sh) and sh["usual_move_pct"].dropna().max() <= 100)

if "--real" in sys.argv:
    past = built[built["date"] == pd.Timestamp("2025-06-02")] if (built["date"] == pd.Timestamp("2025-06-02")).any() else built[built["date"] == sorted(built["date"].unique())[-40]]
    d0 = past["date"].iloc[0]
    rows15 = pd.DataFrame({"stock_symbol": past["symbol"].to_numpy(), "score_date": d0, "timeframe": "short", "horizon_days": 15,
                           "usual_move_pct": 100 * past["usual15"].to_numpy()})
    nifty_all = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
    got = pc.outcomes(rows15, data["stocks"], nifty_all).set_index("stock_symbol")
    exp = past.set_index("symbol")
    same = lambda a, b: bool(np.allclose(np.nan_to_num(a.to_numpy(float), nan=-9), np.nan_to_num(b.to_numpy(float), nan=-9)))  # noqa: E731
    check(f"live check on {d0.date()} (15 days later) gives exactly the training outcomes for {len(got)} stocks: went up, went down, beat the Nifty, beat most",
          same(got["o_went_up"], exp.loc[got.index, "rise15"]) and same(got["o_went_down"], exp.loc[got.index, "fall15"])
          and same(got["o_beat_nifty"], exp.loc[got.index, "beat15"]) and same(got["o_beat_most"], exp.loc[got.index, "xs15"]))

print()
if failures:
    print(f"{len(failures)} CHECK(S) FAILED: {failures}")
    sys.exit(1)
print("ALL CHECKS PASSED")
