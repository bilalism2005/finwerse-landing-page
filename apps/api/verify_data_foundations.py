"""Verification of the Data Foundations stages and scripts (spec/capabilities/data-foundations-for-models.md section 5).

Run from apps/api: `venv/Scripts/python.exe verify_data_foundations.py` (through the stub runner on machines where
trafilatura/finvader cannot be imported). Fully offline: no network, no database; fake Angel One rows, fake stores, a
recording fake session whose SQL is compiled against the PostgreSQL dialect. Exit code 1 on failure.
What it CANNOT prove: how real PostgreSQL executes the snapshot and upsert statements (run
`python -m scripts.snapshot_scores --dry-run` and the backfill on staging after the DDL).
"""
import json
import logging
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", "postgresql://probe:probe@localhost:5432/probe")
for _k in ("NIFTY_SYNC_ENABLED", "SCORE_SNAPSHOT_ENABLED", "BATCH_MODE"):
    os.environ.pop(_k, None)

from sqlalchemy.dialects import postgresql

import models
from services import batch_jobs, nifty_index as ni, score_snapshot as ss
from scripts import backfill_nifty_index as bf, snapshot_scores, sync_listing_status as ls

HERE = os.path.dirname(os.path.abspath(__file__))
PG = postgresql.dialect()
NOW = datetime(2026, 12, 21, 10, 30, tzinfo=timezone.utc)
TODAY = date(2026, 12, 21)
failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


def raises(exc, fn):
    try:
        fn()
    except exc:
        return True
    except Exception:  # noqa: BLE001
        return False
    return False


class Capture(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append((record.levelname, record.getMessage()))

    def has(self, level, needle):
        return any(lv == level and needle in m for lv, m in self.lines)


cap = Capture()
root = logging.getLogger()
for h in list(root.handlers):
    root.removeHandler(h)
root.addHandler(cap)
root.setLevel(logging.INFO)


def row(d, c=100.0, o=None, h=None, l=None, v=0):
    o = c if o is None else o
    h = max(o, c) + 1 if h is None else h
    l = min(o, c) - 1 if l is None else l
    return [f"{d.isoformat()}T00:00:00+05:30", o, h, l, c, v]


def weekdays(a, b):
    d = a
    while d <= b:
        if d.weekday() < 5:
            yield d
        d += timedelta(days=1)


HISTORY = {d: 100.0 + (i % 17) for i, d in enumerate(weekdays(date(1990, 7, 6), TODAY))}


class Provider:
    """Fake getCandleData over HISTORY; records every request."""

    def __init__(self, data=None, fail_after=None, override=None):
        self.data = dict(HISTORY if data is None else data)
        self.calls, self.fail_after, self.override = [], fail_after, override

    def __call__(self, f, t):
        self.calls.append((f, t))
        if self.fail_after is not None and len(self.calls) > self.fail_after:
            raise RuntimeError("provider down")
        if self.override is not None:
            return self.override
        lo, hi = date.fromisoformat(f[:10]), date.fromisoformat(t[:10])
        return [row(d, c) for d, c in sorted(self.data.items()) if lo <= d <= hi]


class Store:
    def __init__(self, rows=None):
        self.rows = dict(rows or {})
        self.upserts, self.commits = [], 0

    def max_date(self):
        return max(self.rows) if self.rows else None

    def min_date(self):
        return min(self.rows) if self.rows else None

    def close_before(self, d):
        ds = [x for x in self.rows if x < d]
        return self.rows[max(ds)][3] if ds else None

    def existing(self, lo, hi):
        return {d: v for d, v in self.rows.items() if lo <= d <= hi}

    def upsert(self, candles, fetched_at):
        self.upserts.append([c.date for c in candles])
        for c in candles:
            self.rows[c.date] = (c.open, c.high, c.low, c.close, c.volume)

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass

    def all_dates(self):
        return sorted(self.rows)


def stored(upto):
    return {d: (c, c + 1, c - 1, c, None) for d, c in HISTORY.items() if d <= upto}


# ---------------------------------------------------------------- validation, dates, windows
print("\n-- nifty validation and windows")
rep = ni.validate_candles([row(date(1990, 7, 6)), row(date(1990, 7, 9), v=5)], TODAY)
check("valid rows kept; volume 0 -> NULL, a real volume kept", [c.volume for c in rep.valid] == [None, 5.0])
check("date is the provider's IST label (1990-07-06)", rep.valid[0].date == date(1990, 7, 6))
check("a UTC timestamp is converted to the IST date", ni.parse_candle_date("2026-12-17T18:30:00+00:00") == date(2026, 12, 18))
bad = [row(date(2026, 1, 5), c=100, o=0), row(date(2026, 1, 6), h=90, l=95), row(date(2026, 1, 7), h=99, o=100, c=100, l=98),
       row(date(2026, 1, 8), c=100), row(date(2026, 1, 9), c=200), row(date(2027, 1, 4))]
rep = ni.validate_candles(bad, TODAY)
check("bad rows rejected: zero price, high<low, high below close, +100% move, future date",
      [d for d, _ in rep.rejected] == [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7), date(2026, 1, 9), date(2027, 1, 4)]
      and [c.date for c in rep.valid] == [date(2026, 1, 8)])
