"""The `probability_scores` daily batch stage (spec/capabilities/probability-scores.md rules 26 and 62).

After Job A has stored today's candles, every eligible stock is scored for Short / Medium / Long with the frozen models
in `model_artifacts`, using the SAME code that built the training cases (training.cases.build_cases + rank_features), and
three rows per stock are upserted into `stock_probability_daily`. The shown numbers are looked up from each model's
stored line table (past outcome rates by score fifth, built from out-of-sample tests). Nothing is trained here and
nothing runs at request time.

Safety: a model is unpickled only if the SHA-256 of its stored bytes equals the value pinned in
config/probability_models.json (committed to the repo), so a changed database row cannot run code here.
Switch: PROBABILITY_SCORES_ENABLED (default OFF until the owner turns it on). The stage never raises.
"""
import hashlib
import json
import logging
import os
import pickle
import time
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, List, Optional

import numpy as np
import pandas as pd
from sqlalchemy import text

logger = logging.getLogger(__name__)

ENV_SWITCH = "PROBABILITY_SCORES_ENABLED"
PINNED_PATH = os.path.join(os.path.dirname(__file__), "..", "config", "probability_models.json")
# Owner 2026-12-22 (rule 65): the shown numbers come from FINER rank groups (top 1%, 1-2%, 2-5% ...), each with the
# average stock's number next to it, plus the stock's rank among the day's stocks. Out-of-sample 2016-2026.
GROUPS_PATH = os.path.join(os.path.dirname(__file__), "..", "config", "probability_groups.json")
MIN_STOCKS = 500                  # fewer stocks with today's candle = a stale day: skip rather than rank a few
# Owner 2026-12-22: score newer stocks too, flagged limited history. Below ~3 months of prices almost every input
# (1-month change, 63-day swings, the usual move) is missing, so those are still left out.
LIMITED_MIN_SESSIONS = 60
TIMEFRAMES = ("short", "medium", "long")
ROLES = ("main", "beat", "rise", "fall", "tup", "tdn", "mup", "mdn")   # tup/tdn rule 70; mup/mdn: biggest move made 60 in 100 (rule 71)


def switch_enabled(environ=None) -> bool:
    raw = (environ if environ is not None else os.environ).get(ENV_SWITCH)
    return str(raw).strip().lower() in ("true", "1", "yes", "on") if raw is not None else False


def load_pinned(path: str = PINNED_PATH) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def safe_unpickle(blob: bytes, expected_sha256: str):
    digest = hashlib.sha256(blob).hexdigest()
    if digest != expected_sha256:
        raise ValueError("model bytes do not match the pinned SHA-256")
    return pickle.loads(blob)  # noqa: S301 - only bytes whose hash is pinned in the repo


def load_models(session, pinned: dict) -> Dict[str, dict]:
    """{model_id: {"model": estimator, "spec": dict, "line_table": dict}} for every pinned model."""
    ids = [tf[k]["model_id"] for tf in pinned["timeframes"].values() for k in ROLES if k in tf]
    rows = session.execute(text("select model_id, model, spec, line_table from model_artifacts where model_id = any(:ids)"),
                           {"ids": ids}).fetchall()
    found = {r[0]: r for r in rows}
    out = {}
    for tf in pinned["timeframes"].values():
        for m in [tf[k] for k in ROLES if k in tf]:
            r = found.get(m["model_id"])
            if r is None:
                raise LookupError(f"model {m['model_id']} is missing from model_artifacts")
            obj = safe_unpickle(bytes(r[1]), m["sha256"])
            spec = r[2] if isinstance(r[2], dict) else json.loads(r[2])
            lt = r[3] if isinstance(r[3], dict) else json.loads(r[3])
            out[m["model_id"]] = {"model": obj["models"]["all"], "spec": spec, "line_table": lt}
    return out


def rank_pct(p: np.ndarray) -> np.ndarray:
    """Rank among the stocks scored today as a share in (0, 1], as in training (pandas rank(pct=True))."""
    return pd.Series(p).rank(pct=True).to_numpy()


