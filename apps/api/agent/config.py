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
# Rolling summary (spec/agent.md section 11): once a thread passes SUMMARY_AFTER_TURNS user turns, a small model
# compresses the messages older than the writer window, again every SUMMARY_EVERY_MESSAGES new messages.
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
SUMMARY_MODEL_TIMEOUT_SECONDS = 8.0
SUMMARY_MAX_TOKENS = 220

# --- live providers (spec/architecture.md "Request-time work policy"; values are proposals tuned from use)
QUOTE_CACHE_SECONDS_OPEN = 60            # price quote cache in market hours
QUOTE_CACHE_SECONDS_CLOSED = 900         # ... and when the market is closed (15 min)
NEWS_CACHE_SECONDS = 6 * 3600            # live news per stock: 6 h
BREAKER_THRESHOLD = 5                    # same value as the batch's CIRCUIT_BREAKER_THRESHOLD
BREAKER_COOLDOWN_SECONDS = 120
ANGEL_CHAT_RPS = 1.0                     # chat lane's own cap, below the shared provider limit (spec: 1 request per second)
ANGEL_CHAT_RPS_BATCH_RUNNING = 0.5       # lower while a batch_runs row for today is running (batch has priority)
ANGEL_SLOT_WAIT_SECONDS = 1.5            # a chat call that cannot get a slot in this time gives up (stored data is used)
ANGEL_HTTP_TIMEOUT_SECONDS = 2.0
INDIANAPI_HTTP_TIMEOUT_SECONDS = 4.0
INDIANAPI_CHAT_LANE = "indianapi_chat"   # api_usage provider value of the chat lane counter (never the batch's row)
INDIANAPI_CHAT_CYCLE_CAP = 950           # 10% of the 10,000-call plan (C1, closed)
INDIANAPI_CYCLE_DAYS = 30
INDIANAPI_CHAT_PER_USER_PER_DAY = 3      # C2
INDIANAPI_CHAT_GLOBAL_PER_HOUR = 4       # architecture.md proposal
NIFTY50_KEY = "^NIFTY50"                 # internal key of the Nifty 50 index quote (Angel One token 99926000, exchange NSE)
RANKED_LIST_SIZE = 5                     # rows per holding period in a highest-scores list
RANKED_PROB_MAX = 15                     # listed stocks whose scores-card rows are read for the list's ▲/▼ moves (3 periods x 5)
RANKED_CANDIDATE_POOL = 60               # top scores read before the liquidity filter
LIQUIDITY_DAYS = 60                      # price-adjustment.md Open Decision 9 (proposal): median traded value over ~60 trading days
LIQUIDITY_FLOOR_RS = _env_float("ASK_AI_LIQUIDITY_FLOOR_RS", 5_000_000.0)   # proposal: 50 lakh median daily traded value

# --- model roles (spec/agent.md section 8). Verified 2026-12-19 against console.groq.com
# structured-outputs docs: openai/gpt-oss-20b and -120b support strict json_schema.
ROUTER_MODEL = _env("ASK_AI_ROUTER_MODEL", "openai/gpt-oss-120b")   # owner 2026-12-24: 120b, steadier on follow-ups
SIMPLE_WRITER_MODEL = _env("ASK_AI_SIMPLE_WRITER_MODEL", "openai/gpt-oss-20b")
COMPLEX_WRITER_MODEL = _env("ASK_AI_COMPLEX_WRITER_MODEL", "openai/gpt-oss-120b")
RETRY_WRITER_MODEL = _env("ASK_AI_RETRY_WRITER_MODEL", "claude-sonnet-5-5")
SUMMARY_MODEL = _env("ASK_AI_SUMMARY_MODEL", "openai/gpt-oss-20b")
# Router chain (rule 10i): the router model, then a second Groq model, then a small Claude model when ANTHROPIC_API_KEY is set (C11).
ROUTER_FALLBACK_MODEL = _env("ASK_AI_ROUTER_FALLBACK_MODEL", "openai/gpt-oss-20b")
ROUTER_OUTAGE_MODEL = _env("ASK_AI_ROUTER_OUTAGE_MODEL", "claude-haiku-4-5")
# Router calls use json_object mode and the code validates the fields (B1, 2026-12-20): the strict json_schema mode returned HTTP 400
# json_validate_failed on gpt-oss-20b for many ordinary questions, deterministically for the same message. Reasoning tokens count
# against max_tokens, so the cap leaves room for a pass at low effort (about 100 to 250 tokens) plus the JSON (about 120).
ROUTER_MAX_TOKENS = 900
ROUTER_REASONING_EFFORT = _env("ASK_AI_ROUTER_REASONING_EFFORT", "low")
ROUTER_RETRIES = 1                       # one more try of the whole chain on a 400 / parse failure (never on a rate limit)

