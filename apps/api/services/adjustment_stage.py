"""Batch integration of price adjustment (spec/capabilities/price-adjustment.md rules 10, 16-17,
20, 23-25, 27-34).

`AdjustmentContext` is loaded once at run start (after the NSE sync in Job A / the single job):
one SELECT of `corporate_actions`, held as a dict by symbol. Workers then call, per stock:

  evaluate_stock_actions(db, symbol, candles_df, now)  re-evaluate the stock's NSE rows against the
                                                       stored candles, persist changes, run the detector
  detect_only(db, symbol, candles_df, now)             detector only (stocks without NSE rows)
  restate_stock(...)                                   archive-then-update restatement of a pending stock

All SQL sits in `SqlAdjustmentStore` (thin, Postgres); the logic above it takes any object with the
same methods, so it is tested with an in-memory fake. Nothing here runs in the request path.
"""
from __future__ import annotations

import contextlib
import json
import logging
import math
import threading
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import pandas as pd

from services import price_adjustment as pa

logger = logging.getLogger(__name__)

HIST_TOLERANCE = 1e-9          # rule 31: restate only when a score differs by more than this
RATIO_REL_TOLERANCE = 1e-12    # evidence floats are rewritten only if they really changed


# ---------------------------------------------------------------- records
@dataclass(frozen=True)
class ActionRecord:
    """Plain snapshot of one corporate_actions row (no ORM object crosses threads)."""
    id: int
    stock_symbol: str
    ex_date: date
    action_type: str
    subject: str
    expected_factor: Optional[float]
    status: str
    reason: Optional[str]
    source: str
    seam_date: Optional[date]
    observed_price_ratio: Optional[float]
    observed_volume_ratio: Optional[float]
    applied_factor: Optional[float]
    rescored_at: Optional[datetime]

    @property
    def effective(self) -> Optional[Tuple[date, float]]:
        """What this row contributes to the adjusted series (None unless applied)."""
        if self.status == pa.APPLIED and self.seam_date is not None and self.applied_factor is not None:
            return (self.seam_date, self.applied_factor)
        return None


@dataclass(frozen=True)
class HistRow:
    id: int
    date: datetime
    short: Optional[float]
    medium: Optional[float]
    long: Optional[float]


def _utc_naive(dt) -> datetime:
    ts = pd.Timestamp(dt)
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return ts.to_pydatetime()


def _same_float(a, b, rel=RATIO_REL_TOLERANCE) -> bool:
    a_none = a is None or (isinstance(a, float) and math.isnan(a))
    b_none = b is None or (isinstance(b, float) and math.isnan(b))
    if a_none or b_none:
        return a_none and b_none
    return abs(a - b) <= rel * max(1.0, abs(a), abs(b))


# ---------------------------------------------------------------- pure diff helpers
def row_update_values(rec: ActionRecord, row: pa.ActionRow, res: pa.RowResult, now: datetime) -> Optional[dict]:
    """Columns to write for one NSE row after re-evaluation, or None if nothing changed
    (rule 34: rows are rewritten only if the evaluation outcome changed)."""
    new = dict(
        status=res.status, reason=res.reason, seam_date=res.seam_date,
        observed_price_ratio=res.observed_price_ratio, observed_volume_ratio=res.observed_volume_ratio,
        applied_factor=res.applied_factor, expected_factor=row.expected_factor,
    )
    same = (
        rec.status == new["status"] and rec.reason == new["reason"] and rec.seam_date == new["seam_date"]
        and _same_float(rec.observed_price_ratio, new["observed_price_ratio"])
        and _same_float(rec.observed_volume_ratio, new["observed_volume_ratio"])
        and _same_float(rec.applied_factor, new["applied_factor"])
        and _same_float(rec.expected_factor, new["expected_factor"])
    )
    if same:
        return None
    values = dict(new, evaluated_at=now)
    if (rec.status, rec.seam_date, rec.applied_factor) != (new["status"], new["seam_date"], new["applied_factor"]):
        values["status_changed_at"] = now
    new_effective = (res.seam_date, res.applied_factor) if res.status == pa.APPLIED else None
    if rec.effective != new_effective and not (
        rec.effective is not None and new_effective is not None
        and rec.effective[0] == new_effective[0] and _same_float(rec.effective[1], new_effective[1])
    ):
        values["rescored_at"] = None        # rule 27: the stock's effective adjustment changed
    return values