def fifth_of(p: np.ndarray) -> np.ndarray:
    """1 (bottom) .. 5 (top) by rank among the stocks scored today, as in training (rank pct x 5)."""
    return np.minimum((rank_pct(p) * 5).astype(int), 4) + 1


def place_in(values: np.ndarray, reference: np.ndarray) -> np.ndarray:
    """Where each value would rank among `reference` (pct, as pandas rank(pct=True, method='average') would give if it
    were added): used to put newer stocks on the established stocks' scale without moving the established ones."""
    ref = np.sort(reference[~np.isnan(reference)])
    n = len(ref)
    if n == 0:
        return np.full(len(values), np.nan)
    lo = np.searchsorted(ref, values, side="left")
    hi = np.searchsorted(ref, values, side="right")
    pct = np.minimum((lo + 0.5 * (hi - lo) + 1) / (n + 1), 1.0)     # its average rank if it joined them, over n + 1
    return np.where(np.isnan(values), np.nan, pct)


def pct_with_limited(p: np.ndarray, limited: np.ndarray) -> np.ndarray:
    """Established stocks: their rank share among themselves (unchanged by newer stocks). Limited-history stocks: the
    share their score would have among the established stocks."""
    out = np.zeros(len(p), dtype=float)
    est = ~limited
    if est.any():
        out[est] = rank_pct(p[est])
    if limited.any():
        out[limited] = place_in(p[limited], p[est])
    return out


def fifths_with_limited(p: np.ndarray, limited: np.ndarray) -> np.ndarray:
    return np.minimum((pct_with_limited(p, limited) * 5).astype(int), 4) + 1


def group_of(pct: np.ndarray, edges: list) -> np.ndarray:
    """Rank share in (0, 1] -> group index 0 .. len(edges) - 2 (same rule as training/group_study.py)."""
    return np.clip(np.searchsorted(np.array(edges[1:-1]) / 100.0, pct, side="left"), 0, len(edges) - 2)


def rank_of(p: np.ndarray) -> np.ndarray:
    """1 = the highest score of the day (ties share the better rank)."""
    return pd.Series(-p).rank(method="min").to_numpy().astype(int)


def load_groups(path: str = GROUPS_PATH) -> Optional[dict]:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None


def half_up(x: float) -> int:
    """46.5 -> 47 (Python's round() would give 46: halves go to the even number)."""
    return int(np.floor(float(x) + 0.5))


def _pick(table: list, fifth: int):
    v = table[fifth - 1] if table is not None else None
    return None if v is None else half_up(v)


def band_of(table: Optional[dict], n: int) -> Optional[dict]:
    """The track-record band (training/direction_study.py) that the shown number n (0-100) falls in."""
    for b in (table or {}).get("bands", []):
        if b["from"] <= n < b["to"] and b.get("cases"):
            return b
    return None


TOUCH_EMPTY = {"touch_pct": None, "tup_n": None, "tup_came_true": None, "tup_lowest_year": None, "tup_highest_year": None,
               "tdn_n": None, "tdn_came_true": None, "tdn_lowest_year": None, "tdn_highest_year": None}


def _track(prefix: str, n: int, table: Optional[dict]) -> dict:
    b = band_of(table, n)
    return {f"{prefix}_n": n, f"{prefix}_came_true": half_up(b["came_true"]) if b else None,
            f"{prefix}_lowest_year": half_up(b["lowest_year"]) if b and b.get("lowest_year") is not None else None,
            f"{prefix}_highest_year": half_up(b["highest_year"]) if b and b.get("highest_year") is not None else None}


MOVE_EMPTY = {"mv_conf": None, "mv_up_pct": None, "mv_up_came_true": None, "mv_up_lowest_year": None, "mv_up_highest_year": None,
              "mv_dn_pct": None, "mv_dn_came_true": None, "mv_dn_lowest_year": None, "mv_dn_highest_year": None}


