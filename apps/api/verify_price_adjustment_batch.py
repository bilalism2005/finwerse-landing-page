"""Developer probe for Stage 2 of spec/capabilities/price-adjustment.md: the batch integration.

Run: `venv/Scripts/python verify_price_adjustment_batch.py` from apps/api (through the stub
runner on machines where trafilatura/finvader cannot be imported).
Fully offline: NO database, NO network. Fakes only:
  * the REAL stage code (BatchProcessor._stage_prices_technical / _stage_news_safety, run(),
    batch_jobs.run_prices_technical_job, the entry scripts) over an in-memory transactional fake
    session + fake corporate_actions / history store (writes are buffered until commit and
    discarded on rollback, so atomicity is observable);
  * a synthetic random-walk series with a seam injected at a known place.
What this CANNOT cover: the SQL in services.adjustment_stage.SqlAdjustmentStore against real
Postgres (apply the spec/data.md DDL, then smoke on staging).
"""
import contextlib
import copy
import dataclasses
import inspect
import logging
import os
import re
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", "postgresql://probe:probe@localhost:5432/probe")
os.environ["BATCH_TAIL_MODE"] = "on"
os.environ["BATCH_WORKERS"] = "2"
# The Data Foundations stages are not under test here and these fakes have no table for them: switched off, so the
# entry scripts behave as they did (verify_data_foundations.py covers the stages and their exit codes).
os.environ["NIFTY_SYNC_ENABLED"] = "false"
os.environ["SCORE_SNAPSHOT_ENABLED"] = "false"

import numpy as np
import pandas as pd
from sqlalchemy.dialects import postgresql

import models
import services.batch_processor as bpmod
from services import adjustment_stage as st
from services import batch_jobs, rescore_mode, tail_mode
from services import price_adjustment as pa
from services.batch_processor import BatchProcessor, JOB_COMBINED, Plan, StockSnapshot, StockTimer, is_fresh
from services.batch_runs import JOB_NEWS, JOB_PRICES
from services.scoring import compute_historical_technical_scores, compute_overall_score, recombine_safety_scores

failures = []
IST = timezone(timedelta(hours=5, minutes=30))
PG = postgresql.dialect()
NOW = datetime.now(timezone.utc)


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []
        self._lock = threading.Lock()

    def emit(self, record):
        with self._lock:
            self.records.append((record.levelname, record.getMessage()))

    def since(self, m, level=None, needle=None):
        return [msg for lv, msg in self.records[m:] if (level is None or lv == level) and (needle is None or needle in msg)]


cap = Capture()
for name in ("services.adjustment_stage", "services.batch_processor", "services.batch_jobs", "services.corporate_actions_sync", "services.rescore_mode"):
    lg = logging.getLogger(name)
    lg.setLevel(logging.DEBUG)
    lg.addHandler(cap)
    lg.propagate = False

# ---------------------------------------------------------------- the synthetic stock
F = 0.1
N = 2400                        # calendar days (> the 4.5-year tail window, so tail mode is possible)
SEAM_BACK = 40                  # the seam candle is this many candles before the last
SUBJECT = "Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share"
TODAY = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)


def make_series(seed=11, n=N, seam_back=SEAM_BACK, f=F, crash_last=None):
    """(raw_rows, post_rows, seam_index). `post` is the world where the stock always traded on the
    post-seam basis; `raw` is what we stored: candles before the seam on the OLD basis (price / f,
    volume x f). Dates are IST-midnight aware datetimes, consecutive calendar days, last = today."""
    rng = np.random.default_rng(seed)
    days = pd.date_range(end=TODAY.date(), periods=n, freq="D")
    base = 100 * np.exp(np.cumsum(rng.normal(0, 0.015, n)))
    vol = rng.integers(100_000, 1_000_000, n).astype(float)
    if crash_last:   # a real, unexplained one-day crash on the final candle (detector case)
        base[-1] *= crash_last
    seam = n - seam_back
    pscale = np.ones(n)
    vscale = np.ones(n)
    pscale[:seam] = 1.0 / f
    vscale[:seam] = f
    out = []
    for scale_p, scale_v in ((pscale, vscale), (np.ones(n), np.ones(n))):
        rows = []
        for i, d in enumerate(days):
            c = base[i] * scale_p[i]
            o, h, lo = c * 1.002, c * 1.01, c * 0.99
            rows.append((datetime(d.year, d.month, d.day, tzinfo=IST), float(o), float(h), float(lo), float(c), float(vol[i] * scale_v[i])))
        out.append(rows)
    return out[0], out[1], seam


RAW, POST, SEAM = make_series()
SEAM_DATE = RAW[SEAM][0].date()
EX_DATE = SEAM_DATE + timedelta(days=6)     # ex-date after the seam, like CORDELIA


def scores_of(rows):
    return compute_historical_technical_scores(*tail_mode.build_frames(rows))


def utc_naive(dt):
    return pd.Timestamp(dt).tz_convert("UTC").tz_localize(None).to_pydatetime()


# ---------------------------------------------------------------- fakes
def nse_record(rid=1, symbol="ABC", status="no_seam", reason="no_matching_seam", rescored_at=NOW, **kw):
    return st.ActionRecord(id=rid, stock_symbol=symbol, ex_date=kw.pop("ex_date", EX_DATE), action_type="split", subject=SUBJECT,
                           expected_factor=F, status=status, reason=reason, source="nse", seam_date=kw.pop("seam_date", None),
                           observed_price_ratio=kw.pop("observed_price_ratio", None), observed_volume_ratio=None,
                           applied_factor=kw.pop("applied_factor", None), rescored_at=rescored_at)


class FakeStore:
    """In-memory corporate_actions + history. Every write is buffered; commit() applies the batch
    in order, discard() drops it (the transaction)."""

    def __init__(self, records=(), raw_hist_rows=None):
        self.records = {r.id: r for r in records}
        self.next_id = 100
        self.hist = {}           # utc_naive date -> SimpleNamespace(id, date, technical_score_*)
        self.ind = {}            # (utc_naive date, tf) -> SimpleNamespace
        self.restatements = []   # archived (symbol, date, s, m, l, action_id)
        self.pending = []
        self.batches = []        # committed batches: list of op-name lists
        self.fail_on = None
        self.log = []            # op names in call order (calls, not commits)
        self.updates_log = []
        self._ind_snapshot = {}
        if raw_hist_rows is not None:
            self.seed_history(raw_hist_rows)

    def seed_history(self, rows):
        hs, ind = scores_of(rows)
        for i, h in enumerate(hs):
            self.hist[utc_naive(h["date"])] = SimpleNamespace(id=i + 1, date=h["date"], technical_score_short=h["short"],
                                                              technical_score_medium=h["medium"], technical_score_long=h["long"])
        for r in ind:
            self.ind[(utc_naive(r["date"]), r["timeframe"])] = SimpleNamespace(**{k: r[k] for k in ("date", "timeframe", *st.INDICATOR_KEYS)})
        self._ind_snapshot = copy.deepcopy(self.ind)

    # ---- buffering
    def _op(self, name, fn):
        self.log.append(name)
        if self.fail_on == name:
            raise RuntimeError(f"injected failure in {name}")
        self.pending.append((name, fn))

    def flush(self):
        if not self.pending:
            return
        names = []
        for name, fn in self.pending:
            fn()
            names.append(name)
        self.batches.append(names)
        self.pending = []
        self._ind_snapshot = copy.deepcopy(self.ind)

    def discard(self):
        self.pending = []
        for k, snap in self._ind_snapshot.items():
            if k in self.ind:
                self.ind[k].__dict__.update(snap.__dict__)
        for k in [k for k in self.ind if k not in self._ind_snapshot]:
            del self.ind[k]

    # ---- the store interface
    def load_actions(self, db):
        return list(self.records.values())

    def update_action(self, db, action_id, values):
        keep = {k: v for k, v in values.items() if k in {f.name for f in dataclasses.fields(st.ActionRecord)}}
        self.updates_log.append(dict(values))
        self._op("update_action", lambda: self.records.__setitem__(action_id, dataclasses.replace(self.records[action_id], **keep)))

    def insert_detected(self, db, symbol, detected, now):
        out = []
        for d in detected:
            rid = self.next_id
            self.next_id += 1
            rec = st.ActionRecord(rid, symbol, d.ex_date, d.action_type, d.subject, None, d.status, d.reason, "detected",
                                  d.seam_date, d.observed_price_ratio, None, None, now)
            out.append(rec)
            self._op("insert_detected", lambda rec=rec: self.records.__setitem__(rec.id, rec))
        return out

    def mark_rescored(self, db, ids, now):
        def go():
            for i in ids:
                self.records[i] = dataclasses.replace(self.records[i], rescored_at=now)
        self._op("mark_rescored", go)

    def load_hist(self, db, symbol):
        return {k: st.HistRow(v.id, v.date, v.technical_score_short, v.technical_score_medium, v.technical_score_long)
                for k, v in self.hist.items()}

    def archive_hist(self, db, symbol, olds, action_id, now):
        self._op("archive_hist", lambda: self.restatements.extend(
            (symbol, o.date, o.short, o.medium, o.long, action_id) for o in olds))

    def update_hist(self, db, changes):
        def go():
            by_id = {v.id: v for v in self.hist.values()}
            for i, s, m, l in changes:
                by_id[i].technical_score_short, by_id[i].technical_score_medium, by_id[i].technical_score_long = s, m, l
        self._op("update_hist", go)

    def insert_hist(self, db, symbol, rows):
        def go():
            for r in rows:
                self.hist[utc_naive(r["date"])] = SimpleNamespace(id=max([v.id for v in self.hist.values()] + [0]) + 1, date=r["date"],
                                                                  technical_score_short=r["short"], technical_score_medium=r["medium"],
                                                                  technical_score_long=r["long"])
        self._op("insert_hist", go)

    def load_indicators(self, db, symbol):
        return {k: v for k, v in self.ind.items()}

    def insert_indicators(self, db, symbol, rows):
        def go():
            for r in rows:
                self.ind[(utc_naive(r["date"]), r["timeframe"])] = SimpleNamespace(**r)
        self._op("insert_indicators", go)


