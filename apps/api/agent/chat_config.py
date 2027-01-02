"""Ask AI Stage 2a configuration: environment switches and the spec numbers for limits and retention.

Everything is read at call time (never at import), so importing the app needs none of these variables and a
test can set them. Only NAMES of secrets appear here; values are never logged or echoed.
Spec: ask-ai-chatbot.md C2/C20/C22, ask-ai-query-log.md Q1/Q4/Q5, api.md rate-limit table.
"""
from __future__ import annotations

import os
from typing import Optional

# --- rate limits (ask-ai-chatbot.md C2, api.md). Numbers are starting values.
USER_PER_HOUR = 20
USER_PER_DAY = 100
IP_PER_HOUR = 60
READS_PER_MINUTE = 60
WRITES_PER_MINUTE = 30              # DELETE / PATCH / PUT / feedback, per user
STREAM_ATTEMPTS_PER_MINUTE = 30     # every shape-valid /chat/stream request, counted before the notice and replay lookups
ACTION_PROPOSALS_PER_HOUR = 20      # Stage 3a: proposals (confirmation cards) per user per hour; a safety cap, owner to tune
MAX_BODY_BYTES = 16 * 1024          # api.md: 413 above a hard size cap (proposal 16 KB)
HOUR_SECONDS = 3600
DAY_SECONDS = 86400

# --- daily AI budget: spec says "an estimated-cost cap (set in configuration)". No number is specified;
# these are placeholders the owner tunes (CHAT_DAILY_AI_BUDGET_USD, CHAT_COST_PER_1K_*).
DEFAULT_DAILY_AI_BUDGET_USD = 0.50
DEFAULT_COST_PER_1K_IN_USD = 0.0006
DEFAULT_COST_PER_1K_OUT_USD = 0.0024

# --- retention (query-log Q1; owner and legal pending, so every number is configuration)
DEFAULT_TEXT_RETENTION_MONTHS = 12
DEFAULT_ACTION_RETENTION_MONTHS = 24
DEFAULT_CHECKPOINT_RETENTION_DAYS = 7
DEFAULT_QUEUE_PRUNE_DAYS = 30

DEFAULT_NOTICE_VERSION = "draft-1"    # the notice text is not final (Q2); a new version re-requires acceptance


def _flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _num(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return float(default)


def chat_v2_enabled() -> bool:
    """CHAT_V2_ENABLED, default false: when false every new /chat endpoint answers 404."""
    return _flag("CHAT_V2_ENABLED", False)


def stock_live_price_enabled() -> bool:
    """STOCK_LIVE_PRICE_ENABLED, default false: GET /stocks/{symbol}/live-price answers 503 not_configured while off
    (probability-scores.md rule 72e; independent of CHAT_V2_ENABLED)."""
    return _flag("STOCK_LIVE_PRICE_ENABLED", False)


STOCK_LIVE_PRICE_PER_MINUTE = 30    # per user (spec/api.md; a proposal, the owner has not confirmed the number)
STOCK_LIVE_PRICE_TIMEOUT_SECONDS = 4.0


LAUNCH_BATCH_CAP = 8550


def launch_cap_warning() -> Optional[str]:
    """A reminder (never a block): while the chat is on, the batch's IndianAPI cap should be at most 8,550 so the batch plus
    the chat lane's 950 calls stay inside the plan (ask-ai-chatbot.md C1). Reads BATCH_INDIANAPI_CYCLE_CAP as the batch does
    (unset means 9,500). The variable belongs to the batch cron, so this process may simply not have it set."""
    if not chat_v2_enabled():
        return None
    raw = os.getenv("BATCH_INDIANAPI_CYCLE_CAP")
    try:
        cap = int(raw.strip()) if raw and raw.strip() else 9500
    except ValueError:
        cap = 9500
    if cap > LAUNCH_BATCH_CAP:
        return (f"CHAT_V2_ENABLED is on and BATCH_INDIANAPI_CYCLE_CAP is {cap} (above {LAUNCH_BATCH_CAP}): batch plus chat lane could exceed the "
                f"IndianAPI plan. Launch checklist: set it to {LAUNCH_BATCH_CAP} on the batch cron before opening the chat to real users.")
    return None


def query_log_enabled() -> bool:
    """Logging of chat_runs content: CHAT_QUERY_LOG_ENABLED (default false) AND a pseudonym secret present."""
    return _flag("CHAT_QUERY_LOG_ENABLED", False) and pseudo_secret() is not None


def pseudo_secret() -> Optional[bytes]:
    """The HMAC key for user_pseudo_id. No default, ever: unset means the log stays disabled (fail closed).
    CHAT_PSEUDO_SECRET is the name asked for in the build task; ANALYTICS_PSEUDONYM_KEY is the spec's name."""
    val = os.getenv("CHAT_PSEUDO_SECRET") or os.getenv("ANALYTICS_PSEUDONYM_KEY")
    return val.encode("utf-8") if val else None


def notice_version() -> str:
    return os.getenv("CHAT_NOTICE_VERSION") or DEFAULT_NOTICE_VERSION


def redis_url() -> Optional[str]:
    return os.getenv("REDIS_URL") or os.getenv("KEY_VALUE_URL") or None


def checkpoint_dsn() -> Optional[str]:
    """CHECKPOINT_DATABASE_URL: a DIRECT or SESSION-mode Postgres connection string (psycopg 3). A transaction
    pooler (Supabase port 6543) is refused. Falls back to DATABASE_URL only when that is not a transaction pooler."""
    url = os.getenv("CHECKPOINT_DATABASE_URL")
    if not url:
        url = os.getenv("DATABASE_URL")
        if not url or is_transaction_pooler(url):
            return None
    if is_transaction_pooler(url):
        return None
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def is_transaction_pooler(url: str) -> bool:
    """Supabase's transaction pooler listens on port 6543 and breaks LangGraph's checkpointer (prepared
    statements, pipeline mode). Direct (5432) and session-mode pooler (5432 on the pooler host) are fine."""
    try:
        from urllib.parse import urlparse
        return urlparse(url).port == 6543
    except ValueError:
        return False


def daily_ai_budget_usd() -> float:
    return _num("CHAT_DAILY_AI_BUDGET_USD", DEFAULT_DAILY_AI_BUDGET_USD)


def cost_per_1k_in() -> float:
    return _num("CHAT_COST_PER_1K_IN_USD", DEFAULT_COST_PER_1K_IN_USD)


def cost_per_1k_out() -> float:
    return _num("CHAT_COST_PER_1K_OUT_USD", DEFAULT_COST_PER_1K_OUT_USD)


def text_retention_months() -> int:
    return int(_num("CHAT_TEXT_RETENTION_MONTHS", DEFAULT_TEXT_RETENTION_MONTHS))


def action_retention_months() -> int:
    return int(_num("CHAT_ACTION_RETENTION_MONTHS", DEFAULT_ACTION_RETENTION_MONTHS))


def checkpoint_retention_days() -> int:
    return int(_num("CHAT_CHECKPOINT_RETENTION_DAYS", DEFAULT_CHECKPOINT_RETENTION_DAYS))


def queue_prune_days() -> int:
    return int(_num("CHAT_QUEUE_PRUNE_DAYS", DEFAULT_QUEUE_PRUNE_DAYS))


def action_proposals_per_hour() -> int:
    return max(1, int(_num("CHAT_ACTION_PROPOSALS_PER_HOUR", ACTION_PROPOSALS_PER_HOUR)))


def trusted_proxy_hops() -> int:
    return max(0, int(_num("CHAT_TRUSTED_PROXY_HOPS", 1)))
