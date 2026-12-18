"""Developer probe for Stage D of the batch-performance work: the cron split
(spec/capabilities/batch-performance.md rules 24-40).

Run directly: `python verify_batch_split.py` from apps/api.

Fakes only -- no live DB / Angel One / IndianAPI / Groq, no writes anywhere.
  * Job A's and Job B's REAL stage code (_stage_prices_technical /
    _stage_news_safety) runs over an in-memory fake session fed with a synthetic
    random-walk candle history (tail mode off so no raw SQL is needed).
  * Job B's wait, the batch_runs lifecycle and the heartbeat use a fake store and
    an injectable clock (no real sleeping).
  * run() is driven end to end over fake sessions for the per-job skip rules.
The only thing NOT covered here is real Postgres behaviour of the new
batch_runs / stock_scores DDL (apply the DDL from spec/data.md and smoke on staging).
"""
import ast
import inspect
import json
import logging
import os
import re
import threading
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
from sqlalchemy.dialects import postgresql

os.environ["BATCH_TAIL_MODE"] = "off"   # full-history path: no tail SQL needed by the fake session

import models
import services.batch_processor as bpmod
from services import batch_jobs, batch_runs
from services.batch_processor import (
    BatchProcessor, JOB_COMBINED, Plan, StockSnapshot, StockTimer, build_technical_upsert,
    is_fresh, merge_data_status, news_job_max_wait, news_job_time_budget, prices_job_time_budget,
)
from services.batch_runs import (
    JOB_NEWS, JOB_PRICES, BatchRunTracker, wait_for_prices_job,
)
from services.scoring import compute_overall_score, recombine_safety_scores

failures = []
IST = timezone(timedelta(hours=5, minutes=30))
PG = postgresql.dialect()


def check(label, condition):
    print(f"[{'PASS' if condition else 'FAIL'}] {label}")
    if not condition:
        failures.append(label)


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.records = []
        self._lock = threading.Lock()

    def emit(self, record):
        with self._lock:
            self.records.append((record.levelname, record.getMessage()))

    def mark(self):
        return len(self.records)

    def since(self, m, level=None, needle=None):
        return [msg for lv, msg in self.records[m:]
                if (level is None or lv == level) and (needle is None or needle in msg)]


cap = Capture()
for name in ("services.batch_processor", "services.batch_runs", "services.batch_jobs"):
    lg = logging.getLogger(name)
    lg.setLevel(logging.INFO)
    lg.addHandler(cap)
    lg.propagate = False

NOW = datetime.now(timezone.utc)

# ============================================================ 1. models
sc = models.StockScore.__table__.c
check("StockScore.computed_at has NO onupdate (Job A's write must not bump it)", sc.computed_at.onupdate is None)
check("StockScore.computed_at keeps its server default (inserts)", sc.computed_at.server_default is not None)
check("StockScore.technical_computed_at: timestamptz, nullable",
      sc.technical_computed_at.nullable and getattr(sc.technical_computed_at.type, "timezone", False))
check("StockScore.technical_status: text/string, nullable", sc.technical_status.nullable)
bt = models.BatchRun.__table__
check("batch_runs: PK is (run_date, job)", [c.name for c in bt.primary_key.columns] == ["run_date", "job"])
check("batch_runs: columns match the spec DDL",
      [c.name for c in bt.columns] == ["run_date", "job", "status", "started_at", "heartbeat_at", "finished_at",
                                       "stocks_total", "stocks_ok", "stocks_failed", "stocks_skipped", "summary"])
check("batch_runs: run_date is DATE, started/heartbeat NOT NULL timestamptz, finished_at nullable",
      type(bt.c.run_date.type).__name__ == "Date" and not bt.c.started_at.nullable
      and not bt.c.heartbeat_at.nullable and bt.c.finished_at.nullable and bt.c.status.nullable is False)

# ============================================================ 2. Job A's only stock_scores write
TECH = {"short": 12.5, "medium": -3.0, "long": 40.0}
stmt = build_technical_upsert("ABC", TECH, "RATE_LIMITED", NOW)
compiled = stmt.compile(dialect=PG)
sql = str(compiled)
set_clause = sql.split("DO UPDATE SET", 1)[1]
set_cols = sorted(p.split("=")[0].strip() for p in set_clause.split(","))
check("upsert ON CONFLICT updates exactly the 5 technical columns",
      set_cols == sorted(["technical_score_short", "technical_score_medium", "technical_score_long",
                          "technical_computed_at", "technical_status"]))
check("upsert never touches computed_at/safety/sentiment/overall/data_status on update",
      not any(w in set_clause for w in ("computed_at =", "safety", "sentiment", "overall", "data_status"))
      or "technical_computed_at" in set_clause and not re.search(r"(?<!technical_)computed_at", set_clause))
check("upsert INSERT list has NO safety/sentiment/overall/data_status columns",
      not any(w in sql.split("ON CONFLICT")[0] for w in ("safety", "sentiment", "overall", "data_status")))
check("a brand-new row is inserted with computed_at explicitly NULL (Job B must not skip it)",
      "computed_at" in sql.split("ON CONFLICT")[0] and compiled.params.get("computed_at", "missing") is None)
check("upsert carries the values + technical_status",
      compiled.params["technical_score_short"] == 12.5 and compiled.params["technical_status"] == "RATE_LIMITED")

# ============================================================ 3. data_status merge (rule 27)
cases = [
    ("SUCCESS", NOW - timedelta(hours=1), "SUCCESS", "SUCCESS"),
    ("RATE_LIMITED", NOW - timedelta(hours=1), "SUCCESS", "RATE_LIMITED"),
    ("SUCCESS", NOW - timedelta(hours=1), "RATE_LIMITED", "RATE_LIMITED"),
    ("SUCCESS", NOW - timedelta(hours=1), "FAILED", "FAILED"),
    ("FAILED", NOW - timedelta(hours=1), "SUCCESS", "FAILED"),
    ("RATE_LIMITED", NOW - timedelta(hours=1), "FAILED", "FAILED"),
    ("FAILED", NOW - timedelta(hours=1), "RATE_LIMITED", "FAILED"),
    ("RATE_LIMITED", NOW - timedelta(hours=1), "RATE_LIMITED", "RATE_LIMITED"),
    # Job A did not process the stock this cycle -> its contribution is FAILED
    ("SUCCESS", NOW - timedelta(hours=21), "SUCCESS", "FAILED"),
    ("SUCCESS", None, "SUCCESS", "FAILED"),
    (None, NOW, "SUCCESS", "FAILED"),
    ("SUCCESS", NOW - timedelta(hours=19, minutes=59), "SUCCESS", "SUCCESS"),
    ("SUCCESS", (NOW - timedelta(hours=1)).replace(tzinfo=None), "SUCCESS", "SUCCESS"),  # naive = UTC
    ("RATE_LIMITED", NOW - timedelta(hours=25), "RATE_LIMITED", "FAILED"),
]
bad = [(c, merge_data_status(c[0], c[1], c[2], NOW)) for c in cases if merge_data_status(c[0], c[1], c[2], NOW) != c[3]]
check(f"merge_data_status: all {len(cases)} cases (worst-wins; stale/NULL Job A = FAILED)", not bad)
if bad:
    print("   mismatches:", bad)