def size_band(table: Optional[dict], size_pct: float) -> Optional[dict]:
    """The track-record band (training/move_study.py, by claimed size in %) that a claimed move falls in."""
    for b in (table or {}).get("by_size", []):
        if b["size_from"] <= size_pct < b["size_to"]:
            return b
    return None


def _move(prefix: str, size_pct: float, table: Optional[dict]) -> dict:
    b = size_band(table, size_pct)
    return {f"mv_{prefix}_pct": round(size_pct, 1), f"mv_{prefix}_came_true": half_up(b["came_true"]) if b else None,
            f"mv_{prefix}_lowest_year": half_up(b["lowest_year"]) if b else None, f"mv_{prefix}_highest_year": half_up(b["highest_year"]) if b else None}


DIR_EMPTY = {"up_model": None, "down_model": None, "dir_shown": None, "dir_n": None, "dir_came_true": None, "dir_cases": None,
             "dir_lowest_year": None, "dir_highest_year": None}


def build_rows(cases: pd.DataFrame, models: Dict[str, dict], pinned: dict, on: date, groups: Optional[dict] = None) -> List[dict]:
    groups = groups if groups is not None else (load_groups() or {})
    rows = []
    for tf_name, tf in pinned["timeframes"].items():
        main, beat = models[tf["main"]["model_id"]], models[tf["beat"]["model_id"]]
        hz = int(tf["horizon_days"])
        feats = main["spec"]["features"]
        if feats != beat["spec"]["features"]:
            raise ValueError("main and beat models of a timeframe must use the same inputs")
        X = cases[feats]
        p = main["model"].predict_proba(X)[:, 1]
        pb = beat["model"].predict_proba(X)[:, 1]
        limited = cases["limited"].to_numpy(dtype=bool) if "limited" in cases else np.zeros(len(cases), dtype=bool)
        pct, pctb = pct_with_limited(p, limited), pct_with_limited(pb, limited)
        f_main, f_beat = np.minimum((pct * 5).astype(int), 4) + 1, np.minimum((pctb * 5).astype(int), 4) + 1
        ranks, total = rank_of(p), len(p)
        L, LB = main["line_table"], beat["line_table"]
        # Owner 2026-12-22 (rule 69): the direct went-up and went-down models' own numbers, the more probable one shown,
        # with the track record of that number's band. Every timeframe, every stock.
        direct = "rise" in tf and "fall" in tf
        if direct:
            rise_m, fall_m = models[tf["rise"]["model_id"]], models[tf["fall"]["model_id"]]
            for mm in (rise_m, fall_m):
                if mm["spec"]["features"] != feats:
                    raise ValueError("the went-up and went-down models must use the same inputs as the main model")
            pr = rise_m["model"].predict_proba(X)[:, 1]
            pf = fall_m["model"].predict_proba(X)[:, 1]
        move = "mup" in tf and "mdn" in tf
        if move:
            mu_m, md_m = models[tf["mup"]["model_id"]], models[tf["mdn"]["model_id"]]
            for mm in (mu_m, md_m):
                if mm["spec"]["features"] != feats:
                    raise ValueError("the move models must use the same inputs as the main model")
            xu = 100 * mu_m["model"].predict(X)            # rise reached at least this % in 60 of 100 cases
            xd = -100 * md_m["model"].predict(X)           # fall reached at least this % in 60 of 100 cases
        touch = "tup" in tf and "tdn" in tf
        if touch:
            tu_m, td_m = models[tf["tup"]["model_id"]], models[tf["tdn"]["model_id"]]
            for mm in (tu_m, td_m):
                if mm["spec"]["features"] != feats:
                    raise ValueError("the touch models must use the same inputs as the main model")
            ptu = tu_m["model"].predict_proba(X)[:, 1]
            ptd = td_m["model"].predict_proba(X)[:, 1]
        G = (groups.get("horizons") or {}).get(str(hz))
        if G is not None:
            g_main, g_beat = group_of(pct, groups["edges"]), group_of(pctb, groups["edges"])
        show_up, show_nifty_n = bool(tf.get("show_went_up")), bool(tf.get("show_beat_nifty_number"))
        for i, sym in enumerate(cases["symbol"].to_numpy()):
            fm, fb = int(f_main[i]), int(f_beat[i])
            row = {
                "stock_symbol": sym, "score_date": on, "timeframe": tf_name, "horizon_days": hz,
                "model_score": round(100 * float(p[i]), 2), "score_fifth": fm,
                "beats_most": _pick(L["beats_most_by_fifth"], fm),
                "nifty_fifth": fb,
                "beat_nifty": _pick(LB["beat_nifty_by_fifth"], fb) if show_nifty_n else None,
                "beat_nifty_avg": half_up(LB["beat_nifty_all"]) if show_nifty_n else None,
                "went_up": _pick(L["went_up_by_fifth"], fm) if show_up else None,
                "went_up_big": _pick(L["up_usual_by_fifth"], fm) if show_up else None,
                "fell_big": None,      # dropped 2026-12-22: no real spread between groups (rule 65)
                "usual_move_pct": round(100 * float(cases[f"usual_now{hz}"].iloc[i]), 1) if show_up and pd.notna(cases[f"usual_now{hz}"].iloc[i]) else None,
                "usual_loss_pct": round(abs(float(L["usual_loss_by_fifth"][fm - 1])), 1) if show_up else None,
                "score_rank": int(ranks[i]), "rank_total": total, "score_group": None, "nifty_group": None,
                "beats_most_avg": None, "went_up_avg": None, "went_up_big_avg": None, "usual_loss_avg_pct": None,
                "groups_version": None,
                "confidence": "low", "shadow": True, "limited_history": bool(limited[i]),
                "model_main": tf["main"]["model_id"], "model_beat": tf["beat"]["model_id"], "model_version": pinned["version"],
            }
            row.update(DIR_EMPTY)
            row.update(TOUCH_EMPTY)
            row.update(MOVE_EMPTY)
            if move:
                row["mv_conf"] = int(tf.get("move_conf") or 60)
                row.update(_move("up", max(float(xu[i]), 0.0), mu_m["line_table"]))
                row.update(_move("dn", max(float(xd[i]), 0.0), md_m["line_table"]))
            if touch:
                row["touch_pct"] = float(tf.get("touch_pct") or 0) or None
                row.update(_track("tup", half_up(100 * float(ptu[i])), tu_m["line_table"]))
                row.update(_track("tdn", half_up(100 * float(ptd[i])), td_m["line_table"]))
            if direct:
                up_n, dn_n = half_up(100 * float(pr[i])), half_up(100 * float(pf[i]))
                shown_up = up_n >= dn_n                       # a tie shows the rise, as before
                n_shown = up_n if shown_up else dn_n
                b = band_of((rise_m if shown_up else fall_m)["line_table"], n_shown)
                row.update({"up_model": up_n, "down_model": dn_n, "dir_shown": "up" if shown_up else "down", "dir_n": n_shown,
                            "dir_came_true": half_up(b["came_true"]) if b else None, "dir_cases": b["cases"] if b else None,
                            "dir_lowest_year": half_up(b["lowest_year"]) if b and b.get("lowest_year") is not None else None,
                            "dir_highest_year": half_up(b["highest_year"]) if b and b.get("highest_year") is not None else None})
            if G is not None:
                gm, gb = int(g_main[i]), int(g_beat[i])
                row.update({
                    "score_group": gm, "nifty_group": gb, "groups_version": groups.get("version"),
                    "beats_most": half_up(G["beats_most"][gm]), "beats_most_avg": half_up(G["beats_most_all"]),
                    "beat_nifty": half_up(G["beat_nifty"][gb]) if show_nifty_n else None,
                    "beat_nifty_avg": half_up(G["beat_nifty_all"]) if show_nifty_n else None,
                    "went_up": half_up(G["went_up"][gm]) if show_up else None,
                    "went_up_avg": half_up(G["went_up_all"]) if show_up else None,
                    "went_up_big": half_up(G["up_usual"][gm]) if show_up else None,
                    "went_up_big_avg": half_up(G["up_usual_all"]) if show_up else None,
                    "usual_loss_pct": round(abs(float(G["usual_loss_pct"][gm])), 1) if show_up else None,
                    "usual_loss_avg_pct": round(abs(float(G["usual_loss_all_pct"])), 1) if show_up else None,
                })
            rows.append(row)
    return rows


