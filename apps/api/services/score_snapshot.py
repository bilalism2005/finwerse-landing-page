"""The `score_snapshot` batch stage: one set-based INSERT ... SELECT that copies every stock's four scores for the three
timeframes (plus the status flags) from `stock_scores` into `stock_score_daily`, keyed (stock_symbol, score_date)
(spec/capabilities/data-foundations-for-models.md section 2, rules 8-13).

* `score_date` is the IST trading date of the RUN (captured when the run started), never "today at the moment of the
  insert", so a run that crosses midnight still files under its own date.
* Re-running on the same date upserts that date's rows (the day ends as the last complete state of that day). A row of an
  earlier date is never touched: the statement only ever inserts rows carrying the bound run date, its single conflict
  target is (stock_symbol, score_date), and `statement_touches_only_run_date` (checked before every execution and by
  verify_data_foundations.py with mutations) refuses any statement that could reach other dates.
* NULL means "Not Available": stock_scores keeps sentiment as text ("Not Available"), the snapshot stores NULL.
* Never raises into the batch: run_score_snapshot_stage logs SCORE_SNAPSHOT_FAILED at ERROR and returns a failed outcome.
"""
import logging
import os
import re
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Optional

logger = logging.getLogger(__name__)

ENV_SWITCH = "SCORE_SNAPSHOT_ENABLED"
SCORE_KINDS = ("overall", "technical", "safety", "sentiment")
TIMEFRAMES = ("short", "medium", "long")
SCORE_COLUMNS = tuple(f"{k}_score_{tf}" for k in SCORE_KINDS for tf in TIMEFRAMES)
NUMERIC_SCORE_COLUMNS = tuple(c for c in SCORE_COLUMNS if not c.startswith("sentiment_"))
SENTIMENT_COLUMNS = tuple(c for c in SCORE_COLUMNS if c.startswith("sentiment_"))
# A stored sentiment is str(float) or "Not Available"; only a plain number is copied, anything else becomes NULL.
NUMBER_REGEX = r"^-?[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?$"
STATUS_COLUMNS = ("data_status", "technical_status", "scores_computed_at", "technical_computed_at", "safety_as_of")
META_COLUMNS = ("scoring_version", "batch_run_id", "code_commit")
INSERT_COLUMNS = ("stock_symbol", "score_date") + SCORE_COLUMNS + STATUS_COLUMNS + META_COLUMNS
UPDATE_COLUMNS = tuple(c for c in INSERT_COLUMNS if c not in ("stock_symbol", "score_date"))   # created_at keeps its first value


def _sentiment_expr(col: str) -> str:
    return f"CASE WHEN s.{col} ~ :num_re THEN CAST(s.{col} AS double precision) ELSE NULL END"


def build_snapshot_sql() -> str:
    """The one statement. Bound parameters: score_date, scoring_version, batch_run_id, code_commit, num_re."""
    select_items = ["s.stock_symbol", ":score_date"]
    for col in SCORE_COLUMNS:
        select_items.append(_sentiment_expr(col) if col in SENTIMENT_COLUMNS else f"s.{col}")
    select_items += [
        "s.data_status", "s.technical_status", "s.computed_at", "s.technical_computed_at",
        "CAST(f.updated_at AT TIME ZONE 'Asia/Kolkata' AS date)",
        ":scoring_version", ":batch_run_id", ":code_commit",
    ]
    has_score = [f"s.{c} IS NOT NULL" for c in NUMERIC_SCORE_COLUMNS] + [f"s.{c} ~ :num_re" for c in SENTIMENT_COLUMNS]
    return (
        f"INSERT INTO stock_score_daily ({', '.join(INSERT_COLUMNS)})\n"
        f"SELECT {', '.join(select_items)}\n"
        f"FROM stock_scores s\n"
        f"LEFT JOIN stock_fundamentals f ON f.stock_symbol = s.stock_symbol\n"
        f"WHERE {' OR '.join(has_score)}\n"
        f"ON CONFLICT (stock_symbol, score_date) DO UPDATE SET "
        f"{', '.join(f'{c} = EXCLUDED.{c}' for c in UPDATE_COLUMNS)}"
    )


_COUNT_SQL = (
    "SELECT count(*) AS rows_total, "
    "count(*) FILTER (WHERE scores_computed_at IS NOT NULL "
    "AND CAST(scores_computed_at AT TIME ZONE 'Asia/Kolkata' AS date) >= :score_date) AS fresh "
    "FROM stock_score_daily WHERE score_date = :score_date"
)
_HASH_SQL = (
    "SELECT md5(coalesce(string_agg(CAST(t AS text), '|' ORDER BY t.stock_symbol), '')) "
    "FROM stock_score_daily t WHERE t.score_date = :score_date"
)


def statement_touches_only_run_date(sql: str) -> bool:
    """True only for a statement that can write nothing but rows of the bound run date: a single
    `INSERT INTO stock_score_daily ... SELECT ... ON CONFLICT (stock_symbol, score_date) DO UPDATE SET <non-key columns>`
    whose score_date comes from the :score_date parameter and which has no DELETE/TRUNCATE/DROP/UPDATE of its own, no date
    condition anywhere (so no way to widen the range), and an update list that never sets a key column."""
    s = re.sub(r"\s+", " ", sql).strip()
    low = s.lower()
    if not low.startswith("insert into stock_score_daily ("):
        return False
    if re.search(r"\b(delete|truncate|drop|alter|merge)\b", low):
        return False
    if low.count("insert into") != 1 or low.count("on conflict") != 1 or len(re.findall(r"\bupdate\b", low)) != 1:
        return False                       # the only UPDATE is the one inside DO UPDATE
    m = re.search(r"\bon conflict \(stock_symbol, score_date\) do update set (.+)$", low)
    if not m:
        return False
    set_list, head = m.group(1), low[:m.start()]
    if " where " in set_list:
        return False                       # nothing may narrow or widen the conflict update
    for assignment in set_list.split(", "):
        target = assignment.split("=")[0].strip()
        if target in ("stock_symbol", "score_date", "created_at") or not assignment.strip().endswith(f"excluded.{target}"):
            return False
    if not re.search(r"\bselect s\.stock_symbol, :score_date, ", head):
        return False                       # the stored date is the bound run date, nothing else
    where_part = head.split(" where ", 1)[1] if " where " in head else ""
    if "score_date" in where_part:
        return False                       # no date condition in the row filter
    from_part = head.split(" from ", 1)[1] if " from " in head else ""
    if "stock_score_daily" in from_part:
        return False                       # the select never reads the table it writes
    return True


