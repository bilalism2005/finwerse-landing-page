import os
import json
import math
import time
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import pandas as pd
import trafilatura
from groq import Groq
from finvader import finvader
from tenacity import retry, wait_exponential, stop_after_attempt, retry_if_exception_type
from sqlalchemy.orm import Session
import httpx

import models
from services import tail_mode
from services.batch_runs import JOB_PRICES, JOB_NEWS
from services import adjustment_stage, price_adjustment
from services.data_fetcher import AngelOneClient, IndianAPIClient
from config.holidays import get_trading_days_between
from services.scoring import (
    compute_overall_score, safe_float, compute_timeframe_sentiment, validate_article_for_stock,
    compute_historical_technical_scores, compute_nonprice_components, recombine_safety_scores,
    NON_PRICE_COMPONENT_KEYS,
)
logger = logging.getLogger(__name__)

# FinVADER (VADER + SentiBignomics + Henry's earnings-press-release word list,
# all Apache 2.0 / CC BY -- no commercial-license gate like Loughran-McDonald)
# scores every article for free. It's only escalated to a real Groq call when
# either (a) its combined score is too close to zero to trust as a real
# direction, or (b) its two component lexicons meaningfully disagree with
# each other -- both are real, empirically-observed failure signals: testing
# showed SentiBignomics alone correctly flags "rising debt/cost" as negative
# while Henry's alone gets it backwards (treats "increased" as inherently
# positive regardless of what increased), and SentiBignomics dilutes severe
# events like fraud that Henry's alone scores correctly. Thresholds below are
# a reasoned starting point from that test set, not empirically tuned at
# scale yet -- revisit once real production data accumulates.
FINVADER_AMBIGUOUS_THRESHOLD = 0.15
FINVADER_DISAGREEMENT_THRESHOLD = 0.4

GROQ_SENTIMENT_SYSTEM_PROMPT = """You are a financial news impact analyst. Given a news article about a specific company, assess its impact on that company's stock.

Return ONLY a JSON object with these exact fields:
- "relevant": true/false -- is this article materially about the company itself (not just a passing mention, not an unrelated topic)?
- "score": an integer from -100 to 100. Sign = direction (positive news vs negative news for the company). Magnitude = how significant/impactful the event is:
  - 90 to 100: transformative (bankruptcy, major fraud, regulatory ban, landmark M&A)
  - 60 to 89: significant (large earnings beat/miss, major contract win/loss, rating change, CEO ousted)
  - 30 to 59: moderate (in-line results with a real surprise, sector news with a clear company angle, new product/partnership)
  - 1 to 29: minor (passing mention, small operational update, routine corporate action)
  - 0: not relevant, or genuinely neutral/mixed with no clear net direction
- "reasoning": one short sentence explaining the score.

Examples:
Article: "Jio Platforms gets Sebi nod for Rs 35,000 crore IPO, India's biggest potential listing" (about Reliance Industries)
{"relevant": true, "score": 50, "reasoning": "Large, real IPO approval for a subsidiary -- moderate-significant, not the parent's core business directly."}

Article: "Company disclosed a major accounting fraud investigation and its CEO has resigned amid the scandal."
{"relevant": true, "score": -90, "reasoning": "Fraud investigation and CEO resignation are transformative, severely negative events."}

Article: "Company held its annual general meeting today as scheduled."
{"relevant": true, "score": 0, "reasoning": "Routine corporate action with no informational content."}
"""

_groq_client = None
_groq_client_lock = threading.Lock()
def get_groq_client():
    global _groq_client
    if _groq_client is None:
        with _groq_client_lock:  # concurrent workers must not build several clients
            if _groq_client is None:
                api_key = os.getenv("GROQ_API_KEY")
                if not api_key:
                    raise RuntimeError("GROQ_API_KEY environment variable not set.")
                _groq_client = Groq(api_key=api_key)
    return _groq_client

# The market-wrap exclusion and the article URL rule live in services/news_rules.py so the queue drain and the
# Ask AI live news client apply exactly the same definition (names kept here for existing callers).
from services.news_rules import MARKET_WRAP_PREFIXES, is_generic_market_wrap as _is_generic_market_wrap  # noqa: E402,F401
from services.news_rules import resolve_article_url  # noqa: E402
from services import news_sentiment  # noqa: E402

def parse_date(date_str):
    try:
        dt = datetime.fromisoformat(date_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))
        return dt
    except Exception:
        dt = pd.to_datetime(date_str).to_pydatetime()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))
        return dt

def to_utc_naive(dt):
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt

def validate_candle_sanity(symbol, date, open_p, high, low, close, volume):
    if open_p < 0 or close < 0 or high < 0 or low < 0:
        raise ValueError(f"Sanity check failed for {symbol} on {date}: Negative values found (O:{open_p}, H:{high}, L:{low}, C:{close})")
    if high < low:
        raise ValueError(f"Sanity check failed for {symbol} on {date}: High cannot be less than low (H:{high}, L:{low})")
    if high < open_p or high < close or low > open_p or low > close:
        raise ValueError(f"Sanity check failed for {symbol} on {date}: High/Low out of bounds relative to Open/Close (O:{open_p}, H:{high}, L:{low}, C:{close})")



# Angel One documents 3 requests/second but also 180/minute for historical
# candles, and pacing at exactly 3/s drew repeated HTTP 403 refusals in
# production (Dec 2026), so the default is 2/s. Pacing is done by one shared limiter
# (AngelOneLimiter, below) -- there are no fixed sleeps on the Angel path
# (spec/capabilities/batch-performance.md rules 4-6).
ANGEL_ONE_MAX_RPS_DEFAULT = 2.0
# Back-off applied to ALL callers after a 429-style response: 5 s, doubling on
# consecutive 429s up to 30 s, reset on the next success.
ANGEL_ONE_PENALTY_INITIAL = 5.0
ANGEL_ONE_PENALTY_MAX = 30.0


def angel_one_max_rps() -> float:
    """ANGEL_ONE_MAX_RPS env knob (default 2). Invalid/non-positive -> default."""
    raw = os.getenv("ANGEL_ONE_MAX_RPS")
    if raw is None or not str(raw).strip():
        return ANGEL_ONE_MAX_RPS_DEFAULT
    try:
        val = float(raw)
        if val > 0 and math.isfinite(val):
            return val
    except ValueError:
        pass
    logger.warning(f"Invalid ANGEL_ONE_MAX_RPS={raw!r}; using default {ANGEL_ONE_MAX_RPS_DEFAULT}")
    return ANGEL_ONE_MAX_RPS_DEFAULT


class RateLimitException(Exception):
    pass

def handle_httpx_errors(retry_state):
    logger.warning(f"Retrying after error: {retry_state.outcome.exception()}")

# After N consecutive per-stock failures against the SAME external API within a
# single run, treat it as a sustained outage/quota exhaustion rather than
# per-stock flakiness and stop calling it for the rest of the run. A live
# EODHD news-endpoint outage once cost ~21s/stock (3 retries x ~7s timeout,
# paid on every one of ~2440 stocks) and was the direct cause of a cron run
# blowing past Render's 12h hard kill -- this bounds that tax to
# threshold x per-attempt-cost regardless of how long the outage lasts.
CIRCUIT_BREAKER_THRESHOLD = 5

# Render hard-kills any cron run at 12h with no useful signal beyond "Timed
# out" (https://render.com/docs/cronjobs). Stopping ourselves at 10h30m
# instead turns that into a clear, diagnosable early exit, and leaves
# headroom for AlertsProcessor + NSEFilingsScraper, which run after this
# batch inside the same cron process (scripts/run_daily_batch.py).
RUN_TIME_BUDGET = timedelta(hours=10, minutes=30)

# Concurrent stocks per job (spec/capabilities/batch-performance.md rules 15-24).
# 1 = sequential (the rollback lever). Read at run start so a Render env change
# applies to the next scheduled run without a redeploy.
BATCH_WORKERS_DEFAULT = 4
# Each worker holds a DB session plus a concurrent usage-counter connection, so
# peak connections ~ 2x workers against the default 15-connection pool.
BATCH_WORKERS_MAX = 7


def batch_workers() -> int:
    raw = os.getenv("BATCH_WORKERS")
    if raw is None or not str(raw).strip():
        return BATCH_WORKERS_DEFAULT
    try:
        val = int(str(raw).strip())
        if val >= 1:
            if val > BATCH_WORKERS_MAX:
                logger.warning(f"BATCH_WORKERS={val} exceeds the DB-pool-safe max; clamped to {BATCH_WORKERS_MAX}")
                return BATCH_WORKERS_MAX
            return val
    except ValueError:
        pass
    logger.warning(f"Invalid BATCH_WORKERS={raw!r}; using default {BATCH_WORKERS_DEFAULT}")
    return BATCH_WORKERS_DEFAULT


# ---------------------------------------------------------------------------
# IndianAPI quota governance (spec/capabilities/daily-batch-data-refresh.md)
# ---------------------------------------------------------------------------
IST = timezone(timedelta(hours=5, minutes=30))

INDIANAPI_PROVIDER = "indianapi"
# Developer plan = 10,000 requests per billing cycle; hard-stop below that. The hard stop is the setting
# BATCH_INDIANAPI_CYCLE_CAP (default 9,500: no real users yet). Launch checklist: when the Ask AI chat opens to real
# users, set it to 8,550 so the batch plus the chat lane's own 950 calls (api_usage row `indianapi_chat`) stay inside the
# plan (spec/architecture.md, ask-ai-chatbot.md C1). Read once at import, like the other module constants.
INDIANAPI_CYCLE_CAP_DEFAULT = 9500


def batch_indianapi_cycle_cap() -> int:
    """BATCH_INDIANAPI_CYCLE_CAP env knob. Unset, empty, non-numeric, non-positive or above the 10,000-call plan -> default."""
    raw = os.getenv("BATCH_INDIANAPI_CYCLE_CAP")
    if raw is None or not str(raw).strip():
        return INDIANAPI_CYCLE_CAP_DEFAULT
    try:
        val = int(str(raw).strip())
        if 0 < val <= 10000:
            return val
    except ValueError:
        pass
    logger.warning(f"Invalid BATCH_INDIANAPI_CYCLE_CAP={raw!r}; using default {INDIANAPI_CYCLE_CAP_DEFAULT}")
    return INDIANAPI_CYCLE_CAP_DEFAULT


INDIANAPI_MONTHLY_CAP = batch_indianapi_cycle_cap()

# Write-back queue drain (ask-ai-chatbot.md C17: the daily job drains ingest_queue; no separate worker). Bounded per run
# so it can never delay scoring: at most this many rows and this many seconds, whichever comes first.
QUEUE_DRAIN_MAX_ROWS = 200
QUEUE_DRAIN_TIME_BUDGET_SECONDS = 120.0
QUEUE_DRAIN_MAX_ATTEMPTS = 3
# A billing cycle runs from the day the plan was (re)newed, NOT the calendar month.
INDIANAPI_CYCLE_DAYS = 30
# No single day may spend more than this, whatever the arithmetic says. A
# calendar-month budget once spent ~9,500 requests on the month's last day.
INDIANAPI_DAILY_CAP = 600
# api_usage.provider for "the key is refusing requests" (period = cycle start).
INDIANAPI_BLOCKED_PROVIDER = "indianapi_blocked"
INDIANAPI_PROBE_SYMBOL = "TCS"
# Plan limit is 1 request/second across the whole process.
INDIANAPI_MIN_INTERVAL = 1.0
FUNDAMENTALS_REFRESH_DAYS = 90
TIER2_NEWS_INTERVAL_TRADING_DAYS = 4
TIER2_NEWS_DAILY_DIVISOR = 4  # at most ceil(tier-2 count / 4) tier-2 news checks per day
FUNDAMENTALS_COST = 6         # /stock + 5 historical_stats

# After /stock, in this order. key -> IndianAPIClient method.
FUNDAMENTALS_ENDPOINTS = (
    ("ratios", "get_ratios"),
    ("quarter", "get_quarterly_results"),
    ("yoy", "get_yoy_results"),
    ("balance", "get_balancesheet"),
    ("shareholding", "get_shareholding_pattern"),
)

_STATUS_RANK = {"SUCCESS": 0, "RATE_LIMITED": 1, "FAILED": 2}


def _worse_status(a: str, b: str) -> str:
    """FAILED > RATE_LIMITED > SUCCESS."""
    return a if _STATUS_RANK.get(a, 0) >= _STATUS_RANK.get(b, 0) else b


class IndianAPILimiter:
    """Process-wide, thread-safe minimum spacing between IndianAPI requests.
    clock/sleep are injectable so the spacing can be unit-tested with a fake
    clock."""

    def __init__(self, min_interval: float = INDIANAPI_MIN_INTERVAL, clock=time.monotonic, sleep=time.sleep):
        self.min_interval = min_interval
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._last = None

    def wait(self):
        # The lock is held across the sleep on purpose: concurrent callers
        # queue up and are released one at a time, min_interval apart.
        # Returns the seconds spent blocked (for the limiter_wait stage timer).
        waited = 0.0
        with self._lock:
            now = self._clock()
            if self._last is not None:
                delta = now - self._last
                if delta < self.min_interval:
                    waited = self.min_interval - delta
                    self._sleep(waited)
                    now = self._clock()
            self._last = now
        return waited