def diff_hist_scores(existing: Dict[datetime, HistRow], recomputed: Sequence[dict], tol: float = HIST_TOLERANCE):
    """(changed, missing): changed = [(HistRow, short, medium, long)] whose stored technical
    score(s) differ from the recomputed value by more than tol; missing = recomputed rows with no
    stored row. Rows that did not change are not returned (rule 31)."""
    changed, missing = [], []
    for hs in recomputed:
        key = _utc_naive(hs["date"])
        old = existing.get(key)
        if old is None:
            missing.append(hs)
            continue
        if not (_same_float(old.short, hs["short"], tol) and _same_float(old.medium, hs["medium"], tol)
                and _same_float(old.long, hs["long"], tol)):
            changed.append((old, hs["short"], hs["medium"], hs["long"]))
    return changed, missing


# ---------------------------------------------------------------- SQL store (thin)
class SqlAdjustmentStore:
    """Every statement the stage issues. Methods take the caller's (worker's) session and never
    commit: the caller owns the transaction."""

    def load_actions(self, db) -> List[ActionRecord]:
        import models
        ca = models.CorporateAction
        rows = db.query(ca.id, ca.stock_symbol, ca.ex_date, ca.action_type, ca.subject, ca.expected_factor,
                        ca.status, ca.reason, ca.source, ca.seam_date, ca.observed_price_ratio,
                        ca.observed_volume_ratio, ca.applied_factor, ca.rescored_at).all()
        return [ActionRecord(*tuple(r)) for r in rows]

    def update_action(self, db, action_id: int, values: dict) -> None:
        import models
        db.query(models.CorporateAction).filter(models.CorporateAction.id == action_id).update(
            values, synchronize_session=False)

    def insert_detected(self, db, symbol: str, detected: Sequence[pa.DetectedAction], now: datetime) -> List[ActionRecord]:
        """INSERT ... ON CONFLICT DO NOTHING; returns the rows actually inserted."""
        if not detected:
            return []
        import models
        from sqlalchemy.dialects.postgresql import insert
        values = [dict(stock_symbol=symbol, ex_date=d.ex_date, action_type=d.action_type, subject=d.subject,
                       status=d.status, reason=d.reason, source="detected", seam_date=d.seam_date,
                       observed_price_ratio=d.observed_price_ratio, rescored_at=now, evaluated_at=now,
                       status_changed_at=now) for d in detected]
        stmt = (insert(models.CorporateAction).values(values)
                .on_conflict_do_nothing(constraint="corporate_actions_uq")
                .returning(models.CorporateAction.id, models.CorporateAction.ex_date))
        got = {ex: i for i, ex in db.execute(stmt).fetchall()}
        return [ActionRecord(got[d.ex_date], symbol, d.ex_date, d.action_type, d.subject, None, d.status, d.reason,
                             "detected", d.seam_date, d.observed_price_ratio, None, None, now)
                for d in detected if d.ex_date in got]

    def mark_rescored(self, db, action_ids: Sequence[int], now: datetime) -> None:
        if not action_ids:
            return
        import models
        db.query(models.CorporateAction).filter(models.CorporateAction.id.in_(list(action_ids))).update(
            {"rescored_at": now}, synchronize_session=False)

    def load_hist(self, db, symbol: str) -> Dict[datetime, HistRow]:
        import models
        h = models.StockHistoricalScore
        rows = db.query(h.id, h.date, h.technical_score_short, h.technical_score_medium,
                        h.technical_score_long).filter(h.stock_symbol == symbol).all()
        return {_utc_naive(r[1]): HistRow(*tuple(r)) for r in rows}

    def archive_hist(self, db, symbol: str, olds: Sequence[HistRow], action_id: Optional[int], now: datetime) -> None:
        import models
        db.bulk_insert_mappings(models.HistoricalScoreRestatement, [
            dict(stock_symbol=symbol, date=o.date, technical_score_short=o.short, technical_score_medium=o.medium,
                 technical_score_long=o.long, corporate_action_id=action_id, restated_at=now) for o in olds])

    def update_hist(self, db, changes: Sequence[Tuple[int, float, float, float]]) -> None:
        import models
        db.bulk_update_mappings(models.StockHistoricalScore, [
            dict(id=i, technical_score_short=s, technical_score_medium=m, technical_score_long=l)
            for i, s, m, l in changes])

    def insert_hist(self, db, symbol: str, rows: Sequence[dict]) -> None:
        import models
        db.bulk_insert_mappings(models.StockHistoricalScore, [
            dict(stock_symbol=symbol, date=r["date"], technical_score_short=r["short"],
                 technical_score_medium=r["medium"], technical_score_long=r["long"]) for r in rows])

    def load_indicators(self, db, symbol: str) -> dict:
        import models
        return {(_utc_naive(i.date), i.timeframe): i for i in db.query(models.StockIndicatorValue).filter(
            models.StockIndicatorValue.stock_symbol == symbol).all()}

    def insert_indicators(self, db, symbol: str, rows: Sequence[dict]) -> None:
        import models
        db.bulk_insert_mappings(models.StockIndicatorValue, [dict(stock_symbol=symbol, **r) for r in rows])


