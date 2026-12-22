"""The one-time final exam (rules 12-14, section 6). Frozen candidates are judged ONCE on the locked years (signal dates
from the lock date on). Nothing is trained on those years: each frozen model file is loaded as it is and scores them.

Three steps:
  rehearse  the same code on development data only: a pretend lock date inside 2015-2021, candidates re-frozen with
            their exact recipe up to that date, a throwaway ledger and registry. Proves the pipeline and its refusals
            without touching the locked years. Run it first, as often as needed.
            python -m training.exam rehearse <dev_cache.pkl> --lock 2020-01-01 --out rehearsal.json
  export    READ-ONLY export of candles and the Nifty 50 up to today (the locked years included), to a local file.
            Needs the owner's approval flag. Run with the API's environment (database access).
            venv/Scripts/python.exe -m training.exam export <exam_cache.pkl> --owner-approved
  run       the exam itself, once per frozen candidate. Refuses an unknown, altered or already examined candidate.
            Writes a start row per candidate to the ledger BEFORE any result is computed, then the result rows, and a
            `final_exam` row per candidate to the registry.
            python -m training.exam run <exam_cache.pkl> --owner-approved --out exam.json

Decision rule fixed before the run: the six primary candidates decide what is shown; the two alternates (one model per
stock trend) are reported beside them and are never swapped in on their exam result, since choosing on the exam would
spend it twice."""
import argparse
import json
import os
import pickle
import sys
from datetime import date, datetime, timedelta, timezone
from statistics import NormalDist

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import numpy as np
import pandas as pd

from training import config
from training.cases import build_cases, rank_features, signal_calendar
from training.condition_stats import judge
from training.evaluate import make_model, measure, rank_ic, walk_forward
from training.ledger import Ledger, spec_hash

ARTIFACTS = os.path.join(os.path.dirname(__file__), "artifacts")
REGISTRY = os.path.join(os.path.dirname(__file__), "..", "..", "..", "research", "training-registry.jsonl")

PRIMARY = {"180c236267b0fa87": "xs15", "d7f49fc14b33a3c2": "xs60", "6172499df9ec0a67": "xs170",
           "da69e340a06ad6c8": "beat15", "82c8598b4bd8163e": "beat60", "52e1857e7e6794cc": "beat170"}
ALTERNATES = {"b3182be90d33b10e": "xs15 per stock trend", "fde05ab1ebe73b64": "xs60 per stock trend"}
LONG = 170


# ---------------------------------------------------------------- candidates: frozen, intact, not yet examined
def registry_rows(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(x) for x in fh if x.strip()]


def load_frozen(h, registry_path, artifacts_dir):
    rows = [r for r in registry_rows(registry_path) if r.get("spec_hash") == h]
    frozen = [r for r in rows if r.get("status") == "frozen_candidate" and r.get("spec")]
    if not frozen:
        raise SystemExit(f"refusing: {h} is not a frozen candidate in the registry")
    if any(r.get("status") == "final_exam" for r in rows):
        raise SystemExit(f"refusing: {h} has already been examined (registry)")
    path = os.path.join(artifacts_dir, f"{h}.pkl")
    if not os.path.exists(path):
        raise SystemExit(f"refusing: the model file of {h} is missing")
    with open(path, "rb") as fh:
        art = pickle.load(fh)
    if spec_hash(art["spec"]) != h or art["spec"] != frozen[-1]["spec"]:
        raise SystemExit(f"refusing: the model file of {h} does not match its frozen specification")
    return art["spec"], art["models"]


def exam_starts(ledger, h):
    starts = [r for r in ledger.rows() if r["event"] == "start" and r["spec"].get("check") == "final_exam" and r["spec"].get("exam_of") == h]
    done = {r["trial_id"] for r in ledger.rows() if r["event"] == "result"}
    return starts, [s for s in starts if s["trial_id"] in done]


# ---------------------------------------------------------------- scoring and frames
def split_col(spec):
    return {"stock": f"cond{spec['horizon']}", "nifty": f"condn{spec['horizon']}", "tier": "tier"}.get(spec.get("split") or "")


def predict(models, spec, rows, base_rate):
    feats, col = spec["features"], split_col(spec)
    if not col:
        return models["all"].predict_proba(rows[feats])[:, 1]
    p = np.full(len(rows), base_rate)                       # same fallback as the walk-forward: the training base rate
    for value, m in models.items():
        sel = (rows[col] == value).to_numpy()
        if sel.any():
            p[sel] = m.predict_proba(rows.loc[sel, feats])[:, 1]
    return p