check("the first row's move is checked against the stored previous close",
      len(ni.validate_candles([row(date(2026, 1, 5), c=200)], TODAY, prev_close=100.0).rejected) == 1)
rep = ni.validate_candles([row(date(1999, 6, 1), c=100), row(date(2000, 1, 3), c=160), row(date(2000, 1, 4), c=161)], TODAY)
check("a large level change across a provider hole is not a one-day move (no cascade of rejections)",
      not rep.rejected and len(rep.valid) == 3)
rep = ni.validate_candles([row(date(2026, 1, 5), c=100), row(date(2026, 1, 6), c=200), row(date(2026, 1, 7), c=101)], TODAY)
check("a one-row spike is rejected alone", [d for d, _ in rep.rejected] == [date(2026, 1, 6)])
check("duplicate dates are refused", raises(ni.NiftyValidationError, lambda: ni.validate_candles(
    [row(date(2026, 1, 5)), row(date(2026, 1, 5))], TODAY)))
check("out-of-order dates are refused", raises(ni.NiftyValidationError, lambda: ni.validate_candles(
    [row(date(2026, 1, 6)), row(date(2026, 1, 5))], TODAY)))
rep = ni.validate_candles([row(date(2026, 11, 8))], TODAY)
check("a weekend-dated row is listed but kept", rep.weekend_dates == [date(2026, 11, 8)] and len(rep.valid) == 1)
check("a hole over 7 days after 2002 is reported, before 2002 ignored", ni.find_gaps(
    [date(1995, 1, 2), date(1995, 3, 2), date(2002, 1, 2), date(2002, 1, 3), date(2002, 1, 20)])
    == [(date(2002, 1, 3), date(2002, 1, 20), 17)])
w = ni.plan_windows(ni.FIRST_DATE, TODAY)
check("windows span at most 1999 days, are contiguous, cover the range, 7 in total",
      len(w) == 7 and all((b - a).days <= 1999 for a, b in w) and w[0][0] == ni.FIRST_DATE and w[-1][1] == TODAY
      and all(w[i + 1][0] == w[i][1] + timedelta(days=1) for i in range(len(w) - 1)))

# ---------------------------------------------------------------- daily sync
print("\n-- daily nifty_sync")
cap.lines.clear()
st, pr = Store(), Provider()
res = ni.run_daily_sync(st, pr, TODAY, NOW)
check("empty table: NIFTY_BACKFILL_NEEDED warning, no request, no write",
      res.skipped_reason == "empty_table" and not pr.calls and not st.rows and cap.has("WARNING", "NIFTY_BACKFILL_NEEDED"))
st = Store(stored(date(2026, 12, 18)))
pr = Provider()
res = ni.run_daily_sync(st, pr, TODAY, NOW)
check("one request, from last stored date - 10 days to today", pr.calls == [("2026-12-08 00:00", "2026-12-21 15:30")])
check("appends only the new day", res.rows_new == 1 and res.rows_changed == 0 and st.upserts == [[TODAY]]
      and res.last_date == TODAY)
res = ni.run_daily_sync(st, Provider(), TODAY, NOW)
check("second run is idempotent: nothing new or changed, no upsert",
      res.rows_new == 0 and res.rows_changed == 0 and len(st.upserts) == 1)
st = Store(stored(date(2026, 9, 1)))
res = ni.run_daily_sync(st, Provider(), TODAY, NOW)
check("a long outage heals from the last stored date", set(st.rows) == {d for d in HISTORY if d <= TODAY})
st = Store(stored(TODAY))
st.rows[date(2026, 12, 17)] = (1.0, 2.0, 0.5, st.rows[date(2026, 12, 17)][3], None)
cap.lines.clear()
res = ni.run_daily_sync(st, Provider(), TODAY, NOW)
check("a partial candle inside the overlap is replaced without a revision warning",
      res.rows_changed == 1 and res.rows_revised_old == 0 and not cap.has("WARNING", "nifty_rows_revised"))