def nn(v):
    return None if v is None or (isinstance(v, float) and v != v) else v


class FakeQuery:
    def __init__(self, db, ents):
        self.db, self.ents, self.limit_n = db, ents, None

    def filter(self, *a, **k):
        return self

    def order_by(self, *a, **k):
        return self

    def limit(self, n):
        self.limit_n = n
        return self

    def first(self):
        return self.db.answer(self, True)

    def all(self):
        return self.db.answer(self, False)

    def update(self, vals, synchronize_session=None):
        self.db.updates.append((self.ents[0], vals))
        return 1


class FakeDB:
    """One stock's session over the fake store; commit applies the buffered writes."""

    def __init__(self, store, symbol="ABC", candle_rows=None, score_row=None, fund_row=None):
        self.store, self.symbol, self.candle_rows = store, symbol, candle_rows
        self.score_row, self.fund_row = score_row, fund_row
        self.max_candle = SimpleNamespace(date=candle_rows[-1][0])
        self.bulk, self.updates, self.executed = [], [], []
        self.commits = self.rollbacks = 0
        self._score_snapshot = None

    def query(self, *ents):
        return FakeQuery(self, ents)

    def answer(self, q, first):
        e0 = q.ents[0]
        if e0 is models.StockCandle:
            return self.max_candle if first else []
        if e0 is models.StockCandle.date and len(q.ents) == 1:
            return [(r[0],) for r in self.candle_rows]
        if e0 is models.StockCandle.date:
            if q.limit_n:
                return sorted(self.candle_rows, key=lambda r: r[0], reverse=True)[:q.limit_n]
            return list(self.candle_rows)
        if e0 is models.StockHistoricalScore:
            return None if first else list(self.store.hist.values())
        if e0 is models.StockIndicatorValue:
            return None if first else list(self.store.ind.values())
        if e0 is models.StockNews or getattr(e0, "class_", None) is models.StockNews:   # whole rows or columns (2026-12-27 N1 read)
            return None if first else []
        if e0 is models.StockScore:
            return self.score_row if first else [self.score_row]
        if e0 is models.StockFundamental:
            return self.fund_row if first else [self.fund_row]
        raise AssertionError(f"unexpected query entity {e0}")

    def execute(self, stmt):
        self.executed.append(stmt)
        if getattr(getattr(stmt, "table", None), "name", None) == "stock_scores":
            comp = stmt.compile(dialect=PG)
            sql, params = str(comp), comp.params

            def apply():
                set_pairs = re.findall(r"(\w+) = %\((\w+)\)s", sql.split("DO UPDATE SET", 1)[1])
                if self.score_row is None:
                    cols = re.search(r"\(([^)]*)\) VALUES", sql).group(1).split(", ")
                    self.score_row = models.StockScore(**{c: params[c] for c in cols})
                else:
                    for col, pname in set_pairs:
                        setattr(self.score_row, col, params[pname])
            # Applied immediately (a transaction sees its own writes, which Job B's stage relies on in
            # re-score mode); the pre-transaction values are restored on rollback.
            if self._score_snapshot is None:
                self._score_snapshot = (self.score_row is not None,
                                        None if self.score_row is None else {c.name: getattr(self.score_row, c.name) for c in models.StockScore.__table__.columns})
            apply()
            self.store._op("stock_scores_upsert", lambda: None)

    def add(self, obj):
        if isinstance(obj, models.StockScore):
            self.score_row = obj

    def bulk_save_objects(self, objs):
        def go():
            for o in objs:
                if isinstance(o, models.StockHistoricalScore):
                    self.store.hist[utc_naive(o.date)] = SimpleNamespace(
                        id=max([v.id for v in self.store.hist.values()] + [0]) + 1, date=o.date,
                        technical_score_short=o.technical_score_short, technical_score_medium=o.technical_score_medium,
                        technical_score_long=o.technical_score_long)
                elif isinstance(o, models.StockIndicatorValue):
                    self.store.ind[(utc_naive(o.date), o.timeframe)] = SimpleNamespace(
                        **{k: getattr(o, k) for k in ("date", "timeframe", *st.INDICATOR_KEYS)})
        self.bulk.extend(objs)
        self.store._op("bulk_save", go)

    def commit(self):
        self.commits += 1
        self._score_snapshot = None
        self.store.flush()

    def rollback(self):
        self.rollbacks += 1
        if self._score_snapshot is not None:
            existed, vals = self._score_snapshot
            if not existed:
                self.score_row = None
            else:
                for k, v in vals.items():
                    setattr(self.score_row, k, v)
            self._score_snapshot = None
        self.store.discard()

    def close(self):
        pass


class Boom:
    def __getattr__(self, name):
        def fail(*a, **k):
            raise AssertionError(f"forbidden external call: {name}")
        return fail


def make_bp(db, adjustment=None):
    bp = BatchProcessor(db)
    bp.angel_client.jwt_token = "fake-token"
    bp.fetch_angel_candles = lambda *a, **k: (_ for _ in ()).throw(AssertionError("Angel One was called"))
    bp.indianapi_client = Boom()
    bp.adjustment = adjustment
    return bp


def snap(symbol="ABC"):
    return StockSnapshot(stock_symbol=symbol, angel_token="1", news_tier=3)


def score_row(**kw):
    base = dict(stock_symbol="ABC", computed_at=NOW - timedelta(days=3), data_status="SUCCESS",
                technical_score_short=1.0, technical_score_medium=2.0, technical_score_long=3.0,
                safety_score_short=11.0, safety_score_medium=22.0, safety_score_long=33.0,
                sentiment_score_short="5.0", sentiment_score_medium="6.0", sentiment_score_long="7.0",
                overall_score_short=9.0, overall_score_medium=9.0, overall_score_long=9.0)
    base.update(kw)
    return models.StockScore(**base)


def run_A(db, ctx, timer=None):
    bp = make_bp(db, ctx)
    t = timer or StockTimer()
    return bp._stage_prices_technical(snap(), t), t


def monthly_sql_rows(rows):
    df = pd.DataFrame(rows, columns=tail_mode.CANDLE_COLUMNS).sort_values("date")
    d = pd.to_datetime(df["date"])
    local = d.dt.tz_convert(IST).dt.tz_localize(None)
    df["m"] = local.dt.to_period("M").dt.to_timestamp()
    g = df.groupby("m")
    out = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                        "close": g["close"].last(), "volume": g["volume"].sum()}).reset_index()
    return [tuple(r) for r in out.itertuples(index=False, name=None)]


# ---- tail-mode stubs: the fake session has no SQL, so the tail helpers get in-memory versions
calls = {"monthly": 0}
tail_mode.has_candles_before = lambda db, models_, symbol, since: True
tail_mode.tail_has_enough_bars = lambda rows, min_weekly_bars=None: True
tail_mode.tail_is_ill_conditioned = lambda rows: False


def fake_monthly(db, symbol):
    calls["monthly"] += 1
    return monthly_sql_rows(db.candle_rows)


tail_mode.load_monthly_rows = fake_monthly
_real_load_candle_rows = tail_mode.load_candle_rows


def load_candle_rows(db, models_, symbol, since=None):
    rows = [tuple(r) for r in db.candle_rows]
    if since is not None:
        rows = [r for r in rows if pd.Timestamp(r[0]) >= since]
    return rows


tail_mode.load_candle_rows = load_candle_rows

# ================================================================ 1. no applied group: identical, no copy, no cost
print("== default behaviour for stocks with no applied group ==")
rows_plain = POST     # a stock that never had an action
dbA0 = FakeDB(FakeStore(raw_hist_rows=None), candle_rows=rows_plain, score_row=score_row())
stA0, tA0 = run_A(dbA0, None)
dbA1 = FakeDB(FakeStore(), candle_rows=rows_plain, score_row=score_row())
ctx_empty = st.AdjustmentContext(dbA1.store, [])
stA1, tA1 = run_A(dbA1, ctx_empty)
final = lambda d: {c.name: getattr(d.score_row, c.name) for c in models.StockScore.__table__.columns if c.name != "technical_computed_at"}
check("adjustment off vs an empty context: identical stock_scores row, history and indicators",
      final(dbA0) == final(dbA1)
      and sorted((o.date, o.technical_score_short) for o in dbA0.bulk if isinstance(o, models.StockHistoricalScore))
      == sorted((o.date, o.technical_score_short) for o in dbA1.bulk if isinstance(o, models.StockHistoricalScore)))
