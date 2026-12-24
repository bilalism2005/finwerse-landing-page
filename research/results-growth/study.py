"""Results-growth study (rule 65g step 2): does adding point-in-time company results to the scores-card inputs make
the out-of-sample ranking better? Same cases, same walk-forward, same model settings; only the inputs differ.

A result counts from the trading day AFTER it was filed (filed_at, IST), so a model only uses what was public.
    python study.py <cases.pkl> <quarterly.pkl> <out.json> [labels] [horizons]"""
import json, os, sys, time
API = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "apps", "api")
sys.path.insert(0, API)
import numpy as np
import pandas as pd
from training import config
from training.cases import feature_columns
from training.evaluate import walk_forward, rank_ic
from training.ledger import Ledger

YEARS = tuple(range(int(os.environ.get("FIRST_YEAR", 2020)), 2027))
TRAIN_FROM = os.environ.get("TRAIN_FROM", "")
FUND = ["fun_rev_yoy", "fun_prof_yoy", "fun_eps_yoy", "fun_margin", "fun_margin_chg", "fun_prof_accel", "fun_sue", "fun_days"]


def _key(d):
    return d.year * 12 + d.month


def events(q: pd.DataFrame) -> pd.DataFrame:
    q = q.copy()
    q["filed_at"] = pd.to_datetime(q["filed_at"], utc=True).dt.tz_convert("Asia/Kolkata")
    q["period_end"] = pd.to_datetime(q["period_end"])
    for c in ("revenue", "total_income", "profit", "eps"):
        q[c] = pd.to_numeric(q[c], errors="coerce").astype(float)
    n_cons = q[q.statement == "consolidated"].groupby("symbol").size()
    keep_cons = set(n_cons[n_cons >= 8].index)
    q = q[((q.statement == "consolidated") & q.symbol.isin(keep_cons)) | ((q.statement == "standalone") & ~q.symbol.isin(keep_cons))]
    out = []
    for sym, g in q.sort_values("filed_at").groupby("symbol", sort=False):
        known = {}                                   # period key -> latest values filed so far
        for r in g.itertuples(index=False):
            known[_key(r.period_end)] = r
            k = max(known)
            cur, ly, prev = known[k], known.get(k - 12), known.get(k - 3)

            def growth(a, b, absden=False):
                if a is None or b is None or not np.isfinite(a) or not np.isfinite(b) or b == 0:
                    return np.nan
                return (a - b) / (abs(b) if absden else b)

            def margin(x):
                return x.profit / x.total_income if x is not None and x.total_income and np.isfinite(x.total_income) and x.total_income > 0 else np.nan

            py = growth(cur.profit, ly.profit if ly else None, True)
            prev_ly = known.get(k - 15)
            py_prev = growth(prev.profit if prev else None, prev_ly.profit if prev_ly else None, True)
            diffs = []
            for j in range(0, 24, 3):
                a, b = known.get(k - j), known.get(k - j - 12)
                if a is not None and b is not None and np.isfinite(a.eps) and np.isfinite(b.eps):
                    diffs.append(a.eps - b.eps)
            sue = diffs[0] / np.std(diffs[1:]) if len(diffs) >= 5 and np.std(diffs[1:]) > 0 else np.nan
            m_cur, m_ly = margin(cur), margin(ly)
            known_day = (r.filed_at.tz_localize(None).normalize() + pd.Timedelta(days=1))
            out.append({"symbol": sym, "known": known_day,
                        "fun_rev_yoy": growth(cur.revenue, ly.revenue if ly else None),
                        "fun_prof_yoy": py, "fun_eps_yoy": growth(cur.eps, ly.eps if ly else None, True),
                        "fun_margin": m_cur, "fun_margin_chg": m_cur - m_ly if np.isfinite(m_cur) and np.isfinite(m_ly) else np.nan,
                        "fun_prof_accel": py - py_prev if np.isfinite(py) and np.isfinite(py_prev) else np.nan, "fun_sue": sue})
    e = pd.DataFrame(out)
    return e.sort_values("known").drop_duplicates(["symbol", "known"], keep="last")


def attach(cases: pd.DataFrame, e: pd.DataFrame) -> pd.DataFrame:
    left = cases[["symbol", "date"]].reset_index().sort_values("date")
    left["date"] = left["date"].astype("datetime64[ns]")
    e = e.assign(known=e["known"].astype("datetime64[ns]"), symbol=e["symbol"].astype(left["symbol"].dtype))
    m = pd.merge_asof(left, e.sort_values("known"), left_on="date", right_on="known", by="symbol", direction="backward")
    m["fun_days"] = (m["date"] - m["known"]).dt.days.astype(float)
    m = m.drop(columns=["date", "symbol"])
    stale = m["fun_days"] > 200
    m.loc[stale, FUND] = np.nan
    m = m.set_index("index").reindex(cases.index)
    out = cases.copy()
    raw = m[FUND].replace([np.inf, -np.inf], np.nan)
    out[FUND] = (pd.concat([cases[["date"]], raw], axis=1).groupby("date")[FUND].rank(pct=True) * 2 - 1).astype("float32")
    return out


def main():
    cases_path, q_path, out_path = sys.argv[1:4]
    labels = (sys.argv[4] if len(sys.argv) > 4 else "xs,beat").split(",")
    horizons = [int(h) for h in (sys.argv[5] if len(sys.argv) > 5 else "15,60,170").split(",")]
    t0 = time.time()
    cases = pd.read_pickle(cases_path)
    base = feature_columns(cases)
    e = events(pd.read_pickle(q_path))
    cases = attach(cases, e)
    if TRAIN_FROM:
        cases = cases[cases.date >= TRAIN_FROM]
    cov = cases[cases.date >= "2020-01-01"].groupby(cases.date.dt.year)["fun_prof_yoy"].apply(lambda s: round(float(s.notna().mean()), 3))
    print("coverage by year", cov.to_dict(), "events", len(e), f"{time.time()-t0:.0f}s", flush=True)
    ledger = Ledger()
    res = {"coverage": {int(k): v for k, v in cov.items()}, "runs": []}
    for label in labels:
        for h in horizons:
            for name, feats in (("base", base), ("base+results", base + FUND)):
                spec = {"study": "results-growth-2" if TRAIN_FROM else "results-growth-1", "train_from": TRAIN_FROM or None, "families": name, "label": label, "horizon": h, "model": "trees",
                        "years": list(YEARS), "fund_inputs": FUND if name != "base" else []}
                if name == "base":
                    spec["check"] = "same-years baseline"
                trial = ledger.start(spec)
                t = walk_forward(cases, feats, label, h, "trees", years=YEARS)
                r = rank_ic(t, h)
                ledger.result(trial, r)
                res["runs"].append({"label": label, "horizon": h, "inputs": name, **r})
                print(label, h, name, r["ic"], r["ic_t"], r["top_minus_bottom_pct"], r["ic_by_year"], f"{time.time()-t0:.0f}s", flush=True)
                with open(out_path, "w") as fh:
                    json.dump(res, fh, indent=1)


if __name__ == "__main__":
    main()