prov = Provider()
prov.data[date(2026, 12, 7)] += 0.5
st = Store(stored(TODAY))
res = ni.sync_window(st, prov, date(2026, 12, 1), TODAY, TODAY, NOW, overlap_cutoff=date(2026, 12, 11))
check("a changed row older than the overlap is updated and logged nifty_rows_revised",
      res.rows_revised_old == 1 and cap.has("WARNING", "nifty_rows_revised"))
check("no rows at all from the provider is an error", raises(ni.NiftyFetchError, lambda: ni.run_daily_sync(
    Store(stored(TODAY)), Provider(override=[]), TODAY, NOW)))
check("a provider error (None) is an error", raises(ni.NiftyFetchError, lambda: ni.sync_window(
    Store(), lambda f, t: None, date(2026, 12, 1), TODAY, TODAY, NOW)))
check("a silently truncated long window is an error", raises(ni.NiftyFetchError, lambda: ni.sync_window(
    Store(), Provider(data={d: c for d, c in HISTORY.items() if d >= date(2024, 1, 1)}), date(2021, 1, 1), TODAY, TODAY, NOW)))
check("a rejected candle fails the daily sync", raises(ni.NiftyFetchError, lambda: ni.run_daily_sync(
    Store(stored(date(2026, 12, 18))), Provider(override=[row(date(2026, 12, 18), 100), row(TODAY, c=100, o=0)]), TODAY, NOW)))


# ---------------------------------------------------------------- SQL of the upsert
class RecSession:
    def __init__(self, fail=False, counts=(10, 8)):
        self.sql, self.params, self.commits, self.rollbacks, self.fail, self.counts = [], [], 0, 0, fail, counts

    def execute(self, stmt, params=None):
        compiled = stmt.compile(dialect=PG)
        self.sql.append(str(compiled))
        self.params.append(dict(params or compiled.params))
        if self.fail:
            raise RuntimeError("db down")
        return SimpleNamespace(fetchone=lambda: self.counts, scalar=lambda: "abc123")

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        pass


s = RecSession()
ni.SqlNiftyStore(s).upsert([ni.Candle(TODAY, 1, 2, 0.5, 1.5, None)], NOW)
check("upsert: ON CONFLICT (date) DO UPDATE, writing only when a value differs",
      "INSERT INTO nifty_index_candles" in s.sql[0] and "ON CONFLICT (date) DO UPDATE" in s.sql[0]
      and s.sql[0].count("IS DISTINCT FROM") == 5)

# ---------------------------------------------------------------- backfill
print("\n-- backfill")
full = Store()
bf.run_backfill(full, Provider(), ni.FIRST_DATE, TODAY, TODAY, NOW)
check("backfill stores every provider date, committing after each of the 7 windows",
      set(full.rows) == set(HISTORY) and full.commits == 7)
half = Store()
check("a run killed after 3 windows raises and keeps the committed windows", raises(RuntimeError, lambda: bf.run_backfill(
    half, Provider(fail_after=3), ni.FIRST_DATE, TODAY, TODAY, NOW)) and 0 < len(half.rows) < len(full.rows))
prov = Provider()
bf.run_backfill(half, prov, ni.FIRST_DATE, TODAY, TODAY, NOW)
check("re-run resumes (fewer requests) and reaches the same table", half.rows == full.rows and len(prov.calls) < 7)
before = len(full.upserts)
r2 = bf.run_backfill(full, Provider(), ni.FIRST_DATE, TODAY, TODAY, NOW, resume=False)
check("a second full walk changes no row", r2.rows_new == 0 and r2.rows_changed == 0 and len(full.upserts) == before)
dry = Store()
rd = bf.run_backfill(dry, Provider(), ni.FIRST_DATE, TODAY, TODAY, NOW, dry_run=True)
check("dry run counts but writes nothing", rd.rows_new == len(HISTORY) and not dry.rows and not dry.upserts and dry.commits == 0)
recent = Store(stored(TODAY))
for d in [d for d in recent.rows if d < date(2026, 1, 1)]:
    del recent.rows[d]