PROMPT_VERSION = "2026-12-25.1"
# Writer calls (D6b, D6c, D7): low reasoning effort and a token cap sized for the 60-120 word answer shape. On
# gpt-oss the reasoning tokens count against max_tokens, so the cap leaves room for a short reasoning pass.
WRITER_REASONING_EFFORT = _env("ASK_AI_WRITER_REASONING_EFFORT", "low")
WRITER_MAX_TOKENS_COMPLEX = 600
WRITER_MAX_TOKENS_SIMPLE = 450
WRITER_MAX_TOKENS_SUMMARY = 500         # v3 summary: at most 45 words (60 deep); gpt-oss reasoning tokens count against this, so there is headroom
GRAPH_VERSION = "stage2b.0"

# --- data freshness thresholds. Price, scores and indicators count WEEKDAYS (Mon-Fri, no holiday calendar; owner decision 2026-12-20: 3);
# fundamentals count calendar days.
STALE_PRICE_DAYS = _env_float("ASK_AI_STALE_PRICE_DAYS", 3)
STALE_SCORES_DAYS = _env_float("ASK_AI_STALE_SCORES_DAYS", 3)
STALE_FUNDAMENTALS_DAYS = _env_float("ASK_AI_STALE_FUNDAMENTALS_DAYS", 120)
STALE_INDICATORS_DAYS = _env_float("ASK_AI_STALE_INDICATORS_DAYS", 3)

# --- verifier tolerances (ask-ai-chatbot.md rule 10a)
HEDGED_SIGNIFICANT_FIGURES = 2
HEDGED_RELATIVE_TOLERANCE = 0.01
MAX_REPAIR_DROPPED_SHARE = 0.4
# Longest draft the verifier will scan. The writer is told to write 60-120 words (about 800
# characters); the number/date scanners grow faster than linearly on pathological digit runs.
VERIFIER_MAX_CHARS = 6000

# Intent sets used by planning and writer selection (spec/agent.md section 8 per-intent table).
COMPLEX_INTENTS = frozenset({"stock_overview", "decision_question", "compare", "portfolio_review", "trade_review"})
SIMPLE_AI_INTENTS = frozenset({"news", "pattern"})
FIXED_MESSAGE_INTENTS = frozenset({"sector", "past_performance", "out_of_scope", "action"})

ENTITY_MEMORY_IDLE_HOURS = 24

# --- under review (ask-ai-chatbot.md rule 13 / C25, 2026-12-20; the 120 days is a working value awaiting the owner)
# A stock is under review only for a corporate action that affects its current numbers: status 'applied' with no re-score yet,
# or status 'quarantined' of a split or bonus whose ex-date is within this many days. Old and 'other' quarantines do not count.
UNDER_REVIEW_QUARANTINE_DAYS = 120
UNDER_REVIEW_QUARANTINE_TYPES = ("split", "bonus")

# --- trade review (ask-ai-chatbot.md rule 26, D2)
CLOSE_LOOKBACK_DAYS = 10                 # the closing-price lookup looks back this many days for the last trading day (rule 21d)
TRADE_REVIEW_MAX_TRADES = 5              # several closed trades and none named: the most recent few, compact


# Owner 2026-12-24: the writer model words a stock answer (answer first, cards, points; agent/lead.py). "0" = the code-built words only.
CHAT_LEAD_WRITER = _env("CHAT_LEAD_WRITER", "1") not in ("0", "false", "off", "")
LEAD_WRITER_RETRIES = int(os.environ.get("CHAT_LEAD_WRITER_RETRIES", "1"))   # one more try with the check reasons before the code-built text