check("is_fresh: 20h window, None is stale", is_fresh(NOW - timedelta(hours=19), NOW)
      and not is_fresh(NOW - timedelta(hours=21), NOW) and not is_fresh(None, NOW))


# ============================================================ 4. fake session for the real stages
def make_candles(n=1700, seed=7):
    rng = np.random.default_rng(seed)
    today = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    days = pd.date_range(end=today.date(), periods=n, freq="D")
    price = 100 * np.exp(np.cumsum(rng.normal(0, 0.015, n)))
    rows = []
    for d, p in zip(days, price):
        o = p * (1 + rng.normal(0, 0.003))
        h = max(o, p) * (1 + abs(rng.normal(0, 0.004)))
        lo = min(o, p) * (1 - abs(rng.normal(0, 0.004)))
        rows.append((datetime(d.year, d.month, d.day, tzinfo=IST), float(o), float(h), float(lo), float(p),
                     float(rng.integers(100_000, 1_000_000))))
    return rows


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
    """One stock's worth of state, standing in for a worker's Session."""

    def __init__(self, symbol, candle_rows, score_row=None, fund_row=None):
        self.symbol = symbol
        self.candle_rows = candle_rows
        self.score_row = score_row
        self.fund_row = fund_row
        self.max_candle = SimpleNamespace(date=candle_rows[-1][0])
        self.executed, self.added, self.bulk, self.updates = [], [], [], []
        self.commits = self.rollbacks = 0

    def query(self, *ents):
        return FakeQuery(self, ents)

    def answer(self, q, first):
        e0 = q.ents[0]
        if e0 is models.StockCandle:
            return self.max_candle if first else []
        if e0 is models.StockCandle.date and len(q.ents) == 1:
            return [(r[0],) for r in self.candle_rows]
        if e0 is models.StockCandle.date:
            if q.limit_n:  # Job B: ORDER BY date DESC LIMIT n
                return sorted(self.candle_rows, key=lambda r: r[0], reverse=True)[:q.limit_n]
            return list(self.candle_rows)  # Job A full path: oldest first
        if e0 in (models.StockHistoricalScore, models.StockIndicatorValue, models.StockNews):
            return None if first else []
        if e0 is models.StockScore:
            return self.score_row if first else [self.score_row]
        if e0 is models.StockFundamental:
            return self.fund_row if first else [self.fund_row]
        raise AssertionError(f"unexpected query entity {e0}")

    def execute(self, stmt):
        self.executed.append(stmt)
        if getattr(getattr(stmt, "table", None), "name", None) == "stock_scores":
            # Apply an upsert exactly as its compiled SQL says (only the SET columns on conflict).
            comp = stmt.compile(dialect=PG)
            sql = str(comp)
            params = comp.params
            set_pairs = re.findall(r"(\w+) = %\((\w+)\)s", sql.split("DO UPDATE SET", 1)[1])
            if self.score_row is None:
                insert_cols = re.search(r"\(([^)]*)\) VALUES", sql).group(1).split(", ")
                self.score_row = models.StockScore(**{c: params[c] for c in insert_cols})
            else:
                for col, pname in set_pairs:
                    setattr(self.score_row, col, params[pname])

    def add(self, obj):
        self.added.append(obj)
        if isinstance(obj, models.StockScore):
            self.score_row = obj
        if isinstance(obj, models.StockFundamental):
            self.fund_row = obj

    def bulk_save_objects(self, objs):
        self.bulk.extend(objs)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        pass


class Boom:
    def __getattr__(self, name):
        def fail(*a, **k):
            raise AssertionError(f"forbidden external call: {name}")
        return fail


def make_bp(db, forbid_indianapi=False, forbid_angel=False):
    bp = BatchProcessor(db)
    bp.angel_client.jwt_token = "fake-token"          # never log in
    bp.fetch_angel_candles = lambda *a, **k: (_ for _ in ()).throw(AssertionError("Angel One was called"))
    if forbid_indianapi:
        bp.indianapi_client = Boom()
    return bp


def snap(symbol="ABC", tier=3):
    return StockSnapshot(stock_symbol=symbol, angel_token="1", news_tier=tier)


def row_dict(row):
    return None if row is None else {c.name: getattr(row, c.name) for c in models.StockScore.__table__.columns}


CANDLES = make_candles()
COMPONENTS = {"ROCE": 40.0, "OPM": 20.0, "ROE": 10.0, "Debt to Equity": 60.0}
OLD_COMPUTED_AT = NOW - timedelta(days=3)


def existing_row(**kw):
    base = dict(stock_symbol="ABC", computed_at=OLD_COMPUTED_AT, data_status="SUCCESS",
                technical_score_short=1.0, technical_score_medium=2.0, technical_score_long=3.0,
                safety_score_short=11.0, safety_score_medium=22.0, safety_score_long=33.0,
                sentiment_score_short="5.0", sentiment_score_medium="6.0", sentiment_score_long="7.0",
                overall_score_short=9.0, overall_score_medium=9.0, overall_score_long=9.0)
    base.update(kw)
    return models.StockScore(**base)


def fund_row():
    return models.StockFundamental(stock_symbol="ABC", pe_ratio=20.0, price_at_fetch=CANDLES[-1][4],
                                   safety_components=json.dumps(COMPONENTS))


# ---- Job A over the real stage code
dbA = FakeDB("ABC", CANDLES, score_row=existing_row())
bpA = make_bp(dbA, forbid_indianapi=True)
bpA.score_sentiment = lambda *a, **k: (_ for _ in ()).throw(AssertionError("sentiment called in Job A"))
before = row_dict(dbA.score_row)
t = StockTimer()
statusA = bpA._stage_prices_technical(snap(), t)
after = row_dict(dbA.score_row)
changed = {k for k in after if after[k] != before[k]}
check("Job A stage: no external IndianAPI/Groq/Angel call needed (candles served from DB), status SUCCESS", statusA == "SUCCESS")
check("Job A stage: exactly one stock_scores statement, and it is the technical upsert",
      len(dbA.executed) == 1 and not any(isinstance(o, models.StockScore) for o in dbA.added))