bf.run_backfill(recent, Provider(), ni.FIRST_DATE, TODAY, TODAY, NOW)
check("a table missing its older part is filled from the start", recent.rows == full.rows)
check("a zero-row window after 2002 is an error", raises(ni.NiftyFetchError, lambda: bf.run_backfill(
    Store(), Provider(data={d: c for d, c in HISTORY.items() if d < date(2012, 1, 1)}), ni.FIRST_DATE, TODAY, TODAY, NOW)))

# ---------------------------------------------------------------- stages
print("\n-- stage switches and failure isolation")


class Proc:
    def __init__(self, fetch=None, token="t"):
        self.angel_client = SimpleNamespace(jwt_token=token)
        self.logins, self.rescore_mode, self.fetch, self.db = 0, False, fetch or Provider(), RecSession()

    def _angel_login(self, stale_token=None):
        self.logins += 1
        self.angel_client.jwt_token = "t"

    def fetch_angel_candles(self, token, interval, f, t):
        assert (token, interval) == ("99926000", "ONE_DAY")
        return self.fetch(f, t)


p = Proc(token=None)
o = ni.run_nifty_sync_stage(p, TODAY, NOW, store=Store(stored(date(2026, 12, 18))), environ={})
check("stage logs in only when there is no token, and logs the NIFTY_SYNC line",
      o.ran and not o.failed and p.logins == 1 and cap.has("INFO", "NIFTY_SYNC rows_fetched="))
for label, env, flag in (("switched off", {"ENABLED": "false"}, False),
                         ("BATCH_MODE=rescore_pending", {"BATCH_MODE": "rescore_pending"}, False),
                         ("the processor is in rescore mode", {}, True)):
    p = Proc()
    p.rescore_mode = flag
    env_n = {("NIFTY_SYNC_ENABLED" if k == "ENABLED" else k): v for k, v in env.items()}
    env_s = {("SCORE_SNAPSHOT_ENABLED" if k == "ENABLED" else k): v for k, v in env.items()}
    o = ni.run_nifty_sync_stage(p, TODAY, NOW, store=Store(stored(TODAY)), environ=env_n)
    check(f"nifty_sync skipped when {label}", not o.ran and not o.failed and not p.fetch.calls and p.logins == 0)
    s = RecSession()
    o = ss.run_score_snapshot_stage(s, TODAY, "rid", processor=p, environ=env_s)
    check(f"score_snapshot skipped when {label}", not o.ran and not s.sql)
cap.lines.clear()
o = ni.run_nifty_sync_stage(Proc(fetch=Provider(fail_after=0)), TODAY, NOW, store=Store(stored(TODAY)), environ={})
check("a provider failure never raises: failed outcome + NIFTY_SYNC_FAILED at ERROR",
      o.failed and cap.has("ERROR", "NIFTY_SYNC_FAILED"))

print("\n-- nifty stage rollback")


class AbortedStore(Store):
    """Like a PostgreSQL session: after a failed statement it stays unusable until rolled back."""

    def __init__(self):
        super().__init__()
        self.aborted = False

    def max_date(self):
        self.aborted = True
        raise RuntimeError('relation "nifty_index_candles" does not exist')

    def rollback(self):
        self.aborted = False


aborted = AbortedStore()
out = ni.run_nifty_sync_stage(Proc(), TODAY, NOW, store=aborted, environ={})
check("a failed query is rolled back, so the batch can keep using the session", out.failed and not aborted.aborted)

# ---------------------------------------------------------------- snapshot
print("\n-- score snapshot statement")
sql = ss.build_snapshot_sql()
flat = re.sub(r"\s+", " ", sql)
check("one INSERT ... SELECT from stock_scores LEFT JOIN stock_fundamentals",
      flat.startswith("INSERT INTO stock_score_daily (") and "FROM stock_scores s LEFT JOIN stock_fundamentals f" in flat)
model_cols = [c.name for c in models.StockScoreDaily.__table__.columns]
check("it fills every table column except created_at", sorted(ss.INSERT_COLUMNS) == sorted(set(model_cols) - {"created_at"}))
check("12 score columns copied; the 3 sentiment columns become NULL unless numeric",
      len(ss.SCORE_COLUMNS) == 12 and all(f"CASE WHEN s.{c} ~ :num_re THEN CAST(s.{c} AS double precision) ELSE NULL END" in sql
                                          for c in ss.SENTIMENT_COLUMNS))
check("'Not Available' is not a number; str(float) values are",
      not re.match(ss.NUMBER_REGEX, "Not Available") and not re.match(ss.NUMBER_REGEX, "nan")
      and all(re.match(ss.NUMBER_REGEX, str(x)) for x in (0.0, -55.5, 100.0, 1e-05)))