def fit_frozen(cases, spec, lock):
    """The recipe of freeze.py, fitted on cases whose outcome was known before `lock` (rehearsal only)."""
    hz, y_col = spec["horizon"], f"{spec['label']}{spec['horizon']}"
    d = cases[cases[y_col].notna() & (cases[f"exit{hz}"] < pd.Timestamp(lock))]
    col = split_col(spec)
    models = {}
    if col:
        for value in d[col].dropna().unique():
            part = d[d[col] == value]
            if len(part) >= 5000:
                models[value] = make_model(spec["model"]).fit(part[spec["features"]], part[y_col])
    else:
        models["all"] = make_model(spec["model"]).fit(d[spec["features"]], d[y_col])
    return models


def nifty_at(nifty, dates):
    idx = nifty.index.searchsorted(pd.DatetimeIndex(dates), side="right") - 1
    v = nifty.to_numpy()[np.clip(idx, 0, None)]
    return np.where(idx >= 0, v, np.nan)


def frame(rows, spec, p, nifty, base_rate):
    hz, lab = spec["horizon"], spec["label"]
    t = pd.DataFrame({"sym_id": rows["sym_id"].to_numpy(), "date": rows["date"].to_numpy(), "y": rows[f"{lab}{hz}"].to_numpy(),
                      "ret": rows[f"ret{hz}"].to_numpy(), "p": p, "base_rate": base_rate,
                      "out_rise": rows[f"rise{hz}"].to_numpy(), "out_fall": rows[f"fall{hz}"].to_numpy(),
                      "out_beat": rows[f"beat{hz}"].to_numpy(), "out_xs": rows[f"xs{hz}"].to_numpy(),
                      "cond": rows[f"cond{hz}"].to_numpy(), "exit": rows[f"exit{hz}"].to_numpy()})
    t["year"] = pd.DatetimeIndex(t["date"]).year
    t["nifty_ret"] = nifty_at(nifty, t["exit"]) / nifty_at(nifty, t["date"]) - 1
    return t


def market_condition(nifty):
    """Mark 4's four conditions: Nifty trailing-60-day return up or down, by trailing-60-day volatility above or below
    its long-run median (an expanding median, so only past days are used)."""
    r60 = nifty / nifty.shift(60) - 1
    v60 = nifty.pct_change().rolling(60).std()
    med = v60.expanding(min_periods=250).median()
    lab = np.where(r60 >= 0, "up", "down")
    lab = pd.Series([f"{a}_{'high' if b else 'low'}_vol" for a, b in zip(lab, (v60 > med).to_numpy())], index=nifty.index)
    lab[r60.isna() | med.isna()] = None
    return lab


# ---------------------------------------------------------------- measurements
def independent(t, hz):
    dates = np.sort(t["date"].unique())
    keep = set(dates[::max(1, int(np.ceil(hz / config.SIGNAL_EVERY)))])
    return t[t["date"].isin(keep)]


def ic_interval(t, n=600, seed=1):
    ic = t.groupby("date").apply(lambda g: g["p"].rank().corr(g["ret"].rank()) if len(g) > 20 else np.nan, include_groups=False).dropna()
    q = ic.index.to_period("Q").astype(str)
    blocks = [ic[q == k].to_numpy() for k in sorted(set(q))]
    rng = np.random.default_rng(seed)
    s = [np.concatenate([blocks[i] for i in rng.integers(0, len(blocks), len(blocks))]).mean() for _ in range(n)]
    return [round(float(np.percentile(s, 2.5)), 4), round(float(np.percentile(s, 97.5)), 4)]


def fifths(t):
    q = np.minimum((t.groupby("date")["p"].rank(pct=True) * 5).astype(int), 4)
    return [round(100 * float(v), 1) for v in t.groupby(q)["y"].mean().reindex(range(5)).to_numpy()]


def marks_1_3(t):
    m = measure(t)
    return {"logloss_gain_pct": m["logloss_gain_pct"], "same_day_pts": m["same_day_pts"],
            "mark1": m["logloss_gain_pct"] >= config.MARK1_LOGLOSS_GAIN_PCT, "mark3": m["same_day_pts"] >= config.MARK3_TOP_FIFTH_PTS}