check("Job A stage: only technical_* / technical_computed_at / technical_status changed on the existing row",
      changed == {"technical_score_short", "technical_score_medium", "technical_score_long",
                  "technical_computed_at", "technical_status"})
check("Job A stage: computed_at, data_status, safety, sentiment, overall untouched",
      all(after[k] == before[k] for k in after if not k.startswith("technical_")))
check("Job A stage: technical_computed_at is fresh and technical_status = Angel outcome",
      is_fresh(after["technical_computed_at"], datetime.now(timezone.utc), timedelta(minutes=1))
      and after["technical_status"] == "SUCCESS")
check("Job A stage: historical scores + indicator values were saved (append path intact)",
      any(isinstance(o, models.StockHistoricalScore) for o in dbA.bulk)
      and any(isinstance(o, models.StockIndicatorValue) for o in dbA.bulk)
      and all(isinstance(o, (models.StockHistoricalScore, models.StockIndicatorValue)) for o in dbA.bulk))
check("Job A stage: stock_candles / symbol_mapping / fundamentals not written",
      not dbA.updates and not any(isinstance(o, (models.StockFundamental, models.StockCandle)) for o in dbA.added + dbA.bulk))
check("Job A stage: timer shows candle_load + compute + db_write time, no 'external' (that is Job B's)",
      t.stages["external"] == 0.0 and t.candles_loaded == len(CANDLES))

# a stock with no stock_scores row: inserted with computed_at NULL
dbN = FakeDB("NEW", CANDLES, score_row=None)
make_bp(dbN, forbid_indianapi=True)._stage_prices_technical(snap("NEW"), StockTimer())
check("Job A on a brand-new stock inserts the row with computed_at NULL (Job B will not skip it)",
      dbN.score_row is not None and dbN.score_row.computed_at is None
      and dbN.score_row.technical_computed_at is not None and dbN.score_row.safety_score_short is None)

# Angel-side failure: stage still writes technical (from stored candles) with technical_status = outcome
dbF = FakeDB("ABC", CANDLES, score_row=existing_row())
bpF = make_bp(dbF)
bpF.db.max_candle = SimpleNamespace(date=CANDLES[-1][0] - timedelta(days=9))  # force a fetch
bpF.fetch_angel_candles = lambda *a, **k: (_ for _ in ()).throw(bpmod.RateLimitException("429"))
stF = bpF._stage_prices_technical(snap(), StockTimer())
check("Job A: Angel rate limit -> returns RATE_LIMITED and stores technical_status=RATE_LIMITED",
      stF == "RATE_LIMITED" and dbF.score_row.technical_status == "RATE_LIMITED")

# ---- Job B over the real stage code, reading Job A's stored technicals
def run_B(db, **kw):
    bp = make_bp(db, forbid_indianapi=True)
    orig = bpmod.compute_historical_technical_scores
    bpmod.compute_historical_technical_scores = lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("Job B recomputed Technical"))
    try:
        st = bp._stage_news_safety(snap(), None, StockTimer())
    finally:
        bpmod.compute_historical_technical_scores = orig
    return st, bp


dbB = FakeDB("ABC", CANDLES, score_row=existing_row(), fund_row=fund_row())
bpmod_tech_before = None
make_bp(dbB)._stage_prices_technical(snap(), StockTimer())  # Job A first (separate jobs)
techA = {k: getattr(dbB.score_row, k) for k in ("technical_score_short", "technical_score_medium", "technical_score_long")}
st, _ = run_B(dbB)
rowB = dbB.score_row
check("Job B never recomputes Technical (compute_historical_technical_scores would have raised) and runs w/o IndianAPI for an unplanned tier-3 stock",
      st == "SUCCESS")
check("Job B leaves Job A's technical_* / technical_computed_at / technical_status exactly as stored",
      all(getattr(rowB, k) == v for k, v in techA.items()) and rowB.technical_status == "SUCCESS"
      and is_fresh(rowB.technical_computed_at, datetime.now(timezone.utc), timedelta(minutes=1)))
check("Job B sets computed_at explicitly (was 3 days old, now fresh)",
      is_fresh(rowB.computed_at, datetime.now(timezone.utc), timedelta(minutes=1)))
tail_df = pd.DataFrame(CANDLES[-300:], columns=["date", "open", "high", "low", "close", "volume"])
exp_safety = recombine_safety_scores(COMPONENTS, 20.0, CANDLES[-1][4], tail_df)["scores"]
check("Job B Safety = recombination of stored components over the latest-300-candle frame",
      all(abs(getattr(rowB, f"safety_score_{k}") - exp_safety[k]) < 1e-9 for k in ("short", "medium", "long")))
check("Job B Overall uses the STORED technical scores (sentiment Not Available -> Tech+Safety only)",
      all(abs(getattr(rowB, f"overall_score_{k}")
              - compute_overall_score(techA[f"technical_score_{k}"], exp_safety[k], None, k)) < 1e-9
          for k in ("short", "medium", "long")))
check("Job B: sentiment 'Not Available' for a stock with no cached articles", rowB.sentiment_score_short == "Not Available")

# stale / missing technicals -> FAILED contribution, stored technical values still used and NOT rewritten
dbS = FakeDB("ABC", CANDLES, score_row=existing_row(technical_computed_at=NOW - timedelta(hours=21), technical_status="SUCCESS"),
             fund_row=fund_row())
st, _ = run_B(dbS)
check("Job B: stale technical_computed_at (21 h) -> data_status FAILED (stocks Job A skipped = FAILED)",
      dbS.score_row.data_status == "FAILED" and st == "FAILED")
check("Job B: stale technicals are carried forward (used for Overall) and not overwritten",
      dbS.score_row.technical_score_short == 1.0 and dbS.score_row.technical_computed_at == NOW - timedelta(hours=21))
dbS2 = FakeDB("ABC", CANDLES, score_row=existing_row(technical_computed_at=None, technical_status=None), fund_row=fund_row())
run_B(dbS2)
check("Job B: NULL technical_computed_at (Job A never ran for the stock) -> FAILED", dbS2.score_row.data_status == "FAILED")
dbS3 = FakeDB("ABC", CANDLES, score_row=existing_row(technical_computed_at=NOW, technical_status="RATE_LIMITED"), fund_row=fund_row())
run_B(dbS3)
check("Job B: fresh technical_status RATE_LIMITED merges into data_status", dbS3.score_row.data_status == "RATE_LIMITED")
dbS4 = FakeDB("NEW", CANDLES, score_row=None, fund_row=fund_row())
run_B(dbS4)
check("Job B with no stock_scores row at all inserts one (data_status FAILED, computed_at set)",
      dbS4.score_row is not None and dbS4.score_row.data_status == "FAILED" and dbS4.score_row.computed_at is not None)