INDICATOR_KEYS = ("cci_value", "cci_sma", "cci_crossover", "rsi_value", "rsi_sma", "rsi_crossover",
                  "macd_line", "macd_signal", "macd_crossover")


# ---------------------------------------------------------------- restatement (rules 30-32)
@dataclass
class RestateResult:
    archived: int = 0
    updated: int = 0
    inserted: int = 0
    indicators_changed: int = 0


def restate_stock(db, store, symbol: str, hist_scores: Sequence[dict], indicators: Sequence[dict],
                  action_ids: Sequence[int], now: datetime) -> RestateResult:
    """Restate a pending stock's derived history. Order matters and is the audit guarantee: the
    old rows are copied into historical_score_restatements BEFORE they are updated in place;
    unchanged rows are not touched; missing dates are inserted; changed indicator values are
    upserted. NO commit here: the caller commits this together with the technical score write and
    `mark_rescored` in ONE transaction, so any failure rolls everything back and the stock stays
    pending (rule 32)."""
    out = RestateResult()
    existing = store.load_hist(db, symbol)
    changed, missing = diff_hist_scores(existing, hist_scores)
    if changed:
        store.archive_hist(db, symbol, [c[0] for c in changed], action_ids[0] if action_ids else None, now)
        out.archived = len(changed)
        store.update_hist(db, [(old.id, s, m, l) for old, s, m, l in changed])
        out.updated = len(changed)
    if missing:
        store.insert_hist(db, symbol, missing)
        out.inserted = len(missing)

    existing_ind = store.load_indicators(db, symbol)
    new_ind = []
    for ind in indicators:
        rec = existing_ind.get((_utc_naive(ind["date"]), ind["timeframe"]))
        if rec is None:
            new_ind.append({"date": ind["date"], "timeframe": ind["timeframe"], **{k: ind[k] for k in INDICATOR_KEYS}})
            continue
        dirty = False
        for k in INDICATOR_KEYS:
            if not _same_float(getattr(rec, k), ind[k], 0.0):
                setattr(rec, k, ind[k])
                dirty = True
        if dirty:
            out.indicators_changed += 1
    if new_ind:
        store.insert_indicators(db, symbol, new_ind)
    out.indicators_changed += len(new_ind)
    return out