def edge_over_guessing(t, outcome):
    """Track record (the model's lean, score 50 or above = yes, matched what happened) against plain guessing in the same
    condition (the stock's own trend over the look-back), counted on independent cases."""
    rows, n_all, edge_sum = {}, 0, 0.0
    for c, g in t[t[outcome].notna()].groupby("cond"):
        y = g[outcome].to_numpy()
        acc = float(((g["p"].to_numpy() >= 0.5) == (y == 1)).mean())
        guess = float(max(y.mean(), 1 - y.mean()))
        rows[str(c)] = {"right_pct": round(100 * acc, 1), "guess_pct": round(100 * guess, 1), "edge_pp": round(100 * (acc - guess), 1), "cases": int(len(g))}
        n_all += len(g)
        edge_sum += len(g) * (acc - guess)
    return {"edge_pp": round(100 * edge_sum / max(n_all, 1), 2), "by_condition": rows}


def shown_lines(t_all, exam_years, hz, nf_long):
    """The lines a user is shown, rebuilt for each exam year only from cases whose outcome was known before that year:
    rise / fall by definition B at 15 and 60 days (rule 58), the long-run line at 170 days (rule 60), and the beat-Nifty
    and beats-most-stocks lines by definition B."""
    from training.long_line import fit_link, logit, nifty_frame, sig
    t_all = t_all.copy()
    t_all["tenth"] = np.minimum((t_all.groupby("date")["p"].rank(pct=True) * 10).astype(int), 9)
    lag = pd.Timedelta(days=int(hz * 1.6) + 5)
    nf = None
    if hz == LONG:
        import training.long_line as ll
        ll.HZ = LONG
        nf = nifty_frame(nf_long)
        t_all["ndate"] = nf.index[np.clip(nf.index.searchsorted(t_all["date"], side="right") - 1, 0, None)]
        t_all["m"] = nf.loc[t_all["ndate"], "fwd"].to_numpy()
    out = {}
    for outcome in ("out_rise", "out_fall", "out_beat", "out_xs"):
        d = t_all[t_all[outcome].notna()]
        ys, ps, per_year = [], [], {}
        for year in exam_years:
            start = pd.Timestamp(int(year), 1, 1)
            past = d[(d["date"] < start - lag) & (d["exit"] < start)]
            now = d[d["year"] == year]
            if not len(now) or not len(past):
                continue
            if hz == LONG and outcome in ("out_rise", "out_fall"):
                g = past.dropna(subset=["m"]).groupby(["date", "tenth"]).agg(s=("out_rise", "mean"), n=("out_rise", "size"), m=("m", "first")).reset_index()
                _, _, lift = fit_link(g)
                nr = nf[nf["exit"] < start]["fwd"].dropna().iloc[::5]
                rise = sig(logit(float((nr > 0).mean())) + lift[now["tenth"].to_numpy()] - lift.mean())
                p = rise if outcome == "out_rise" else 1 - rise
            else:
                p = now["tenth"].map(past.groupby("tenth")[outcome].mean()).to_numpy(dtype=float)
            y = now[outcome].to_numpy()
            ys.append(y)
            ps.append(p)
            per_year[int(year)] = {"said": round(100 * float(np.nanmean(p)), 1), "happened": round(100 * float(y.mean()), 1)}
        if not ys:
            continue
        y, p = np.concatenate(ys), np.concatenate(ps)
        r = judge(y, p)
        ok = ~np.isnan(p)
        r.pop("table", None)
        r["brier"] = round(float(((p[ok] - y[ok]) ** 2).mean()), 4)
        r["plain_guess_pct"] = round(100 * float(max(y.mean(), 1 - y.mean())), 1)
        r["year_error_pts"] = round(float(np.mean([abs(v["said"] - v["happened"]) for v in per_year.values()])), 1)
        r["by_year"] = per_year
        r["method"] = "long-run level + score tenth (rule 60)" if hz == LONG and outcome in ("out_rise", "out_fall") else "definition B (rule 58)"
        out[outcome[4:]] = r
    return out