# ---- stage code structure (no cross-job leakage)
srcA = inspect.getsource(BatchProcessor._stage_prices_technical)
srcB = inspect.getsource(BatchProcessor._stage_news_safety)
check("Job B stage source does not call the technical computation or touch Angel One",
      not re.search(r"compute_historical_technical_scores|fetch_angel_candles|_angel_login|angel_client", srcB))
import textwrap
idsA = {n.id for n in ast.walk(ast.parse(textwrap.dedent(srcA))) if isinstance(n, ast.Name)} |        {n.attr for n in ast.walk(ast.parse(textwrap.dedent(srcA))) if isinstance(n, ast.Attribute)}
check("Job A stage code (identifiers, not comments) does not touch IndianAPI/Groq/sentiment/overall/safety",
      not [i for i in idsA if re.search(r"indianapi|score_sentiment|groq|safety|overall|sentiment|recombine", i, re.I)])
check("Job B stage does not write technical_* columns",
      not re.search(r"score_record\.technical", srcB))

# ============================================================ 5. combined path == A then B
def final_state(db):
    d = row_dict(db.score_row)
    d.pop("computed_at"), d.pop("technical_computed_at")
    hist = sorted((o.date, o.technical_score_short, o.technical_score_medium, o.technical_score_long)
                  for o in db.bulk if isinstance(o, models.StockHistoricalScore))
    nn = lambda v: None if (isinstance(v, float) and v != v) else v   # NaN != NaN
    ind = sorted(((o.date, o.timeframe, nn(o.cci_value), nn(o.rsi_value), nn(o.macd_line))
                  for o in db.bulk if isinstance(o, models.StockIndicatorValue)), key=lambda r: (r[0], r[1]))
    return d, hist, ind


dbSep = FakeDB("ABC", CANDLES, score_row=existing_row(), fund_row=fund_row())
bpSepA = make_bp(dbSep, forbid_indianapi=True)
bpSepA._job = JOB_PRICES
stA = bpSepA._process_stock_impl(snap(), None, StockTimer())
bpSepB = make_bp(dbSep, forbid_indianapi=True)
bpSepB._job = JOB_NEWS
stB = bpSepB._process_stock_impl(snap(), None, StockTimer())

dbCom = FakeDB("ABC", CANDLES, score_row=existing_row(), fund_row=fund_row())
bpCom = make_bp(dbCom, forbid_indianapi=True)
check("combined is the default job", bpCom._job == JOB_COMBINED)
stC = bpCom._process_stock_impl(snap(), None, StockTimer())
check("Job A job returns the Angel outcome, Job B job the merged status, combined returns the merged status",
      stA == "SUCCESS" and stB == "SUCCESS" and stC == "SUCCESS")
check("combined sequential path produces the same stock_scores row as Job A then Job B (all columns but timestamps)",
      final_state(dbCom)[0] == final_state(dbSep)[0])
check("...the same new historical-score rows", final_state(dbCom)[1] == final_state(dbSep)[1] and final_state(dbCom)[1])
check("...and the same indicator values", final_state(dbCom)[2] == final_state(dbSep)[2] and final_state(dbCom)[2])
check("combined: computed_at advanced (B ran) and technical_computed_at set (A ran)",
      is_fresh(dbCom.score_row.computed_at, datetime.now(timezone.utc), timedelta(minutes=1))
      and is_fresh(dbCom.score_row.technical_computed_at, datetime.now(timezone.utc), timedelta(minutes=1)))

# stage order + per-stock skip flags in the dispatcher
order = []
bpO = BatchProcessor(db=None)
bpO._stage_prices_technical = lambda m, t: order.append("A") or "RATE_LIMITED"
bpO._stage_news_safety = lambda m, a, t: order.append("B") or "SUCCESS"
bpO._process_stock_impl(StockSnapshot("X"), None, StockTimer())
check("combined dispatcher runs Job A's stage then Job B's stage", order == ["A", "B"])
for job, flags, expect in (
    (JOB_PRICES, (True, True), ["A"]), (JOB_NEWS, (True, True), ["B"]),
    (JOB_COMBINED, (True, False), ["A"]), (JOB_COMBINED, (False, True), ["B"]),
    (JOB_COMBINED, (False, False), []), (JOB_PRICES, (False, True), []), (JOB_NEWS, (True, False), []),
):
    order.clear()
    bpO._job = job
    bpO._process_stock_impl(StockSnapshot("X", run_prices=flags[0], run_news=flags[1]), None, StockTimer())
    check(f"dispatch job={job} run_prices={flags[0]} run_news={flags[1]} -> stages {expect}", order == expect)


# ============================================================ 6. run(): per-job skip rules, budgets, heartbeat
class MainDB:
    def __init__(self, mappings, computed_at, technical_at):
        self.mappings, self.computed_at, self.technical_at = mappings, computed_at, technical_at
        self.queried = []

    def query(self, *ents):
        owner = self
        self.queried.append(tuple(ents))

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


def run_job(job, computed_at=None, technical_at=None, n=8, work=0.0, **run_kw):
    os.environ["BATCH_WORKERS"] = "2"
    mappings = [SimpleNamespace(stock_symbol=f"S{i}", angel_token=str(i), news_tier=1, last_news_check=None) for i in range(n)]
    main = MainDB(mappings, computed_at or {}, technical_at or {})
    bp = BatchProcessor(main, session_factory=Sess)
    plans = []
    bp.build_run_plan = lambda ms: (plans.append([m.stock_symbol for m in ms]) or Plan())
    seen = {}

    def impl(mapping, action, timer):
        seen[mapping.stock_symbol] = (mapping.run_prices, mapping.run_news)
        if work:
            import time
            time.sleep(work)
        return "SUCCESS"
    bp._process_stock_impl = impl
    res = bp.run(job=job, **run_kw)
    return res, seen, plans, main


fresh = NOW - timedelta(hours=2)
stale = NOW - timedelta(hours=30)
# S0: both fresh, S1: only technical fresh, S2: only computed_at fresh, S3: both stale, rest NULL/absent
comp_map = {"S0": fresh, "S1": stale, "S2": fresh, "S3": stale}
tech_map = {"S0": fresh, "S1": fresh, "S2": stale, "S3": stale}

