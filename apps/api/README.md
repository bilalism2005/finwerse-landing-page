# Finwerse API

FastAPI service that fetches market/fundamental data, computes stock scores, and serves them to the web/mobile clients.

## Stack
- **FastAPI** + **Uvicorn**
- **SQLAlchemy** (ORM) → **Postgres** (`DATABASE_URL`)
- **APScheduler** — daily batch job at 10:15 UTC (3:45 PM IST)
- **pandas** / **pandas-ta** — indicator math
- **httpx** + **pyotp** (TOTP) — external data sources (EODHD, IndianAPI, Angel One)

## Setup

Requires **Python 3.12.2** (see `.python-version`).

```bash
cd apps/api
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

### Environment

Copy and fill in `apps/api/.env`:
```bash
cp .env.example .env
```

Required variables:
```bash
DATABASE_URL=postgresql://user:pass@host:5432/dbname

# External market-data providers (all required for a full batch run)
INDIANAPI_KEY=...
EODHD_API_KEY=...
ANGEL_ONE_CLIENT_ID=...
ANGEL_ONE_PIN=...
ANGEL_ONE_TOTP_SECRET=...
ANGEL_ONE_API_KEY=...

# Login-token verification (public project URL; API refuses to start without it)
SUPABASE_URL=https://<ref>.supabase.co
# Optional: legacy HS256 tokens only (secret)
SUPABASE_JWT_SECRET=...
```

> On Render the secrets are set as `sync: false` env vars in the dashboard, so they must be added manually. `SUPABASE_URL` is the public project address (not a secret) and is a plain value in `render.yaml`. Locally everything lives in `.env` (git-ignored).

### Database + first run

```bash
python init_db.py        # create tables from models.py
python seed_and_run.py   # seed data and run one full batch so scores exist
```

`BatchProcessor` (in `services/batch_processor.py`) reads from `data_fetcher.py`, scores via `scoring.py`, and writes rows to the `StockScore` table.

## Run

```bash
uvicorn main:app --host 0.0.0.0 --port 8000
```

- Health: `GET /` → `{"status":"healthy"}`
- Stocks:
  - `GET /stocks/top?score_type=overall&timeframe=short&limit=10`
  - `GET /stocks/search?q=INFY&timeframe=short`
  - `GET /stocks/{symbol}/score?timeframe=medium`

`score_type` ∈ `overall|technical|safety|sentiment`; `timeframe` ∈ `short|medium|long`.

## Ask AI agent checks

```bash
# working directory: apps/api
venv/Scripts/python.exe verify_agent.py
```

Offline probe of the Ask AI agent core (graph paths, tools, fallbacks, loop limit, verifier, cards, resolver, model layer, thread ownership, whole-turn cap, and the fixed question set). Exit code 1 on any failure; it prints `ALL CHECKS PASSED` at the end. It uses fake models and a fake repository (`agent_testing/`), no database and no network, and never touches a real `GROQ_API_KEY` in your environment. Its false-rejection figure is a synthetic check on template-written drafts, not a measurement of real model output.

## Ask AI Stage 2a (persistence, gate, endpoints)

The new `/chat/*` endpoints (`routers/chat.py`) are **off by default**: with `CHAT_V2_ENABLED` unset or false every `/chat/*` route answers `404`. The old `POST /chatbot/ask` is untouched. All routes need the strict login (`get_current_user`).

Environment variable **names** (values go in `.env` / Render env vars only, never in source; none is needed to start the API):

| Variable | Purpose |
|---|---|
| `CHAT_V2_ENABLED` | `true` switches the `/chat/*` endpoints on (default false) |
| `CHECKPOINT_DATABASE_URL` | Postgres connection for the LangGraph checkpointer (psycopg 3). Must be a **direct or session-mode** connection, not the Supabase transaction pooler (port 6543). Falls back to `DATABASE_URL` only if that is not a transaction pooler. Unset: `POST /chat/stream` answers `503 not_configured` |
| `REDIS_URL` or `KEY_VALUE_URL` | Render Key Value for rate-limit counters and per-thread locks. Unset: a single-instance in-process limiter is used (logged as such); unreachable: in-process counters at half the caps |
| `CHAT_QUERY_LOG_ENABLED` | `true` writes `chat_runs` (default false; keep false until the notice and consent screen ship) |
| `CHAT_PSEUDO_SECRET` | server secret for `user_pseudo_id` (HMAC). Unset: the query log stays disabled; there is no default (`ANALYTICS_PSEUDONYM_KEY`, the spec's name, is also read) |
| `CHAT_NOTICE_VERSION` | current notice version (default `draft-1`); a new value re-requires acceptance |
| `CHAT_DAILY_AI_BUDGET_USD`, `CHAT_COST_PER_1K_IN_USD`, `CHAT_COST_PER_1K_OUT_USD` | daily AI cost cap per user and the price estimate behind it (placeholders to tune) |
| `CHAT_TEXT_RETENTION_MONTHS`, `CHAT_ACTION_RETENTION_MONTHS`, `CHAT_CHECKPOINT_RETENTION_DAYS`, `CHAT_QUEUE_PRUNE_DAYS` | retention numbers (defaults 12, 24, 7, 30; owner and legal pending) |
| `CHAT_TRUSTED_PROXY_HOPS` | how many proxy hops to trust in `X-Forwarded-For` for the per-IP limit (default 1) |

Manual steps (run by the owner, after the Ask AI tables from `spec/data.md` exist):

```bash
# working directory: apps/api
venv/Scripts/python.exe -m agent.checkpoint setup    # creates LangGraph's checkpoint tables (needs CHECKPOINT_DATABASE_URL)
```

Maintenance functions, **not scheduled yet** (the daily job will call them later): `ChatService().run_retention()` (12-month text, 24-month action text, 7-day checkpoints, processed-queue pruning; safe to re-run) and `ChatService().cleanup_checkpoints()`.

Offline probe (no database, no network, fake Redis, recorded SQL compiled against the PostgreSQL dialect):

```bash
# working directory: apps/api
venv/Scripts/python.exe verify_chat_api.py
```

Exit code 1 on any failure; prints `ALL CHECKS PASSED`. It cannot prove that Postgres accepts the SQL or how the real checkpointer and Redis behave; that needs a live smoke test.

## Ask AI Stage 2b (live data, queue drain, summary, profile, new tools)

Built behind the same `CHAT_V2_ENABLED` switch (off by default). What it adds, in `agent/`:

- **Live quote** (`live_quote.py`): Angel One quote client behind the live-quote interface. 60 s cache in market hours (15 min when closed), a circuit breaker, a chat-lane rate limit of its own (1 request per second in Key Value, 0.5 while a batch run is `running`), 2 s fast-path cap enforced by the caller. Used by the price fallback (stored candle missing or stale) and by the market tool (Nifty 50, token 99926000).
- **Live news** (`live_news.py`): IndianAPI news client with its own capped lane (`api_usage` row `indianapi_chat`, 950 calls per 30-day cycle), 6 h per-stock cache, breaker, per-user (3 a day), hourly (4) and daily-allowance limits. Results are only appended to `ingest_queue`; Twitter is the second source; a refused or exhausted lane makes the answer say news could not be refreshed.
- **Daily job drain** (`services/batch_processor.py` `drain_ingest_queue`, called by `services/batch_jobs.py` before Job B scores any stock, and by `scripts/run_daily_batch.py`): applies pending `news_article` rows to `stock_news` through the batch's own article path, bounded (200 rows, 120 s, 3 attempts per row).
- **Rolling summary** (`summary.py`), **profile writes from what the user states** (`profile.py`), and the **market, highest-scores, trade-review and portfolio-health tools** plus education with draft cards (`tools.py`, `templates.py`, `graph.py`).

Environment variable **names** added (values in `.env` / Render only): `BATCH_INDIANAPI_CYCLE_CAP` (the batch's IndianAPI hard stop per cycle, default 9500; **launch checklist: set 8550 when the chat opens to real users**), `ASK_AI_SUMMARY_MODEL` (default `openai/gpt-oss-20b`), `ASK_AI_LIQUIDITY_FLOOR_RS` (highest-scores liquidity floor, default 5,000,000). Existing names reused: `ANGEL_ONE_CLIENT_ID`, `ANGEL_ONE_PIN` (or `ANGEL_ONE_PASSWORD`), `ANGEL_ONE_API_KEY`, `ANGEL_ONE_TOTP_SECRET` (or `ANGEL_ONE_TOTP_KEY`), `INDIANAPI_KEY`, `GROQ_API_KEY`, `REDIS_URL`.

Offline probe (no database, no network, fake HTTP and Key Value, recorded SQL compiled against the PostgreSQL dialect):

```bash
# working directory: apps/api
venv/Scripts/python.exe verify_chat_tools.py
```

Exit code 1 on any failure; prints `ALL CHECKS PASSED`. It also runs the whole fixed question set (`agent_testing/question_set.json`, a growing fixed set of about 50 planned) against the fakes. It cannot prove real Angel One, IndianAPI, Postgres or Redis behaviour; the owner runs the live smoke tests.

### Ask AI Stage 3a: actions with confirmation (switch still off)

- **Planner** (`agent/actions.py`): code only. The model never writes; parameters (stock, quantity, price, date, alert condition) are read from the user's own message and answers, validated, and shown on a confirmation card (`confirm` event). Missing fields are asked with the existing `choices` pause.
- **`ActionService`** (`agent/action_service.py`): `chat_actions` audit rows (propose, decide, cancel) and the only place a write is executed, through `services/portfolio_actions.py` (the REST routes' own code, moved there unchanged), inside one transaction with a savepoint.
- **`POST /chat/confirm`** (`routers/chat.py`): body `{thread_id, pending_id, action_id, confirmation_token, decision}`; a typed "yes" arrives through `/chat/stream` and is handled by the graph.
- New alert-edit function `edit_alert` (active alerts only; a fired alert is not re-armed).

New environment variable name: `CHAT_ACTION_PROPOSALS_PER_HOUR` (optional, default 20).

```bash
# working directory: apps/api
venv/Scripts/python.exe verify_chat_actions.py
```

Exit code 1 on any failure; prints `ALL CHECKS PASSED`. Fake models, an in-memory fake session with real savepoint/rollback semantics, no network, no database. It cannot prove PostgreSQL row locks, CHECK constraints or two taps at the same instant; the owner runs the live smoke test.

### Ask AI trade flow: record-or-analyse (D8) and add-this-trade (D9)

- The router **model** labels a past-tense trade statement (`trade_statement`: `none`, `past_sale`, `past_purchase`); **code** (`agent/trades.py`, the `trade_intent` node in `agent/graph.py`) reads the quantity, price and date, then asks ONE question with two buttons ("Record it in my portfolio" / "Analyse this trade"). Keyword rules are only the fallback while the router model is down.
- A trade is analysed only if it is saved as a closed trade. Otherwise the chat says so and offers "Add this trade" (or "Add a trade", or "Record the sale" for a stock still held). "Add this trade" asks the missing details one at a time, shows one confirmation card, and on confirm saves the holding and its sale in ONE transaction with ONE `chat_actions` row (stored as `record_sale` with `params.closed_trade = true`, so no table change is needed).

```bash
# working directory: apps/api
venv/Scripts/python.exe verify_chat_trades.py
```

Exit code 1 on any failure; prints `ALL CHECKS PASSED`. Scripted router model, fake repository, in-memory fake session with real savepoint/rollback semantics, no network, no database. It cannot prove PostgreSQL row locks or CHECK constraints; the owner runs the live smoke test.

### 2026-12-27 audit fixes: news sentiment, Impulse Analyzer, account deletion

Apply `migrations_manual/2026-12-27_news_sentiment_fix.sql` (additive) before deploying this code. `..._phase2.sql` waits until production no longer inserts news with `ON CONFLICT (source_url)`.

```bash
# working directory: apps/api
venv/Scripts/python.exe verify_news_sentiment_fix.py   # sentiment-feed.md N1-N19 (fake Groq, recording session)
venv/Scripts/python.exe verify_impulse_clarity.py      # impulse-analyzer.md I1-I4, golden values against HEAD
venv/Scripts/python.exe verify_account_deletion.py     # DELETE /account (two fake users, fake admin API)
# One-off re-score of stored news (by hand only). Dry run by default: writes a CSV, no database write.
venv/Scripts/python.exe -m scripts.rescore_news_sentiment --compare-csv ../../research/news-sentiment-validation/sample.csv
venv/Scripts/python.exe -m scripts.rescore_news_sentiment --apply      # only after the validation gate passes
```

Each verify script exits 1 on any failure and prints `ALL CHECKS PASSED`; none uses the network or a database. The re-score script exits 2 with "Rate limited, run again later" when both Groq models answer 429; run it again to continue.

## Notes
- The app's `startup_event` starts the background scheduler. In production use the cron trigger; locally the batch only runs once at 10:15 UTC unless you call `seed_and_run.py`.
- `scratch/` and the `test_*.py` / `verify_*.py` scripts are developer probes — safe to ignore for normal operation.