def examine_one(spec, t_exam, t_dev, hz, n_candidates, nf_long, lock):
    """All marks for one candidate. t_exam: frozen-model scores on the locked years; t_dev: walk-forward scores of the
    same recipe on the development years (for mark 4's development years and the shown lines' earlier cases)."""
    t = t_exam[t_exam["y"].notna()]
    res = {"cases": int(len(t)), "independent_cases": int(len(independent(t, hz))),
           "signal_dates": [str(t["date"].min().date()), str(t["date"].max().date())]}
    m = measure(t)
    res["measure"] = {k: v for k, v in m.items() if k != "calibration_table"}
    ic = rank_ic(t, hz)
    res["rank_ic"] = ic
    res["ic_interval"] = ic_interval(t)
    from sklearn.metrics import roc_auc_score
    res["auc"] = round(float(roc_auc_score(t["y"], t["p"])), 4)
    fif = fifths(t)
    res["fifths_pct"] = fif
    steps_ok = all(fif[i + 1] - fif[i] >= -config.ORDER_STEP_TOLERANCE_PTS for i in range(4))
    marks = {}
    marks["1_logloss"] = m["logloss_gain_pct"] >= config.MARK1_LOGLOSS_GAIN_PCT
    marks["2_order"] = bool(steps_ok and fif[4] > fif[0] and res["ic_interval"][0] > 0)
    marks["3_top_fifth"] = m["same_day_pts"] >= config.MARK3_TOP_FIFTH_PTS
    # mark 4: per test year (development and locked) and per market condition
    years = {}
    for frame_, tag in ((t_dev[t_dev["y"].notna()], "dev"), (t, "exam")):
        for y, g in frame_.groupby("year"):
            if len(independent(g, hz)) >= config.MIN_INDEPENDENT_CASES and g["date"].nunique() >= 5:
                years[f"{tag}_{int(y)}"] = marks_1_3(g)
    conds = {}
    for c, g in t.groupby("mkt_cond"):
        if len(independent(g, hz)) >= config.MIN_INDEPENDENT_CASES and g["date"].nunique() >= 5:
            conds[str(c)] = marks_1_3(g)
    year_share = float(np.mean([v["mark1"] and v["mark3"] for v in years.values()])) if years else 0.0
    cond_held = int(sum(v["mark1"] and v["mark3"] for v in conds.values()))
    marks["4_years_conditions"] = bool(year_share >= config.MARK4_YEAR_SHARE and cond_held >= config.MARK4_CONDITIONS)
    res["mark4"] = {"years": years, "conditions": conds, "year_share_held": round(year_share, 2), "conditions_held": cond_held}
    bar = NormalDist().inv_cdf(1 - config.EXAM_ONE_SIDED_ALPHA / max(n_candidates, 1))
    marks["5_tries"] = bool(ic["ic_t"] == ic["ic_t"] and ic["ic_t"] >= bar)
    res["mark5"] = {"ic_t": ic["ic_t"], "bar": round(bar, 2), "candidates_examined": n_candidates,
                    "development_tries": Ledger().tries()}
    edge = edge_over_guessing(t, "y")
    res["edge"] = edge
    acc = m["accuracy_pct"] / 100
    too_good = acc >= config.LEAKAGE_REVIEW_ACCURACY or res["auc"] > config.LEAKAGE_REVIEW_AUC or edge["edge_pp"] >= config.LEAKAGE_REVIEW_EDGE_PP
    marks["6_leakage"] = not too_good
    if spec["label"] == "beat":
        q = t.groupby("date")["p"].rank(pct=True)
        per = (t["ret"] - t["nifty_ret"])[q > 0.8].groupby(t["date"][q > 0.8]).mean().to_frame("x")
        from training.evaluate import _block_ci
        res["beat_excess_top_fifth_pct"] = {"mean": round(100 * float(per["x"].mean()), 2), "ci": _block_ci(per, "x")}
        res["beat_excess_all_pct"] = round(100 * float((t["ret"] - t["nifty_ret"]).mean()), 2)
        res["beat_excess_positive"] = bool(res["beat_excess_top_fifth_pct"]["ci"][0] > 0)
    res["marks"] = marks
    all_marks = all(marks.values()) and res.get("beat_excess_positive", True)
    n_ind = res["independent_cases"]
    if too_good:
        label = "leakage_review"
    elif n_ind < config.CONFIDENCE_MIN_CASES or edge["edge_pp"] < config.CONFIDENCE_MEDIUM_EDGE_PP:
        label = "low"
    elif edge["edge_pp"] >= config.CONFIDENCE_HIGH_EDGE_PP and all_marks:
        label = "high"
    else:
        label = "medium"
    res["all_marks_pass"] = bool(all_marks)
    res["exam_label"] = label
    res["label_note"] = "shown capped at Low until the live trial ends without a fail (rule 43)"
    exam_years = sorted(t_exam["year"].unique())
    res["shown_lines"] = shown_lines(pd.concat([t_dev, t_exam], ignore_index=True), exam_years, hz, nf_long)
    return res