res, seen, plans, main = run_job(JOB_PRICES, comp_map, tech_map)
check("Job A skips by technical_computed_at only: S0,S1 skipped; S2 (stale technical) and S3.. processed",
      "S0" not in seen and "S1" not in seen and all(s in seen for s in ("S2", "S3", "S4", "S7")) and res["skipped"] == 2)
check("Job A never plans IndianAPI spend and never queries computed_at",
      plans == [] and not any(len(e) == 2 and e[1] is models.StockScore.computed_at for e in main.queried))
check("Job A processed flags: run_prices only", all(v == (True, False) for v in seen.values()))
res, seen, plans, main = run_job(JOB_NEWS, comp_map, tech_map)
check("Job B skips by computed_at only: S0,S2 skipped; S1 (technical fresh but computed_at stale) processed",
      "S0" not in seen and "S2" not in seen and all(s in seen for s in ("S1", "S3", "S4")) and res["skipped"] == 2)
check("Job B plans IndianAPI only over the stocks it will process; reads technical_computed_at only for the rule-29 'Job A wrote after Job B' check (price-adjustment rule 29)",
      plans == [sorted(seen)] and any(len(e) == 2 and e[1] is models.StockScore.technical_computed_at for e in main.queried))
check("Job B processed flags: run_news only", all(v == (False, True) for v in seen.values()))
res, seen, plans, main = run_job(JOB_COMBINED, comp_map, tech_map)
check("combined: S0 skipped (both fresh); S1 runs B only; S2 runs A only; S3.. run both",
      "S0" not in seen and seen["S1"] == (False, True) and seen["S2"] == (True, False)
      and seen["S3"] == (True, True) and seen["S5"] == (True, True) and res["skipped"] == 1)
res, seen, plans, main = run_job(JOB_PRICES, comp_map, tech_map, skip_computed_today=False)
check("skip_computed_today=False processes everything for the job", len(seen) == 8 and res["skipped"] == 0)
res, seen, plans, main = run_job(JOB_NEWS, {"S%d" % i: (fresh).replace(tzinfo=None) for i in range(3)}, {})
check("naive timestamps are read as UTC for the skip rule", all(f"S{i}" not in seen for i in range(3)) and res["skipped"] == 3)

# result dict + summary JSON (rule 32)
res, seen, _, _ = run_job(JOB_PRICES, n=5)
payload = json.loads(res["summary_json"])
check("run() returns counts and a JSON summary (wall, workers, tail_mode, commit, per-stage sum/p50/p95/max)",
      res["total"] == 5 and res["ok"] == 5 and res["failed"] == 0 and res["skipped"] == 0
      and payload["job"] == JOB_PRICES and payload["workers"] == 2 and payload["tail_mode"] == "off"
      and "commit" in payload and set(payload["stages"]["compute"]) == {"sum", "p50", "p95", "max"})

# passed time budget is honoured (not RUN_TIME_BUDGET)
res, seen, _, _ = run_job(JOB_PRICES, n=60, work=0.05, time_budget=timedelta(seconds=0.3))
check("explicit time_budget stops the loop early and reports time_budget_stopped",
      res["time_budget_stopped"] and 0 < res["processed"] < 60)
res, seen, _, _ = run_job(JOB_NEWS, n=6, budget_started_at=NOW - timedelta(hours=5), time_budget=timedelta(hours=4))
check("budget_started_at counts the wait: a Job B whose budget is already spent starts no stock",
      res["time_budget_stopped"] and res["processed"] == 0 and not seen)

# heartbeat from the main loop even when no stock finishes
beats = []
orig_poll = bpmod.RUNNING_HEARTBEAT_POLL_SECONDS
bpmod.RUNNING_HEARTBEAT_POLL_SECONDS = 0.05
try:
    res, seen, _, _ = run_job(JOB_PRICES, n=2, work=0.4, heartbeat=lambda done: beats.append(done))
finally:
    bpmod.RUNNING_HEARTBEAT_POLL_SECONDS = orig_poll
check(f"heartbeat callback fires repeatedly while stocks are still running ({len(beats)} calls)", len(beats) >= 4)

# a heartbeat callback that raises cannot stop the run
res, seen, _, _ = run_job(JOB_PRICES, n=4, heartbeat=lambda done: 1 / 0)
check("a failing heartbeat callback never stops the loop", res["processed"] == 4)


# ============================================================ 7. Job B's wait for Job A (fake clock)
class Clock:
    def __init__(self):
        self.t = datetime(2026, 11, 30, 11, 15, tzinfo=timezone.utc)
        self.sleeps = []
        self.hooks = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += timedelta(seconds=s)
        for h in self.hooks:
            h(self)


class Store:
    """Fake batch_runs: dict keyed (run_date, job)."""

    def __init__(self, clock):
        self.rows, self.clock, self.read_error = {}, clock, None
        self.log = []

    def upsert_start(self, run_date, job, now):
        self.rows[(run_date, job)] = dict(status="running", started_at=now, heartbeat_at=now, finished_at=None,
                                          total=None, ok=None, failed=None, skipped=None, summary=None)
        self.log.append(("start", job))

    def heartbeat(self, run_date, job, now):
        self.rows[(run_date, job)]["heartbeat_at"] = now
        self.log.append(("heartbeat", job))

    def finish(self, run_date, job, status, now, total=None, ok=None, failed=None, skipped=None, summary=None):
        self.rows[(run_date, job)].update(status=status, finished_at=now, heartbeat_at=now, total=total, ok=ok,
                                          failed=failed, skipped=skipped, summary=summary)
        self.log.append(("finish", job, status))

    def read(self, run_date, job):
        if self.read_error:
            raise self.read_error
        r = self.rows.get((run_date, job))
        return None if r is None else dict(r)


RUN_DATE = date(2026, 11, 30)
POLL = timedelta(seconds=30)


def seed_a(store, status="running", beat_age=timedelta(0)):
    now = store.clock.now()
    store.rows[(RUN_DATE, JOB_PRICES)] = dict(status=status, started_at=now - timedelta(minutes=50),
                                              heartbeat_at=now - beat_age, finished_at=None)


ck = Clock(); st_ = Store(ck); seed_a(st_, "completed")
m = cap.mark()
out = wait_for_prices_job(st_, RUN_DATE, timedelta(minutes=120), now=ck.now, sleep=ck.sleep)
check("A completed: Job B proceeds immediately, no sleep, no ERROR", out[0] == "completed" and ck.sleeps == [] and not cap.since(m, "ERROR"))