class AngelOneLimiter:
    """Process-wide, thread-safe pacing for every Angel One HTTP request
    (login/TOTP, each backfill page, each candle fetch). Same mechanism as
    IndianAPILimiter (injectable clock/sleep, lock-guarded "next allowed
    time"), plus penalize()/note_success() so a 429-style response pauses all
    callers together. min_interval = 1 / ANGEL_ONE_MAX_RPS."""

    def __init__(self, max_rps: float = None, clock=time.monotonic, sleep=time.sleep,
                 penalty_initial: float = ANGEL_ONE_PENALTY_INITIAL,
                 penalty_max: float = ANGEL_ONE_PENALTY_MAX):
        rps = angel_one_max_rps() if max_rps is None else max_rps
        self.min_interval = 1.0 / rps
        self._clock = clock
        self._sleep = sleep
        self._penalty_initial = penalty_initial
        self._penalty_max = penalty_max
        self._queue_lock = threading.Lock()   # callers are released one at a time
        self._state_lock = threading.Lock()   # guards _next_allowed / _penalty
        self._next_allowed = None
        self._penalty = 0.0

    def wait(self) -> float:
        """Block until this caller may issue a request. Returns seconds waited."""
        waited = 0.0
        with self._queue_lock:
            while True:
                now = self._clock()
                with self._state_lock:
                    target = self._next_allowed
                if target is None or now >= target:
                    break
                delay = target - now
                waited += delay
                # Sleep outside the state lock so penalize() is never blocked;
                # re-check after waking in case a penalty arrived meanwhile.
                self._sleep(delay)
            with self._state_lock:
                nxt = self._clock() + self.min_interval
                if self._next_allowed is None or nxt > self._next_allowed:
                    self._next_allowed = nxt
        return waited

    def penalize(self) -> float:
        """A 429-style response was seen: push the next-allowed time out for
        every caller. 5 s, doubling on consecutive 429s, capped at 30 s.
        Returns the penalty applied."""
        with self._state_lock:
            self._penalty = self._penalty_initial if self._penalty <= 0 else min(self._penalty * 2, self._penalty_max)
            until = self._clock() + self._penalty
            if self._next_allowed is None or until > self._next_allowed:
                self._next_allowed = until
            return self._penalty

    def note_success(self):
        with self._state_lock:
            self._penalty = 0.0


# ---------------------------------------------------------------------------
# Stage timing (spec/capabilities/batch-performance.md rules 1-3)
# ---------------------------------------------------------------------------
TIMING_STAGES = ("angel_fetch", "limiter_wait", "candle_load", "compute", "db_write", "external")
_timing_ctx = threading.local()


def record_limiter_wait(seconds: float):
    """Attribute time blocked in a rate limiter to the current stock's timer
    (no-op outside a timed stock)."""
    timer = getattr(_timing_ctx, "timer", None)
    if timer is not None and seconds:
        timer.add_limiter_wait(seconds)


class StockTimer:
    """Wall-clock per stage for one stock. Exactly one stage is current at a
    time; time blocked in a limiter is reported under `limiter_wait` and
    excluded from the stage it occurred in. Adds no DB queries and no sleeps."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._start = clock()
        self.stages = {s: 0.0 for s in TIMING_STAGES}
        self._current = None
        self._stage_start = None
        self._wait_in_stage = 0.0
        self.candles_loaded = 0
        self.hist_rows_saved = 0
        self.tail = "off"  # "on" only if the tail-mode load was actually used for this stock
        self.tail_fallback = False  # tail mode enabled but this stock took the full path (too few bars / error)
        self.total = 0.0

    def enter(self, stage: str):
        """Close the current stage (if any) and open `stage`."""
        self._close()
        self._current = stage
        self._stage_start = self._clock()
        self._wait_in_stage = 0.0

    def _close(self):
        if self._current is not None:
            elapsed = self._clock() - self._stage_start
            self.stages[self._current] += max(elapsed - self._wait_in_stage, 0.0)
            self._current = None

    def add_limiter_wait(self, seconds: float):
        self.stages["limiter_wait"] += seconds
        self._wait_in_stage += seconds

    def finish(self):
        self._close()
        self.total = self._clock() - self._start
        return self


def format_stock_timing(symbol: str, status: str, t: StockTimer) -> str:
    s = t.stages
    return (
        f"STOCK_TIMING symbol={symbol} status={status} total={t.total:.2f}s "
        f"angel_fetch={s['angel_fetch']:.2f}s limiter_wait={s['limiter_wait']:.2f}s "
        f"candle_load={s['candle_load']:.2f}s compute={s['compute']:.2f}s "
        f"db_write={s['db_write']:.2f}s external={s['external']:.2f}s "
        f"candles_loaded={t.candles_loaded} hist_rows_saved={t.hist_rows_saved} tail={t.tail}"
    )


def _percentile(sorted_vals, pct: float) -> float:
    """Nearest-rank percentile of an already-sorted list (0.0 if empty)."""
    if not sorted_vals:
        return 0.0
    rank = max(math.ceil(pct / 100.0 * len(sorted_vals)), 1)
    return sorted_vals[min(rank, len(sorted_vals)) - 1]


def format_batch_summary(job: str, wall: float, processed: int, skipped: int, failed: int,
                         rate_limited: int, time_budget_stopped: bool, workers: int,
                         tail_mode: str, timers, commit: str = None) -> str:
    parts = [
        f"BATCH_SUMMARY job={job} wall={wall:.1f}s stocks_processed={processed} skipped={skipped} "
        f"failed={failed} rate_limited={rate_limited} time_budget_stopped={str(bool(time_budget_stopped)).lower()} "
        f"workers={workers} tail_mode={tail_mode} "
        f"tail_stocks={sum(1 for t in timers if t.tail == 'on')} "
        f"tail_fallbacks={sum(1 for t in timers if t.tail_fallback)}"
    ]
    for stage in TIMING_STAGES:
        vals = sorted(t.stages[stage] for t in timers)
        parts.append(
            f"{stage}_sum={sum(vals):.1f}s {stage}_p50={_percentile(vals, 50):.2f}s "
            f"{stage}_p95={_percentile(vals, 95):.2f}s {stage}_max={(vals[-1] if vals else 0.0):.2f}s"
        )
    if commit:
        parts.append(f"commit={commit}")
    return " ".join(parts)


def build_batch_summary_dict(job: str, wall: float, processed: int, skipped: int, failed: int,
                             rate_limited: int, time_budget_stopped: bool, workers: int,
                             tail_mode: str, timers, commit: str = None) -> dict:
    """The BATCH_SUMMARY payload as a JSON-able dict (stored in batch_runs.summary,
    rule 3/32): wall seconds, per-stage sum/p50/p95/max, workers, tail_mode, commit SHA."""
    stages = {}
    for stage in TIMING_STAGES:
        vals = sorted(t.stages[stage] for t in timers)
        stages[stage] = {
            "sum": round(sum(vals), 3), "p50": round(_percentile(vals, 50), 3),
            "p95": round(_percentile(vals, 95), 3), "max": round(vals[-1] if vals else 0.0, 3),
        }
    return {
        "job": job, "wall_seconds": round(wall, 1), "stocks_processed": processed, "skipped": skipped,
        "failed": failed, "rate_limited": rate_limited, "time_budget_stopped": bool(time_budget_stopped),
        "workers": workers, "tail_mode": tail_mode,
        "tail_stocks": sum(1 for t in timers if t.tail == "on"),
        "tail_fallbacks": sum(1 for t in timers if t.tail_fallback),
        "stages": stages, "commit": commit,
    }


@dataclass
class StockAction:
    """What the plan admitted for one stock today. `news` = a /stock news check
    (tier-1 daily / tier-2 cadence); `fund` = the fundamentals bundle (its
    /stock request also serves as the news check)."""
    fund: bool = False
    news: bool = False


@dataclass
class PlanInput:
    symbol: str
    tier: int
    fund_exists: bool
    fund_updated_at: datetime = None
    components_null: bool = True
    last_news_check: datetime = None


@dataclass
class Plan:
    actions: dict = field(default_factory=dict)  # symbol -> StockAction
    planned_cost: int = 0
    tier1_news: int = 0
    fundamentals: int = 0
    tier2_news: int = 0
    fundamentals_due_total: int = 0


def _to_naive_utc(dt):
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _ist_date(dt) -> date:
    """IST calendar date of a datetime (tz-naive values are taken as UTC)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST).date()


def _tier_of(mapping) -> int:
    t = getattr(mapping, "news_tier", None)
    return t if t in (1, 2, 3) else 3


def is_fundamentals_due(fund_exists: bool, updated_at, components_null: bool, now_utc: datetime) -> bool:
    """Due iff no row, OR older than 90 days, OR safety_components IS NULL.
    No weekday / 7-day rule."""
    if not fund_exists or components_null or updated_at is None:
        return True
    return (_to_naive_utc(now_utc) - _to_naive_utc(updated_at)) > timedelta(days=FUNDAMENTALS_REFRESH_DAYS)


def fundamentals_sort_key(p: PlanInput):
    """tier asc, then missing-row / NULL-components first, then updated_at asc,
    then symbol."""
    oldest_group = 0 if (not p.fund_exists or p.components_null) else 1
    upd = _to_naive_utc(p.fund_updated_at) if (p.fund_exists and p.fund_updated_at) else datetime.min
    return (p.tier, oldest_group, upd, p.symbol)


def _news_check_sort_key(p: PlanInput):
    """Oldest last_news_check first (NULL first), then symbol."""
    return (0 if p.last_news_check is None else 1,
            _to_naive_utc(p.last_news_check) if p.last_news_check else datetime.min,
            p.symbol)


def is_tier1_news_due(last_news_check, today: date) -> bool:
    return last_news_check is None or _ist_date(last_news_check) < today


def is_tier2_news_due(last_news_check, today: date) -> bool:
    if last_news_check is None:
        return True
    last = _ist_date(last_news_check)
    return get_trading_days_between(last + timedelta(days=1), today) >= TIER2_NEWS_INTERVAL_TRADING_DAYS


def remaining_trading_days(today: date, cycle_start: date) -> int:
    """NSE trading days from today to the end of the billing cycle, inclusive (min 1)."""
    cycle_end = cycle_start + timedelta(days=INDIANAPI_CYCLE_DAYS - 1)
    return max(1, get_trading_days_between(today, cycle_end))


