"""Named constants and model roles for the Ask AI agent (spec/agent.md sections 8 and 13).

Model names, prompt/graph versions and timeouts are configuration, so a model swap is an
environment change, never a code change. Nothing here is a secret; API keys are read from the
environment only where a client is built (llm.py), and only their presence is ever reported.
"""
import os


def _env(name: str, default: str) -> str:
    value = os.getenv(name)
    return value if value else default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return float(default)


# --- spec/agent.md section 13
PENDING_EXPIRY_MINUTES = 15
AGENT_MAX_STEPS = 6
TURN_DEADLINE_SECONDS = 45.0
SIMPLE_INTENT_TARGET_SECONDS = 5.0
LIVE_FALLBACK_CAP_SECONDS = 4.0
LIVE_FALLBACK_CAP_FAST_SECONDS = 2.0
VERIFIER_MAX_REGENERATIONS = 1
ROUTER_WINDOW_MESSAGES = 10
WRITER_WINDOW_MESSAGES = 4
MAX_MESSAGE_CHARS = 2000
# TODO(Stage 2): the rolling conversation summary is NOT built in Stage 1. These two constants are the
# spec/agent.md section 13 values, kept so the Stage 2 summary node reads them from config:
# summarise once a thread passes SUMMARY_AFTER_TURNS turns, then every SUMMARY_EVERY_MESSAGES messages.
SUMMARY_AFTER_TURNS = 12
SUMMARY_EVERY_MESSAGES = 6
# Hard cap on the WHOLE turn (graph run), over and above the loop_check deadline: a slow model or
# tool can never hold a turn past this. Slightly above TURN_DEADLINE_SECONDS so loop_check wins normally.
TURN_HARD_CAP_SECONDS = 60.0

# --- per-call timeouts (spec/architecture.md, proposals)
DB_TOOL_TIMEOUT_SECONDS = 3.0
TWITTER_TIMEOUT_SECONDS = 4.0
TWITTER_TIMEOUT_FAST_SECONDS = 2.0
ROUTER_MODEL_TIMEOUT_SECONDS = 8.0
WRITER_MODEL_TIMEOUT_SECONDS = 25.0

# --- model roles (spec/agent.md section 8). Verified 2026-12-19 against console.groq.com
# structured-outputs docs: openai/gpt-oss-20b and -120b support strict json_schema.
ROUTER_MODEL = _env("ASK_AI_ROUTER_MODEL", "openai/gpt-oss-20b")
SIMPLE_WRITER_MODEL = _env("ASK_AI_SIMPLE_WRITER_MODEL", "openai/gpt-oss-20b")
COMPLEX_WRITER_MODEL = _env("ASK_AI_COMPLEX_WRITER_MODEL", "openai/gpt-oss-120b")
RETRY_WRITER_MODEL = _env("ASK_AI_RETRY_WRITER_MODEL", "claude-sonnet-5-5")

PROMPT_VERSION = "2026-12-19.1"
GRAPH_VERSION = "stage1.0"

# --- data freshness thresholds (calendar days between the as-of date and today)
STALE_PRICE_DAYS = _env_float("ASK_AI_STALE_PRICE_DAYS", 4)
STALE_SCORES_DAYS = _env_float("ASK_AI_STALE_SCORES_DAYS", 4)
STALE_FUNDAMENTALS_DAYS = _env_float("ASK_AI_STALE_FUNDAMENTALS_DAYS", 120)
STALE_INDICATORS_DAYS = _env_float("ASK_AI_STALE_INDICATORS_DAYS", 4)

# --- verifier tolerances (ask-ai-chatbot.md rule 10a)
HEDGED_SIGNIFICANT_FIGURES = 2
HEDGED_RELATIVE_TOLERANCE = 0.01
MAX_REPAIR_DROPPED_SHARE = 0.4
# Longest draft the verifier will scan. The writer is told to stay under 300 words (about 2,500
# characters); the number/date scanners grow faster than linearly on pathological digit runs.
VERIFIER_MAX_CHARS = 6000

# Intent sets used by planning and writer selection (spec/agent.md section 8 per-intent table).
COMPLEX_INTENTS = frozenset({"stock_overview", "decision_question", "compare", "portfolio_review", "trade_review"})
SIMPLE_AI_INTENTS = frozenset({"news", "pattern"})
FIXED_MESSAGE_INTENTS = frozenset({"market", "sector", "ranked_list", "past_performance", "out_of_scope", "action"})

ENTITY_MEMORY_IDLE_HOURS = 24