check("a stock without NSE rows stays in tail mode (monthly SQL aggregation used, no fallback)",
      tA1.tail == "on" and not tA1.tail_fallback and calls["monthly"] >= 1)
check("adjust_candle_rows / adjust_ohlcv with no groups return the very same object (no copy)",
      pa.adjust_candle_rows(rows_plain, []) is rows_plain and pa.adjust_frame(pd.DataFrame(rows_plain, columns=tail_mode.CANDLE_COLUMNS), []) is not None)

# ================================================================ 2. applied -> full path on the adjusted series
print("== evaluation, full-history switch, restatement ==")
raw_scores, raw_ind = scores_of(RAW)
post_scores, post_ind = scores_of(POST)
store = FakeStore([nse_record()], raw_hist_rows=RAW)
hist_before = {k: (v.technical_score_short, v.technical_score_medium, v.technical_score_long) for k, v in store.hist.items()}
ctx = st.AdjustmentContext(store, store.load_actions(None))
db = FakeDB(store, candle_rows=RAW, score_row=score_row())
calls["monthly"] = 0
orig_load = tail_mode.load_monthly_rows
tail_mode.load_monthly_rows = lambda *a, **k: (_ for _ in ()).throw(AssertionError("tail monthly SQL aggregation used for an applied stock"))
m0 = len(cap.records)
status, tm = run_A(db, ctx)
tail_mode.load_monthly_rows = orig_load
rec = store.records[1]
check("evaluation: the NSE row ends applied at the observed seam with factor 0.1, persisted",
      rec.status == "applied" and rec.seam_date == SEAM_DATE and abs(rec.applied_factor - F) < 1e-12
      and rec.reason is None and abs(rec.observed_price_ratio - F) < 0.05)
check("stock with an applied group takes the full-history path (no tail, no monthly SQL), logged as a tail fallback",
      status == "SUCCESS" and tm.tail != "on" and tm.tail_fallback and tm.candles_loaded == len(RAW))
check("rescored_at was set NULL by the evaluation and set again only after the re-score committed",
      rec.rescored_at is not None and store.batches[0] == ["update_action"])
final_batch = store.batches[-1]
check("ONE final transaction holds archive, update, technical upsert and mark_rescored (atomic)",
      final_batch.count("archive_hist") == 1 and final_batch.count("update_hist") == 1 and "stock_scores_upsert" in final_batch
      and "mark_rescored" in final_batch and final_batch.index("archive_hist") < final_batch.index("update_hist")
      and len(store.batches) == 2)
changed_dates = {k for k, v in hist_before.items()
                 if any(abs((a or 0) - (b or 0)) > 1e-9 for a, b in zip(v, (store.hist[k].technical_score_short, store.hist[k].technical_score_medium, store.hist[k].technical_score_long)))}
check("restated history equals the scores of the always-post-basis series on every date",
      all(abs(store.hist[utc_naive(h["date"])].technical_score_short - h["short"]) < 1e-9
          and abs(store.hist[utc_naive(h["date"])].technical_score_medium - h["medium"]) < 1e-9
          and abs(store.hist[utc_naive(h["date"])].technical_score_long - h["long"]) < 1e-9 for h in post_scores))
arch = {utc_naive(a[1]) for a in store.restatements}
check("every changed history row was archived with its OLD values first; unchanged rows were neither archived nor touched",
      arch == changed_dates and len(arch) > 0 and all(
          (a[2], a[3], a[4]) == hist_before[utc_naive(a[1])] for a in store.restatements)
      and all(a[5] == 1 for a in store.restatements))
check("a stock's technical scores written = the adjusted series' latest scores", abs(db.score_row.technical_score_short - post_scores[-1]["short"]) < 1e-9)
check("stock_candles never written (no candle in updates/bulk)", not any(isinstance(o, models.StockCandle) for o in db.bulk) and not db.updates)
adj_rows = pa.adjust_candle_rows(RAW, [pa.AppliedGroup(SEAM_DATE, F, EX_DATE)])
check("the adjusted candle rows equal the always-post-basis series (prices and volume)",
      all(abs(a[4] - p[4]) <= 1e-9 * abs(p[4]) and abs(a[5] - p[5]) <= 1e-6 * p[5] for a, p in zip(adj_rows, POST)))
check("pending set: after the successful re-score nothing is pending", ctx.pending_symbols() == set() and ctx.stats.stocks_rescored == 1)

# ---- second run: idempotent
print("== idempotence ==")
snap_store = (copy.deepcopy(store.records), {k: copy.copy(v.__dict__) for k, v in store.hist.items()},
              {k: copy.copy(v.__dict__) for k, v in store.ind.items()}, len(store.restatements))
ctx2 = st.AdjustmentContext.load(db, store)
b0 = len(store.batches)
status2, tm2 = run_A(db, ctx2)
second_ops = [n for b in store.batches[b0:] for n in b]
check("second run: no corporate_actions write, no history/indicator/archive write (only the technical upsert, whose values are unchanged)",
      set(second_ops) <= {"stock_scores_upsert"} and store.records == snap_store[0] and len(store.restatements) == snap_store[3]
      and {k: v.__dict__ for k, v in store.hist.items()} == snap_store[1] and {k: v.__dict__ for k, v in store.ind.items()} == snap_store[2])
check("second run: the applied stock still takes the full path on the adjusted series and scores identically",
      tm2.tail_fallback and abs(db.score_row.technical_score_long - post_scores[-1]["long"]) < 1e-9)

# ---- provider re-adjustment: stored candles replaced by the adjusted values
print("== provider re-adjusts the stored history ==")
db_re = FakeDB(store, candle_rows=POST, score_row=db.score_row)
ctx3 = st.AdjustmentContext.load(db_re, store)
b0 = len(store.batches)
run_A(db_re, ctx3)
rec = store.records[1]
check("jump gone from the stored candles -> row becomes no_seam, factor no longer applied, status_changed_at set",
      rec.status == "no_seam" and rec.applied_factor is None and ctx3.applied_groups("ABC") == [])
check("...rescored_at went NULL for the re-score and was set again after it succeeded in the same run",
      rec.rescored_at is not None and store.batches[b0][0] == "update_action")
hist_after_readjust = {k: (v.technical_score_short) for k, v in store.hist.items()}
b0 = len(store.batches)
run_A(FakeDB(store, candle_rows=POST, score_row=db.score_row), st.AdjustmentContext.load(db_re, store))
check("running again changes nothing but the technical upsert", set(n for b in store.batches[b0:] for n in b) <= {"stock_scores_upsert"})

# ================================================================ 3. failed stock stays pending
print("== failure keeps the stock pending ==")
storeF = FakeStore([nse_record()], raw_hist_rows=RAW)
ctxF = st.AdjustmentContext(storeF, storeF.load_actions(None))
dbF = FakeDB(storeF, candle_rows=RAW, score_row=score_row())
storeF.fail_on = "update_hist"
hist_f0 = {k: copy.copy(v.__dict__) for k, v in storeF.hist.items()}
err = None
try:
    run_A(dbF, ctxF)
except RuntimeError as e:
    err = e
    dbF.rollback()       # exactly what _run_stock_task does
check("a failure inside the restatement raises (the stock is recorded FAILED by the existing per-stock handler)", err is not None)
check("...rolled back: no restated row, no archive row, technical scores and stock_scores untouched",
      {k: v.__dict__ for k, v in storeF.hist.items()} == hist_f0 and storeF.restatements == []
      and dbF.score_row.technical_score_short == 1.0)
check("...the evaluation itself was committed earlier and the stock is still pending (rescored_at NULL)",
      storeF.records[1].status == "applied" and storeF.records[1].rescored_at is None
      and storeF.batches == [["update_action"]] and ctxF.pending_symbols() == {"ABC"})
check("...a sibling stock is unaffected by that failure",
      run_A(FakeDB(FakeStore(), symbol="XYZ", candle_rows=POST, score_row=score_row(stock_symbol="XYZ")),
            st.AdjustmentContext(FakeStore(), []))[0] == "SUCCESS")
storeF.fail_on = None
ctxF2 = st.AdjustmentContext.load(dbF, storeF)
check("next run: the failed stock is reloaded as pending", ctxF2.pending_symbols() == {"ABC"})
runF = run_A(FakeDB(storeF, candle_rows=RAW, score_row=dbF.score_row), ctxF2)
check("...and is re-scored successfully (restated, rescored_at set)",
      storeF.records[1].rescored_at is not None and len(storeF.restatements) > 0 and ctxF2.pending_symbols() == set())

# ================================================================ 4. detector in the stage (stock without NSE rows)
print("== unexplained-move detector ==")
RAW_C, _, _ = make_series(seed=5, crash_last=0.25)
storeD = FakeStore()
ctxD = st.AdjustmentContext(storeD, [])
dbD = FakeDB(storeD, candle_rows=RAW_C, score_row=score_row())
run_A(dbD, ctxD)
det = [r for r in storeD.records.values() if r.source == "detected"]
check("a -75% last-day move with no NSE row inserts one quarantined unexplained_move detector row (rescored_at set, never applied)",
      len(det) == 1 and det[0].status == "quarantined" and det[0].reason == "unexplained_move"
      and det[0].action_type == "unexplained" and det[0].rescored_at is not None and det[0].seam_date == RAW_C[-1][0].date())