check("status flags, safety_as_of (IST), scoring version, run id, commit are selected",
      all(x in flat for x in ("s.data_status", "s.technical_status", "s.computed_at", "s.technical_computed_at",
                              "CAST(f.updated_at AT TIME ZONE 'Asia/Kolkata' AS date)", ":scoring_version",
                              ":batch_run_id", ":code_commit")))
check("same-date re-run overwrites: ON CONFLICT (stock_symbol, score_date) DO UPDATE of the non-key columns",
      "ON CONFLICT (stock_symbol, score_date) DO UPDATE SET overall_score_short = EXCLUDED.overall_score_short" in flat)
check("the shipped statement can touch only the run date", ss.statement_touches_only_run_date(sql))
mutations = {
    "date is current_date - 1": sql.replace("s.stock_symbol, :score_date,", "s.stock_symbol, CURRENT_DATE - 1,"),
    "date read from the stock row": sql.replace("s.stock_symbol, :score_date,", "s.stock_symbol, CAST(s.computed_at AS date),"),
    "date condition in the filter": sql.replace("WHERE ", "WHERE score_date < :score_date OR "),
    "update list sets score_date": sql.replace("DO UPDATE SET ", "DO UPDATE SET score_date = EXCLUDED.score_date, "),
    "conflict on the symbol only": sql.replace("ON CONFLICT (stock_symbol, score_date)", "ON CONFLICT (stock_symbol)"),
    "an extra DELETE": sql + "; DELETE FROM stock_score_daily",
    "an extra UPDATE": sql + "; UPDATE stock_score_daily SET score_date = :score_date",
    "selecting from the snapshot table": sql.replace("FROM stock_scores s", "FROM stock_score_daily s"),
}
for name, m in mutations.items():
    check(f"mutation refused: {name}", m != sql and not ss.statement_touches_only_run_date(m))

s = RecSession()
res = ss.run_snapshot(s, TODAY, "rid-1", "abc", dry_run=False)
check("real run: run date and version bound, commits once, counts fresh/stale",
      s.commits == 1 and s.rollbacks == 0 and s.params[0]["score_date"] == TODAY
      and s.params[0]["scoring_version"] == "scoring-v1" and s.params[0]["batch_run_id"] == "rid-1"
      and (res.rows, res.fresh, res.stale) == (10, 8, 2))
s = RecSession()
res = ss.run_snapshot(s, TODAY, "rid", dry_run=True)
check("dry run: same statement, rolls back, never commits, returns a hash",
      s.commits == 0 and s.rollbacks == 1 and res.digest == "abc123" and "INSERT INTO stock_score_daily" in s.sql[0])
good = ss.build_snapshot_sql
ss.build_snapshot_sql = lambda: mutations["an extra DELETE"]
s = RecSession()
check("run_snapshot refuses to execute an unsafe statement",
      raises(RuntimeError, lambda: ss.run_snapshot(s, TODAY, "r")) and not s.sql)
ss.build_snapshot_sql = good
cap.lines.clear()
o = ss.run_score_snapshot_stage(RecSession(), TODAY, "rid", environ={}, code_commit="abc")
check("SCORE_SNAPSHOT log line",
      o.ran and cap.has("INFO", "SCORE_SNAPSHOT date=2026-12-21 rows=10 fresh=8 stale=2 version=scoring-v1"))
s = RecSession(fail=True)
o = ss.run_score_snapshot_stage(s, TODAY, "rid", environ={})
check("a database failure never raises: rollback, failed outcome, SCORE_SNAPSHOT_FAILED at ERROR",
      o.failed and s.rollbacks >= 1 and s.commits == 0 and cap.has("ERROR", "SCORE_SNAPSHOT_FAILED"))
s = RecSession()
check("snapshot_scores --dry-run exits 0 and commits nothing",
      snapshot_scores.main(["--dry-run"], session_factory=lambda: s) == 0 and s.commits == 0 and s.rollbacks == 1)

# ---------------------------------------------------------------- batch jobs wiring
print("\n-- batch jobs: order, failure isolation, unchanged outputs")
SUMMARY = json.dumps({"job": "x", "processed": 3})


class JobProc:
    adjustment = None

    def __init__(self, events):
        self.events = events

    def run(self, **kw):
        self.events.append("stock_loop")
        return dict(total=3, ok=3, failed=0, skipped=0, summary_json=SUMMARY, time_budget_stopped=False)