@dataclass
class SnapshotResult:
    score_date: date
    rows: int = 0
    fresh: int = 0
    stale: int = 0
    seconds: float = 0.0
    version: str = ""
    batch_run_id: str = ""
    digest: Optional[str] = None
    dry_run: bool = False


def new_batch_run_id() -> str:
    return str(uuid.uuid4())


def current_code_commit(environ=None) -> Optional[str]:
    """RENDER_GIT_COMMIT when set, else `git rev-parse HEAD` (None when neither is available)."""
    env = environ if environ is not None else os.environ
    commit = (env.get("RENDER_GIT_COMMIT") or "").strip()
    if commit:
        return commit
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5,
                             cwd=os.path.dirname(os.path.abspath(__file__)))
        sha = out.stdout.strip()
        return sha if out.returncode == 0 and re.fullmatch(r"[0-9a-f]{7,40}", sha) else None
    except Exception:  # noqa: BLE001
        return None


def run_snapshot(session, score_date: date, batch_run_id: str, code_commit: Optional[str] = None,
                 scoring_version: Optional[str] = None, dry_run: bool = False) -> SnapshotResult:
    """Execute the snapshot for `score_date`. `dry_run` runs the same statement inside the transaction, reads the counts and
    hash, and ROLLS BACK (writes nothing). Otherwise commits. Raises on any failure (the stage wrapper handles that)."""
    from sqlalchemy import text
    if scoring_version is None:
        from services.scoring import SCORING_VERSION as scoring_version
    sql = build_snapshot_sql()
    if not statement_touches_only_run_date(sql):
        raise RuntimeError("score_snapshot statement failed its own safety check; refusing to run")
    started = time.monotonic()
    params = dict(score_date=score_date, scoring_version=scoring_version, batch_run_id=batch_run_id,
                  code_commit=code_commit, num_re=NUMBER_REGEX)
    try:
        session.execute(text(sql), params)
        row = session.execute(text(_COUNT_SQL), {"score_date": score_date}).fetchone()
        rows_total, fresh = int(row[0]), int(row[1])
        digest = None
        if dry_run:
            digest = session.execute(text(_HASH_SQL), {"score_date": score_date}).scalar()
            session.rollback()
        else:
            session.commit()
    except Exception:
        session.rollback()
        raise
    return SnapshotResult(score_date=score_date, rows=rows_total, fresh=fresh, stale=rows_total - fresh,
                          seconds=time.monotonic() - started, version=scoring_version, batch_run_id=batch_run_id,
                          digest=digest, dry_run=dry_run)


def format_snapshot_line(res: SnapshotResult) -> str:
    return (f"SCORE_SNAPSHOT date={res.score_date.isoformat()} rows={res.rows} fresh={res.fresh} stale={res.stale} "
            f"version={res.version} seconds={res.seconds:.1f}")


def switch_enabled(environ=None) -> bool:
    """SCORE_SNAPSHOT_ENABLED, default on. Only an explicit false/0/no/off switches it off."""
    raw = (environ if environ is not None else os.environ).get(ENV_SWITCH)
    return str(raw).strip().lower() not in ("false", "0", "no", "off") if raw is not None else True


@dataclass
class StageOutcome:
    ran: bool = False
    failed: bool = False
    reason: Optional[str] = None
    result: Optional[SnapshotResult] = None


def run_score_snapshot_stage(session, score_date: date, batch_run_id: str, processor=None, environ=None,
                             code_commit: Optional[str] = None, runner=None) -> StageOutcome:
    """The batch stage. NEVER raises: a failure logs `SCORE_SNAPSHOT_FAILED reason=...` at ERROR and returns a failed
    outcome (the entry script exits non-zero at the end of the run; alerts and filings still run). Skipped when switched
    off (SCORE_SNAPSHOT_ENABLED=false) and in BATCH_MODE=rescore_pending."""
    environ = environ if environ is not None else os.environ
    if not switch_enabled(environ):
        logger.info("SCORE_SNAPSHOT skipped: SCORE_SNAPSHOT_ENABLED is off")
        return StageOutcome(reason="switched_off")
    from services import rescore_mode
    if rescore_mode.mode_active(environ) or getattr(processor, "rescore_mode", False):
        logger.info("SCORE_SNAPSHOT skipped: BATCH_MODE=rescore_pending")
        return StageOutcome(reason="rescore_pending")
    try:
        res = (runner or run_snapshot)(session, score_date, batch_run_id,
                                       code_commit if code_commit is not None else current_code_commit(environ))
        logger.info(format_snapshot_line(res))
        return StageOutcome(ran=True, result=res)
    except Exception as e:  # noqa: BLE001 - the stage must never fail the batch
        logger.error(f"SCORE_SNAPSHOT_FAILED reason={type(e).__name__}: {str(e)[:300]}")
        try:
            session.rollback()
        except Exception:  # noqa: BLE001
            pass
        return StageOutcome(ran=True, failed=True, reason=type(e).__name__)