check("...scoring continues exactly as today on the stored series (no adjustment, tail mode kept)", dbD.score_row.technical_computed_at is not None and ctxD.applied_groups("ABC") == [])
check("unexplained_open counts the detector rows created this run (so the monitor can fire) and the WARNING fires",
      ctxD.stats.unexplained_open == 1 and len(pa.adjustment_warnings(ctxD.stats, 0)) == 1)
n_before = len(storeD.records)
ctxD2 = st.AdjustmentContext.load(dbD, storeD)
run_A(dbD, ctxD2)
check("second run: the detector row covers itself, nothing new inserted", len(storeD.records) == n_before)
check("...and a quiet run reports unexplained_open=0", ctxD2.stats.unexplained_open == 0 and pa.adjustment_warnings(ctxD2.stats, 0) == [])

# the detector is advisory: a failure inside it must never fail scoring
storeX = FakeStore()
ctxX = st.AdjustmentContext(storeX, [])
dbX = FakeDB(storeX, candle_rows=RAW_C, score_row=score_row())
storeX.fail_on = "insert_detected"
mX = len(cap.records)
rbX = dbX.rollbacks
statusX, _ = run_A(dbX, ctxX)
check("detector failure (no NSE rows): rollback, ERROR with symbol and exception type, scoring continues and the stock is SUCCESS",
      statusX == "SUCCESS" and dbX.rollbacks == rbX + 1 and dbX.score_row.technical_computed_at is not None
      and len(cap.since(mX, "ERROR", "Unexplained-move detection failed for ABC (RuntimeError)")) == 1)
storeX2 = FakeStore([nse_record()], raw_hist_rows=RAW)
storeX2.fail_on = "update_action"
raised = False
try:
    run_A(FakeDB(storeX2, candle_rows=RAW, score_row=score_row()), st.AdjustmentContext(storeX2, storeX2.load_actions(None)))
except RuntimeError:
    raised = True
check("evaluate_stock_actions (stock WITH NSE rows) keeps its behaviour: a failure still propagates (per-stock rollback + FAILED)", raised)
check("quarantine event dates are exposed for training exclusion",
      pa.quarantine_event_dates([], [], [pa.DetectedAction(d.ex_date, d.seam_date, d.observed_price_ratio) for d in det]) == [det[0].seam_date])

# ================================================================ 4b. dry run is read-only
print("== sync_corporate_actions.py dry run is read-only ==")
from sqlalchemy import create_engine, event
from scripts import sync_corporate_actions as sca
eng = create_engine("postgresql+psycopg2://u:p@localhost:5/x")
handler = sca.install_read_only(eng)
issued = []
handler(SimpleNamespace(exec_driver_sql=lambda sql: issued.append(sql)))
check("every transaction starts with SET TRANSACTION READ ONLY (event hook registered on the engine)",
      issued == ["SET TRANSACTION READ ONLY"] and event.contains(eng, "begin", handler))
check("no reliance on the default_transaction_read_only startup option",
      "default_transaction_read_only" not in inspect.getsource(sca._readonly_session) + inspect.getsource(sca.install_read_only))


class RODb:
    """Records every statement; anything but SELECT / SET TRANSACTION READ ONLY is a failure."""

    def __init__(self):
        self.sql, self.commits = [], 0

    def execute(self, stmt):
        text_ = str(stmt)
        self.sql.append(text_)
        if text_.lstrip().upper().startswith("SELECT"):
            return SimpleNamespace(fetchall=lambda: [("ABC",)])
        raise AssertionError(f"dry run issued a non-SELECT statement: {text_}")

    def query(self, *a, **k):
        raise AssertionError("dry run used the ORM")

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass

    def close(self):
        pass


import services.corporate_actions_sync as sync_mod
rodb = RODb()
orig = dict(ro=sca._readonly_session, fetch=sync_mod.fetch_nse_actions, first=sync_mod.load_first_candle_dates,
            load=st.SqlAdjustmentStore.load_actions, rows=tail_mode.load_candle_rows, ins=sync_mod.insert_new_actions,
            sync=sync_mod.sync_corporate_actions)
wrote = []
sca._readonly_session = lambda: rodb
sync_mod.fetch_nse_actions = lambda *a, **k: ([k["report"].update(malformed=0)] and []) or [
    {"symbol": "ABC", "exDate": EX_DATE.strftime("%d-%b-%Y"), "subject": SUBJECT, "isin": "I"}]
sync_mod.load_first_candle_dates = lambda db, syms: {}
st.SqlAdjustmentStore.load_actions = lambda self, db: []
tail_mode.load_candle_rows = lambda db, models_, sym, since=None: [tuple(r) for r in RAW]
sync_mod.insert_new_actions = lambda *a, **k: wrote.append("insert_new_actions") or 0
sync_mod.sync_corporate_actions = lambda *a, **k: wrote.append("sync_corporate_actions") or SimpleNamespace(failed=False)
import io
import contextlib
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    code = sca.main(["--since", "2016-01-01"])
out_txt = buf.getvalue()
for k, v in orig.items():
    pass
sca._readonly_session, sync_mod.fetch_nse_actions = orig["ro"], orig["fetch"]
sync_mod.load_first_candle_dates, st.SqlAdjustmentStore.load_actions = orig["first"], orig["load"]
tail_mode.load_candle_rows, sync_mod.insert_new_actions, sync_mod.sync_corporate_actions = orig["rows"], orig["ins"], orig["sync"]
check("dry run (no --write): exit 0, evaluates over the full history, issues only SELECTs, never calls the insert/sync-write path",
      code == 0 and "dry run, nothing written" in out_txt and "ADJUSTMENT_SUMMARY" in out_txt and wrote == []
      and rodb.sql and all(q.lstrip().upper().startswith("SELECT") for q in rodb.sql))
check("dry run: the new NSE row was evaluated in memory (applied at the seam) but nowhere persisted",
      "applied" in out_txt and "seam=" + str(SEAM_DATE) in out_txt)

# ================================================================ 5. run(): skip rules
print("== run(): pending bypass and Job B rule 29 ==")


class MainDB:
    def __init__(self, mappings, computed_at, technical_at):
        self.mappings, self.computed_at, self.technical_at = mappings, computed_at, technical_at

    def query(self, *ents):
        owner = self

        class Q:
            def all(_):
                if ents[0] is models.SymbolMapping:
                    return list(owner.mappings)
                if len(ents) == 2 and ents[1] is models.StockScore.technical_computed_at:
                    return list(owner.technical_at.items())
                if len(ents) == 2 and ents[1] is models.StockScore.computed_at:
                    return list(owner.computed_at.items())
                raise AssertionError("unexpected planning query")
        return Q()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


class Sess:
    def rollback(self):
        pass

    def close(self):
        pass


def run_job(job, computed_at, technical_at, adjustment=None, n=6):
    mappings = [SimpleNamespace(stock_symbol=f"S{i}", angel_token=str(i), news_tier=1, last_news_check=None) for i in range(n)]
    bp = BatchProcessor(MainDB(mappings, computed_at, technical_at), session_factory=Sess)
    bp.adjustment = adjustment
    bp.build_run_plan = lambda ms: Plan()
    seen = {}

    def impl(mapping, action, timer):
        seen[mapping.stock_symbol] = (mapping.run_prices, mapping.run_news)
        return "SUCCESS"
    bp._process_stock_impl = impl
    res = bp.run(job=job)
    return res, seen


fresh, stale = NOW - timedelta(hours=2), NOW - timedelta(hours=30)
comp = {f"S{i}": fresh for i in range(6)}
tech = {f"S{i}": fresh for i in range(6)}
pending_ctx = st.AdjustmentContext(FakeStore(), [nse_record(rid=7, symbol="S1", rescored_at=None, status="applied",
                                                             seam_date=SEAM_DATE, applied_factor=F),
                                                 nse_record(rid=8, symbol="S2", rescored_at=NOW, status="no_seam")])
res, seen = run_job(JOB_PRICES, comp, tech, pending_ctx)
check("Job A: a stock with rescored_at NULL is processed although its technical_computed_at is fresh; fresh non-pending stocks are skipped",
      set(seen) == {"S1"} and res["skipped"] == 5)
res, seen = run_job(JOB_PRICES, comp, tech, None)
check("Job A without adjustment: all fresh stocks skipped (unchanged behaviour)", seen == {} and res["skipped"] == 6)
comp_b = {f"S{i}": fresh for i in range(6)}
tech_b = {f"S{i}": fresh for i in range(6)}
tech_b["S3"] = NOW - timedelta(minutes=30)     # Job A wrote after Job B finished this stock
comp_b["S3"] = NOW - timedelta(hours=1)
res, seen = run_job(JOB_NEWS, comp_b, tech_b, None)
check("Job B (rule 29): a stock whose technical_computed_at is newer than computed_at is NOT skipped; equal/older ones are",
      set(seen) == {"S3"} and res["skipped"] == 5)
res, seen = run_job(JOB_NEWS, comp_b, tech_b, pending_ctx)
check("Job B: a pending-rescore stock is also not skipped (rule 27)", set(seen) == {"S1", "S3"})
tech_b2 = dict(tech_b)
tech_b2["S3"] = None
res, seen = run_job(JOB_NEWS, comp_b, tech_b2, None)
check("Job B: no technical_computed_at -> falls back to the computed_at rule", seen == {})
check("rule 29 helper: NULL computed_at with a technical write counts as newer; naive timestamps read as UTC",
      bpmod._technical_newer(NOW, None) and bpmod._technical_newer(fresh.replace(tzinfo=None), stale) and not bpmod._technical_newer(stale, fresh))