def usual_vol(dates, ohlcv) -> float:
    """Daily volatility of the last 63 sessions, known today (the base of the "usual move", as in training)."""
    from training import config
    from training.cases import stock_frame
    df = stock_frame(dates, ohlcv)
    return float(df.c.pct_change().rolling(config.USUAL_MOVE_DAYS).std().iloc[-1])


def add_usual_move(cases: pd.DataFrame, vols: Dict[str, float], pinned: dict) -> pd.DataFrame:
    """The stock's usual move over each length: daily volatility x sqrt(length). A value above 100% is bad data
    (an unadjusted split or a broken candle) and is left empty rather than shown."""
    v = cases["symbol"].map(vols)
    for tf in pinned["timeframes"].values():
        hz = int(tf["horizon_days"])
        u = v * np.sqrt(hz)
        cases[f"usual_now{hz}"] = u.where(u <= 1.0)
    return cases


UPSERT = text("""
insert into stock_probability_daily (stock_symbol, score_date, timeframe, horizon_days, model_score, score_fifth, beats_most,
  nifty_fifth, beat_nifty, beat_nifty_avg, went_up, went_up_big, fell_big, usual_move_pct, usual_loss_pct, confidence,
  shadow, limited_history, model_main, model_beat, model_version, score_rank, rank_total, score_group, nifty_group,
  beats_most_avg, went_up_avg, went_up_big_avg, usual_loss_avg_pct, groups_version, up_model, down_model, dir_shown, dir_n,
  dir_came_true, dir_cases, dir_lowest_year, dir_highest_year, touch_pct, tup_n, tup_came_true, tup_lowest_year, tup_highest_year,
  tdn_n, tdn_came_true, tdn_lowest_year, tdn_highest_year, mv_conf, mv_up_pct, mv_up_came_true, mv_up_lowest_year, mv_up_highest_year,
  mv_dn_pct, mv_dn_came_true, mv_dn_lowest_year, mv_dn_highest_year)
values (:stock_symbol, :score_date, :timeframe, :horizon_days, :model_score, :score_fifth, :beats_most, :nifty_fifth,
  :beat_nifty, :beat_nifty_avg, :went_up, :went_up_big, :fell_big, :usual_move_pct, :usual_loss_pct, :confidence, :shadow,
  :limited_history, :model_main, :model_beat, :model_version, :score_rank, :rank_total, :score_group, :nifty_group,
  :beats_most_avg, :went_up_avg, :went_up_big_avg, :usual_loss_avg_pct, :groups_version, :up_model, :down_model, :dir_shown,
  :dir_n, :dir_came_true, :dir_cases, :dir_lowest_year, :dir_highest_year, :touch_pct, :tup_n, :tup_came_true, :tup_lowest_year,
  :tup_highest_year, :tdn_n, :tdn_came_true, :tdn_lowest_year, :tdn_highest_year, :mv_conf, :mv_up_pct, :mv_up_came_true,
  :mv_up_lowest_year, :mv_up_highest_year, :mv_dn_pct, :mv_dn_came_true, :mv_dn_lowest_year, :mv_dn_highest_year)
on conflict (stock_symbol, score_date, timeframe) do update set
  horizon_days = excluded.horizon_days, model_score = excluded.model_score, score_fifth = excluded.score_fifth,
  beats_most = excluded.beats_most, nifty_fifth = excluded.nifty_fifth, beat_nifty = excluded.beat_nifty,
  beat_nifty_avg = excluded.beat_nifty_avg, went_up = excluded.went_up, went_up_big = excluded.went_up_big,
  fell_big = excluded.fell_big, usual_move_pct = excluded.usual_move_pct, usual_loss_pct = excluded.usual_loss_pct,
  confidence = excluded.confidence, shadow = excluded.shadow, limited_history = excluded.limited_history,
  model_main = excluded.model_main, model_beat = excluded.model_beat, model_version = excluded.model_version,
  score_rank = excluded.score_rank, rank_total = excluded.rank_total, score_group = excluded.score_group,
  nifty_group = excluded.nifty_group, beats_most_avg = excluded.beats_most_avg, went_up_avg = excluded.went_up_avg,
  went_up_big_avg = excluded.went_up_big_avg, usual_loss_avg_pct = excluded.usual_loss_avg_pct,
  groups_version = excluded.groups_version, up_model = excluded.up_model, down_model = excluded.down_model,
  dir_shown = excluded.dir_shown, dir_n = excluded.dir_n, dir_came_true = excluded.dir_came_true, dir_cases = excluded.dir_cases,
  dir_lowest_year = excluded.dir_lowest_year, dir_highest_year = excluded.dir_highest_year, touch_pct = excluded.touch_pct,
  tup_n = excluded.tup_n, tup_came_true = excluded.tup_came_true, tup_lowest_year = excluded.tup_lowest_year,
  tup_highest_year = excluded.tup_highest_year, tdn_n = excluded.tdn_n, tdn_came_true = excluded.tdn_came_true,
  tdn_lowest_year = excluded.tdn_lowest_year, tdn_highest_year = excluded.tdn_highest_year, mv_conf = excluded.mv_conf,
  mv_up_pct = excluded.mv_up_pct, mv_up_came_true = excluded.mv_up_came_true, mv_up_lowest_year = excluded.mv_up_lowest_year,
  mv_up_highest_year = excluded.mv_up_highest_year, mv_dn_pct = excluded.mv_dn_pct, mv_dn_came_true = excluded.mv_dn_came_true,
  mv_dn_lowest_year = excluded.mv_dn_lowest_year, mv_dn_highest_year = excluded.mv_dn_highest_year, created_at = now()
""")