# ---------------------------------------------------------------- one-transaction helper (re-score mode)
class AtomicRollback(RuntimeError):
    """A stage tried to roll back inside an atomic per-stock transaction."""


@contextlib.contextmanager
def atomic_session(session):
    """Make every session.commit() inside the block a flush and turn any session.rollback() into an
    error, so several stages can run as ONE transaction; the caller commits once at the end (and the
    existing per-stock handler rolls back on any exception). Instance-level patches, restored on exit."""
    flush = getattr(session, "flush", None)
    real_commit, real_rollback = session.commit, session.rollback

    def deferred_commit():
        if flush is not None:
            flush()

    def refuse_rollback():
        raise AtomicRollback("rollback requested inside an atomic re-score; aborting the stock")

    session.commit, session.rollback = deferred_commit, refuse_rollback
    try:
        yield session
    finally:
        session.commit, session.rollback = real_commit, real_rollback


# ---------------------------------------------------------------- run context
@dataclass
class StockOutcome:
    applied: List[pa.AppliedGroup] = field(default_factory=list)
    pending_ids: List[int] = field(default_factory=list)   # rows with rescored_at IS NULL after evaluation
    changed: bool = False

    @property
    def pending(self) -> bool:
        return bool(self.pending_ids)

    @property
    def full_history(self) -> bool:
        """Rule 17: a stock with an applied group (or a pending re-score) takes the full-history path."""
        return bool(self.applied) or self.pending