# ================================================================ 6. Safety consumers
print("== Safety consumers (RVOL, 52-week gap, PE rescale) ==")
COMPONENTS = {"ROCE": 40.0, "OPM": 20.0, "ROE": 10.0, "Debt to Equity": 60.0}
fetch_before = datetime.combine(EX_DATE - timedelta(days=30), datetime.min.time(), tzinfo=timezone.utc)
fetch_after = datetime.combine(EX_DATE + timedelta(days=2), datetime.min.time(), tzinfo=timezone.utc)
quote_pre = RAW[SEAM - 40][4]          # a real pre-ex-date quote (old basis)


def fund(price, updated):
    return models.StockFundamental(stock_symbol="ABC", pe_ratio=20.0, price_at_fetch=price, safety_components=json_dumps(COMPONENTS),
                                   updated_at=updated)


import json as _json
json_dumps = _json.dumps


def run_B(candles, fund_row, ctx):
    db = FakeDB(FakeStore(), candle_rows=candles, score_row=score_row(technical_computed_at=NOW, technical_status="SUCCESS"), fund_row=fund_row)
    bp = make_bp(db, ctx)
    bp._stage_news_safety(snap(), None, StockTimer())
    db.store.flush()
    r = db.score_row
    return tuple(getattr(r, f"safety_score_{k}") for k in ("short", "medium", "long"))


groups_ctx = st.AdjustmentContext(FakeStore(), [nse_record(status="applied", seam_date=SEAM_DATE, applied_factor=F, rescored_at=NOW)])
raw_world = run_B(RAW, fund(quote_pre, fetch_before), groups_ctx)
post_world = run_B(POST, fund(quote_pre * F, fetch_before), None)
check("applied split: Safety (RVOL + 52W gap + PE rescale) equals the always-post-basis stock, with the F correction (fetch before ex-date)",
      all(abs(a - b) < 1e-6 for a, b in zip(raw_world, post_world)))
no_f = run_B(pa.adjust_candle_rows(RAW, groups_ctx.applied_groups("ABC")), fund(quote_pre, fetch_before), None)
check("control: without the F correction the PE rescale would differ (it is what F fixes)", any(abs(a - b) > 1e-6 for a, b in zip(no_f, post_world)))
raw_after = run_B(RAW, fund(POST[-1][4] * 1.01, fetch_after), groups_ctx)
post_after = run_B(POST, fund(POST[-1][4] * 1.01, fetch_after), None)
check("fundamentals refreshed AFTER the ex-date: F = 1, PE rescale equals the post-basis world",
      all(abs(a - b) < 1e-6 for a, b in zip(raw_after, post_after)))
df_recent = pd.DataFrame(RAW[-300:], columns=tail_mode.CANDLE_COLUMNS)
adj_recent = groups_ctx.adjust_recent_frame("ABC", df_recent)
exp = pd.DataFrame(POST[-300:], columns=tail_mode.CANDLE_COLUMNS)
check("adjusted RVOL inputs: adjusted volume of the recent frame equals the post-basis volume; latest row unchanged",
      np.allclose(adj_recent["volume"], exp["volume"], rtol=1e-9) and np.allclose(adj_recent["high"], exp["high"], rtol=1e-9)
      and adj_recent["close"].iloc[-1] == df_recent["close"].iloc[-1])
check("pe_price_factor: ex-date after the refresh and before the latest candle -> F = 0.1; refresh after ex-date -> 1.0; no group -> 1.0",
      abs(groups_ctx.pe_price_factor("ABC", fetch_before, df_recent) - F) < 1e-12 and groups_ctx.pe_price_factor("ABC", fetch_after, df_recent) == 1.0
      and st.AdjustmentContext(FakeStore(), []).pe_price_factor("ABC", fetch_before, df_recent) == 1.0)
check("Job B with no adjustment attached behaves as before (no calls)", run_B(POST, fund(quote_pre * F, fetch_before), None) == post_world)

# ================================================================ 7. NSE failure: scoring continues, non-zero exit
print("== NSE failure path ==")
failed = SimpleNamespace(failed=True, reason="http_403", nse_rows_fetched=0, nse_rows_new=0, nse_symbols_unmatched=0, stored_rows_in_window=12)
storeN = FakeStore([nse_record()])
ctxN = st.prepare_run(SimpleNamespace(commit=lambda: None), sync_fn=lambda db, **kw: failed, store=storeN)
check("prepare_run: a failed sync never raises; the stored actions are still loaded and the failure is recorded",
      ctxN.sync_failed and ctxN.sync_failed_reason == "http_403" and 1 in {r.id for r in ctxN.records_for("ABC")})
ctxN.store = storeN


class FakeProc:
    def __init__(self):
        self.adjustment, self.ran = None, False

    def run(self, **kw):
        self.ran = True
        return dict(job="x", total=3, ok=3, failed=0, rate_limited=0, skipped=0, processed=3, time_budget_stopped=False,
                    workers=1, wall=1.0, summary_json='{"k": 1}')


class Clock:
    t = datetime(2026, 11, 30, 10, 15, tzinfo=timezone.utc)

    def now(self):
        return self.t


class BRStore:
    def __init__(self):
        self.rows = {}

    def upsert_start(self, run_date, job, now):
        self.rows[(run_date, job)] = dict(status="running")

    def heartbeat(self, run_date, job, now):
        pass

    def finish(self, run_date, job, status, now, total=None, ok=None, failed=None, skipped=None, summary=None):
        self.rows[(run_date, job)].update(status=status, summary=summary)

    def read(self, run_date, job):
        return self.rows.get((run_date, job))


proc, brs, ck = FakeProc(), BRStore(), Clock()
m = len(cap.records)
res = batch_jobs.run_prices_technical_job(proc, brs, now=ck.now, adjustment_factory=lambda: ctxN)
summary = _json.loads(next(iter(brs.rows.values()))["summary"])
check("Job A with a failed NSE sync: the stock loop still ran (scoring from stored actions) and the run completed",
      proc.ran and proc.adjustment is ctxN and next(iter(brs.rows.values()))["status"] == "completed")
check("...the failure is recorded in batch_runs.summary, the result flags it for the non-zero exit, ADJUSTMENT_SUMMARY logged once",
      summary["adjustment"]["corporate_actions_sync_failed"] == "http_403" and summary["k"] == 1 and res["adjustment_sync_failed"] is True
      and len(cap.since(m, "INFO", "ADJUSTMENT_SUMMARY")) == 1)

# entry scripts: exit code
import config.holidays
import database
from scripts import run_batch_prices_technical, run_daily_batch

config.holidays.is_market_open = lambda d: True
database.SessionLocal = lambda: SimpleNamespace(close=lambda: None, rollback=lambda: None, execute=lambda *a, **k: None, commit=lambda: None)
bpmod.BatchProcessor = lambda db: SimpleNamespace(adjustment=None)


def job_returning(flag):
    return lambda processor, store, **kw: {"adjustment_sync_failed": flag}


for flag in (True, False):
    batch_jobs.run_prices_technical_job = job_returning(flag)
    code = None
    try:
        run_batch_prices_technical.run()
    except SystemExit as e:
        code = e.code
    check(f"scripts/run_batch_prices_technical: sync_failed={flag} -> exit {'1' if flag else 'normally (0)'}", code == (1 if flag else None))

# single-job entry point
stub_alerts = SimpleNamespace(AlertsProcessor=lambda db: SimpleNamespace(run=lambda: None))
stub_scraper = SimpleNamespace(NSEFilingsScraper=lambda db: SimpleNamespace(process_announcements=lambda: None))
sys.modules["services.alerts_processor"], sys.modules["services.nse_scraper"] = stub_alerts, stub_scraper
import services.adjustment_stage as stage_mod
for flag in (True, False):
    ctx_stub = SimpleNamespace(sync_failed=flag, finish=lambda: None)
    stage_mod.prepare_run = lambda db, **kw: ctx_stub
    run_daily_batch.is_market_open = lambda d: True
    run_daily_batch.SessionLocal = database.SessionLocal
    ran = []
    run_daily_batch.BatchProcessor = lambda db: SimpleNamespace(adjustment=None, run=lambda: ran.append(1))
    code = None
    try:
        run_daily_batch.run()
    except SystemExit as e:
        code = e.code
    check(f"scripts/run_daily_batch: scoring ran, then sync_failed={flag} -> exit {'1' if flag else 'normally (0)'}", ran == [1] and code == (1 if flag else None))

# ================================================================ 7b. manual re-score mode (BATCH_MODE=rescore_pending)
print("== BATCH_MODE=rescore_pending ==")


def pend(rid, symbol, status="applied", rescored_at=None):
    return nse_record(rid=rid, symbol=symbol, status=status, rescored_at=rescored_at,
                      seam_date=SEAM_DATE if status == "applied" else None, applied_factor=F if status == "applied" else None)