class RunStore:
    def __init__(self):
        self.finished = None

    def upsert_start(self, *a, **k):
        pass

    def heartbeat(self, *a, **k):
        pass

    def finish(self, run_date, job, status, now, *a, **k):
        self.finished = (status, a, k)

    def read(self, *a):
        return None


def job_a(stage=None, rid=None):
    events, store = [], RunStore()
    wrapped = None if stage is None else (lambda: (events.append("nifty"), stage())[1])
    result = batch_jobs.run_prices_technical_job(JobProc(events), store, now=lambda: NOW, prices_budget=timedelta(hours=1),
                                                 nifty_stage=wrapped, batch_run_id=rid)
    return result, events, store


def job_b(stage=None, rid=None, clock=None):
    events, store, seen = [], RunStore(), []
    wrapped = None if stage is None else (lambda d, r: (events.append("snapshot"), seen.append(d), stage())[2])
    result = batch_jobs.run_news_safety_job(
        JobProc(events), store, lambda: events.append("alerts"), now=clock or (lambda: NOW), sleep=lambda s: None,
        news_budget=timedelta(hours=1), max_wait=timedelta(0), snapshot_stage=wrapped, batch_run_id=rid)
    return result, events, store, seen


off_a = lambda: ni.run_nifty_sync_stage(Proc(), environ={"NIFTY_SYNC_ENABLED": "false"})  # noqa: E731
off_b = lambda: ss.run_score_snapshot_stage(RecSession(), TODAY, "r", environ={"SCORE_SNAPSHOT_ENABLED": "false"})  # noqa: E731
good_stage = lambda: SimpleNamespace(ran=True, failed=False)  # noqa: E731
failing = lambda: SimpleNamespace(ran=True, failed=True)  # noqa: E731


def boom():
    raise RuntimeError("stage bug")


base_a, base_b = job_a(), job_b()
a, b = job_a(off_a, "rid"), job_b(off_b, "rid")
check("Job A with NIFTY_SYNC_ENABLED off: result and stored batch_runs row identical to before",
      a[0] == base_a[0] and a[2].finished == base_a[2].finished and a[2].finished is not None)
check("Job B with SCORE_SNAPSHOT_ENABLED off: result and stored batch_runs row identical to before",
      b[0] == base_b[0] and b[2].finished == base_b[2].finished and b[2].finished is not None)
for label, stage in (("failed", failing), ("crashed", boom)):
    r, ev, store = job_a(stage, "rid")
    check(f"Job A, {label} nifty stage: runs before the stock loop, every stock still processed, flag set",
          ev == ["nifty", "stock_loop"] and r["nifty_sync_failed"] and r["ok"] == 3 and store.finished[0] == "completed")
    r, ev, store, _ = job_b(stage, "rid")
    check(f"Job B, {label} snapshot: after the loop, before alerts, alerts still run, flag set",
          ev == ["stock_loop", "snapshot", "alerts"] and r["score_snapshot_failed"] and store.finished[0] == "completed")
r, _, _ = job_a(good_stage, "rid-9")
check("batch_run_id is added to the run summary",
      json.loads(r["summary_json"]) == {"job": "x", "processed": 3, "batch_run_id": "rid-9"})
start = datetime(2026, 12, 21, 11, 15, tzinfo=timezone.utc)
times = iter([start])
_, _, _, seen = job_b(good_stage, "r", clock=lambda: next(times, start + timedelta(hours=9)))
check("the snapshot is filed under the date the run started, even past IST midnight", seen == [date(2026, 12, 21)])

# ---------------------------------------------------------------- entry scripts
print("\n-- entry scripts: order and exit code")
import config.holidays  # noqa: E402
import database  # noqa: E402
import services.adjustment_stage as adj_mod  # noqa: E402
import services.alerts_processor as alerts_mod  # noqa: E402
import services.batch_processor as bp  # noqa: E402
import services.batch_runs as runs_mod  # noqa: E402
import services.nse_scraper as nse_mod  # noqa: E402
import scripts.run_batch_news_safety as script_b  # noqa: E402
import scripts.run_batch_prices_technical as script_a  # noqa: E402
import scripts.run_daily_batch as script_single  # noqa: E402