class AdjustmentContext:
    def __init__(self, store, records: Iterable[ActionRecord], scan_last: Optional[int] = pa.DETECTOR_RECENT_CANDLES):
        self.store = store
        self.scan_last = scan_last
        self.by_symbol: Dict[str, List[ActionRecord]] = {}
        for r in records:
            self.by_symbol.setdefault(r.stock_symbol, []).append(r)
        self.stats = pa.AdjustmentStats()
        self.sync_failed_reason: Optional[str] = None
        self.stored_nse_rows_in_window = 0
        self._lock = threading.Lock()

    @classmethod
    def load(cls, db, store=None, scan_last: Optional[int] = pa.DETECTOR_RECENT_CANDLES) -> "AdjustmentContext":
        """One SELECT at run start. An unreadable corporate_actions table raises: the run fails
        loudly rather than silently scoring on mixed prices (spec External Calls)."""
        store = store or SqlAdjustmentStore()
        records = store.load_actions(db)
        db.commit()  # release the read transaction
        return cls(store, records, scan_last)

    # ---- reads
    def records_for(self, symbol: str) -> List[ActionRecord]:
        return self.by_symbol.get(symbol, [])

    def applied_groups(self, symbol: str) -> List[pa.AppliedGroup]:
        """One AppliedGroup per (ex_date, seam, factor): the rows of a compound group share them."""
        seen: Dict[Tuple[date, date, float], pa.AppliedGroup] = {}
        for r in self.records_for(symbol):
            if r.effective is not None and r.source == "nse":
                seen[(r.ex_date, *r.effective)] = pa.AppliedGroup(r.effective[0], r.effective[1], r.ex_date)
        return sorted(seen.values(), key=lambda g: g.seam_date)

    def pending_symbols(self) -> set:
        return {s for s, recs in self.by_symbol.items() if any(r.rescored_at is None for r in recs)}

    def pending_applied(self) -> List[ActionRecord]:
        """Rows with status 'applied' and rescored_at IS NULL: what the manual re-score mode selects."""
        return [r for recs in self.by_symbol.values() for r in recs
                if r.source == "nse" and r.status == pa.APPLIED and r.rescored_at is None]

    def has_nse_rows(self, symbol: str) -> bool:
        return any(r.source == "nse" for r in self.records_for(symbol))

    # ---- Safety consumers (rule 16)
    def adjust_recent_frame(self, symbol: str, df):
        """Job B's recent-candles frame (a 'date' column) on the post-seam basis; no applied group
        -> the same object."""
        if df is None:
            return df
        return pa.adjust_frame(df, self.applied_groups(symbol))

    def pe_price_factor(self, symbol: str, fundamentals_updated, df) -> float:
        """F for the PE rescale: pe * latest_close / (price_at_fetch * F). 1.0 if nothing applies."""
        groups = self.applied_groups(symbol)
        if not groups or fundamentals_updated is None or df is None or len(df) == 0:
            return 1.0
        updated = pd.Timestamp(fundamentals_updated)
        updated = (updated.tz_convert(pa.IST) if updated.tzinfo is not None else updated.tz_localize("UTC").tz_convert(pa.IST)).date()
        latest = pa.ist_trading_dates([df["date"].iloc[-1]])[0].item()
        return pa.pe_rescale_factor(groups, updated, latest)

    # ---- per-stock evaluation (rules 10, 20, 27, 34)
    def evaluate_stock_actions(self, db, symbol: str, candles: pd.DataFrame, now: datetime) -> StockOutcome:
        """Re-evaluate the stock's NSE rows against `candles` (IST-date frame, full history),
        persist rows whose outcome changed, then run the detector over the adjusted series. Calls
        db.commit() for its own writes: in a normal run that is a separate transaction from the
        re-score (so an evaluation survives a failed re-score and the stock stays pending); in
        re-score mode (BATCH_MODE=rescore_pending) it runs inside `atomic_session`, where that commit
        is only a flush and the evaluation is committed or rolled back together with the re-score."""
        records = self.records_for(symbol)
        nse = []
        for rec in records:
            if rec.source != "nse":
                continue
            row = pa.ActionRow.from_subject(rec.ex_date, rec.subject)
            if row is not None:
                nse.append((rec, row))
        ev = pa.evaluate_stock(candles, [row for _, row in nse])

        updated: Dict[int, ActionRecord] = {}
        new_quarantines = 0
        for (rec, row), res in zip(nse, ev.rows):
            values = row_update_values(rec, row, res, now)
            if values is None:
                continue
            self.store.update_action(db, rec.id, values)
            updated[rec.id] = replace(
                rec, status=res.status, reason=res.reason, seam_date=res.seam_date,
                observed_price_ratio=res.observed_price_ratio, observed_volume_ratio=res.observed_volume_ratio,
                applied_factor=res.applied_factor, expected_factor=row.expected_factor,
                rescored_at=values["rescored_at"] if "rescored_at" in values else rec.rescored_at)
            if res.status == pa.QUARANTINED and rec.status != pa.QUARANTINED:
                new_quarantines += 1

        applied = ev.applied_groups()
        detected_rows = self._detect(db, symbol, candles, [row for _, row in nse], ev.rows, applied, now)
        db.commit()

        with self._lock:
            kept = [updated.get(r.id, r) for r in records] + detected_rows
            self.by_symbol[symbol] = kept
            grouped = {i for g in ev.groups for i in g.row_indices}
            for g in ev.groups:
                self.stats.add_group(g.result)
            for i, res in enumerate(ev.rows):
                if i not in grouped:
                    self.stats.add_group(res)
            self.stats.new_quarantines += new_quarantines + len(detected_rows)
        return StockOutcome(applied=applied,
                            pending_ids=[r.id for r in kept if r.rescored_at is None],
                            changed=bool(updated))

    def detect_only(self, db, symbol: str, candles: pd.DataFrame, now: datetime) -> None:
        """Stocks with no NSE rows: only the unexplained-move scan over the candles in memory."""
        detected_rows = self._detect(db, symbol, candles, [], [], [], now)
        if detected_rows:
            db.commit()
            with self._lock:
                self.by_symbol[symbol] = self.records_for(symbol) + detected_rows
                self.stats.new_quarantines += len(detected_rows)

    def _detect(self, db, symbol, candles, rows, results, applied, now) -> List[ActionRecord]:
        existing = [r.seam_date or r.ex_date for r in self.records_for(symbol) if r.source == "detected"]
        covered = pa.covering_dates(rows, results, existing)
        adjusted = pa.adjust_ohlcv(candles, applied)
        found = pa.detect_unexplained(adjusted, covered, self.scan_last)
        inserted = self.store.insert_detected(db, symbol, found, now) if found else []
        if inserted:
            # `unexplained_open` in the run summary = detector rows created THIS run: moves no
            # quarantined/ignored row covered (rule 20), now quarantined. The read-only
            # adjustment_report.py computes the true open figure over the full history.
            with self._lock:
                self.stats.unexplained_open += len(inserted)
        return inserted

    # ---- after a successful re-score
    def note_rescored(self, symbol: str, action_ids: Sequence[int], now: datetime) -> None:
        with self._lock:
            ids = set(action_ids)
            self.by_symbol[symbol] = [replace(r, rescored_at=now) if r.id in ids else r for r in self.records_for(symbol)]
            self.stats.stocks_rescored += 1

    # ---- end of run
    def summary_dict(self) -> dict:
        s = self.stats
        return {
            "nse_rows_fetched": s.nse_rows_fetched, "nse_rows_new": s.nse_rows_new,
            "nse_rows_malformed": s.nse_rows_malformed,
            "nse_symbols_unmatched": s.nse_symbols_unmatched, "groups_applied": s.groups_applied,
            "groups_no_seam": s.groups_no_seam, "groups_quarantined": dict(s.groups_quarantined),
            "groups_ignored": s.groups_ignored, "volume_unusable": s.volume_unusable,
            "volume_inconsistent_applied": s.volume_inconsistent_applied,
            "unexplained_open": s.unexplained_open, "stocks_rescored": s.stocks_rescored,
            "corporate_actions_sync_failed": self.sync_failed_reason,
        }

    def finish(self) -> None:
        """Emit the single ADJUSTMENT_SUMMARY line and its WARNINGs (rule 25)."""
        logger.info(pa.format_adjustment_summary(self.stats))
        for w in pa.adjustment_warnings(self.stats, self.stored_nse_rows_in_window):
            logger.warning(w)

    @property
    def sync_failed(self) -> bool:
        return self.sync_failed_reason is not None