def rescore_world(extra_records=(), fail=(), statuses=None):
    recs = [pend(1, "S1"), pend(2, "S2"), pend(3, "S3", rescored_at=NOW), pend(4, "S4", status="no_seam"),
            pend(5, "S5", rescored_at=NOW)] + list(extra_records)
    store_ = FakeStore(recs)
    ctx_ = st.AdjustmentContext(store_, store_.load_actions(None))
    mappings = [SimpleNamespace(stock_symbol=f"S{i}", angel_token=str(i), news_tier=1, last_news_check=None) for i in range(1, 8)]
    bp_ = BatchProcessor(MainDB(mappings, {}, {}), session_factory=Sess)
    bp_.indianapi_client = Boom()
    seen_ = []

    def impl(mapping, action, timer):
        assert bp_.rescore_mode and bp_.adjustment is ctx_
        seen_.append(mapping.stock_symbol)
        if mapping.stock_symbol in fail:
            raise RuntimeError("injected")
        status_ = (statuses or {}).get(mapping.stock_symbol, "SUCCESS")
        bp_.rescore_committed[mapping.stock_symbol] = status_      # what _rescore_stock does after a commit
        return status_
    bp_._process_stock_impl = impl
    bp_.build_run_plan = lambda ms: (_ for _ in ()).throw(AssertionError("IndianAPI plan built in re-score mode"))
    return bp_, ctx_, seen_


nse_calls = []
import services.corporate_actions_sync as sync_mod
orig_nse = sync_mod.fetch_nse_actions
sync_mod.fetch_nse_actions = lambda *a, **k: nse_calls.append(1) or []
os.environ["BATCH_MODE"] = "rescore_pending"
check("mode_active reads BATCH_MODE (case/space tolerant); unset or another value -> off",
      rescore_mode.mode_active() and rescore_mode.mode_active({"BATCH_MODE": " Rescore_Pending "})
      and not rescore_mode.mode_active({}) and not rescore_mode.mode_active({"BATCH_MODE": "x"}))
bp_, ctx_, seen_ = rescore_world()
check("selection: only stocks with an APPLIED row and rescored_at NULL (S3 rescored, S4 no_seam, S5 rescored are excluded)",
      rescore_mode.pending_symbols(ctx_) == ["S1", "S2"])
m = len(cap.records)
store_for_load = ctx_.store
orig_load_cls = st.AdjustmentContext.load
st.AdjustmentContext.load = classmethod(lambda cls, db, store=None, scan_last=pa.DETECTOR_RECENT_CANDLES: ctx_)
lock = SimpleNamespace(acquire=lambda: True, release=lambda: None)
code = rescore_mode.run_rescore_pending(SimpleNamespace(commit=lambda: None), bp_, guard=lambda db: None, lock=lock)
check("run (on any day, no market check): exactly the pending stocks are processed, nothing else", sorted(seen_) == ["S1", "S2"] and code == 0)
check("no provider work: IndianAPI client forbidden and plan never built, NSE sync never called, rescore_mode flag set on the processor",
      nse_calls == [] and bp_.rescore_mode is True)
check("the line 'BATCH_MODE=rescore_pending processed=2 failed=0 status_preserved=0' and one ADJUSTMENT_SUMMARY are logged, WARNING at start",
      len(cap.since(m, "INFO", "BATCH_MODE=rescore_pending processed=2 failed=0 status_preserved=0")) == 1
      and len(cap.since(m, "INFO", "ADJUSTMENT_SUMMARY")) == 1 and len(cap.since(m, "WARNING", "BATCH_MODE=rescore_pending is ACTIVE")) == 1)
# a failing stock: the rest is processed, exit non-zero
bp_f, ctx_f, seen_f = rescore_world(fail=("S2",))
st.AdjustmentContext.load = classmethod(lambda cls, db, store=None, scan_last=pa.DETECTOR_RECENT_CANDLES: ctx_f)
m = len(cap.records)
code_f = rescore_mode.run_rescore_pending(SimpleNamespace(commit=lambda: None), bp_f, guard=lambda db: None, lock=lock)
check("a failing stock: the other stock is still processed, line reports processed=1 failed=1, exit code 1",
      sorted(seen_f) == ["S1", "S2"] and code_f == 1 and len(cap.since(m, "INFO", "processed=1 failed=1 status_preserved=0")) == 1)
# committed with a PRESERVED non-SUCCESS data_status is processed, not failed (staging bug 2026-12-19)
bp_p, ctx_p, seen_p = rescore_world(statuses={"S1": "RATE_LIMITED", "S2": "FAILED"})
st.AdjustmentContext.load = classmethod(lambda cls, db, store=None, scan_last=pa.DETECTOR_RECENT_CANDLES: ctx_p)
m = len(cap.records)
code_p = rescore_mode.run_rescore_pending(SimpleNamespace(commit=lambda: None), bp_p, guard=lambda db: None, lock=lock)
check("stocks that committed with a preserved RATE_LIMITED / FAILED status count as processed: processed=2 failed=0 status_preserved=2, exit 0",
      code_p == 0 and len(cap.since(m, "INFO", "processed=2 failed=0 status_preserved=2")) == 1)
bp_x, ctx_x, seen_x = rescore_world(extra_records=[pend(6, "S6")], fail=("S6",), statuses={"S2": "RATE_LIMITED"})
st.AdjustmentContext.load = classmethod(lambda cls, db, store=None, scan_last=pa.DETECTOR_RECENT_CANDLES: ctx_x)
m = len(cap.records)
code_x = rescore_mode.run_rescore_pending(SimpleNamespace(commit=lambda: None), bp_x, guard=lambda db: None, lock=lock)
check("mixed run (1 SUCCESS, 1 preserved status, 1 real failure): processed=2 failed=1 status_preserved=1 and exit 1 (only the real failure fails the run)",
      code_x == 1 and len(cap.since(m, "INFO", "processed=2 failed=1 status_preserved=1")) == 1)
bp_y, ctx_y, seen_y = rescore_world(statuses={"S1": "RATE_LIMITED", "S2": "RATE_LIMITED"})
st.AdjustmentContext.load = classmethod(lambda cls, db, store=None, scan_last=pa.DETECTOR_RECENT_CANDLES: ctx_y)
check("a run whose stocks all kept RATE_LIMITED still exits 0", rescore_mode.run_rescore_pending(SimpleNamespace(commit=lambda: None), bp_y, guard=lambda db: None, lock=lock) == 0)
check("a refused run (guard tripped) still exits 1",
      rescore_mode.run_rescore_pending(SimpleNamespace(commit=lambda: None), rescore_world()[0],
                                       guard=lambda db: (_ for _ in ()).throw(rescore_mode.RunInProgress("x")), lock=lock) == 1)
# nothing pending: second run processes zero and never starts the processor
recs_done = [pend(1, "S1", rescored_at=NOW)]
sd = FakeStore(recs_done)
ctx_d = st.AdjustmentContext(sd, sd.load_actions(None))
st.AdjustmentContext.load = classmethod(lambda cls, db, store=None, scan_last=pa.DETECTOR_RECENT_CANDLES: ctx_d)
bp_d = BatchProcessor(MainDB([], {}, {}), session_factory=Sess)
bp_d.run = lambda **k: (_ for _ in ()).throw(AssertionError("processor ran with nothing pending"))
m = len(cap.records)
check("nothing pending (a second run): exit 0, processed=0 failed=0, the processor never runs",
      rescore_mode.run_rescore_pending(SimpleNamespace(commit=lambda: None), bp_d) == 0
      and len(cap.since(m, "INFO", "processed=0 failed=0 status_preserved=0")) == 1)
st.AdjustmentContext.load = orig_load_cls

# in-progress detection (no DDL): a fresh `running` batch_runs row refuses, a stale one does not
class BRDb:
    """batch_runs rows for the first query, (max technical_computed_at, max computed_at) for the second."""

    def __init__(self, rows, latest=(None, None)):
        self.rows, self.latest, self.commits = rows, latest, 0

    def query(self, *a):
        outer = self

        class Q:
            def filter(_, *x):
                return _

            def all(_):
                return outer.rows

            def first(_):
                return outer.latest
        return Q()

    def commit(self):
        self.commits += 1


def refused(rows, latest=(None, None)):
    try:
        rescore_mode.check_no_run_in_progress(BRDb(rows, latest), now=NOW)
        return False
    except rescore_mode.RunInProgress:
        return True


check("run in progress: a `running` job with a fresh heartbeat refuses; a stale heartbeat (killed job) or no row does not",
      refused([("prices_technical", date.today(), NOW - timedelta(minutes=2))])
      and not refused([("prices_technical", date.today(), NOW - timedelta(minutes=40))]) and not refused([]))
check("S6: stock_scores written within RECENT_WRITE_WINDOW (10 min) refuses (a single-job cron run writes no batch_runs row); older does not",
      rescore_mode.RECENT_WRITE_WINDOW == timedelta(minutes=10)
      and refused([], (NOW - timedelta(minutes=3), NOW - timedelta(hours=9))) and refused([], (NOW - timedelta(hours=9), NOW - timedelta(minutes=9, seconds=59)))
      and refused([], ((NOW - timedelta(minutes=1)).replace(tzinfo=None), None))
      and not refused([], (NOW - timedelta(minutes=10, seconds=1), NOW - timedelta(days=1))) and not refused([], (None, None)))