def compute_daily_allowance(calls_used: int, today: date, cycle_start: date,
                            cap: int = None) -> int:
    """(cap - used) / trading days left in the cycle, never negative and never
    more than INDIANAPI_DAILY_CAP. `cap` defaults to the module setting
    INDIANAPI_MONTHLY_CAP (BATCH_INDIANAPI_CYCLE_CAP), read at call time."""
    cap = INDIANAPI_MONTHLY_CAP if cap is None else cap
    share = max(0, (cap - calls_used) // remaining_trading_days(today, cycle_start))
    return min(share, INDIANAPI_DAILY_CAP)


def build_plan(inputs, allowance, today: date, now_utc: datetime) -> Plan:
    """Decide today's IndianAPI spend, in priority order, each item atomic and
    admitted while the cumulative cost fits `allowance` (None = unlimited):
      1. tier-1 news checks (1 request each)
      2. fundamentals-due stocks, tier then oldest first (6 requests, or 5 when
         the stock's /stock was already admitted in step 1)
      3. tier-2 news checks (1 request each), capped at ceil(tier-2 count / 4),
         excluding stocks already admitted in step 2
    Not admitted = deferral, not failure."""
    plan = Plan()
    budget = float("inf") if allowance is None else allowance
    spent = 0

    def act(sym):
        return plan.actions.setdefault(sym, StockAction())

    # 1. Tier-1 news
    t1 = sorted((p for p in inputs if p.tier == 1 and is_tier1_news_due(p.last_news_check, today)), key=_news_check_sort_key)
    for p in t1:
        if spent + 1 > budget:
            break
        act(p.symbol).news = True
        spent += 1
        plan.tier1_news += 1

    # 2. Fundamentals-due
    due = sorted((p for p in inputs if is_fundamentals_due(p.fund_exists, p.fund_updated_at, p.components_null, now_utc)),
                 key=fundamentals_sort_key)
    plan.fundamentals_due_total = len(due)
    for p in due:
        existing = plan.actions.get(p.symbol)
        cost = FUNDAMENTALS_COST - 1 if (existing is not None and existing.news) else FUNDAMENTALS_COST
        if spent + cost > budget:
            break
        act(p.symbol).fund = True
        spent += cost
        plan.fundamentals += 1

    # 3. Tier-2 news (cap ceil(count/4)), excluding stocks already admitted in step 2
    tier2_all = [p for p in inputs if p.tier == 2]
    tier2_cap = math.ceil(len(tier2_all) / TIER2_NEWS_DAILY_DIVISOR)
    t2 = sorted((p for p in tier2_all
                 if is_tier2_news_due(p.last_news_check, today)
                 and not (p.symbol in plan.actions and plan.actions[p.symbol].fund)),
                key=_news_check_sort_key)
    for p in t2[:tier2_cap]:
        if spent + 1 > budget:
            break
        act(p.symbol).news = True
        spent += 1
        plan.tier2_news += 1

    plan.planned_cost = spent
    return plan


def parse_safety_components(raw):
    """JSON text -> {indicator: score} limited to the known non-price keys, or
    None if NULL/invalid/empty (i.e. no usable components)."""
    if not raw:
        return None
    try:
        obj = json.loads(raw)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    comps = {k: v for k, v in obj.items() if k in NON_PRICE_COMPONENT_KEYS and isinstance(v, (int, float))}
    return comps or None


def build_fresh_fundamentals(stock_data, bundle, df_daily):
    """From a complete successful bundle: banded non-price components, raw
    metrics, and price_at_fetch (the /stock price, else the latest daily close)."""
    components, metrics = compute_nonprice_components(
        bundle["ratios"], stock_data, bundle["quarter"], bundle["yoy"], bundle["balance"], bundle["shareholding"]
    )
    reusable = (stock_data or {}).get("stockDetailsReusableData") or {}
    price = safe_float(reusable.get("price"))
    if not price or price <= 0:
        price = None
        if df_daily is not None and len(df_daily) > 0:
            close = safe_float(df_daily["close"].iloc[-1], 0.0)
            if close > 0:
                price = close
    return {"components": components, "metrics": metrics, "price_at_fetch": price}


_FORCE_LOGIN = object()


@dataclass
class StockSnapshot:
    """Plain, thread-safe copy of the symbol_mapping fields a worker needs
    (spec rule 16): no ORM instance ever crosses threads."""
    stock_symbol: str
    angel_token: str = None
    news_tier: int = 3
    last_news_check: datetime = None
    # Per-job skip decisions (rule 29), made once in run(): which stage(s) this stock needs.
    run_prices: bool = True
    run_news: bool = True


# ---------------------------------------------------------------------------
# Split-job helpers (spec/capabilities/batch-performance.md rules 25-29, 35)
# ---------------------------------------------------------------------------
JOB_COMBINED = "daily_batch"   # the sequential rollback path (scripts/run_daily_batch.py)
FRESH_WINDOW = timedelta(hours=20)  # per-job skip / technical-freshness window (rules 27, 29)
RECENT_CANDLES_LIMIT = 300     # Job B: ORDER BY date DESC LIMIT 300 (rule 8)
RUNNING_HEARTBEAT_POLL_SECONDS = 30.0  # main loop wakes at least this often to heartbeat

PRICES_JOB_TIME_BUDGET_DEFAULT_MIN = 180
NEWS_JOB_TIME_BUDGET_DEFAULT_MIN = 240
NEWS_JOB_MAX_WAIT_DEFAULT_MIN = 120


def _minutes_env(name: str, default: int) -> timedelta:
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return timedelta(minutes=default)
    try:
        val = float(raw)
        if val > 0 and math.isfinite(val):
            return timedelta(minutes=val)
    except ValueError:
        pass
    logger.warning(f"Invalid {name}={raw!r}; using default {default} minutes")
    return timedelta(minutes=default)


def prices_job_time_budget() -> timedelta:
    """PRICES_JOB_TIME_BUDGET_MINUTES (default 180): Job A self-stop."""
    return _minutes_env("PRICES_JOB_TIME_BUDGET_MINUTES", PRICES_JOB_TIME_BUDGET_DEFAULT_MIN)


def news_job_time_budget() -> timedelta:
    """NEWS_JOB_TIME_BUDGET_MINUTES (default 240): Job B self-stop, including its wait for Job A."""
    return _minutes_env("NEWS_JOB_TIME_BUDGET_MINUTES", NEWS_JOB_TIME_BUDGET_DEFAULT_MIN)


def news_job_max_wait() -> timedelta:
    """NEWS_JOB_MAX_WAIT_FOR_PRICES_MINUTES (default 120): Job B's maximum wait for Job A."""
    return _minutes_env("NEWS_JOB_MAX_WAIT_FOR_PRICES_MINUTES", NEWS_JOB_MAX_WAIT_DEFAULT_MIN)


def _technical_newer(technical_at, computed_at) -> bool:
    """True if Job A wrote this stock's technical scores after Job B last finished it (rule 29)."""
    if technical_at is None:
        return False
    if computed_at is None:
        return True
    return _to_naive_utc(technical_at) > _to_naive_utc(computed_at)


def is_fresh(ts, now_utc: datetime, window: timedelta = FRESH_WINDOW) -> bool:
    """True iff `ts` is within `window` of `now_utc` (tz-naive values are taken as UTC)."""
    if ts is None:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts >= now_utc - window


def merge_data_status(technical_status, technical_computed_at, b_status: str, now_utc: datetime) -> str:
    """Rule 27: worst(Job A's technical_status, Job B's outcome), FAILED > RATE_LIMITED > SUCCESS.
    Job A's contribution counts only if technical_computed_at is within 20 h; a stock
    Job A did not process this cycle (stale/NULL) contributes FAILED."""
    if is_fresh(technical_computed_at, now_utc) and technical_status in _STATUS_RANK:
        tech = technical_status
    else:
        tech = "FAILED"
    return _worse_status(b_status, tech)


def build_technical_upsert(symbol: str, tech_scores: dict, technical_status: str, now_utc: datetime):
    """Job A's ONLY write to stock_scores: a keyed upsert of technical_score_*,
    technical_computed_at and technical_status. The ON CONFLICT DO UPDATE set never
    includes safety/sentiment/overall/data_status/computed_at. A brand-new row is
    inserted with computed_at explicitly NULL (so Job B, whose skip check is
    computed_at within 20 h, does not skip it)."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    technical = {
        "technical_score_short": tech_scores["short"],
        "technical_score_medium": tech_scores["medium"],
        "technical_score_long": tech_scores["long"],
        "technical_computed_at": now_utc,
        "technical_status": technical_status,
    }
    return pg_insert(models.StockScore).values(
        stock_symbol=symbol, computed_at=None, **technical
    ).on_conflict_do_update(index_elements=["stock_symbol"], set_=technical)


def assemble_sentiment_scores(raw_articles, now) -> dict:
    """short/medium/long sentiment from cached articles (windows 3/15/30 days),
    with the short->medium fallback (daily-batch-data-refresh.md rule 12): if
    short is 'Not Available' and medium is not, short takes medium's value (the
    identical 15-day-window number). Long is never changed and medium never
    falls back. This is the ONE place the fallback is applied; it runs before
    Overall is computed and before the stock_scores write."""
    scores = {
        "short": compute_timeframe_sentiment(raw_articles, 3, now),
        "medium": compute_timeframe_sentiment(raw_articles, 15, now),
        "long": compute_timeframe_sentiment(raw_articles, 30, now),
    }
    if scores["short"] == "Not Available" and scores["medium"] != "Not Available":
        scores["short"] = scores["medium"]
    return scores


class BatchProcessor:
    def __init__(self, db: Session, session_factory=None):
        # `db` is the MAIN thread's session (planning queries only). Worker
        # threads each get their own session via the thread-local below; the
        # `db` property resolves to whichever belongs to the calling thread.
        self._tls = threading.local()
        self._main_db = db
        self._session_factory = session_factory
        # One lock for shared mutable state (breaker counters/flags, usage
        # counter, run totals). Reentrant: helpers call each other under it.
        self._state_lock = threading.RLock()
        # Serializes Angel One login/re-login (double-checked inside).
        self._angel_login_lock = threading.Lock()
        self.angel_client = AngelOneClient()
        self.indianapi_client = IndianAPIClient()
        self._indianapi_consecutive_failures = 0
        self._indianapi_circuit_open = False
        # Whether the failure that tripped the breaker was a 429 -- decides
        # RATE_LIMITED vs FAILED for stocks skipped because the breaker is open.
        self._indianapi_circuit_opened_by_429 = False
        self._groq_sentiment_consecutive_failures = 0
        self._groq_sentiment_circuit_open = False
        # One limiter for the whole process: >= 1.0 s between any two IndianAPI requests.
        self._indianapi_limiter = IndianAPILimiter()
        # One limiter for every Angel One request (login, backfill pages, candle fetches).
        self._angel_limiter = AngelOneLimiter()
        # Billing-cycle quota counter (mirror of api_usage; authoritative copy is the
        # DB row). _usage_period is the cycle's start date, "YYYY-MM-DD".
        self._usage_period = None
        self._quota_unavailable = False  # key is refusing requests: issue none
        self._run_calls = 0              # requests issued this run (daily cap)
        self._usage_calls = 0
        # Requests reserved (cap-checked + counted in flight) but not yet
        # persisted to api_usage; cap check = calls + inflight (rule 17).
        self._usage_inflight = 0
        self._cap_warned = False
        # Per-stock timers/statuses of this run, for BATCH_SUMMARY.
        self.stock_timers = []
        self.stock_statuses = []
        # Which stage(s) run() executes: JOB_COMBINED (A then B per stock, the
        # run_daily_batch.py rollback path), JOB_PRICES (Job A) or JOB_NEWS (Job B).
        self._job = JOB_COMBINED
        self._time_budget = RUN_TIME_BUDGET
        # Price adjustment (spec/capabilities/price-adjustment.md): an AdjustmentContext attached by
        # the entry points (services.adjustment_stage.prepare_run). None = off: every stock behaves
        # exactly as before (no copy, no cost).
        self.adjustment = None
        # Manual re-score mode (price-adjustment rules 45-50, BATCH_MODE=rescore_pending): set by
        # services.rescore_mode only. Same per-stock path as a normal run, no provider calls.
        self.rescore_mode = False
        # symbol -> final data_status of every stock whose re-score COMMITTED (re-score mode). A stock
        # that raised/rolled back is absent; one that committed with a preserved non-SUCCESS status
        # (previous RATE_LIMITED/FAILED kept on purpose) is present with that status.
        self.rescore_committed = {}

    @property
    def db(self):
        session = getattr(self._tls, "db", None)
        return session if session is not None else self._main_db

    @db.setter
    def db(self, value):
        self._main_db = value

    def _new_session(self):
        if self._session_factory is None:
            from database import SessionLocal  # lazy: needs DATABASE_URL
            self._session_factory = SessionLocal
        return self._session_factory()

    # ---- IndianAPI usage counter / billing-cycle hard stop --------------------
    def _current_period(self) -> str:
        return self._usage_period or datetime.now(IST).date().isoformat()

    def _load_usage(self) -> int:
        """Read the latest billing cycle's counter from api_usage. Rows keyed
        "YYYY-MM" (the old calendar-month scheme) are ignored."""
        row = self.db.query(models.ApiUsage).filter(
            models.ApiUsage.provider == INDIANAPI_PROVIDER,
            models.ApiUsage.period.like("____-__-__"),
        ).order_by(models.ApiUsage.period.desc()).first()
        calls = int(row.calls) if row is not None and row.calls is not None else 0
        period = row.period if row is not None else None
        # Close the read transaction so it does not stay open for the whole run.
        self.db.commit()
        self._usage_period = period
        self._usage_calls = calls
        return calls

    def _is_marked_blocked(self) -> bool:
        row = self.db.query(models.ApiUsage).filter(
            models.ApiUsage.provider == INDIANAPI_BLOCKED_PROVIDER,
            models.ApiUsage.period == self._usage_period,
        ).first()
        self.db.commit()
        return row is not None

    def _mark_blocked(self):
        """Remember that this cycle's key is refusing requests (quota used up or
        plan lapsed), so the next run probes before spending anything."""
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        try:
            stmt = pg_insert(models.ApiUsage).values(
                provider=INDIANAPI_BLOCKED_PROVIDER, period=self._current_period(), calls=1
            ).on_conflict_do_nothing(index_elements=["provider", "period"])
            with self.db.get_bind().begin() as conn:
                conn.execute(stmt)
        except Exception as e:
            logger.error(f"Failed to record blocked IndianAPI state: {e}")

    def _clear_blocked(self):
        self.db.query(models.ApiUsage).filter(
            models.ApiUsage.provider == INDIANAPI_BLOCKED_PROVIDER,
            models.ApiUsage.period == self._usage_period,
        ).delete(synchronize_session=False)
        self.db.commit()

    def _probe_indianapi(self) -> str:
        """One request to see whether the key works: "ok", "refused" (429) or
        "error". Counted only when it succeeds."""
        try:
            self._indianapi_limiter.wait()
            self.indianapi_client.get_stock_details(INDIANAPI_PROBE_SYMBOL)
            return "ok"
        except httpx.HTTPStatusError as e:
            return "refused" if e.response.status_code == 429 else "error"
        except Exception as e:
            logger.error(f"IndianAPI probe failed: {e}")
            return "error"

    def _resolve_cycle(self, today: date) -> int:
        """Load the current billing cycle, starting a new one once a renewal is
        confirmed by a working request. Handles a late (or early) renewal: the
        cycle begins the day the key actually works. Returns calls used."""
        calls = self._load_usage()
        self._quota_unavailable = False
        first_ever = self._usage_period is None
        cycle_over = (not first_ever and
                      today >= date.fromisoformat(self._usage_period) + timedelta(days=INDIANAPI_CYCLE_DAYS))
        exhausted = not first_ever and calls >= INDIANAPI_MONTHLY_CAP
        blocked = not first_ever and self._is_marked_blocked()
        if not (first_ever or cycle_over or exhausted or blocked):
            return calls

        outcome = self._probe_indianapi()
        # A working key starts a new cycle if the old one ran out its days or its
        # quota. A block inside a live cycle that simply clears keeps the count.
        if outcome == "ok" and (first_ever or cycle_over or exhausted):
            self._usage_period = today.isoformat()
            self._usage_calls = self._persist_usage_increment(self._usage_period)
            logger.info(f"IndianAPI key is working: new billing cycle starts {self._usage_period}.")
        elif outcome == "ok":
            self._clear_blocked()
            logger.info("IndianAPI key is working again within the current cycle.")
        elif outcome == "refused" or cycle_over or exhausted or blocked:
            self._quota_unavailable = True
            self._usage_period = self._usage_period or today.isoformat()
            logger.warning(
                "IndianAPI is refusing requests (quota used up or plan not renewed) -- "
                "skipping news and fundamentals this run; will check again next run."
            )
        return self._usage_calls

    def _persist_usage_increment(self, period: str):
        """Atomic upsert (+1) committed on its own connection, independent of
        the per-stock session transaction, so a later rollback or process kill
        cannot lose a counted request. Returns the new count."""
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        stmt = pg_insert(models.ApiUsage).values(
            provider=INDIANAPI_PROVIDER, period=period, calls=1
        ).on_conflict_do_update(
            index_elements=["provider", "period"],
            set_={"calls": models.ApiUsage.calls + 1},
        ).returning(models.ApiUsage.calls)
        with self.db.get_bind().begin() as conn:
            return int(conn.execute(stmt).scalar())

    def _record_indianapi_request(self):
        """Persist the +1 for a request that was reserved in _indianapi_call and
        release the reservation. Durable upsert runs on its own connection,
        outside the state lock (it does network I/O)."""
        period = self._current_period()
        persisted = None
        try:
            persisted = self._persist_usage_increment(period)
        except Exception as e:
            # Never let a counter-write problem take down the run; keep counting locally.
            logger.error(f"Failed to persist api_usage increment ({period}): {e}")
        with self._state_lock:
            self._usage_period = period
            self._usage_inflight = max(self._usage_inflight - 1, 0)
            if persisted is None:
                self._usage_calls += 1
            else:
                # max(): concurrent workers' DB results can arrive out of order.
                self._usage_calls = max(self._usage_calls, persisted)

    def _monthly_cap_reached(self) -> bool:
        with self._state_lock:
            if self._quota_unavailable or self._run_calls >= INDIANAPI_DAILY_CAP:
                return True
            return (self._usage_calls + self._usage_inflight) >= INDIANAPI_MONTHLY_CAP

    def _indianapi_call(self, symbol: str, method_name: str):
        """One IndianAPI request through the cap check, circuit breaker and
        shared 1 req/s limiter. Every request actually issued is counted exactly
        once (success, 429, error, timeout), with no automatic retry. The cap
        check and the reservation (count in flight) happen together under the
        state lock, so concurrent workers can never overshoot the cap.
        Returns (data, None) on success or (None, "RATE_LIMITED"|"FAILED")."""
        with self._state_lock:
            if self._monthly_cap_reached():
                warn = not self._cap_warned
                self._cap_warned = True
                blocked = ("RATE_LIMITED", warn, self._usage_calls)
            elif self._indianapi_circuit_open:
                blocked = ("RATE_LIMITED" if self._indianapi_circuit_opened_by_429 else "FAILED", False, 0)
            else:
                blocked = None
                self._usage_inflight += 1  # reserve before the request is issued
                self._run_calls += 1
        if blocked is not None:
            if blocked[1]:
                logger.warning(
                    f"IndianAPI budget unavailable ({blocked[2]}/{INDIANAPI_MONTHLY_CAP} this cycle, "
                    f"{self._run_calls}/{INDIANAPI_DAILY_CAP} this run) -- "
                    f"no further IndianAPI requests this run."
                )
            return None, blocked[0]  # cap block is not a failure: breaker count untouched

        data = None
        error = None
        try:
            record_limiter_wait(self._indianapi_limiter.wait())
            data = getattr(self.indianapi_client, method_name)(symbol)
        except Exception as e:  # httpx.HTTPStatusError, timeouts, bad JSON, ...
            error = e
        self._record_indianapi_request()

        if error is None:
            with self._state_lock:
                self._indianapi_consecutive_failures = 0
            return data, None
        if isinstance(error, httpx.HTTPStatusError) and error.response.status_code == 429:
            logger.warning(f"IndianAPI rate limit hit (429) for {symbol} ({method_name})")
            self._note_indianapi_failure(symbol, rate_limited=True)
            return None, "RATE_LIMITED"
        if isinstance(error, httpx.HTTPStatusError):
            logger.error(f"IndianAPI HTTP error {error.response.status_code} for {symbol} ({method_name})")
        else:
            logger.error(f"IndianAPI error for {symbol} ({method_name}): {error}")
        self._note_indianapi_failure(symbol)
        return None, "FAILED"

    def _fetch_fundamentals_bundle(self, symbol: str):
        """The 5 historical_stats requests (the /stock request is made by the
        caller), issued sequentially. All-or-nothing: on the first failure the
        remaining requests are NOT issued. Returns (bundle, None) or
        (None, status)."""
        bundle = {}
        for key, method_name in FUNDAMENTALS_ENDPOINTS:
            data, call_status = self._indianapi_call(symbol, method_name)
            if call_status is not None:
                return None, call_status
            bundle[key] = data
        return bundle, None

    def _note_indianapi_failure(self, symbol: str, rate_limited: bool = False):
        with self._state_lock:
            self._indianapi_consecutive_failures += 1
            opened_now = (not self._indianapi_circuit_open
                          and self._indianapi_consecutive_failures >= CIRCUIT_BREAKER_THRESHOLD)
            if opened_now:
                self._indianapi_circuit_open = True
                self._indianapi_circuit_opened_by_429 = rate_limited
            failures = self._indianapi_consecutive_failures
        if opened_now and rate_limited:
            self._mark_blocked()
        if opened_now:  # exactly once, however many workers fail concurrently
            logger.error(
                f"IndianAPI failed/rate-limited {failures} times in a row "
                f"(latest: {symbol}) -- disabling fundamentals+news fetching for the rest of this run."
            )

    def _note_groq_sentiment_failure(self, symbol: str):
        with self._state_lock:
            self._groq_sentiment_consecutive_failures += 1
            opened_now = (not self._groq_sentiment_circuit_open
                          and self._groq_sentiment_consecutive_failures >= CIRCUIT_BREAKER_THRESHOLD)
            if opened_now:
                self._groq_sentiment_circuit_open = True
            failures = self._groq_sentiment_consecutive_failures
        if opened_now:
            logger.error(
                f"Groq sentiment scoring failed {failures} times in a row "
                f"(latest: {symbol}) -- disabling escalated sentiment scoring for the rest of this run "
                f"(FinVADER's own score is still used for ambiguous/disagreement cases when this is open)."
            )

    def _angel_login(self, stale_token=_FORCE_LOGIN):
        """Angel One login/TOTP, paced by the shared limiter and serialized by
        one lock with a re-check inside it (spec rule 18): if another worker
        already refreshed the token (current token present and different from
        the `stale_token` this caller saw fail), reuse it instead of logging in
        again. stale_token=None means "no token yet"; the default (no argument)
        forces a login."""
        with self._angel_login_lock:
            if stale_token is not _FORCE_LOGIN:
                current = self.angel_client.jwt_token
                if current and current != stale_token:
                    return
            record_limiter_wait(self._angel_limiter.wait())
            self.angel_client.login()

    def _angel_candle_request(self, token, interval, from_date, to_date):
        """One getCandleData HTTP request, paced by the shared limiter."""
        record_limiter_wait(self._angel_limiter.wait())
        return self.angel_client.get_historical_candles(
            symboltoken=token,
            interval=interval,
            from_date=from_date,
            to_date=to_date
        )

    @retry(
        wait=wait_exponential(multiplier=1, min=2, max=10),
        stop=stop_after_attempt(5),
        retry=retry_if_exception_type((httpx.HTTPError, RateLimitException)),
        after=handle_httpx_errors
    )
    def fetch_angel_candles(self, token, interval, from_date, to_date):
        token_used = self.angel_client.jwt_token  # the token this request will carry
        res = self._angel_candle_request(token, interval, from_date, to_date)

        # Check if the token has expired
        if isinstance(res, dict) and (res.get('errorCode') == 'AG8001' or res.get('message') == 'Invalid Token'):
            logger.warning("Angel One session token expired (AG8001). Re-authenticating...")
            self._angel_login(stale_token=token_used)  # no-op if a peer already refreshed it
            # Retry request once
            res = self._angel_candle_request(token, interval, from_date, to_date)

        if not res or not res.get('status'):
            msg = str(res.get('message', '')) if res else 'Empty response'
            if res and ("Too Many Requests" in str(res) or "403" in msg or "429" in msg or res.get('errorcode') == 'AB1010'):
                # Pause every caller, not just this retry (spec rule 6).
                penalty = self._angel_limiter.penalize()
                logger.warning(f"Angel One rate limit: pausing all Angel requests for {penalty:.0f}s")
                raise RateLimitException(f"Angel One Rate Limit Hit: {msg}")
            logger.error(f"Angel One Error: {res}")
            return None
        self._angel_limiter.note_success()
        return res.get('data')


    @retry(
        wait=wait_exponential(multiplier=1, min=2, max=10),
        stop=stop_after_attempt(3),
        retry=retry_if_exception_type(Exception),
        after=handle_httpx_errors
    )
    def _groq_score_article(self, company_name: str, text: str):
        """Returns a -1..1 polarity, or None if Groq judges the article not
        actually relevant (a second opinion beyond our own pre-filter -- only
        reached for FinVADER's ambiguous/disagreement cases, so the extra
        reasoning cost is paid on a small fraction of articles, not all of
        them)."""
        client = get_groq_client()
        user_prompt = f"Company: {company_name}\nArticle: {text[:4000]}"
        completion = client.chat.completions.create(
            model="openai/gpt-oss-120b",
            messages=[
                {"role": "system", "content": GROQ_SENTIMENT_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.2,
            max_tokens=800,
            response_format={"type": "json_object"},
        )
        result = json.loads(completion.choices[0].message.content)
        if not result.get("relevant", True):
            return None
        return safe_float(result.get("score"), 0.0) / 100.0

    def score_sentiment(self, mapping_symbol: str, company_name: str, text: str):
        """FinVADER (free, in-process, no memory/hosting risk -- VADER's
        engine plus the Apache-2.0/CC-BY-licensed SentiBignomics and Henry's
        earnings-press-release lexicons) scores every article. Escalates to
        a real Groq call only when FinVADER's own signal can't be trusted:
        either its combined score is too close to zero, or its two component
        lexicons meaningfully disagree with each other (both are real,
        empirically-observed failure modes -- see the module-level comment
        on the threshold constants). Returns a -1..1 polarity, or None if the
        article should be skipped entirely (Groq's relevance check caught
        something our own pre-filter didn't).
        """
        combined = finvader(text, use_sentibignomics=True, use_henry=True, indicator="compound")
        senti_only = finvader(text, use_sentibignomics=True, use_henry=False, indicator="compound")
        henry_only = finvader(text, use_sentibignomics=False, use_henry=True, indicator="compound")

        ambiguous = abs(combined) < FINVADER_AMBIGUOUS_THRESHOLD
        disagree = (senti_only * henry_only < 0) or (abs(senti_only - henry_only) > FINVADER_DISAGREEMENT_THRESHOLD)

        if (not ambiguous and not disagree) or self._groq_sentiment_circuit_open:
            return combined

        try:
            groq_score = self._groq_score_article(company_name, text)
            with self._state_lock:
                self._groq_sentiment_consecutive_failures = 0
            return groq_score
        except Exception as e:
            logger.warning(f"Groq escalation failed for {mapping_symbol}, falling back to FinVADER: {e}")
            self._note_groq_sentiment_failure(mapping_symbol)
            return combined

    def _get_news_scorer(self):
        """One AI news scorer per processor (shared rate limiter across worker threads, N11)."""
        scorer = getattr(self, "_news_scorer", None)
        if scorer is None:
            with self._state_lock:
                scorer = getattr(self, "_news_scorer", None)
                if scorer is None:
                    scorer = news_sentiment.NewsSentimentScorer()
                    self._news_scorer = scorer
        return scorer

    def retry_unscored_news(self, max_rows: int = None, now: datetime = None) -> dict:
        """N10: with SENTIMENT_AI_ENABLED on, score up to SENTIMENT_RETRY_PER_RUN stored rows of the last 30 days whose
        sentiment_version is NULL, oldest first, through the N11 limiter. Groq calls only (no IndianAPI request).
        A failed or invalid row stays NULL and is retried next run; a rate-limit stop ends the pass. Commits per row.
        Logs counts only."""
        stats = {"examined": 0, "scored": 0, "not_relevant": 0, "unscored": 0, "rate_limited": 0}
        if not news_sentiment.ai_enabled():
            return stats
        limit = news_sentiment.retry_per_run() if max_rows is None else max_rows
        if limit <= 0:
            return stats
        now = now or datetime.now(timezone.utc)
        N, M = models.StockNews, models.SymbolMapping
        rows = (self.db.query(N.id, N.stock_symbol, N.headline, N.full_text, N.summary, M.company_name)
                .outerjoin(M, M.stock_symbol == N.stock_symbol)
                .filter(N.sentiment_version.is_(None), N.article_date >= now - timedelta(days=30))
                .order_by(N.article_date.asc(), N.id.asc()).limit(limit).all())
        scorer = self._get_news_scorer()
        for row_id, symbol, headline, full_text, summary, company_name in rows:
            stats["examined"] += 1
            res = scorer.score(symbol, company_name or symbol, headline or "",
                               news_sentiment.choose_body(full_text, summary), ref=str(row_id))
            if res.status == "rate_limited":
                stats["rate_limited"] = 1
                break
            if res.status != "ok":
                stats["unscored"] += 1
                continue
            try:
                self.db.query(N).filter(N.id == row_id, N.sentiment_version.is_(None)).update(
                    news_sentiment.columns_for(res, datetime.now(timezone.utc)), synchronize_session=False)
                self.db.commit()
            except Exception as e:  # noqa: BLE001
                logger.error(f"sentiment retry: row {row_id} write failed: {type(e).__name__}")
                self.db.rollback()
                stats["unscored"] += 1
                continue
            stats["not_relevant" if res.relevance == "not_relevant" else "scored"] += 1
        logger.info("SENTIMENT_RETRY " + " ".join(f"{k}={v}" for k, v in stats.items()))
        return stats

    def process_stock(self, mapping: models.SymbolMapping, action: "StockAction" = None):
        """Process one stock with per-stage timing. Emits one STOCK_TIMING line
        (also when the stock raises, with status=FAILED), records the timer on
        self.stock_timers for the BATCH_SUMMARY, and returns the stock's
        data_status."""
        timer = StockTimer()
        _timing_ctx.timer = timer
        # Read before the try: after a failed DB transaction, touching an expired
        # ORM attribute in the finally could raise and mask the real error.
        symbol = mapping.stock_symbol
        status = "FAILED"  # replaced on normal return; stays FAILED if it raises
        try:
            status = self._process_stock_impl(mapping, action, timer)
            return status
        finally:
            _timing_ctx.timer = None
            timer.finish()
            with self._state_lock:
                self.stock_timers.append(timer)
                self.stock_statuses.append(status)
            logger.info(format_stock_timing(symbol, status, timer))

    def _process_stock_impl(self, mapping, action: "StockAction", timer: "StockTimer"):
        """Dispatch to the per-job stage(s) (spec/capabilities/batch-performance.md
        rules 25-26, 29, 35). Job A runs only the prices+technical stage, Job B only
        the news+safety stage; the combined rollback path (run_daily_batch.py) runs
        A's stage then B's stage for the same stock, B reading the technical scores
        A just committed -- exactly what two separate jobs do. `run_prices` /
        `run_news` are the per-job skip decisions made in run() (rule 29)."""
        logger.info(f"Processing {mapping.stock_symbol}...")
        if self.rescore_mode:
            return self._rescore_stock(mapping, timer)
        job = self._job
        run_a = job in (JOB_COMBINED, JOB_PRICES) and getattr(mapping, "run_prices", True)
        run_b = job in (JOB_COMBINED, JOB_NEWS) and getattr(mapping, "run_news", True)
        status = "SUCCESS"
        if run_a:
            status = self._stage_prices_technical(mapping, timer)
        if run_b:
            status = self._stage_news_safety(mapping, action, timer)
        return status

    def _rescore_stock(self, mapping, timer: "StockTimer"):
        """Re-score mode (rules 45-50): Job A's stage (full-history technical re-score on the
        adjusted series, indicators, atomic restatement, rescored_at) THEN Job B's stage with an
        empty StockAction (no news, no IndianAPI request: Safety from the stored components and
        freshly computed price-driven parts, Sentiment from cached stock_news, Overall via
        compute_overall_score, computed_at set), all in ONE transaction. Any exception rolls the
        whole stock back and it stays pending."""
        session = self.db
        symbol = mapping.stock_symbol
        with adjustment_stage.atomic_session(session):
            self._stage_prices_technical(mapping, timer)
            status = self._stage_news_safety(mapping, StockAction(), timer)
        # Checked BEFORE the commit: a stock that is still pending (e.g. no candles) raises here, the
        # worker rolls the whole transaction back and nothing (zeros included) is committed.
        if symbol in {r.stock_symbol for r in self.adjustment.pending_applied()}:
            raise RuntimeError(f"{symbol} is still pending after the re-score (no candles?)")
        session.commit()
        self.rescore_committed[symbol] = status
        return status

    def _evaluate_adjustment(self, symbol: str):
        """Re-evaluate this stock's NSE corporate actions against its stored candles
        (price-adjustment rules 10, 20, 27). Returns (StockOutcome, full candle rows or None).
        Only stocks that have NSE rows pay for a full-history load; the rows are reused by the
        full-history technical path below when that path is taken."""
        adj = self.adjustment
        if not adj.has_nse_rows(symbol):
            return adjustment_stage.StockOutcome(), None
        rows = tail_mode.load_candle_rows(self.db, models, symbol)
        outcome = adj.evaluate_stock_actions(
            self.db, symbol, price_adjustment.candles_to_ist_frame(rows), datetime.now(timezone.utc))
        return outcome, rows

    # ======================================================================
    # Job A stage: Prices (Angel One) + Technical (rules 25, 29)
    # ======================================================================
    def _stage_prices_technical(self, mapping, timer: "StockTimer"):
        """Candles (Angel One) + tail Technical compute + historical_scores /
        indicator_values saves, then writes ONLY technical_score_*,
        technical_computed_at and technical_status to stock_scores (never
        safety/sentiment/overall/data_status/computed_at). Returns the stock's
        Angel One outcome (the technical_status). Needs no IndianAPI/Groq."""
        data_status = "SUCCESS"

        # 1. Fetch/Update Daily Candle Data in Database Cache
        timer.enter("angel_fetch")
        if not self.angel_client.jwt_token and not self.rescore_mode:
            self._angel_login(stale_token=None)  # serialized + double-checked

        now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
        
        # Check if we already have daily candles in Supabase for this stock
        max_candle = self.db.query(models.StockCandle).filter(
            models.StockCandle.stock_symbol == mapping.stock_symbol,
            models.StockCandle.timeframe == 'D'
        ).order_by(models.StockCandle.date.desc()).first()

        # Get existing dates from the DB
        # Tail mode (rule 8): existence checks are limited to the fetch window
        # (the incremental fetch starts at the last stored candle) instead of
        # loading every stored date; a stock with no candles has none to load.
        use_tail = tail_mode.tail_mode_enabled()
        if use_tail and not max_candle:
            existing_dates = set()
        else:
            existing_q = self.db.query(models.StockCandle.date).filter(
                models.StockCandle.stock_symbol == mapping.stock_symbol,
                models.StockCandle.timeframe == 'D'
            )
            if use_tail:
                existing_q = existing_q.filter(models.StockCandle.date >= max_candle.date - timedelta(days=10))
            existing_dates = {to_utc_naive(c[0]) for c in existing_q.all()}

        try:
            if not max_candle:
                if self.rescore_mode and not self.angel_client.jwt_token:
                    self._angel_login(stale_token=None)   # re-score mode: only a stock with NO candles needs Angel One
                logger.info(f"Performing exhaustive historical backfill for {mapping.stock_symbol}...")
                current_to_date = now
                total_candles_fetched = 0
                
                while True:
                    to_date_str = current_to_date.strftime("%Y-%m-%d %H:%M")
                    # Go back 1999 days (~5.5 years)
                    from_date_obj = current_to_date - timedelta(days=1999)
                    from_date_str = from_date_obj.strftime("%Y-%m-%d %H:%M")
                    
                    logger.info(f"Fetching candles from {from_date_str} to {to_date_str}...")
                    daily_data = self.fetch_angel_candles(mapping.angel_token, "ONE_DAY", from_date_str, to_date_str)
                    
                    if not daily_data or len(daily_data) == 0:
                        logger.info("No more candles returned by API. Backfill complete.")
                        break
                        
                    logger.info(f"Fetched {len(daily_data)} candles.")
                    
                    # Bulk insert this batch using the O(1) set check
                    new_candles = []
                    for c in daily_data:
                        dt = parse_date(c[0])
                        dt_utc = to_utc_naive(dt)
                        if dt_utc not in existing_dates:
                            try:
                                o_val = safe_float(c[1])
                                h_val = safe_float(c[2])
                                l_val = safe_float(c[3])
                                cl_val = safe_float(c[4])
                                v_val = safe_float(c[5])
                                validate_candle_sanity(mapping.stock_symbol, dt, o_val, h_val, l_val, cl_val, v_val)
                                db_candle = models.StockCandle(
                                    stock_symbol=mapping.stock_symbol,
                                    timeframe='D',
                                    date=dt,
                                    open=o_val,
                                    high=h_val,
                                    low=l_val,
                                    close=cl_val,
                                    volume=v_val
                                )
                                new_candles.append(db_candle)
                                existing_dates.add(dt_utc)
                            except ValueError as ve:
                                logger.error(ve)
                    
                    if new_candles:
                        self.db.bulk_save_objects(new_candles)
                        self.db.commit()
                        
                    total_candles_fetched += len(daily_data)
                    
                    # Determine the earliest date in the fetched batch
                    earliest_date_str = daily_data[0][0]
                    earliest_date = parse_date(earliest_date_str)
                    
                    if earliest_date >= current_to_date or len(daily_data) < 10:
                        break
                        
                    current_to_date = earliest_date - timedelta(days=1)
                    
                logger.info(f"Finished backfill. Total candles fetched/processed: {total_candles_fetched}")
            else:
                # Incremental update: check missing trading days
                last_date = max_candle.date
                last_date_obj = last_date.date() if hasattr(last_date, 'date') else last_date
                today_obj = now.date()
                
                # Check how many trading days are missing (from day after last_date to today)
                missing_trading_days = get_trading_days_between(last_date_obj + timedelta(days=1), today_obj)
                
                # We always want to fetch at least to update today's candle (if it's a trading day) or yesterday's
                # But if missing_trading_days == 0 and last_date_obj is not less than today, we can skip.
                # Actually, if missing is 0 and last_date is today or in the future, skip.
                if self.rescore_mode:
                    recent_data = []   # re-score mode never fetches candles for a stock that has some
                elif missing_trading_days == 0 and last_date_obj >= today_obj:
                    logger.info(f"No new trading days for {mapping.stock_symbol} since {last_date_obj}. Skipping incremental fetch.")
                    recent_data = []
                else:
                    # Format dates (overlap by starting from last_date to overwrite today's/yesterday's candle in case it was incomplete)
                    from_date_str = last_date.strftime("%Y-%m-%d %H:%M")
                    to_date_str = now.strftime("%Y-%m-%d %H:%M")
                    
                    logger.info(f"Fetching incremental candles (Missing trading days: {missing_trading_days}) from {from_date_str} to {to_date_str}...")
                    recent_data = self.fetch_angel_candles(mapping.angel_token, "ONE_DAY", from_date_str, to_date_str)
                
                if recent_data:
                    # Optimized batch upsert for incremental candles
                    recent_dates = [parse_date(c[0]) for c in recent_data]
                    existing_candles_recent = self.db.query(models.StockCandle).filter(
                        models.StockCandle.stock_symbol == mapping.stock_symbol,
                        models.StockCandle.timeframe == 'D',
                        models.StockCandle.date.in_(recent_dates)
                    ).all()
                    existing_map = {to_utc_naive(ec.date): ec for ec in existing_candles_recent}
                    
                    new_count = 0
                    updated_count = 0
                    for c in recent_data:
                        dt = parse_date(c[0])
                        dt_utc = to_utc_naive(dt)
                        exists = existing_map.get(dt_utc)
                        
                        if not exists:
                            try:
                                o_val = safe_float(c[1])
                                h_val = safe_float(c[2])
                                l_val = safe_float(c[3])
                                cl_val = safe_float(c[4])
                                v_val = safe_float(c[5])
                                validate_candle_sanity(mapping.stock_symbol, dt, o_val, h_val, l_val, cl_val, v_val)
                                db_candle = models.StockCandle(
                                    stock_symbol=mapping.stock_symbol,
                                    timeframe='D',
                                    date=dt,
                                    open=o_val,
                                    high=h_val,
                                    low=l_val,
                                    close=cl_val,
                                    volume=v_val
                                )
                                self.db.add(db_candle)
                                new_count += 1
                                existing_dates.add(dt_utc)
                            except ValueError as ve:
                                logger.error(ve)
                        else:
                            try:
                                o_val = safe_float(c[1])
                                h_val = safe_float(c[2])
                                l_val = safe_float(c[3])
                                cl_val = safe_float(c[4])
                                v_val = safe_float(c[5])
                                validate_candle_sanity(mapping.stock_symbol, dt, o_val, h_val, l_val, cl_val, v_val)
                                exists.open = o_val
                                exists.high = h_val
                                exists.low = l_val
                                exists.close = cl_val
                                exists.volume = v_val
                                updated_count += 1
                            except ValueError as ve:
                                logger.error(ve)
                    self.db.commit()
                    logger.info(f"Incremental update complete: added {new_count}, updated {updated_count} candles.")
        except RateLimitException as re:
            data_status = "RATE_LIMITED"
            logger.warning(f"Angel One rate limit exception for {mapping.stock_symbol}: {re}")
            self.db.rollback()
        except Exception as e:
            data_status = "FAILED"
            logger.error(f"Angel One candle fetch failed for {mapping.stock_symbol}: {e}")
            # Without this, a DB-level error here (e.g. a failed INSERT) leaves the
            # session's transaction aborted -- every subsequent query in this same
            # process_stock call (starting with db_candles just below) would raise
            # "current transaction is aborted" instead of the real error.
            self.db.rollback()

        # Price adjustment: re-evaluate this stock's corporate actions on the stored candles just
        # refreshed. A stock with an applied group (or a pending re-score) takes the full-history
        # path on the adjusted series (rule 17); everything else is untouched.
        adj = self.adjustment
        adj_out, adj_full_rows = None, None
        if adj is not None:
            timer.enter("candle_load")
            adj_out, adj_full_rows = self._evaluate_adjustment(mapping.stock_symbol)
        force_full = adj_out is not None and adj_out.full_history
        restate = adj_out is not None and adj_out.pending

        # Affected-from boundary: last stored candle date BEFORE this run's fetch,
        # minus a 5-day buffer. None for a stock that had no candles (first-ever
        # backfill -> full path, all historical scores inserted).
        affected_from_date = None
        if max_candle:
            affected_from_date = last_date - timedelta(days=5)

        # Load daily candles to build weekly/monthly and compute scores.
        # Tail mode (spec rules 7-10): only the daily tail from tail_start, weekly
        # resampled from it, monthly aggregated in Postgres from the full history.
        # Full history is kept for the first-ever backfill, BATCH_TAIL_MODE=off, a
        # history that already fits inside the window, and as the fallback if the
        # tail load/aggregation errors.
        timer.enter("candle_load")
        symbol_ = mapping.stock_symbol
        candle_rows = None
        monthly_rows = None
        if use_tail and force_full:
            logger.info(f"{symbol_} has an applied corporate-action adjustment or a pending re-score; using full history on the adjusted series.")
            timer.tail_fallback = True
        if use_tail and affected_from_date is not None and not force_full:
            try:
                tail_start = tail_mode.compute_tail_start(affected_from_date, tail_mode.tail_years())
                if tail_mode.has_candles_before(self.db, models, symbol_, tail_start):
                    candle_rows = tail_mode.load_candle_rows(self.db, models, symbol_, since=tail_start)
                    if not tail_mode.tail_has_enough_bars(candle_rows) or tail_mode.tail_is_ill_conditioned(candle_rows):
                        # Window holds too few weekly bars to warm up (long data gap /
                        # sparse stock): the requirement is a bar count, not calendar time.
                        logger.info(f"Tail window for {symbol_} is ill-conditioned or has too few weekly bars; using full history.")
                        timer.tail_fallback = True
                        candle_rows = None
                    else:
                        monthly_rows = tail_mode.load_monthly_rows(self.db, symbol_)
                        if not candle_rows or not monthly_rows:
                            candle_rows, monthly_rows = None, None
                            timer.tail_fallback = True
                        else:
                            timer.tail = "on"
            except Exception as e:
                logger.warning(f"Tail-mode candle load failed for {symbol_}, falling back to full history: {e}")
                self.db.rollback()
                candle_rows, monthly_rows = None, None
                timer.tail_fallback = True
                timer.tail = "off"
        if candle_rows is None:
            candle_rows = adj_full_rows if adj_full_rows is not None else tail_mode.load_candle_rows(self.db, models, symbol_)
        if adj_out is not None and adj_out.applied:
            candle_rows = price_adjustment.adjust_candle_rows(candle_rows, adj_out.applied)
        if adj is not None and candle_rows and not adj.has_nse_rows(symbol_):
            # Advisory: the detector must never fail scoring. (evaluate_stock_actions, for stocks
            # that have NSE rows, keeps the per-stock rollback + FAILED behaviour.)
            try:
                adj.detect_only(self.db, symbol_, price_adjustment.candles_to_ist_frame(candle_rows), datetime.now(timezone.utc))
            except Exception as detect_err:
                self.db.rollback()
                logger.error(f"Unexplained-move detection failed for {symbol_} ({type(detect_err).__name__}); scoring continues.")

        restated = False
        if not candle_rows:
            logger.warning(f"No candle data available in DB for {mapping.stock_symbol}, skipping technicals.")
            tech_scores = {"short": 0.0, "medium": 0.0, "long": 0.0}
            df_daily = None
        else:
            timer.candles_loaded = len(candle_rows)
            timer.enter("compute")
            df_daily, df_weekly, df_monthly = tail_mode.build_frames(candle_rows, monthly_rows)

            # Compute historical scores
            logger.info(f"Computing historical technical scores for {mapping.stock_symbol}...")
            hist_scores, all_indicators = compute_historical_technical_scores(df_daily, df_weekly, df_monthly)
            
            if restate:
                # Rules 30-32: archive-then-update restatement of this stock's history and indicator
                # values. NOT committed here: committed below together with the technical score
                # write and rescored_at, so any failure rolls it all back and the stock stays pending.
                timer.enter("db_write")
                rr = adjustment_stage.restate_stock(
                    self.db, adj.store, mapping.stock_symbol, hist_scores, all_indicators,
                    adj_out.pending_ids, datetime.now(timezone.utc))
                restated = True
                timer.hist_rows_saved = rr.inserted
                logger.info(f"Restated {mapping.stock_symbol}: archived={rr.archived} updated={rr.updated} "
                            f"inserted={rr.inserted} indicators_changed={rr.indicators_changed}.")
            else:
                # Write/Upsert historical scores in database (Optimized via single query map lookup)
                logger.info(f"Saving historical score records to database...")
            
                # To avoid overwriting thousands of unchanged historical scores over WAN on every run,
                # we only upsert scores starting from our incremental fetch boundary (minus a 5-day buffer).
                timer.enter("db_write")
                existing_scores_q = self.db.query(models.StockHistoricalScore).filter(
                    models.StockHistoricalScore.stock_symbol == mapping.stock_symbol
                )
                if use_tail and affected_from_date is not None:
                    # Only dates >= affected_from are ever candidates for saving.
                    existing_scores_q = existing_scores_q.filter(models.StockHistoricalScore.date >= affected_from_date)
                existing_scores = existing_scores_q.all()
                existing_score_map = {to_utc_naive(es.date): es for es in existing_scores}
            
                score_inserts = []
                saved_count = 0
                for hs in hist_scores:
                    # Skip saving if it's before the affected date range
                    if affected_from_date and hs['date'] < affected_from_date:
                        continue

                    hs_date_utc = to_utc_naive(hs['date'])

                    # Append-only (spec/capabilities/impulse-analyzer.md: "Requires
                    # stock_historical_scores to be dated, append-only history" --
                    # shared with the chatbot's planned backtest tool). A date's
                    # score is computed once and frozen; silently revising it on a
                    # later run would let a trade's Impulse-Analyzer verdict flip
                    # with no trade activity involved. Skip dates that already
                    # have a row instead of updating them in place.
                    if hs_date_utc in existing_score_map:
                        continue

                    db_hist_score = models.StockHistoricalScore(
                        stock_symbol=mapping.stock_symbol,
                        date=hs['date'],
                        technical_score_short=hs['short'],
                        technical_score_medium=hs['medium'],
                        technical_score_long=hs['long']
                    )
                    score_inserts.append(db_hist_score)
                    saved_count += 1

                if score_inserts:
                    self.db.bulk_save_objects(score_inserts)
                self.db.commit()
                timer.hist_rows_saved = saved_count
                logger.info(f"Saved {saved_count} new historical scores for {mapping.stock_symbol}.")
            
                # --- Save Raw Indicator Values ---
                logger.info(f"Saving exact indicator values to database...")
            
                # Get existing indicators to update instead of insert (prevent duplicate errors)
                # Only pull for the affected dates to save memory
                existing_inds_query = self.db.query(models.StockIndicatorValue).filter(
                    models.StockIndicatorValue.stock_symbol == mapping.stock_symbol
                )
                if affected_from_date:
                    existing_inds_query = existing_inds_query.filter(models.StockIndicatorValue.date >= affected_from_date)
            
                existing_inds = existing_inds_query.all()
            
                # Map: (date_utc, timeframe) -> db_record
                existing_inds_map = {(to_utc_naive(ei.date), ei.timeframe): ei for ei in existing_inds}
            
                ind_inserts = []
                ind_saved_count = 0
            
                for ind in all_indicators:
                    if affected_from_date and ind['date'] < affected_from_date:
                        continue
                    
                    ind_date_utc = to_utc_naive(ind['date'])
                    tf = ind['timeframe']
                
                    exists_ind = existing_inds_map.get((ind_date_utc, tf))
                
                    if not exists_ind:
                        db_ind = models.StockIndicatorValue(
                            stock_symbol=mapping.stock_symbol,
                            date=ind['date'],
                            timeframe=tf,
                            cci_value=ind['cci_value'],
                            cci_sma=ind['cci_sma'],
                            cci_crossover=ind['cci_crossover'],
                            rsi_value=ind['rsi_value'],
                            rsi_sma=ind['rsi_sma'],
                            rsi_crossover=ind['rsi_crossover'],
                            macd_line=ind['macd_line'],
                            macd_signal=ind['macd_signal'],
                            macd_crossover=ind['macd_crossover']
                        )
                        ind_inserts.append(db_ind)
                        ind_saved_count += 1
                    else:
                        # Dirty track manually
                        updated = False
                        for key in ['cci_value', 'cci_sma', 'cci_crossover', 'rsi_value', 'rsi_sma', 'rsi_crossover', 'macd_line', 'macd_signal', 'macd_crossover']:
                            if getattr(exists_ind, key) != ind[key]:
                                setattr(exists_ind, key, ind[key])
                                updated = True
                        if updated:
                            ind_saved_count += 1
            
                if ind_inserts:
                    self.db.bulk_save_objects(ind_inserts)
                self.db.commit()
                logger.info(f"Saved/updated {ind_saved_count} raw indicator values for {mapping.stock_symbol}.")
            

            if hist_scores:
                latest_hs = hist_scores[-1]
                tech_scores = {
                    "short": latest_hs["short"] if latest_hs["short"] is not None else 0.0,
                    "medium": latest_hs["medium"] if latest_hs["medium"] is not None else 0.0,
                    "long": latest_hs["long"] if latest_hs["long"] is not None else 0.0
                }
            else:
                tech_scores = {"short": 0.0, "medium": 0.0, "long": 0.0}

        # 2. Write ONLY this job's columns to stock_scores (rule 25): a keyed upsert
        # so the update path cannot touch safety/sentiment/overall/data_status/
        # computed_at (a brand-new row gets computed_at NULL, so Job B does not skip it).
        timer.enter("db_write")
        now_written = datetime.now(timezone.utc)
        self.db.execute(build_technical_upsert(
            mapping.stock_symbol, tech_scores, data_status, now_written))
        if restated:
            adj.store.mark_rescored(self.db, adj_out.pending_ids, now_written)
        self.db.commit()
        if restated:
            adj.note_rescored(mapping.stock_symbol, adj_out.pending_ids, now_written)
        logger.info(f"Wrote technical scores for {mapping.stock_symbol} (technical_status={data_status}).")
        return data_status

    # ======================================================================
    # Job B stage: News + Safety + Overall (rules 26-28)
    # ======================================================================
    def _load_recent_daily_frame(self, symbol: str):
        """Latest ~300 daily candles as a DataFrame (oldest first) for Safety
        recombination: 52W High Gap needs ~252, RVOL 21, plus the latest close.
        ORDER BY date DESC LIMIT 300 -- Job B never needs the full history
        (rule 8). None if the stock has no candles."""
        c = models.StockCandle
        rows = self.db.query(c.date, c.open, c.high, c.low, c.close, c.volume).filter(
            c.stock_symbol == symbol, c.timeframe == "D"
        ).order_by(c.date.desc()).limit(RECENT_CANDLES_LIMIT).all()
        if not rows:
            return None
        return pd.DataFrame([tuple(r) for r in reversed(rows)], columns=tail_mode.CANDLE_COLUMNS)

    # ---- ingest_queue drain (Ask AI write-back queue) ---------------------------------------
    def drain_ingest_queue(self, max_rows: int = None, time_budget_seconds: float = None, clock=time.monotonic) -> dict:
        """Apply pending `news_article` rows of ingest_queue to stock_news through _ingest_news_item, the same
        dedupe/validation/scoring path as the batch's own IndianAPI articles, so a row is idempotent (a duplicate url
        is skipped, never stored twice). Called by the entry points
        (services/batch_jobs.run_news_safety_job and scripts/run_daily_batch.py) on the main session BEFORE
        processor.run(), so new articles are already in stock_news when each stock's sentiment is recomputed from its
        cached rows the same day. run() itself is unchanged.

        Per row, in its own transaction: done (article stored) | skipped (duplicate, not relevant, market wrap,
        unknown symbol, malformed) | still pending with attempts + 1 and last_error (a transient failure), turning
        failed after QUEUE_DRAIN_MAX_ATTEMPTS. Bounded by rows and seconds. Never raises: any failure leaves the rows
        pending and the batch unchanged. Only ingest_queue and stock_news are written."""
        stats = {"examined": 0, "done": 0, "skipped": 0, "retry": 0, "failed": 0, "stopped": None}
        max_rows = QUEUE_DRAIN_MAX_ROWS if max_rows is None else max_rows
        budget = QUEUE_DRAIN_TIME_BUDGET_SECONDS if time_budget_seconds is None else time_budget_seconds
        t0 = clock()
        IQ = models.IngestQueue
        try:
            rows = [(r.id, r.stock_symbol, dict(r.payload or {}), int(r.attempts or 0), r.idempotency_key)
                    for r in self.db.query(IQ).filter(IQ.kind == "news_article", IQ.status == "pending")
                    .order_by(IQ.created_at.asc(), IQ.id.asc()).limit(max_rows).all()]
            self.db.commit()       # close the read transaction
        except Exception as e:
            logger.error(f"ingest_queue drain: read failed, queue left as it is: {type(e).__name__}")
            try:
                self.db.rollback()
            except Exception:
                pass
            stats["stopped"] = "read_failed"
            return stats
        if not rows:
            return stats
        now = datetime.now(IST)
        for row_id, row_symbol, payload, attempts, key in rows:
            if clock() - t0 >= budget:
                stats["stopped"] = "time_budget"
                break
            symbol = (row_symbol or payload.get("symbol") or "").strip()
            try:
                # Claim the row for this transaction: FOR UPDATE SKIP LOCKED, re-read under the lock. A row another run holds
                # is left alone, and one it already finished is not counted again (no double-counted attempts).
                locked = self.db.query(IQ.status, IQ.attempts).filter(IQ.id == row_id).with_for_update(skip_locked=True).first()
                if locked is None or locked[0] != "pending":
                    self.db.rollback()
                    stats["claimed_elsewhere"] = stats.get("claimed_elsewhere", 0) + 1
                    continue
                attempts = int(locked[1] or 0)
                stats["examined"] += 1
                mapping = (self.db.query(models.SymbolMapping.stock_symbol, models.SymbolMapping.company_name)
                           .filter(models.SymbolMapping.stock_symbol == symbol).first()) if symbol else None
                if mapping is None:
                    status, reason = "skipped", "unknown_symbol"
                else:
                    item = {"headline": payload.get("headline"), "url": payload.get("url") or key, "summary": payload.get("summary") or "",
                            "date": payload.get("date") or ""}
                    code = self._ingest_news_item(symbol, (payload.get("company_name") or mapping[1] or ""), item, now)
                    if code in ("inserted", "inserted_unscored"):
                        status, reason = "done", None
                    elif code == "sentiment_failed":
                        status, reason = ("failed" if attempts + 1 >= QUEUE_DRAIN_MAX_ATTEMPTS else "pending"), "sentiment_failed"
                    else:
                        status, reason = "skipped", code
                self.db.query(IQ).filter(IQ.id == row_id).update({
                    "status": status, "attempts": attempts + 1, "last_error": reason,
                    "processed_at": (datetime.now(timezone.utc) if status != "pending" else None)}, synchronize_session=False)
                self.db.commit()
                stats["retry" if status == "pending" else status] += 1
            except Exception as e:
                reason = f"error:{type(e).__name__}"[:200]
                logger.error(f"ingest_queue drain: row {row_id} failed: {type(e).__name__}")
                try:
                    self.db.rollback()
                    failed = attempts + 1 >= QUEUE_DRAIN_MAX_ATTEMPTS
                    self.db.query(IQ).filter(IQ.id == row_id).update({
                        "status": "failed" if failed else "pending", "attempts": attempts + 1, "last_error": reason,
                        "processed_at": datetime.now(timezone.utc) if failed else None}, synchronize_session=False)
                    self.db.commit()
                    stats["failed" if failed else "retry"] += 1
                except Exception:
                    try:
                        self.db.rollback()
                    except Exception:
                        pass
        logger.info("INGEST_QUEUE_DRAIN " + " ".join(f"{k}={v}" for k, v in stats.items()))
        return stats

    def _ingest_news_item(self, symbol: str, company_name: str, item: dict, now: datetime) -> str:
        """The ONE path an IndianAPI article takes into stock_news: used by the per-stock news stage and by the
        ingest_queue drain, so both dedupe and validate identically. Executes on this thread's session and does NOT
        commit (the caller commits). Returns a status code:
        inserted | invalid | duplicate | market_wrap | not_relevant | sentiment_failed | groq_not_relevant.
        `item` has IndianAPI's shape: headline, url (relative or absolute), summary, date."""
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        headline = (item.get("headline") or "").strip()
        rel_url = (item.get("url") or "").strip()
        if not headline or not rel_url:
            return "invalid"

        # IndianAPI only ever returns a relative path; every sample observed during
        # investigation resolved against Livemint.
        url = resolve_article_url(rel_url)

        # Dedup key (sentiment-feed.md, data.md): (source_url, stock_symbol) once the phase-2 index is in place
        # (NEWS_ROW_PER_STOCK on); until then source_url alone, because the unique index on source_url (which the
        # production code on `main` relies on) would silently drop a second stock's row anyway.
        dedup = self.db.query(models.StockNews.id).filter(models.StockNews.source_url == url)
        if news_sentiment.row_per_stock():
            dedup = dedup.filter(models.StockNews.stock_symbol == symbol)
        if dedup.first():
            return "duplicate"

        if _is_generic_market_wrap(headline):
            return "market_wrap"

        pseudo_article = {"title": headline, "content": item.get("summary", ""), "symbols": []}
        if not validate_article_for_stock(pseudo_article, symbol, company_name):
            logger.info(f"Article skipped (not relevant): {headline} | url: {url}")
            return "not_relevant"

        # Prefer full article text for a better-informed sentiment
        # call; fall back to headline+summary if the fetch/extraction
        # fails, rather than dropping the article entirely.
        text_for_scoring = f"{headline}. {item.get('summary', '')}".strip()
        # Persisted to StockNews.full_text only when extraction genuinely
        # succeeded this run (spec/data.md) -- stays None on any failure
        # path (fetch error, non-200, short/empty extraction).
        full_text_to_persist = None
        try:
            page = httpx.get(url, timeout=15.0, headers={"User-Agent": "Mozilla/5.0"}, follow_redirects=True)
            if page.status_code == 200:
                extracted = trafilatura.extract(page.text)
                if extracted and len(extracted.strip()) > 50:
                    text_for_scoring = extracted
                    full_text_to_persist = extracted
        except Exception as e:
            logger.warning(f"Full-text fetch failed for {url}, scoring headline+summary only: {e}")

        # StockNews.summary is populated independently of full_text
        # extraction success, whenever IndianAPI supplied one.
        summary_to_persist = (item.get("summary") or "").strip() or None

        # The five sentiment columns (sentiment-feed.md N8, N9): NULL unless the AI scorer answered.
        new_cols = dict(news_sentiment.EMPTY_COLUMNS)
        outcome = "inserted"
        if news_sentiment.ai_enabled():
            # N4-N8: the AI reads company, symbol, headline and the first 1,200 body characters.
            res = self._get_news_scorer().score(
                symbol, company_name, headline,
                news_sentiment.choose_body(full_text_to_persist, summary_to_persist), ref="new")
            if res.status == "ok" and res.relevance == "not_relevant":
                logger.info(f"Article skipped (AI: not relevant) symbol={symbol}")
                return "ai_not_relevant"
            if res.status == "ok":
                new_cols = news_sentiment.columns_for(res, datetime.now(timezone.utc))
                polarity = res.score / 100.0   # N3: keeps the old column filled; nothing reads it
            else:
                # Both models failed / rate limited: stored with no label, not counted, retried later (N8, N10).
                polarity = 0.0
                outcome = "inserted_unscored"
        else:
            try:
                polarity = self.score_sentiment(symbol, company_name, text_for_scoring)
            except Exception as e:
                logger.error(f"Sentiment scoring failed for {symbol} ({url}): {e}")
                return "sentiment_failed"

            if polarity is None:
                # Groq's own relevance check caught something our
                # pre-filter didn't -- skip storing this article entirely
                # rather than counting it as a neutral 0.
                logger.info(f"Article skipped (Groq flagged not relevant): {headline} | url: {url}")
                return "groq_not_relevant"

        date_str = item.get("date", "")
        try:
            article_dt = datetime.fromisoformat(date_str.replace("Z", "+00:00")) if date_str else now
        except Exception:
            article_dt = now

        # Use PostgreSQL ON CONFLICT DO NOTHING to guarantee idempotency and no crashes
        stmt = pg_insert(models.StockNews).values(
            stock_symbol=symbol,
            article_date=article_dt,
            polarity=polarity,
            source_url=url,
            headline=headline,
            full_text=full_text_to_persist,
            summary=summary_to_persist,
            **new_cols,
        ).on_conflict_do_nothing()   # no target: works with the source_url index now and the (url, symbol) one later
        self.db.execute(stmt)
        return outcome

    def _stage_news_safety(self, mapping, action: "StockAction", timer: "StockTimer"):
        """IndianAPI fundamentals/news (Part 1 plan), sentiment, Safety
        recombination, Overall, data_status merge (rule 27) and the explicit
        computed_at write. Reads Job A's stored technical scores -- it never
        recomputes Technical. Needs no Angel One credentials."""
        data_status = "SUCCESS"
        now = datetime.now(timezone(timedelta(hours=5, minutes=30)))

        # Stored technical scores written by Job A (+ previous safety for carry-forward),
        # captured as plain values before any commit expires the ORM object.
        timer.enter("candle_load")
        prev = self.db.query(models.StockScore).filter(models.StockScore.stock_symbol == mapping.stock_symbol).first()
        tech_scores = {
            "short": (prev.technical_score_short if prev is not None and prev.technical_score_short is not None else 0.0),
            "medium": (prev.technical_score_medium if prev is not None and prev.technical_score_medium is not None else 0.0),
            "long": (prev.technical_score_long if prev is not None and prev.technical_score_long is not None else 0.0),
        }
        tech_computed_at = prev.technical_computed_at if prev is not None else None
        prev_data_status = prev.data_status if prev is not None else None
        tech_status = prev.technical_status if prev is not None else None
        prev_safety = None
        if prev is not None and prev.safety_score_short is not None:
            prev_safety = {"short": prev.safety_score_short, "medium": prev.safety_score_medium,
                           "long": prev.safety_score_long}
        df_daily = self._load_recent_daily_frame(mapping.stock_symbol)
        # Price adjustment (rule 16): RVOL (volume) and the 52-week gap read the adjusted series.
        if self.adjustment is not None:
            df_daily = self.adjustment.adjust_recent_frame(mapping.stock_symbol, df_daily)

        # 2. Safety score (spec/capabilities/daily-batch-data-refresh.md).
        # The IndianAPI plan (which stocks get a /stock news check and/or the
        # 6-request fundamentals bundle today) was decided up front in run()
        # from the daily allowance; here we only execute it for this stock.
        timer.enter("external")
        action = action or StockAction()
        tier = _tier_of(mapping)
        safety_scores = {"scores": {"short": 50.0, "medium": 50.0, "long": 50.0}, "metrics": {}}

        fund_record = self.db.query(models.StockFundamental).filter(models.StockFundamental.stock_symbol == mapping.stock_symbol).first()

        # One /stock request per stock per run: reused as the news check and as
        # the first request of the fundamentals bundle.
        stock_data = None
        stock_ok = False
        if action.fund or action.news:
            stock_data, call_status = self._indianapi_call(mapping.stock_symbol, "get_stock_details")
            if call_status is None:
                stock_ok = True
            else:
                data_status = _worse_status(data_status, call_status)

        # All-or-nothing fundamentals bundle: sequential, stops at the first
        # failure, and a failed bundle writes nothing (the stock stays due).
        fresh = None
        if action.fund and stock_ok:
            bundle, bundle_status = self._fetch_fundamentals_bundle(mapping.stock_symbol)
            if bundle is None:
                data_status = _worse_status(data_status, bundle_status)
            else:
                try:
                    fresh = build_fresh_fundamentals(stock_data, bundle, df_daily)
                except Exception as e:
                    data_status = _worse_status(data_status, "FAILED")
                    logger.error(f"Error computing fundamentals/safety components for {mapping.stock_symbol}: {e}")

        if fresh is not None and not fresh.get("components"):
            # A 200 response with empty payloads yields no usable components.
            # Treat it as a failed bundle: write nothing, so the stock stays due.
            logger.error(f"Fundamentals bundle for {mapping.stock_symbol} produced no usable components; not saving.")
            data_status = _worse_status(data_status, "FAILED")
            fresh = None

        components = None
        metrics_for_record = None
        pe_for_recombine = None
        price_for_recombine = None
        if fresh is not None:
            components = fresh["components"]
            metrics_for_record = fresh["metrics"]
            pe_for_recombine = fresh["metrics"].get("pe_ratio")
            price_for_recombine = fresh["price_at_fetch"]
        elif fund_record is not None:
            components = parse_safety_components(fund_record.safety_components)
            pe_for_recombine = fund_record.pe_ratio
            price_for_recombine = fund_record.price_at_fetch

        if (components and self.adjustment is not None and fresh is None and fund_record is not None
                and price_for_recombine):
            # PE rescale F correction (rule 16): an action after the fundamentals refresh moved the
            # price basis the stored real quote (price_at_fetch) is on.
            price_for_recombine = price_for_recombine * self.adjustment.pe_price_factor(
                mapping.stock_symbol, fund_record.updated_at, df_daily)
        if components:
            recombined = recombine_safety_scores(components, pe_for_recombine, price_for_recombine, df_daily)
            safety_scores = {"scores": recombined["scores"], "metrics": metrics_for_record or {}}
            logger.info(f"Recombined safety scores for {mapping.stock_symbol} ({'fresh fundamentals' if fresh is not None else 'stored components'}): {safety_scores['scores']}")
        else:
            # No usable stored components yet (still in the bootstrap queue,
            # including every pre-change row): do NOT recompute Safety from
            # price-only indicators -- carry the previously stored score forward
            # (neutral 50.0 if none was ever stored).
            if prev_safety is not None:
                logger.info(f"No stored safety components for {mapping.stock_symbol}; carrying forward stored safety scores...")
                safety_scores = {"scores": dict(prev_safety), "metrics": {}}

        # 3. News ingestion from the /stock response, scored via FinVADER
        # (escalating to Groq for ambiguous/disagreement cases -- see
        # score_sentiment()), cached in DB. A /stock response fetched for ANY
        # reason counts as this stock's news check (no second request), except
        # for tier-3 stocks fetched purely for fundamentals: tier 3 = no news.
        # IndianAPI's recentNews is a loose "trending finance news" feed, not a
        # per-company stream, so it still needs relevance filtering plus a
        # market-wide-wrap exclusion (see MARKET_WRAP_PREFIXES).
        # Sentiment itself is recomputed every day below from cached rows.
        sentiment_scores = {"short": "Not Available", "medium": "Not Available", "long": "Not Available"}

        ingest_news = stock_ok and (action.news or (action.fund and tier in (1, 2)))
        news_stock_data = stock_data if ingest_news else None

        company_name = ""
        if news_stock_data:
            # companyName is a top-level field, NOT nested under
            # stockDetailsReusableData (that block is price/ratio data only --
            # confirmed live; the old .get("stockDetailsReusableData", {}).get("name")
            # path always returned "", which combined with the old fail-open
            # behavior in validate_article_for_stock meant relevance filtering
            # was never actually running in production before this fix).
            company_name = news_stock_data.get("companyName", "")

        recent_news = (news_stock_data or {}).get("recentNews") or []

        if recent_news:
            for item in recent_news:
                self._ingest_news_item(mapping.stock_symbol, company_name, item, now)
            self.db.commit()

        # Read cached articles for this stock from DB for the rolling 30-day window
        try:
            thirty_days_ago = now - timedelta(days=30)
            # N1 (sentiment-feed.md): only 'subject' rows at the current SENTIMENT_VERSION count, as
            # sentiment_score / 100; the old polarity column is never read for scoring.
            N = models.StockNews
            db_articles = self.db.query(N.article_date, N.relevance, N.sentiment_version, N.sentiment_score).filter(
                N.stock_symbol == mapping.stock_symbol,
                N.article_date >= thirty_days_ago,
                N.relevance == "subject",
                N.sentiment_version == news_sentiment.SENTIMENT_VERSION,
                N.sentiment_score.isnot(None),
            ).all()

            raw_articles = news_sentiment.counted_articles(
                [{"article_date": r[0], "relevance": r[1], "sentiment_version": r[2], "sentiment_score": r[3]}
                 for r in db_articles])
            if raw_articles:
                # Calculate timeframe weighted sentiment (3/15/30-day windows),
                # including the short->medium fallback (applied in this one place).
                sentiment_scores = assemble_sentiment_scores(raw_articles, now)
                logger.info(f"Computed database-cached sentiment scores for {mapping.stock_symbol}: {sentiment_scores}")
        except Exception as e:
            logger.error(f"Error calculating sentiment from database cache for {mapping.stock_symbol}: {e}")
            # If the query above (not just the in-memory scoring) is what failed,
            # the session's transaction is left aborted; every subsequent query
            # in this call (starting with the StockScore lookup below) would
            # otherwise raise "current transaction is aborted".
            self.db.rollback()

        if ingest_news:
            # /stock succeeded and its news was ingested: this is the stock's
            # news check (committed with the score write below). Set after the
            # sentiment-read block so its rollback path can't discard it.
            # Keyed UPDATE in this worker's own session (no shared ORM object);
            # committed together with the score write below.
            self.db.query(models.SymbolMapping).filter(
                models.SymbolMapping.stock_symbol == mapping.stock_symbol
            ).update({"last_news_check": datetime.now(IST)}, synchronize_session=False)

        # 4. Overall Scores
        overall_short = compute_overall_score(tech_scores['short'], safety_scores['scores']['short'], sentiment_scores['short'] if sentiment_scores['short'] != "Not Available" else None, 'short')
        overall_medium = compute_overall_score(tech_scores['medium'], safety_scores['scores']['medium'], sentiment_scores['medium'] if sentiment_scores['medium'] != "Not Available" else None, 'medium')
        overall_long = compute_overall_score(tech_scores['long'], safety_scores['scores']['long'], sentiment_scores['long'] if sentiment_scores['long'] != "Not Available" else None, 'long')

        # 5. Save Scores to DB
        timer.enter("db_write")
        score_record = self.db.query(models.StockScore).filter(models.StockScore.stock_symbol == mapping.stock_symbol).first()
        if not score_record:
            score_record = models.StockScore(stock_symbol=mapping.stock_symbol)
            self.db.add(score_record)
            
        # data_status = worst(Job A's technical_status if fresh, else FAILED; Job B's
        # outcome) -- rule 27. Technical columns are Job A's: not written here.
        data_status = merge_data_status(
            tech_status, tech_computed_at, data_status, datetime.now(timezone.utc))
        if self.rescore_mode and prev_data_status in _STATUS_RANK:
            # Re-score mode made no provider calls, so it cannot have cured a previous
            # RATE_LIMITED/FAILED: keep the worse of the stored and the new status.
            data_status = _worse_status(data_status, prev_data_status)
        score_record.data_status = data_status
        # Job B finished this stock's full refresh (rule 28): explicit, the model has no onupdate.
        score_record.computed_at = datetime.now(timezone.utc)

        score_record.safety_score_short = safety_scores['scores']['short']
        score_record.safety_score_medium = safety_scores['scores']['medium']
        score_record.safety_score_long = safety_scores['scores']['long']
        
        score_record.sentiment_score_short = str(sentiment_scores['short'])
        score_record.sentiment_score_medium = str(sentiment_scores['medium'])
        score_record.sentiment_score_long = str(sentiment_scores['long'])
        
        score_record.overall_score_short = overall_short
        score_record.overall_score_medium = overall_medium
        score_record.overall_score_long = overall_long
        
        # 6. Save fundamentals ONLY when the whole bundle succeeded (a failed or
        # partial bundle writes/touches nothing, so the stock stays due).
        if fresh is not None:
            if not fund_record:
                fund_record = models.StockFundamental(stock_symbol=mapping.stock_symbol)
                self.db.add(fund_record)

            metrics = fresh["metrics"]
            fund_record.period = metrics.get('period')
            fund_record.sales = safe_float(metrics.get('sales'))
            fund_record.eps = safe_float(metrics.get('eps'))
            fund_record.opm = safe_float(metrics.get('opm'))
            fund_record.roce = safe_float(metrics.get('roce'))
            fund_record.roe = safe_float(metrics.get('roe'))
            fund_record.debt_to_equity = safe_float(metrics.get('debt_to_equity'))
            fund_record.pe_ratio = safe_float(metrics.get('pe_ratio'))
            fund_record.market_cap = safe_float(metrics.get('market_cap'))
            fund_record.fii_holding_pct = safe_float(metrics.get('fii_holding_pct'))
            fund_record.price_at_fetch = fresh["price_at_fetch"]
            fund_record.safety_components = json.dumps(fresh["components"])
            fund_record.updated_at = datetime.now(timezone.utc)

        self.db.commit()
        logger.info(f"Successfully processed {mapping.stock_symbol} (status={data_status}).")
        return data_status


    def _load_plan_inputs(self, mappings):
        fund_rows = {
            r[0]: (r[1], r[2]) for r in self.db.query(
                models.StockFundamental.stock_symbol,
                models.StockFundamental.updated_at,
                models.StockFundamental.safety_components,
            ).all()
        }
        inputs = []
        for m in mappings:
            row = fund_rows.get(m.stock_symbol)
            inputs.append(PlanInput(
                symbol=m.stock_symbol,
                tier=_tier_of(m),
                fund_exists=row is not None,
                fund_updated_at=row[0] if row is not None else None,
                components_null=(row is None or row[1] is None),
                last_news_check=m.last_news_check,
            ))
        self.db.commit()  # release the read transaction
        return inputs

    def build_run_plan(self, mappings):
        """Load usage + DB state and decide today's IndianAPI spend."""
        now_utc = datetime.now(timezone.utc)
        today = datetime.now(IST).date()
        self._run_calls = 0
        calls = self._resolve_cycle(today)
        cycle_start = date.fromisoformat(self._current_period())
        if self._quota_unavailable or calls >= INDIANAPI_MONTHLY_CAP:
            # Nothing can be issued. Plan everything that would otherwise be due
            # (unconstrained) so those stocks attempt, are blocked, and end
            # RATE_LIMITED (spec rule 16).
            allowance = None
        else:
            allowance = compute_daily_allowance(calls, today, cycle_start)
        inputs = self._load_plan_inputs(mappings)
        plan = build_plan(inputs, allowance, today, now_utc)
        logger.info(
            f"IndianAPI plan: cycle_start={cycle_start} used={calls}/{INDIANAPI_MONTHLY_CAP} "
            f"trading_days_left={remaining_trading_days(today, cycle_start)} "
            f"allowance={'none(key unavailable or cap reached)' if allowance is None else allowance} "
            f"planned_cost={plan.planned_cost} tier1_news={plan.tier1_news} "
            f"fundamentals={plan.fundamentals}/{plan.fundamentals_due_total} due tier2_news={plan.tier2_news}"
        )
        return plan

    def run(self, skip_computed_today: bool = True, job: str = JOB_COMBINED,
            time_budget: timedelta = None, budget_started_at: datetime = None, heartbeat=None,
            only_symbols=None):
        """Run the stock loop for one job and return a result dict.

        job=JOB_COMBINED: A's stage then B's stage per stock (rollback path, rule 35).
        job=JOB_PRICES:   Job A only; skips stocks with technical_computed_at < 20 h old.
        job=JOB_NEWS:     Job B only (Part 1 plan); skips stocks with computed_at < 20 h old.
        `time_budget` defaults to RUN_TIME_BUDGET; `budget_started_at` lets Job B count
        its wait for Job A against its budget. `heartbeat(done)` is called from the
        main loop at least every RUNNING_HEARTBEAT_POLL_SECONDS (rule 30)."""
        logger.info(f"Starting Batch Processing Loop (job={job})... commit={os.getenv('RENDER_GIT_COMMIT') or 'unknown'}")
        self._job = job
        self._time_budget = time_budget if time_budget is not None else RUN_TIME_BUDGET
        run_started_at = budget_started_at or datetime.now(timezone.utc)
        run_clock_start = time.monotonic()
        self.stock_timers = []
        self.stock_statuses = []
        mappings = self.db.query(models.SymbolMapping).all()
        logger.info(f"Found {len(mappings)} total stocks in symbol_mapping.")
        if only_symbols is not None:   # re-score mode: exactly these stocks, no skip rule, no plan
            only = set(only_symbols)
            mappings = [m for m in mappings if m.stock_symbol in only]
            skip_computed_today = False

        # Batch-load every stock's last computed_at / technical_computed_at once
        # instead of issuing one query per mapping inside the loop below.
        want_prices = job in (JOB_COMBINED, JOB_PRICES)
        want_news = job in (JOB_COMBINED, JOB_NEWS)
        computed_at_map = {}
        technical_at_map = {}
        # Stocks whose adjustment changed and are not yet re-scored (rule 27): due even if fresh.
        pending_adjustment = self.adjustment.pending_symbols() if self.adjustment is not None else set()
        if skip_computed_today:
            if want_news:
                computed_at_map = dict(
                    self.db.query(models.StockScore.stock_symbol, models.StockScore.computed_at).all()
                )
            if want_prices or want_news:
                technical_at_map = dict(
                    self.db.query(models.StockScore.stock_symbol, models.StockScore.technical_computed_at).all()
                )

        # Decide up front which stocks actually need processing today (per-job skip
        # rules, rule 29), so the IndianAPI allowance is not spent on skipped stocks.
        # Job A skips on technical_computed_at, Job B on computed_at (within 20 h).
        pending = []
        skipped_count = 0
        now_utc = datetime.now(timezone.utc)
        for idx, mapping in enumerate(mappings, 1):
            sym = mapping.stock_symbol
            pending_rescore = sym in pending_adjustment
            run_prices = want_prices and not (skip_computed_today and is_fresh(technical_at_map.get(sym), now_utc)
                                              and not pending_rescore)
            # Rule 29: Job B must not skip a stock whose Job A technical write is newer than its own
            # computed_at, or Overall would stay stale for up to a day.
            run_news = want_news and not (skip_computed_today and is_fresh(computed_at_map.get(sym), now_utc)
                                          and not _technical_newer(technical_at_map.get(sym), computed_at_map.get(sym))
                                          and not pending_rescore)
            if not run_prices and not run_news:
                logger.info(f"[{idx}/{len(mappings)}] Skipping {mapping.stock_symbol} (already computed in this batch).")
                skipped_count += 1
                continue
            pending.append((idx, mapping, run_prices, run_news))

        # Plain snapshots for the workers, taken BEFORE the planning queries
        # (their commits expire ORM attributes; no ORM instance crosses threads).
        pending = [
            (idx, StockSnapshot(
                stock_symbol=m.stock_symbol, angel_token=m.angel_token,
                news_tier=_tier_of(m), last_news_check=m.last_news_check,
                run_prices=rp, run_news=rn))
            for idx, m, rp, rn in pending
        ]

        # Part 1's allowance/priority plan (IndianAPI) is only for stocks whose News+Safety
        # stage runs; Job A never plans or spends IndianAPI. Computed once, on the main session.
        plan = (self.build_run_plan([snap for _, snap in pending if snap.run_news])
                if want_news and not self.rescore_mode else Plan())

        workers = batch_workers()
        logger.info(f"Batch workers: {workers}")
        processed_count = 0
        critical_error_count = 0
        time_budget_stopped = False
        stop = threading.Event()
        executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="batch-worker")
        inflight = {}

        budget = self._time_budget

        def log_budget_stop(idx):
            elapsed = datetime.now(timezone.utc) - run_started_at
            remaining = len(mappings) - idx + 1
            logger.warning(
                f"Time budget of {budget} exceeded after {processed_count} stocks processed "
                f"({elapsed} elapsed) -- stopping early to leave headroom for the alerts/filings "
                f"steps and avoid Render's 12h cron hard kill. Remaining stocks left unprocessed "
                f"this run; they'll be first in line next run since they were never computed today. "
                f"({remaining} not started; in-flight stocks finish first.)"
            )

        try:
            feed = iter(pending)
            exhausted = False
            while True:
                # Lazy, bounded feeding: never more than `workers` stocks in
                # flight, taken from `pending` in the same order as before.
                while not exhausted and not stop.is_set() and len(inflight) < workers:
                    nxt = next(feed, None)
                    if nxt is None:
                        exhausted = True
                        break
                    idx, snap = nxt
                    if datetime.now(timezone.utc) - run_started_at >= budget:
                        time_budget_stopped = True
                        stop.set()
                        log_budget_stop(idx)
                        break
                    fut = executor.submit(
                        self._run_stock_task, idx, len(mappings), snap,
                        plan.actions.get(snap.stock_symbol), stop, run_started_at,
                    )
                    inflight[fut] = (idx, snap)
                if not inflight:
                    break
                # Wake at least every RUNNING_HEARTBEAT_POLL_SECONDS even if no stock finishes
                # (e.g. a long first-ever backfill) so the batch_runs heartbeat stays fresh.
                done, _ = wait(list(inflight), timeout=RUNNING_HEARTBEAT_POLL_SECONDS, return_when=FIRST_COMPLETED)
                if heartbeat is not None:
                    try:
                        heartbeat(processed_count + critical_error_count + len(done))
                    except Exception as hb_err:  # coordination must never stop the loop
                        logger.error(f"heartbeat callback failed: {hb_err}")
                for fut in done:
                    idx, snap = inflight.pop(fut)
                    outcome = fut.result()  # _run_stock_task never raises
                    if outcome == "ok":
                        processed_count += 1
                    elif outcome == "error":
                        critical_error_count += 1
                    elif outcome == "skipped_time_budget" and not time_budget_stopped:
                        time_budget_stopped = True
                        log_budget_stop(idx)
        finally:
            # Drain: in-flight stocks run to completion; nothing new starts.
            stop.set()
            executor.shutdown(wait=True)
            # Always emitted, including on an early stop or an unexpected crash.
            summary_json = None
            wall = time.monotonic() - run_clock_start
            failed_count = sum(1 for st in self.stock_statuses if st == "FAILED")
            rate_limited_count = sum(1 for st in self.stock_statuses if st == "RATE_LIMITED")
            try:
                summary_kwargs = dict(
                    job=job,
                    wall=wall,
                    processed=processed_count,
                    skipped=skipped_count,
                    # a stock that raises is recorded FAILED by process_stock, so critical errors are already included
                    failed=failed_count,
                    rate_limited=rate_limited_count,
                    time_budget_stopped=time_budget_stopped,
                    workers=workers,
                    tail_mode="on" if tail_mode.tail_mode_enabled() else "off",
                    timers=self.stock_timers,
                    commit=os.getenv("RENDER_GIT_COMMIT") or "unknown",
                )
                logger.info(format_batch_summary(**summary_kwargs))
                summary_json = json.dumps(build_batch_summary_dict(**summary_kwargs))
            except Exception as summary_err:
                # Never let a reporting bug mask a loop exception or crash the run.
                logger.error(f"BATCH_SUMMARY formatting failed: {summary_err}")

        logger.info(
            f"Batch Processing Loop Complete. "
            f"processed={processed_count} skipped(cache)={skipped_count} critical_errors={critical_error_count} "
            f"time_budget_stopped={time_budget_stopped} workers={workers} "
            f"indianapi_calls_this_month={self._usage_calls} "
            f"indianapi_circuit_open={self._indianapi_circuit_open} (consecutive_failures={self._indianapi_consecutive_failures}) "
            f"groq_sentiment_circuit_open={self._groq_sentiment_circuit_open} (consecutive_failures={self._groq_sentiment_consecutive_failures})"
        )
        return {
            "job": job,
            "total": len(mappings),
            "processed": processed_count,
            "ok": sum(1 for st in self.stock_statuses if st == "SUCCESS"),
            "failed": failed_count,
            "rate_limited": rate_limited_count,
            "skipped": skipped_count,
            "time_budget_stopped": time_budget_stopped,
            "workers": workers,
            "wall": wall,
            "summary_json": summary_json,
        }

    def _run_stock_task(self, idx, total, snap, action, stop, run_started_at):
        """One stock on a worker thread, with its OWN session (sessions are not
        thread-safe). Never raises: returns "ok" | "error" | "skipped_time_budget".
        Rolls back only this worker's session and always closes it."""
        if stop.is_set() or datetime.now(timezone.utc) - run_started_at >= self._time_budget:
            return "skipped_time_budget"
        session = None
        try:
            session = self._new_session()
            self._tls.db = session
            logger.info(f"[{idx}/{total}] Processing {snap.stock_symbol}...")
            self.process_stock(snap, action)
            return "ok"
        except Exception as e:
            logger.error(f"Critical error processing {snap.stock_symbol}: {e}")
            if session is not None:
                try:
                    session.rollback()
                except Exception:
                    pass
            return "error"
        finally:
            self._tls.db = None
            if session is not None:
                try:
                    session.close()
                except Exception as close_err:
                    logger.warning(f"Session close failed for {snap.stock_symbol}: {close_err}")