for status in ("time_budget_stopped", "failed"):
    ck = Clock(); st_ = Store(ck); seed_a(st_, status)
    m = cap.mark()
    out = wait_for_prices_job(st_, RUN_DATE, timedelta(minutes=120), now=ck.now, sleep=ck.sleep)
    errs = cap.since(m, "ERROR")
    check(f"A {status}: proceeds immediately, logs an ERROR naming the cause, does not raise",
          out[0] == status and ck.sleeps == [] and len(errs) == 1 and status in errs[0])

# A running with a fresh heartbeat -> Job B waits, polling every 30 s; completes after 6 polls
ck = Clock(); st_ = Store(ck); seed_a(st_, "running")


def a_alive_then_done(c, n=[0]):
    n[0] += 1
    r = st_.rows[(RUN_DATE, JOB_PRICES)]
    r["heartbeat_at"] = c.now()
    if n[0] == 6:
        r["status"] = "completed"


ck.hooks.append(a_alive_then_done)
m = cap.mark()
out = wait_for_prices_job(st_, RUN_DATE, timedelta(minutes=120), now=ck.now, sleep=ck.sleep)
check("A running + fresh heartbeat: Job B waits, polling every 30 s, then proceeds on completed (no ERROR)",
      out[0] == "completed" and ck.sleeps == [30] * 6 and not cap.since(m, "ERROR"))

# stale heartbeat (> 15 min) at first poll -> dead, proceed immediately with ERROR
ck = Clock(); st_ = Store(ck); seed_a(st_, "running", beat_age=timedelta(minutes=16))
m = cap.mark()
out = wait_for_prices_job(st_, RUN_DATE, timedelta(minutes=120), now=ck.now, sleep=ck.sleep)
check("A running with a 16-min-old heartbeat: treated as dead immediately, ERROR logged",
      out[0] == "stale_heartbeat" and ck.sleeps == [] and len(cap.since(m, "ERROR")) == 1)
ck = Clock(); st_ = Store(ck); seed_a(st_, "running", beat_age=timedelta(minutes=14))
ck.hooks.append(lambda c: None)
out = wait_for_prices_job(st_, RUN_DATE, timedelta(minutes=120), now=ck.now, sleep=ck.sleep)
check("a 14-min-old heartbeat is NOT yet stale: Job B keeps waiting until it crosses 15 min (~1 min later)",
      out[0] == "stale_heartbeat" and 1 <= len(ck.sleeps) <= 3)

# A heartbeats for 10 minutes then dies
ck = Clock(); st_ = Store(ck); seed_a(st_, "running")
start_t = ck.now()
ck.hooks.append(lambda c: st_.rows[(RUN_DATE, JOB_PRICES)].update(heartbeat_at=c.now())
                if c.now() - start_t <= timedelta(minutes=10) else None)
out = wait_for_prices_job(st_, RUN_DATE, timedelta(minutes=120), now=ck.now, sleep=ck.sleep)
elapsed = ck.now() - start_t
check(f"A dies after 10 min of heartbeats: Job B gives up ~15 min later ({elapsed})",
      out[0] == "stale_heartbeat" and timedelta(minutes=25) <= elapsed <= timedelta(minutes=26, seconds=30))

# alive forever -> wait cap
ck = Clock(); st_ = Store(ck); seed_a(st_, "running")
ck.hooks.append(lambda c: st_.rows[(RUN_DATE, JOB_PRICES)].update(heartbeat_at=c.now()))
m = cap.mark()
out = wait_for_prices_job(st_, RUN_DATE, timedelta(minutes=120), now=ck.now, sleep=ck.sleep)
check("A alive but never finishes: Job B stops waiting at the 120-minute cap and logs ERROR",
      out[0] == "wait_cap" and sum(ck.sleeps) == 120 * 60 and len(cap.since(m, "ERROR")) == 1)

# no row ever
ck = Clock(); st_ = Store(ck)
m = cap.mark()
out = wait_for_prices_job(st_, RUN_DATE, timedelta(minutes=120), now=ck.now, sleep=ck.sleep)
check("no Job A row for today after the full wait: 'never ran', ERROR, proceeds",
      out[0] == "never_ran" and sum(ck.sleeps) == 120 * 60 and len(cap.since(m, "ERROR")) == 1)
ck = Clock(); st_ = Store(ck)
st_.rows[(RUN_DATE - timedelta(days=1), JOB_PRICES)] = dict(status="completed", heartbeat_at=ck.now(), started_at=ck.now())
out = wait_for_prices_job(st_, RUN_DATE, timedelta(minutes=5), now=ck.now, sleep=ck.sleep)
check("yesterday's completed Job A row is not mistaken for today's", out[0] == "never_ran")
ck = Clock(); st_ = Store(ck)
ck.hooks.append(lambda c: st_.rows.__setitem__((RUN_DATE, JOB_PRICES), dict(
    status="completed", heartbeat_at=c.now(), started_at=c.now())) if len(c.sleeps) == 3 else None)
out = wait_for_prices_job(st_, RUN_DATE, timedelta(minutes=120), now=ck.now, sleep=ck.sleep)
check("Job B started before Job A: waits for the row to appear, then sees it complete", out[0] == "completed" and len(ck.sleeps) == 3)

# read errors never raise
ck = Clock(); st_ = Store(ck); st_.read_error = RuntimeError("relation batch_runs does not exist")
m = cap.mark()
try:
    out = wait_for_prices_job(st_, RUN_DATE, timedelta(minutes=2), now=ck.now, sleep=ck.sleep)
    raised = False
except Exception:
    raised = True
check("a batch_runs read error never raises; Job B proceeds after the cap", not raised and out[0] == "never_ran")

# sleep never overshoots the cap
ck = Clock(); st_ = Store(ck)
wait_for_prices_job(st_, RUN_DATE, timedelta(seconds=75), now=ck.now, sleep=ck.sleep)
check("polling never sleeps past the cap (30,30,15)", ck.sleeps == [30, 30, 15])

# ============================================================ 8. heartbeat throttle + batch_runs lifecycle via the job functions
ck = Clock(); st_ = Store(ck)
tr = BatchRunTracker(st_, JOB_PRICES, RUN_DATE, now=ck.now)
tr.start()
st_.log.clear()
ck.t += timedelta(seconds=10); tr.heartbeat(5)
check("heartbeat is throttled: nothing written 10 s / 5 stocks after the last write", st_.log == [])
ck.t += timedelta(seconds=51); tr.heartbeat(5)
check("heartbeat written after 60 s", st_.log == [("heartbeat", JOB_PRICES)])
tr.heartbeat(54)
check("heartbeat NOT written at +49 stocks", len(st_.log) == 1)
tr.heartbeat(56)
check("heartbeat written at +50 stocks", len(st_.log) == 2)