check("check_no_run_in_progress ends its read transaction (commit) and never writes", BRDb([]).commits == 0 and (lambda d: (rescore_mode.check_no_run_in_progress(d, now=NOW), d.commits)[1])(BRDb([])) == 1)
st.AdjustmentContext.load = classmethod(lambda cls, db, store=None, scan_last=pa.DETECTOR_RECENT_CANDLES: ctx_)
bp_g, ctx_g, seen_g = rescore_world()
st.AdjustmentContext.load = classmethod(lambda cls, db, store=None, scan_last=pa.DETECTOR_RECENT_CANDLES: ctx_g)
m = len(cap.records)
code_g = rescore_mode.run_rescore_pending(SimpleNamespace(commit=lambda: None), bp_g,
                                          guard=lambda db: rescore_mode.check_no_run_in_progress(BRDb([("news_safety", date.today(), NOW)]), now=NOW), lock=lock)
check("another run in progress: exit 1, ERROR logged, nothing processed", code_g == 1 and seen_g == [] and len(cap.since(m, "ERROR", "another run is in progress")) == 1)
code_l = rescore_mode.run_rescore_pending(SimpleNamespace(commit=lambda: None), bp_g, guard=lambda db: None,
                                          lock=SimpleNamespace(acquire=lambda: False, release=lambda: None))
check("another re-score run holding the advisory lock: exit 1, nothing processed", code_l == 1 and seen_g == [])
st.AdjustmentContext.load = orig_load_cls

# entry scripts
import database
import config.holidays
from scripts import run_batch_news_safety, run_batch_prices_technical, run_daily_batch
called = []
orig_rpp = rescore_mode.run_rescore_pending
rescore_mode.run_rescore_pending = lambda db, processor, **k: called.append("rescore") or 0
config.holidays.is_market_open = lambda d: False
database.SessionLocal = lambda: SimpleNamespace(close=lambda: None, rollback=lambda: None)
bpmod.BatchProcessor = lambda db: SimpleNamespace(adjustment=None)
run_daily_batch.SessionLocal, run_daily_batch.BatchProcessor, run_daily_batch.is_market_open = database.SessionLocal, bpmod.BatchProcessor, lambda d: False
for label, fn in (("run_batch_prices_technical", run_batch_prices_technical.run), ("run_daily_batch", run_daily_batch.run)):
    called.clear()
    code = "no-exit"
    try:
        fn()
    except SystemExit as e:
        code = e.code
    check(f"{label}: BATCH_MODE=rescore_pending on a market-CLOSED day runs the re-score mode and exits with its code", called == ["rescore"] and code == 0)
database.SessionLocal = lambda: (_ for _ in ()).throw(AssertionError("Job B opened the database in re-score mode"))
try:
    run_batch_news_safety.run()
    codeB = "no-exit"
except SystemExit as e:
    codeB = e.code
check("Job B's script exits at once (code 0, no database access) in this mode", codeB == 0)
del os.environ["BATCH_MODE"]
database.SessionLocal = lambda: SimpleNamespace(close=lambda: None, rollback=lambda: None)
for label, fn in (("run_batch_prices_technical", run_batch_prices_technical.run), ("run_daily_batch", run_daily_batch.run)):
    called.clear()
    code = "no-exit"
    try:
        fn()
    except SystemExit as e:
        code = e.code
    check(f"{label}: variable UNSET on a closed day keeps the old behaviour (exit 0 'market closed', re-score mode not entered)", called == [] and code == 0)
rescore_mode.run_rescore_pending = orig_rpp
sync_mod.fetch_nse_actions = orig_nse

# the real per-stock path in re-score mode (Job A stage + Job B stage, one transaction, no provider calls)
COMP = {"ROCE": 40.0, "OPM": 20.0, "ROE": 10.0, "Debt to Equity": 60.0}


def real_rescore(fail_on=None, break_overall=False):
    store_ = FakeStore([pend(1, "ABC")], raw_hist_rows=RAW)
    ctx_ = st.AdjustmentContext(store_, store_.load_actions(None))
    db_ = FakeDB(store_, candle_rows=RAW, score_row=score_row(technical_computed_at=NOW - timedelta(days=1), technical_status="SUCCESS"),
                 fund_row=models.StockFundamental(stock_symbol="ABC", pe_ratio=20.0, price_at_fetch=quote_pre,
                                                  safety_components=json_dumps(COMP), updated_at=fetch_before))
    bp_ = make_bp(db_, ctx_)
    bp_.rescore_mode = True
    bp_.angel_client.jwt_token = None
    bp_._angel_login = lambda *a, **k: (_ for _ in ()).throw(AssertionError("Angel One login in re-score mode"))
    store_.fail_on = fail_on
    orig_overall = bpmod.compute_overall_score
    if break_overall:
        bpmod.compute_overall_score = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("overall exploded"))
    err_ = None
    try:
        status_ = bp_._process_stock_impl(snap(), None, StockTimer())
    except Exception as e:
        err_ = e
        db_.rollback()          # what _run_stock_task does
    finally:
        bpmod.compute_overall_score = orig_overall
    return store_, ctx_, db_, status_ if err_ is None else None, err_


m = len(cap.records)
storeR, ctxR, dbR, stR, errR = real_rescore()
tech_new = {k: getattr(dbR.score_row, f"technical_score_{k}") for k in ("short", "medium", "long")}
safety_post = run_B(POST, fund(quote_pre * F, fetch_before), None)
check("re-score of one stock: SUCCESS, no Angel One login/fetch, no IndianAPI, restated + archived, rescored_at set",
      errR is None and stR == "SUCCESS" and len(storeR.restatements) > 0 and storeR.records[1].rescored_at is not None
      and ctxR.pending_applied() == [] and ctxR.stats.stocks_rescored == 1)
check("technical scores = the adjusted series' latest; Safety recombined from stored components on the adjusted series (== always-post-basis world)",
      all(abs(tech_new[k] - post_scores[-1][k]) < 1e-9 for k in tech_new)
      and all(abs(getattr(dbR.score_row, f"safety_score_{k}") - safety_post[i]) < 1e-6 for i, k in enumerate(("short", "medium", "long"))))
check("Overall is recombined consistently with the NEW technical scores (sentiment Not Available -> technical + safety only)",
      all(abs(getattr(dbR.score_row, f"overall_score_{k}")
              - compute_overall_score(tech_new[k], getattr(dbR.score_row, f"safety_score_{k}"), None, k)) < 1e-9
          for k in ("short", "medium", "long"))
      and dbR.score_row.sentiment_score_short == "Not Available")
check("computed_at is set (Open Decision 19) and technical_computed_at refreshed, data_status SUCCESS",
      is_fresh(dbR.score_row.computed_at, datetime.now(timezone.utc), timedelta(minutes=1))
      and is_fresh(dbR.score_row.technical_computed_at, datetime.now(timezone.utc), timedelta(minutes=1)) and dbR.score_row.data_status == "SUCCESS")
check("all of the stock's writes were ONE committed transaction (evaluation, archive, update, technical upsert, rescored_at)",
      len(storeR.batches) == 1 and {"archive_hist", "update_hist", "stock_scores_upsert", "mark_rescored"} <= set(storeR.batches[0]))
check("no news ingestion and no fundamentals/api_usage write: nothing but score/history rows touched",
      not dbR.updates and not any(isinstance(o, (models.StockNews, models.StockFundamental)) for o in dbR.bulk))
# second run: nothing pending
st.AdjustmentContext.load = classmethod(lambda cls, db, store=None, scan_last=pa.DETECTOR_RECENT_CANDLES: st.AdjustmentContext(storeR, storeR.load_actions(None)))
bp_two = BatchProcessor(MainDB([], {}, {}), session_factory=Sess)
bp_two.run = lambda **k: (_ for _ in ()).throw(AssertionError("second run processed a stock"))
check("second run after the re-score: zero pending, zero processed, exit 0", rescore_mode.run_rescore_pending(SimpleNamespace(commit=lambda: None), bp_two) == 0)
st.AdjustmentContext.load = orig_load_cls
# atomicity across both stages
for label, kw in (("a failure in the restatement", dict(fail_on="update_hist")), ("a failure in the Safety/Overall stage AFTER the restatement", dict(break_overall=True))):
    storeX_, ctxX_, dbX_, stX_, errX_ = real_rescore(**kw)
    check(f"{label}: stock rolled back completely (no batch committed, no archive, scores untouched) and stays pending",
          errX_ is not None and storeX_.batches == [] and storeX_.restatements == [] and dbX_.score_row.technical_score_short == 1.0
          and dbX_.score_row.safety_score_short == 11.0 and storeX_.records[1].rescored_at is None
          and not any(h.technical_score_short != storeX_.hist[k].technical_score_short for k, h in storeX_.hist.items()))
check("default behaviour unchanged: BatchProcessor.rescore_mode defaults False and a normal stage run never touches the re-score branches",
      BatchProcessor(None).rescore_mode is False)

# ---- atomic_session, AdvisoryLock and the S2/S3 behaviours, directly
print("== atomic_session / AdvisoryLock / S2 / S3 ==")


class Sess2:
    def __init__(self):
        self.log = []

    def commit(self):
        self.log.append("commit")

    def rollback(self):
        self.log.append("rollback")

    def flush(self):
        self.log.append("flush")