@dataclass
class StageOutcome:
    ran: bool = False
    failed: bool = False
    reason: Optional[str] = None
    rows: int = 0
    stocks: int = 0
    score_date: Optional[date] = None


def collect_cases(market_reader, today: date):
    """Reads the full adjusted history (from 2009, exactly as in training: shorter windows change slow inputs) in
    chunks of 100 stocks and keeps only each stock's row for the latest Nifty date. Established stocks (the training
    rule: MIN_SESSIONS+ sessions) are ranked among themselves exactly as in training; newer stocks (LIMITED_MIN_SESSIONS
    or more) get each input placed on the established stocks' scale and are flagged `limited`.
    Returns (cases, usual volatility per stock, the date)."""
    from training import config as tcfg
    from training.cases import feature_columns, finish_cases, rank_features, stock_rows
    est_parts, new_parts, vols, seen, state = [], [], {}, [0], {}

    def take(chunk, nifty_rows):
        if "nifty" not in state:
            state["nifty"] = pd.Series({pd.Timestamp(d): v for d, v in nifty_rows}).sort_index()
            state["on"] = state["nifty"].index.max()
        on = state["on"]
        fresh = {s: v for s, v in chunk.items() if pd.Timestamp(v[0][-1]) == on}
        est = {s: v for s, v in fresh.items() if len(v[0]) >= tcfg.MIN_SESSIONS + 20}
        new = {s: v for s, v in fresh.items() if s not in est}
        rows = stock_rows(est, state["nifty"], pd.DatetimeIndex([on]), first_id=seen[0])
        if rows:                                   # one table per chunk, not one per stock: far less memory
            est_parts.append(pd.concat(rows, ignore_index=True))
        rows_new = stock_rows(new, state["nifty"], pd.DatetimeIndex([on]), first_id=seen[0] + len(est),
                              min_sessions=LIMITED_MIN_SESSIONS - 20)
        if rows_new:
            new_parts.append(pd.concat(rows_new, ignore_index=True))
        seen[0] += len(chunk)
        for s in fresh:
            vols[s] = usual_vol(*fresh[s])

    market_reader(today + timedelta(days=1), on_chunk=take, min_sessions=LIMITED_MIN_SESSIONS)
    n = sum(len(p) for p in est_parts)
    if n < MIN_STOCKS:
        raise RuntimeError(f"only {n} stocks have a candle on {state.get('on')}")
    raw = finish_cases(est_parts, state["nifty"])
    cases = rank_features(raw)
    cases["limited"] = False
    if new_parts:
        young = pd.concat(new_parts, ignore_index=True).replace([np.inf, -np.inf], np.nan)
        for c in raw.columns:                      # market-wide inputs are the same for every stock that day
            if c.startswith(tcfg.RAW_FEATURE_PREFIXES) and not c.startswith("sea_"):
                young[c] = raw[c].iloc[0]
        for f in feature_columns(cases):
            if f.startswith(tcfg.RAW_FEATURE_PREFIXES):
                continue
            if f in young:
                young[f] = (place_in(young[f].to_numpy(dtype=float), raw[f].to_numpy(dtype=float)) * 2 - 1).astype("float32")
        for f in feature_columns(cases):
            if f not in young:
                young[f] = np.nan
        young["limited"] = True
        cases = pd.concat([cases, young[[c for c in cases.columns if c in young.columns]]], ignore_index=True)
    return cases, vols, state["on"]