RESULT = dict(job="x", total=100, ok=90, failed=7, rate_limited=3, skipped=10, processed=97,
              time_budget_stopped=False, workers=4, wall=12.0, summary_json='{"k": 1}')


class FakeProc:
    def __init__(self, store, result=None, raises=None, on_run=None):
        self.store, self.result, self.raises, self.on_run = store, dict(result or RESULT), raises, on_run
        self.kwargs = None

    def run(self, **kw):
        self.kwargs = kw
        if self.on_run:
            self.on_run(kw)
        if self.raises:
            raise self.raises
        return self.result


# Job A lifecycle
ck = Clock(); st_ = Store(ck)
rows_during = {}
proc = FakeProc(st_, on_run=lambda kw: rows_during.update(dict(st_.rows[(RUN_DATE, JOB_PRICES)])))
batch_jobs.run_prices_technical_job(proc, st_, now=ck.now)
row = st_.rows[(RUN_DATE, JOB_PRICES)]
check("Job A: row is `running` (with heartbeat) while the stock loop runs", rows_during.get("status") == "running"
      and rows_during.get("finished_at") is None)
check("Job A: terminal row `completed` with counts, summary and finished_at",
      row["status"] == "completed" and (row["total"], row["ok"], row["failed"], row["skipped"]) == (100, 90, 7, 10)
      and row["summary"] == '{"k": 1}' and row["finished_at"] is not None)
check("Job A: processor.run got job=prices_technical, the Job A budget (default 180 min) and a heartbeat callable",
      proc.kwargs["job"] == JOB_PRICES and proc.kwargs["time_budget"] == timedelta(minutes=180) and callable(proc.kwargs["heartbeat"]))
ck = Clock(); st_ = Store(ck)
batch_jobs.run_prices_technical_job(FakeProc(st_, result=dict(RESULT, time_budget_stopped=True)), st_, now=ck.now)
check("Job A: time budget stop -> status time_budget_stopped", st_.rows[(RUN_DATE, JOB_PRICES)]["status"] == "time_budget_stopped")
ck = Clock(); st_ = Store(ck)
try:
    batch_jobs.run_prices_technical_job(FakeProc(st_, raises=RuntimeError("boom")), st_, now=ck.now)
    raised = False
except RuntimeError:
    raised = True
check("Job A: an uncaught crash marks the row `failed` and re-raises (script exits non-zero)",
      raised and st_.rows[(RUN_DATE, JOB_PRICES)]["status"] == "failed")
ck = Clock(); st_ = Store(ck)
st_.upsert_start = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("relation batch_runs does not exist"))
proc = FakeProc(st_)
try:
    batch_jobs.run_prices_technical_job(proc, st_, now=ck.now)
    survived = proc.kwargs is not None
except Exception:
    survived = False
check("a batch_runs write problem never stops Job A's stock loop (best effort, ERROR logged)", survived)

# Job B lifecycle
def job_b(store, ck, proc, post=None, gc=None, **kw):
    seq = []
    post = post or (lambda: seq.append("alerts+filings"))
    gc = gc or (lambda: seq.append("gc"))
    batch_jobs.run_news_safety_job(proc, store, post, gc, now=ck.now, sleep=ck.sleep, **kw)
    return seq


ck = Clock(); st_ = Store(ck); seed_a(st_, "completed")
seen_in_post = {}
seq = []
proc = FakeProc(st_, on_run=lambda kw: seq.append("loop"))
job_b(st_, ck, proc, post=lambda: (seq.append("alerts+filings"),
                                   seen_in_post.update(dict(st_.rows[(RUN_DATE, JOB_NEWS)]))),
      gc=lambda: seq.append("gc"))
rowb = st_.rows[(RUN_DATE, JOB_NEWS)]
check("Job B order: stock loop -> alerts+filings -> GC", seq == ["loop", "alerts+filings", "gc"])
check("Job B: its row is still `running` while alerts/filings run, and `completed` only after they finish",
      seen_in_post.get("status") == "running" and rowb["status"] == "completed" and rowb["finished_at"] is not None)
check("Job B: counts + summary stored on its row", (rowb["total"], rowb["ok"]) == (100, 90) and rowb["summary"] == '{"k": 1}')
check("Job B: loop got job=news_safety, the Job B budget (240 min), budget_started_at = script start, heartbeat",
      proc.kwargs["job"] == JOB_NEWS and proc.kwargs["time_budget"] == timedelta(minutes=240)
      and proc.kwargs["budget_started_at"] == datetime(2026, 11, 30, 11, 15, tzinfo=timezone.utc) and callable(proc.kwargs["heartbeat"]))

# B after A failed: still runs everything, no raise
ck = Clock(); st_ = Store(ck); seed_a(st_, "failed")
seq = []
m = cap.mark()
job_b(st_, ck, FakeProc(st_, on_run=lambda kw: seq.append("loop")))
check("Job B proceeds (ERROR logged) when Job A failed, and itself completes",
      seq[:1] == ["loop"] and st_.rows[(RUN_DATE, JOB_NEWS)]["status"] == "completed" and cap.since(m, "ERROR", "failed"))

# B with A never running: wait is capped by min(wait cap, Job B budget)
ck = Clock(); st_ = Store(ck)
proc = FakeProc(st_)
job_b(st_, ck, proc, max_wait=timedelta(minutes=120), news_budget=timedelta(minutes=10))
check("Job B's wait is bounded by its own time budget (10 min budget -> waits <= 10 min)",
      sum(ck.sleeps) == 600 and proc.kwargs["time_budget"] == timedelta(minutes=10)
      and proc.kwargs["budget_started_at"] == datetime(2026, 11, 30, 11, 15, tzinfo=timezone.utc))
check("Job B heartbeats its own row while it waits", any(e == ("heartbeat", JOB_NEWS) for e in st_.log))

# B budget stop -> time_budget_stopped, but only after alerts/filings
ck = Clock(); st_ = Store(ck); seed_a(st_, "completed")
seq = []
job_b(st_, ck, FakeProc(st_, result=dict(RESULT, time_budget_stopped=True)))
check("Job B budget stop still runs alerts/filings/GC and ends time_budget_stopped",
      st_.rows[(RUN_DATE, JOB_NEWS)]["status"] == "time_budget_stopped")