events = []
db = SimpleNamespace(rollback=lambda: None, execute=lambda *a, **k: None, commit=lambda: None, close=lambda: None)
ctx = SimpleNamespace(sync_failed=False, finish=lambda: None, pending_symbols=lambda: set())
config.holidays.is_market_open = lambda d: True
script_single.is_market_open = lambda d: True
database.SessionLocal = lambda: db
script_single.SessionLocal = lambda: db
bp.BatchProcessor = lambda _db: JobProc(events)
script_single.BatchProcessor = bp.BatchProcessor
adj_mod.prepare_run = lambda _db: ctx
adj_mod.merge_into_batch_summary = lambda s, c: s
adj_mod.AdjustmentContext.load = staticmethod(lambda _db: ctx)
runs_mod.BatchRunStore = lambda *_: RunStore()
alerts_mod.AlertsProcessor = lambda _db: SimpleNamespace(run=lambda: events.append("alerts"))
nse_mod.NSEFilingsScraper = lambda _db: SimpleNamespace(process_announcements=lambda: events.append("filings"))
batch_jobs.wait_for_prices_job = lambda *a, **k: (runs_mod.WAIT_COMPLETED, "")


def exit_code(fn):
    events.clear()
    try:
        fn()
    except SystemExit as e:
        return e.code
    return 0


for nifty_bad, snap_bad in ((False, False), (True, False), (False, True)):
    ni.run_nifty_sync_stage = lambda proc, **k: (events.append("nifty"), SimpleNamespace(ran=True, failed=nifty_bad))[1]
    ss.run_score_snapshot_stage = lambda *a, **k: (events.append("snapshot"), SimpleNamespace(ran=True, failed=snap_bad))[1]
    label = f"nifty_failed={nifty_bad} snapshot_failed={snap_bad}"
    code = exit_code(script_single.run)
    check(f"single job, {label}: order nifty, stocks, snapshot, alerts; exit {int(nifty_bad or snap_bad)}",
          events == ["nifty", "stock_loop", "snapshot", "alerts", "filings"] and code == int(nifty_bad or snap_bad))
    code = exit_code(script_a.run)
    check(f"Job A script, {label}: exit {int(nifty_bad)}, no snapshot",
          events == ["nifty", "stock_loop"] and code == int(nifty_bad))
    code = exit_code(script_b.run)
    check(f"Job B script, {label}: exit {int(snap_bad)}, no nifty",
          events == ["stock_loop", "snapshot", "alerts", "filings"] and code == int(snap_bad))

# ---------------------------------------------------------------- listing status
# ---------------------------------------------------------------- snapshot script time guard
print("\n-- snapshot script time guard")


def never():
    raise AssertionError("opened a session")


check("a real snapshot before 15:45 IST on a trading day is refused without touching the database",
      snapshot_scores.main([], session_factory=never, now_utc=datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)) == 1)

print("\n-- listing status")
EQ = {f"S{i:04d}": "n" for i in range(1600)}
MAP = {s: ("equity", None) for s in list(EQ)[:1000]}
MAP.update({"GONE": ("equity", None), "OLDNAME": ("equity", None), "SOMEETF": ("etf", None), "ZZNSETEST": (None, None),
            "FORMER": (None, None), "S0000": ("equity", json.dumps(["FORMER"]))})
CHANGES = [("x", "OLDNAME", "S0001")]
D0 = date(2026, 10, 1)


def decide(existing, today, candles=None):
    ev, rep = ls.decide_events(MAP, EQ, CHANGES, existing, today, candles or {})
    return {(e["stock_symbol"], e["event_type"], e["event_date"], e["detail"]) for e in ev}, rep


ev, rep = decide([], D0)
check("first run: absent symbol is not_in_listing/initial_sweep; renames are symbol_changed; ETF and test symbol ignored",
      ev == {("GONE", "not_in_listing", D0, "initial_sweep"), ("OLDNAME", "symbol_changed", D0, "OLDNAME->S0001"),
             ("FORMER", "symbol_changed", D0, "FORMER->S0000")} and rep["absent"] == 3)
seen = [("GONE", "not_in_listing", D0), ("OLDNAME", "symbol_changed", D0), ("FORMER", "symbol_changed", D0)]
check("24 days later: still pending, nothing written (renames not repeated)", decide(seen, D0 + timedelta(days=24))[0] == set())
check("25 days later: delisted, dated at the FIRST absence",
      decide(seen, D0 + timedelta(days=25))[0] == {("GONE", "delisted", D0, f"confirmed_absent_on={D0 + timedelta(days=25)}")})
back = D0 + timedelta(days=40)
check("a symbol that traded after its sighting is not confirmed; a new sighting is stored",
      decide(seen, back, {"GONE": D0 + timedelta(days=20)})[0] == {("GONE", "not_in_listing", back, "absent_but_traded")})