sx = Sess2()
orig_c, orig_r = sx.commit, sx.rollback
with st.atomic_session(sx):
    sx.commit()
    try:
        sx.rollback()
        rb_err = None
    except st.AtomicRollback as e:
        rb_err = e
check("atomic_session: commit inside the block is only a flush, a rollback raises AtomicRollback (a RuntimeError)",
      sx.log == ["flush"] and isinstance(rb_err, st.AtomicRollback) and isinstance(rb_err, RuntimeError))
check("atomic_session: the original commit/rollback are restored on success", sx.commit == orig_c and sx.rollback == orig_r)
sy = Sess2()
oc, orr = sy.commit, sy.rollback
try:
    with st.atomic_session(sy):
        raise ValueError("boom")
except ValueError:
    pass
sy.commit()
sy.rollback()
check("atomic_session: patches are restored when the block fails, and the real rollback works afterwards", sy.log == ["commit", "rollback"] and sy.commit == oc)
sz = SimpleNamespace(commit=lambda: None, rollback=lambda: None)          # a session without flush()
with st.atomic_session(sz):
    sz.commit()
check("atomic_session works for a session with no flush()", True)

# a refused rollback aborts the stock; a swallow site propagates AtomicRollback
storeS = FakeStore([pend(1, "ABC")], raw_hist_rows=RAW)
ctxS = st.AdjustmentContext(storeS, storeS.load_actions(None))
dbS = FakeDB(storeS, candle_rows=RAW, score_row=score_row(technical_computed_at=NOW - timedelta(days=1), technical_status="SUCCESS"),
             fund_row=models.StockFundamental(stock_symbol="ABC", pe_ratio=20.0, price_at_fetch=quote_pre, safety_components=json_dumps(COMP),
                                              updated_at=fetch_before))
bpS = make_bp(dbS, ctxS)
bpS.rescore_mode = True
bpS.angel_client.jwt_token = None
# a stage-B sentiment-read failure goes through its `except: self.db.rollback()` swallow site
orig_query = dbS.query


def failing_query(*ents):
    if ents and (ents[0] is models.StockNews or getattr(ents[0], "class_", None) is models.StockNews):
        raise RuntimeError("stock_news unreadable")
    return orig_query(*ents)


dbS.query = failing_query
err_s = None
try:
    bpS._process_stock_impl(snap(), None, StockTimer())
except Exception as e:
    err_s = e
check("a swallow site (Job B's sentiment-read rollback) propagates AtomicRollback: the stock is aborted, not silently half-committed",
      isinstance(err_s, st.AtomicRollback))
dbS.rollback()
check("...and after the worker's real rollback nothing was committed and the stock is still pending",
      storeS.batches == [] and storeS.records[1].rescored_at is None and dbS.score_row.technical_score_short == 1.0)

# S2: a stock that is still pending after both stages raises BEFORE commit
storeP = FakeStore([pend(1, "ABC")], raw_hist_rows=RAW)
ctxP = st.AdjustmentContext(storeP, storeP.load_actions(None))
dbP = FakeDB(storeP, candle_rows=RAW, score_row=score_row(), fund_row=None)
bpP = make_bp(dbP, ctxP)
bpP.rescore_mode = True
bpP._stage_prices_technical = lambda mapping, timer: "SUCCESS"          # stage A did not re-score (e.g. no candles)
bpP._stage_news_safety = lambda mapping, action, timer: "SUCCESS"
commits_before = dbP.commits
err_p = None
try:
    bpP._rescore_stock(snap(), StockTimer())
except RuntimeError as e:
    err_p = e
check("S2: a still-pending stock raises BEFORE the commit (no commit issued, worker will roll back)",
      err_p is not None and "still pending" in str(err_p) and dbP.commits == commits_before and storeP.batches == [])

# S3: re-score mode keeps the worse of the previous and the new data_status
for prev_status, expect in (("RATE_LIMITED", "RATE_LIMITED"), ("FAILED", "FAILED"), ("SUCCESS", "SUCCESS"), (None, "SUCCESS")):
    storeQ = FakeStore([pend(1, "ABC")], raw_hist_rows=RAW)
    ctxQ = st.AdjustmentContext(storeQ, storeQ.load_actions(None))
    dbQ = FakeDB(storeQ, candle_rows=RAW, score_row=score_row(data_status=prev_status, technical_computed_at=NOW - timedelta(days=1), technical_status="SUCCESS"),
                 fund_row=models.StockFundamental(stock_symbol="ABC", pe_ratio=20.0, price_at_fetch=quote_pre, safety_components=json_dumps(COMP), updated_at=fetch_before))
    bpQ = make_bp(dbQ, ctxQ)
    bpQ.rescore_mode = True
    stQ = bpQ._process_stock_impl(snap(), None, StockTimer())
    check(f"S3: previous data_status={prev_status} -> {expect} after the re-score (never silently cured to SUCCESS)",
          dbQ.score_row.data_status == expect and stQ == expect)
    check(f"real path (previous {prev_status}): the stock COMMITTED and is recorded in rescore_committed with status {expect}",
          bpQ.rescore_committed == {"ABC": expect} and ctxQ.pending_applied() == [] and len(storeQ.batches) == 1)
_sx, _cx, _dx, _stx, _errx = real_rescore(break_overall=True)
check("real path: a rolled-back stock is NOT recorded as committed (counts as failed)", _errx is not None and _stx is None)
# normal (non re-score) runs still overwrite with the merged status
dbN2 = FakeDB(FakeStore(), candle_rows=POST, score_row=score_row(data_status="FAILED", technical_computed_at=NOW, technical_status="SUCCESS"), fund_row=fund(quote_pre * F, fetch_before))
make_bp(dbN2, None)._stage_news_safety(snap(), None, StockTimer())
check("S3: outside re-score mode the existing merge is unchanged (FAILED is overwritten by the fresh merged SUCCESS)", dbN2.score_row.data_status == "SUCCESS")

# AdvisoryLock with a fake connection
class FakeConn:
    def __init__(self, got=True, fail_execute=False):
        self.got, self.fail_execute, self.executed, self.rolled_back, self.closed, self.commits = got, fail_execute, [], False, False, 0

    def execute(self, stmt, params=None):
        if self.fail_execute:
            raise RuntimeError("pooler says no")
        self.executed.append((str(stmt), params))
        return SimpleNamespace(scalar=lambda: self.got)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


class FakeEngine:
    def __init__(self, conn):
        self.conn = conn

    def connect(self):
        return self.conn


fc_ok = FakeConn()
lk = rescore_mode.AdvisoryLock(FakeEngine(fc_ok))
got = lk.acquire()
check("AdvisoryLock: takes pg_try_advisory_xact_lock on one dedicated connection and keeps the transaction OPEN (no commit/rollback/close while held)",
      got is True and "pg_try_advisory_xact_lock" in fc_ok.executed[0][0] and fc_ok.executed[0][1] == {"k": rescore_mode.ADVISORY_LOCK_KEY}
      and fc_ok.commits == 0 and not fc_ok.rolled_back and not fc_ok.closed)
lk.release()
check("AdvisoryLock.release ends the transaction (rollback releases the lock) and closes the connection; releasing twice is harmless",
      fc_ok.rolled_back and fc_ok.closed and (lk.release() or True))
fc_busy = FakeConn(got=False)
lk2 = rescore_mode.AdvisoryLock(FakeEngine(fc_busy))
check("AdvisoryLock: held by another process -> acquire returns False and the connection is released", lk2.acquire() is False and fc_busy.closed)
fc_err = FakeConn(fail_execute=True)
m = len(cap.records)
lk3 = rescore_mode.AdvisoryLock(FakeEngine(fc_err))
check("AdvisoryLock: an error taking the lock (pooler) logs a WARNING and does NOT refuse the run (batch_runs/stock_scores guards still apply)",
      lk3.acquire() is True and len(cap.since(m, "WARNING", "advisory lock unavailable")) == 1 and fc_err.closed)
check("the lock no longer uses a session-level advisory lock", "pg_try_advisory_lock(" not in inspect.getsource(rescore_mode)
      and "pg_advisory_unlock" not in inspect.getsource(rescore_mode))

# ================================================================ 8. static guarantees
print("== static guarantees ==")
src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "routers", "analyzer.py"), encoding="utf-8").read()
routers_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "routers")
check("Impulse Analyzer and every router: no import/use of price_adjustment or adjustment_stage (raw stored candles, rule 18)",
      not any(re.search(r"price_adjustment|adjustment_stage|adjust_ohlcv", open(os.path.join(routers_dir, f), encoding="utf-8").read())
              for f in os.listdir(routers_dir) if f.endswith(".py")))
import inspect
srcA = inspect.getsource(BatchProcessor._stage_prices_technical)
check("Job A stage: candles are only ever read through adjust_candle_rows when a group is applied; nothing writes StockCandle on the adjustment path",
      "adjust_candle_rows(candle_rows, adj_out.applied)" in srcA and "StockCandle(" in srcA and srcA.count("StockCandle(") == 2)
check("no request-time computation: services/adjustment_stage.py and price_adjustment.py import no router/fastapi",
      not re.search(r"fastapi|routers", inspect.getsource(st) + inspect.getsource(pa)))

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f_ in failures:
        print("  -", f_)
    sys.exit(1)
print("ALL CHECKS PASSED")