# ---------------------------------------------------------------- the shared exam procedure
def examine(cases, nifty, nf_long, lock, until, candidates, ledger, registry_path, mode, resume=False):
    """candidates: {hash: (spec, models)}. cases: every case (development and exam period) from one build."""
    if not candidates:
        raise SystemExit("refusing: no candidates")
    ledger_rows = {}
    for h in candidates:
        starts, finished = exam_starts(ledger, h)
        if finished:
            raise SystemExit(f"refusing: {h} has already been examined (ledger)")
        if starts and not resume:
            raise SystemExit(f"refusing: an exam of {h} was started and did not finish; rerun with --resume-after-crash "
                             "only if no result was ever read")
    settings = {k: getattr(config, k) for k in dir(config) if k.isupper() and k.startswith(("LEAKAGE", "CONFIDENCE", "MARK", "MIN_IND", "ORDER", "EXAM"))}
    for h in candidates:     # rule 15: every exam is written down BEFORE its result is computed
        ledger_rows[h] = ledger.start({"check": "final_exam", "exam_of": h, "mode": mode, "lock_date": str(lock),
                                       "until": str(until), "settings": settings, "primary": h in PRIMARY})
    mk = market_condition(nifty)
    cases = cases.copy()
    cases["mkt_cond"] = mk.reindex(cases["date"]).to_numpy()
    lock_ts, until_ts = pd.Timestamp(lock), pd.Timestamp(until)
    results = {}
    for h, (spec, models) in candidates.items():
        hz, y_col = spec["horizon"], f"{spec['label']}{spec['horizon']}"
        dev = cases[cases["date"] < lock_ts].copy()
        for c in ("rise", "fall", "beat", "xs", "ret", "raw", "big_rise", "big_fall"):          # outcomes not known by the lock date
            dev.loc[dev[f"exit{hz}"] >= lock_ts, f"{c}{hz}"] = np.nan
        dev.loc[dev[f"exit{hz}"] >= lock_ts, f"exit{hz}"] = pd.NaT
        base_rate = float(dev.loc[dev[y_col].notna(), y_col].mean())
        test = cases[(cases["date"] >= lock_ts) & (cases["date"] < until_ts) & cases[y_col].notna()]
        t_exam = frame(test, spec, predict(models, spec, test, base_rate), nifty, base_rate)
        t_exam["mkt_cond"] = test["mkt_cond"].to_numpy()
        years = [y for y in config.TEST_YEARS if y < lock_ts.year]
        wf = walk_forward(dev, spec["features"], spec["label"], hz, spec["model"], condition=split_col(spec), years=years)
        extra = dev[["sym_id", "date", f"cond{hz}", f"exit{hz}", "mkt_cond"]].rename(columns={f"cond{hz}": "cond", f"exit{hz}": "exit"})
        t_dev = wf.merge(extra, on=["sym_id", "date"], how="left")
        t_dev["nifty_ret"] = np.nan
        res = examine_one(spec, t_exam, t_dev, hz, len(candidates), nf_long, lock)
        res.update({"spec_hash": h, "role": PRIMARY.get(h) or ALTERNATES.get(h) or "rehearsal", "primary": h in PRIMARY or mode == "rehearsal",
                    "label": spec["label"], "horizon": hz, "split": spec.get("split") or "", "base_rate_pct": round(100 * base_rate, 1)})
        ledger.result(ledger_rows[h], {k: v for k, v in res.items() if k != "shown_lines"})
        with open(registry_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"spec_hash": h, "status": "final_exam", "mode": mode, "exam_label": res["exam_label"],
                                 "all_marks_pass": res["all_marks_pass"], "marks": res["marks"], "edge_pp": res["edge"]["edge_pp"],
                                 "cases": res["cases"], "independent_cases": res["independent_cases"], "ic": res["rank_ic"]["ic"],
                                 "lock_date": str(lock), "until": str(until), "at": datetime.now(timezone.utc).isoformat()}, sort_keys=True) + "\n")
        results[h] = res
        print(json.dumps({"hash": h, "role": res["role"], "ic": res["rank_ic"]["ic"], "ic_t": res["rank_ic"]["ic_t"],
                          "marks": res["marks"], "edge_pp": res["edge"]["edge_pp"], "label": res["exam_label"]}), flush=True)
    return results