def prepare_run(db, sync_fn=None, store=None, today: Optional[date] = None, since: Optional[date] = None,
                scan_last: Optional[int] = pa.DETECTOR_RECENT_CANDLES) -> AdjustmentContext:
    """Start of Job A / the single job: sync NSE (a failure is logged loudly by the sync and
    recorded here, never raised), then load the context (so newly inserted rows are evaluated in
    this very run). Returns the context; `ctx.sync_failed` drives the non-zero exit at run end."""
    if sync_fn is None:
        from services.corporate_actions_sync import sync_corporate_actions as sync_fn
    result = sync_fn(db, since=since, today=today)
    ctx = AdjustmentContext.load(db, store, scan_last)
    ctx.stats.nse_rows_fetched = result.nse_rows_fetched
    ctx.stats.nse_rows_new = result.nse_rows_new
    ctx.stats.nse_rows_malformed = getattr(result, "nse_rows_malformed", 0)
    ctx.stats.nse_rows_stored_class = getattr(result, "nse_rows_stored_class", result.nse_rows_fetched)
    ctx.stats.nse_symbols_unmatched = result.nse_symbols_unmatched
    ctx.stored_nse_rows_in_window = result.stored_rows_in_window
    if result.failed:
        ctx.sync_failed_reason = result.reason or "unknown"
    return ctx


def merge_into_batch_summary(summary_json: Optional[str], ctx: AdjustmentContext) -> str:
    """Record the adjustment summary (and a sync failure) inside the batch_runs.summary payload."""
    try:
        payload = json.loads(summary_json) if summary_json else {}
    except ValueError:
        payload = {}
    payload["adjustment"] = ctx.summary_dict()
    return json.dumps(payload)