again = seen + [("GONE", "not_in_listing", back)]
stop = back + timedelta(days=25)
check("once it stops trading it IS recorded as delisted, dated at the latest sighting",
      decide(again, stop, {"GONE": back})[0] == {("GONE", "delisted", back, f"confirmed_absent_on={stop}")})
check("once delisted, nothing more is written", decide(seen + [("GONE", "delisted", D0)], D0 + timedelta(days=60))[0] == set())
check("an implausible drop (many symbols absent) aborts", raises(ls.NameSyncAbort, lambda: ls.decide_events(
    {**MAP, **{f"X{i}": ("equity", None) for i in range(250)}}, EQ, CHANGES, [], D0, {})))


class LStore:
    def __init__(self):
        self.inserted = []

    def mapping(self):
        return MAP

    def events(self):
        return []

    def last_candle_dates(self, symbols):
        return {}

    def insert(self, ev):
        self.inserted += ev

    def rollback(self):
        pass

    def close(self):
        pass


def csvs(n):
    eq = "SYMBOL,NAME OF COMPANY\n" + "".join(f"S{i:04d},Name {i}\n" for i in range(n))
    ch = "NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL\nx,OLDNAME,S0001\n" + "".join(f"n,O{i},N{i}\n" for i in range(600))
    return lambda url: eq if "EQUITY_L" in url else ch


store = LStore()
check("listing --dry-run writes nothing",
      ls.main(["--dry-run"], download=csvs(1600), store_factory=lambda: store, today=D0) == 0 and not store.inserted)
check("a real run inserts the proposals",
      ls.main([], download=csvs(1600), store_factory=lambda: store, today=D0) == 0 and len(store.inserted) == 3)
store = LStore()
check("fewer than 1,500 listed rows: exit 1, nothing written",
      ls.main([], download=csvs(1400), store_factory=lambda: store, today=D0) == 1 and not store.inserted)


def down(url):
    raise ls.NameSyncAbort("HTTP 403")


check("download failure: exit 1, nothing written",
      ls.main([], download=down, store_factory=lambda: store, today=D0) == 1 and not store.inserted)

# ---------------------------------------------------------------- DDL <-> models
print("\n-- migration SQL and models")
with open(os.path.join(HERE, "migrations_manual", "2026-12-21_data_foundations.sql"), encoding="utf-8") as fh:
    code = re.sub(r"--[^\n]*", "", fh.read())
with open(os.path.join(HERE, "..", "..", "spec", "data.md"), encoding="utf-8") as fh:
    block = fh.read().split("### Data Foundations (2026-12-20", 1)[1].split("```sql", 1)[1].split("```", 1)[0]
norm = lambda t: re.sub(r"\s+", " ", re.sub(r"--[^\n]*", "", t)).strip()  # noqa: E731
check("the SQL file is the spec/data.md block, statement for statement", norm(code) == norm(block))
check("additive and re-runnable: no DROP/TRUNCATE/DELETE/column change, every CREATE has IF NOT EXISTS",
      not re.search(r"\b(DROP|TRUNCATE|DELETE|ADD COLUMN|ALTER COLUMN)\b", code)
      and len(re.findall(r"\bCREATE\b", code)) == len(re.findall(r"IF NOT EXISTS", code)) == 4)
check("RLS on for the three tables and anon/authenticated revoked",
      code.count("ENABLE ROW LEVEL SECURITY") == 3 and "FROM anon, authenticated" in code)
for model in (models.NiftyIndexCandle, models.StockScoreDaily, models.SymbolListingEvent):
    t = model.__table__
    body = re.search(rf"CREATE TABLE IF NOT EXISTS {t.name} \((.*?)\n\);", code, re.S).group(1)
    cols = {m.group(1): m.group(2) for m in re.finditer(r"^\s{4}([a-z_]+)\s+(.+?),?\s*$", body, re.M)}
    check(f"{t.name}: same columns in model and DDL", set(cols) == {c.name for c in t.columns})
    check(f"{t.name}: same nullability", all(
        c.nullable == ("NOT NULL" not in cols[c.name] and "PRIMARY KEY" not in cols[c.name] and not c.primary_key)
        for c in t.columns if c.name in cols))

print("\nALL CHECKS PASSED" if not failures else f"\n{len(failures)} CHECK(S) FAILED: {failures}")
sys.exit(1 if failures else 0)