def build(stocks, nifty_rows):
    nifty = pd.Series({pd.Timestamp(d): v for d, v in nifty_rows}).sort_index()
    return rank_features(build_cases(stocks, nifty, signal_calendar(nifty))), nifty


# ---------------------------------------------------------------- commands
def cmd_rehearse(a):
    lock = date.fromisoformat(a.lock)
    if not (date(2016, 1, 1) <= lock <= date(2021, 1, 1)):
        raise SystemExit("the rehearsal lock must fall inside the development years")
    from training.run import load_cases
    cases = load_cases(a.cache)
    if cases["date"].max() >= pd.Timestamp(config.EXAM1_LOCK_DATE):
        raise SystemExit("refusing: the rehearsal data reaches the locked years")
    with open(a.cache, "rb") as fh:
        nifty = pd.Series({pd.Timestamp(d): v for d, v in pickle.load(fh)["nifty"]}).sort_index()
    with open(a.nifty_long, "rb") as fh:
        nf_long = pickle.load(fh)["nifty"]
    work = os.path.abspath(a.work)
    os.makedirs(os.path.join(work, "artifacts"), exist_ok=True)
    reg, led = os.path.join(work, "registry.jsonl"), os.path.join(work, "ledger.jsonl")
    for p in (reg, led):
        if os.path.exists(p):
            os.remove(p)
    real = {r["spec_hash"]: r["spec"] for r in registry_rows(REGISTRY) if r.get("spec_hash") in (a.hashes.split(",") if a.hashes else list(PRIMARY) + list(ALTERNATES)) and r.get("spec")}
    candidates = {}
    for h0, spec0 in real.items():
        spec = {**spec0, "lock_date": lock.isoformat(), "rehearsal_of": h0}
        models = fit_frozen(cases, spec, lock)
        h = spec_hash(spec)
        with open(os.path.join(work, "artifacts", f"{h}.pkl"), "wb") as fh:
            pickle.dump({"spec": spec, "models": models}, fh)
        with open(reg, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"spec_hash": h, "status": "frozen_candidate", "spec": spec}) + "\n")
        candidates[h] = load_frozen(h, reg, os.path.join(work, "artifacts"))
        print(f"rehearsal candidate {h} (recipe of {h0}) frozen through {lock}", flush=True)
    ledger = Ledger(led)
    res = examine(cases, nifty, nf_long, lock, config.EXAM1_LOCK_DATE, candidates, ledger, reg, "rehearsal")
    checks = {}
    try:                                                      # a second exam of the same candidate must be refused
        examine(cases, nifty, nf_long, lock, config.EXAM1_LOCK_DATE, {h: candidates[h] for h in list(candidates)[:1]}, ledger, reg, "rehearsal")
        checks["second_run_refused"] = False
    except SystemExit:
        checks["second_run_refused"] = True
    try:
        load_frozen("0" * 16, reg, os.path.join(work, "artifacts"))
        checks["unfrozen_refused"] = False
    except SystemExit:
        checks["unfrozen_refused"] = True
    h = list(candidates)[0]
    try:
        load_frozen(h, reg, os.path.join(work, "artifacts"))
        checks["examined_refused_by_registry"] = False
    except SystemExit:
        checks["examined_refused_by_registry"] = True
    tampered = os.path.join(work, "artifacts", f"{h}.pkl")
    with open(tampered, "rb") as fh:
        art = pickle.load(fh)
    art["spec"] = {**art["spec"], "horizon": 1}
    with open(reg + ".t", "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"spec_hash": "f" * 16, "status": "frozen_candidate", "spec": art["spec"]}) + "\n")
    with open(os.path.join(work, "artifacts", "f" * 16 + ".pkl"), "wb") as fh:
        pickle.dump(art, fh)
    try:
        load_frozen("f" * 16, reg + ".t", os.path.join(work, "artifacts"))
        checks["altered_file_refused"] = False
    except SystemExit:
        checks["altered_file_refused"] = True
    checks["real_ledger_untouched"] = not any(r["spec"].get("check") == "final_exam" for r in Ledger().rows() if r["event"] == "start")
    print("rehearsal checks:", checks, flush=True)
    if a.out:
        with open(a.out, "w") as fh:
            json.dump({"lock": str(lock), "checks": checks, "results": res}, fh, indent=1, default=str)
    return 0 if all(checks.values()) else 1


def cmd_export(a):
    if not a.owner_approved:
        raise SystemExit("refusing: the exam export needs the owner's approval (--owner-approved)")
    from sqlalchemy import text
    from training.export import read_market
    until = date.today() + timedelta(days=1)
    data = read_market(until)
    from database import SessionLocal
    db = SessionLocal()
    try:
        db.execute(text("set transaction read only"))
        nf_long = [(r[0], float(r[1])) for r in db.execute(text("select date, close from nifty_index_candles where close > 0 order by date"))]
    finally:
        db.rollback()
        db.close()
    with open(a.out, "wb") as fh:
        pickle.dump({**data, "nifty_long": nf_long, "lock_date": config.EXAM1_LOCK_DATE.isoformat(), "until": until.isoformat(),
                     "programme": config.PROGRAMME_VERSION, "exam_export": True}, fh)
    latest = max(d[-1] for d, _ in data["stocks"].values())
    print(f"exam export: stocks {len(data['stocks'])} nifty {len(data['nifty'])} nifty_long {len(nf_long)} latest {latest}")
    return 0


def cmd_run(a):
    if not a.owner_approved:
        raise SystemExit("refusing: the final exam needs the owner's approval (--owner-approved)")
    hashes = list(PRIMARY) + list(ALTERNATES)
    candidates = {h: load_frozen(h, REGISTRY, ARTIFACTS) for h in hashes}         # refuses before anything is read
    for h, (spec, _) in candidates.items():
        if spec["lock_date"] != config.EXAM1_LOCK_DATE.isoformat() or pd.Timestamp(spec["trained_through"]) >= pd.Timestamp(config.EXAM1_LOCK_DATE):
            raise SystemExit(f"refusing: {h} was not frozen before the lock date")
    with open(a.cache, "rb") as fh:
        data = pickle.load(fh)
    if not data.get("exam_export") or data.get("lock_date") != config.EXAM1_LOCK_DATE.isoformat():
        raise SystemExit("refusing: not an exam export")
    built = a.cache + ".cases.pkl"
    if os.path.exists(built) and os.path.getmtime(built) >= os.path.getmtime(a.cache):
        cases = pd.read_pickle(built)
        nifty = pd.Series({pd.Timestamp(d): v for d, v in data["nifty"]}).sort_index()
    else:
        cases, nifty = build(data["stocks"], data["nifty"])
        cases.to_pickle(built)
    # the development part must rebuild the cases the candidates were trained on (same data, same code)
    check = {}
    for h, (spec, _) in candidates.items():
        hz, y_col = spec["horizon"], f"{spec['label']}{spec['horizon']}"
        n = int((cases[y_col].notna() & (cases[f"exit{hz}"] < pd.Timestamp(config.EXAM1_LOCK_DATE))).sum())
        check[h] = {"training_cases_frozen": spec["training_cases"], "rebuilt": n}
    print("development cases rebuilt vs frozen:", json.dumps(check), flush=True)
    res = examine(cases, nifty, data["nifty_long"], config.EXAM1_LOCK_DATE, data["until"], candidates, Ledger(), REGISTRY, "final",
                  resume=a.resume_after_crash)
    if a.out:
        with open(a.out, "w") as fh:
            json.dump({"lock": config.EXAM1_LOCK_DATE.isoformat(), "until": data["until"], "rebuild_check": check, "results": res}, fh, indent=1, default=str)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("rehearse")
    r.add_argument("cache")
    r.add_argument("--nifty-long", required=True)
    r.add_argument("--lock", default="2020-01-01")
    r.add_argument("--hashes", default="")
    r.add_argument("--work", required=True)
    r.add_argument("--out", default=None)
    e = sub.add_parser("export")
    e.add_argument("out")
    e.add_argument("--owner-approved", action="store_true")
    x = sub.add_parser("run")
    x.add_argument("cache")
    x.add_argument("--owner-approved", action="store_true")
    x.add_argument("--resume-after-crash", action="store_true")
    x.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    return {"rehearse": cmd_rehearse, "export": cmd_export, "run": cmd_run}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