def run_scoring(session, pinned: dict, market_reader=None, today: Optional[date] = None, models=None) -> StageOutcome:
    t0 = time.time()
    models = models or load_models(session, pinned)
    if market_reader is None:
        from training.export import read_market
        market_reader = read_market
    cases, vols, on = collect_cases(market_reader, today or date.today())
    cases = add_usual_move(cases, vols, pinned)
    rows = build_rows(cases, models, pinned, on.date())
    for i in range(0, len(rows), 500):
        session.execute(UPSERT, rows[i:i + 500])
    session.commit()
    logger.info(f"PROBABILITY_SCORES date={on.date()} stocks={len(cases)} rows={len(rows)} version={pinned['version']} "
                f"seconds={time.time() - t0:.1f}")
    return StageOutcome(ran=True, rows=len(rows), stocks=len(cases), score_date=on.date())


def run_probability_stage(session, environ=None, runner=None, pinned_path: str = PINNED_PATH) -> StageOutcome:
    """The batch stage. NEVER raises: a failure logs `PROBABILITY_SCORES_FAILED reason=...` and returns a failed outcome
    (yesterday's rows stay; the entry script exits non-zero at the end). Off unless PROBABILITY_SCORES_ENABLED is on."""
    environ = environ if environ is not None else os.environ
    if not switch_enabled(environ):
        logger.info("PROBABILITY_SCORES skipped: PROBABILITY_SCORES_ENABLED is off")
        return StageOutcome(reason="switched_off")
    from services import rescore_mode
    if rescore_mode.mode_active(environ):
        logger.info("PROBABILITY_SCORES skipped: BATCH_MODE=rescore_pending")
        return StageOutcome(reason="rescore_pending")
    try:
        return (runner or run_scoring)(session, load_pinned(pinned_path))
    except Exception as e:  # noqa: BLE001 - the stage must never fail the batch
        logger.error(f"PROBABILITY_SCORES_FAILED reason={type(e).__name__}: {str(e)[:300]}")
        try:
            session.rollback()
        except Exception:  # noqa: BLE001
            pass
        return StageOutcome(ran=True, failed=True, reason=type(e).__name__)