# B failures: alerts crash / loop crash -> failed + GC still attempted + re-raise
for label, kwargs in (("alerts/filings crash", dict(post=lambda: 1 / 0)),
                      ("stock loop crash", dict())):
    ck = Clock(); st_ = Store(ck); seed_a(st_, "completed")
    seq = []
    proc = FakeProc(st_, raises=RuntimeError("loop boom") if label == "stock loop crash" else None)
    try:
        job_b(st_, ck, proc, gc=lambda: seq.append("gc"), **kwargs)
        raised = False
    except Exception:
        raised = True
    check(f"Job B {label}: row `failed`, GC still attempted, error propagates (exit 1)",
          raised and st_.rows[(RUN_DATE, JOB_NEWS)]["status"] == "failed" and seq == ["gc"])
ck = Clock(); st_ = Store(ck); seed_a(st_, "completed")
try:
    job_b(st_, ck, FakeProc(st_), gc=lambda: 1 / 0)
    gc_ok = st_.rows[(RUN_DATE, JOB_NEWS)]["status"] == "completed"
except Exception:
    gc_ok = False
check("a GC failure is logged but does not fail Job B (as in run_daily_batch)", gc_ok)

# ============================================================ 9. env knobs
for name, fn, default in (("PRICES_JOB_TIME_BUDGET_MINUTES", prices_job_time_budget, 180),
                          ("NEWS_JOB_TIME_BUDGET_MINUTES", news_job_time_budget, 240),
                          ("NEWS_JOB_MAX_WAIT_FOR_PRICES_MINUTES", news_job_max_wait, 120)):
    os.environ.pop(name, None)
    d_ok = fn() == timedelta(minutes=default)
    os.environ[name] = "45"
    s_ok = fn() == timedelta(minutes=45)
    ok_bad = True
    for bad_val in ("abc", "0", "-5", "", "nan", "inf"):
        os.environ[name] = bad_val
        ok_bad = ok_bad and fn() == timedelta(minutes=default)
    os.environ.pop(name, None)
    check(f"{name}: default {default} min, override honoured, invalid -> default", d_ok and s_ok and ok_bad)

# ============================================================ 10. entry points + rollback path wiring
import importlib
mod_a = importlib.import_module("scripts.run_batch_prices_technical")
mod_b = importlib.import_module("scripts.run_batch_news_safety")
mod_c = importlib.import_module("scripts.run_daily_batch")
check("all three entry scripts import and expose run()", all(callable(getattr(m_, "run", None)) for m_ in (mod_a, mod_b, mod_c)))
srcC = inspect.getsource(mod_c.run)
check("run_daily_batch.py (rollback path) still calls BatchProcessor.run() with defaults = combined A-then-B, then alerts, filings, GC",
      "processor.run()" in srcC and "AlertsProcessor" in srcC and "NSEFilingsScraper" in srcC and "DELETE FROM alerts" in srcC
      and inspect.signature(BatchProcessor.run).parameters["job"].default == JOB_COMBINED)
check("run_daily_batch.py does not use batch_runs (no coordination in the rollback path)", "batch_runs" not in srcC)
srcA_s, srcB_s = inspect.getsource(mod_a), inspect.getsource(mod_b)
check("Job A script: market-open check + run_prices_technical_job; no alerts/filings/IndianAPI/Groq",
      "is_market_open" in srcA_s and "run_prices_technical_job" in srcA_s
      and not re.search(r"AlertsProcessor|NSEFilingsScraper|INDIANAPI|GROQ", srcA_s))
check("Job B script: market-open check + run_news_safety_job with alerts, NSE filings and GC; no Angel One",
      "is_market_open" in srcB_s and "run_news_safety_job" in srcB_s and "AlertsProcessor" in srcB_s
      and "NSEFilingsScraper" in srcB_s and "DELETE FROM alerts" in srcB_s and not re.search(r"ANGEL", srcB_s))
for f in ("services/batch_processor.py", "services/batch_runs.py", "services/batch_jobs.py", "models.py",
          "scripts/run_batch_prices_technical.py", "scripts/run_batch_news_safety.py", "scripts/run_daily_batch.py"):
    ast.parse(open(f, encoding="utf-8").read())
check("all touched files parse (ast)", True)

# ============================================================ 11. render.yaml
try:
    import yaml
    cfg = yaml.safe_load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "render.yaml"), encoding="utf-8"))
    crons = {s["name"]: s for s in cfg["services"] if s["type"] == "cron"}
    want = {
        "finwerse-batch-cron": (None, "python -m scripts.run_batch_prices_technical", "15 10 * * 1-5"),
        "finwerse-batch-cron-staging": ("staging", "python -m scripts.run_batch_prices_technical", "15 10 * * 1-5"),
        "finwerse-batch-news-cron": (None, "python -m scripts.run_batch_news_safety", "15 11 * * 1-5"),
        "finwerse-batch-news-cron-staging": ("staging", "python -m scripts.run_batch_news_safety", "15 11 * * 1-5"),
    }
    check("render.yaml defines exactly the four cron services of rule 34", set(crons) == set(want))
    for name, (branch, start, sched) in want.items():
        s = crons[name]
        keys = [e["key"] for e in s["envVars"]]
        a_keys = {"DATABASE_URL", "ANGEL_ONE_CLIENT_ID", "ANGEL_ONE_PIN", "ANGEL_ONE_TOTP_SECRET", "ANGEL_ONE_API_KEY"}
        b_keys = {"DATABASE_URL", "INDIANAPI_KEY", "GROQ_API_KEY"}
        expect_keys = a_keys if "prices" in start else b_keys
        check(f"{name}: branch/start/schedule/env python/plan starter/rootDir/build/autoDeploy off/PYTHON_VERSION",
              s.get("branch") == branch and s["startCommand"] == start and s["schedule"] == sched
              and s["env"] == "python" and s["plan"] == "starter" and s["rootDir"] == "apps/api"
              and s["buildCommand"] == "pip install -r requirements.txt" and s["autoDeployTrigger"] == "off"
              and {"key": "PYTHON_VERSION", "value": "3.12.2"} in s["envVars"])
        check(f"{name}: least-privilege secrets {sorted(expect_keys)}, all sync:false, nothing else",
              set(keys) - {"PYTHON_VERSION"} == expect_keys
              and all(e.get("sync") is False for e in s["envVars"] if e["key"] != "PYTHON_VERSION"))
    webs = [s for s in cfg["services"] if s["type"] == "web"]
    check("the two web services are untouched (still free plan, uvicorn)", len(webs) == 2 and all(w["plan"] == "free" for w in webs))
except ImportError:
    print("[SKIP] PyYAML not installed; render.yaml not parsed")

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f_ in failures:
        print("  -", f_)
    raise SystemExit(1)
print("ALL CHECKS PASSED")
