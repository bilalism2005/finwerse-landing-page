# AI Agent Rules

**These rules apply to every Claude Code session in this repo.**

Read this file completely before doing anything else. Adapted from `smallTechOrg/zero-shot-claude-boilerplate`'s `harness/rules/ai-agents.md` — the universal rules are kept, the `uv run`/Alembic/single-service assumptions are replaced with finwerse's real 3-surface stack (`apps/web` bun/npm, `apps/api` pip/venv, `apps/mobile` bun/npm+Expo).

---

## ⚠ Non-Negotiable Rules

These rules are never optional, never skipped, and must survive context compression.

1. **README must always be accurate.** Every command in `README.md` (root) and `apps/api/README.md` must work exactly as written, from the directory stated. Before ending any session or marking any work complete: run the README commands yourself if you touched anything they document — if any fail, fix the README first.

2. **Never claim a test passed if you didn't run it.** "It should work" is not a passing test. Run the actual test command for the surface you touched (see `## Test Commands` below). Show the output. If you can't run it, say so — do not fabricate results.

3. **Commands use the right package-manager prefix per surface.** `apps/web` and `apps/mobile`: `bun run <script>` (npm/yarn lockfiles also present — match whichever the user is actually using if unclear, but default to `bun` per the root README). `apps/api`: activate the venv or prefix with the venv's Python (`apps/api/.venv/Scripts/python` on Windows, `apps/api/.venv/bin/python` on Unix) — there is no `uv`, no `pyproject.toml` in `apps/api`; it's plain `pip install -r requirements.txt` into a `venv`.

4. **Working directory must be explicit.** Any doc section with shell commands must state the exact working directory (`apps/web`, `apps/api`, or `apps/mobile`) at the top of the code block — finwerse is a monorepo, "run from project root" is ambiguous.

5. **No SQLite substitute for Postgres.** finwerse's production DB is Supabase Postgres (with `pgvector`). Tests and local dev must run against Postgres — never SQLite as a stand-in, since `pgvector`/`UUID` column types and Postgres-specific SQL (e.g. `analyzer.py`'s raw `EXTRACT(EPOCH FROM ...)` query) don't behave identically on SQLite.

6. **Golden-path smoke coverage before calling a change done.** If the change touches an HTTP surface, exercise the primary path end-to-end (not just unit-test the function in isolation) and confirm the actual response content, not just a status code.

7. **Real-key testing is the default for anything hitting Groq, twitterapi.io, or the market-data providers.** There is no offline-passing requirement for these paths — a stub is acceptable only for CI runs that genuinely lack keys, guarded with a skip, never presented as a passing gate.

8. **Every commit must be pushed immediately, to `staging`, never `main`.** See `harness/rules/git.md` — this is the most load-bearing rule in this repo given the standing branch policy.

9. **Never compute a score inline in a router.** All scores (technical, safety, sentiment, overall, probability scores, ranked lists) are computed by the daily batch (`services/batch_processor.py`, `services/scoring.py`). If a feature seems to need a live score, the batch job's output is missing a field. **Changed by the owner 2026-12-19:** the Ask AI agent may fetch live data (price, news) and run small bounded calculations at request time, and (owner 2027-01-02) the stock page may fetch one live price for one stock when the user taps "Check the live price" (`GET /stocks/{symbol}/live-price`), both only inside the budgets, caches, rate limits, circuit breakers and write-back queue defined in `spec/architecture.md` (request-time work policy); request code never writes directly into batch-owned tables.

10. **Never hardcode a secret or a secret fallback in source.** See the live finding already documented in `harness/rules/secret-hygiene.md` — do not repeat that pattern elsewhere.

---

## Test Commands

| Surface | Command | Working dir |
|---|---|---|
| `apps/web` | `bun run test` (vitest) | `apps/web` |
| `apps/mobile` | `npm run test:search` (Node's built-in test runner on `src/search/matcher.test.ts`; needs Node 22.18+ for native TypeScript stripping) covers only the pure stock-search code (matcher, index validation, paging, row labels). There is still no automated test for screens or components, so UI changes also need manual smoke-testing via `expo start`. Type-check with `npx tsc --noEmit` (baseline: one pre-existing error at `app/_layout.tsx(130,64)`). | `apps/mobile` |
| `apps/api` | Login verification: `venv/Scripts/python.exe verify_login_verification.py` (exit code 1 on failure; no network, no database). Price adjustment: `venv/Scripts/python.exe verify_price_adjustment.py`, and the others through a stub runner where the machine blocks compiled libraries. Ask AI agent core (Stage 1): `venv/Scripts/python.exe verify_agent.py` (exit code 1 on failure; fake models and repository, no network, no database; prints `ALL CHECKS PASSED`). Ask AI Stage 2a (persistence, gate, endpoints): `venv/Scripts/python.exe verify_chat_api.py` (exit code 1 on failure; fake models, fake Redis, a recording fake session whose SQL is compiled against the PostgreSQL dialect, no network, no database connection; prints `ALL CHECKS PASSED`; it cannot prove real Postgres, psycopg or Redis behaviour, which needs a live smoke test). Ask AI Stage 2b (live Angel One quote and IndianAPI news clients, the daily-job drain of `ingest_queue`, `BATCH_INDIANAPI_CYCLE_CAP`, rolling summary, profile writes, the new tools and the fixed question set, which keeps growing toward about 50 questions): `venv/Scripts/python.exe verify_chat_tools.py` (exit code 1 on failure; fake HTTP, fake Key Value, a recording session whose SQL is compiled against the PostgreSQL dialect, no network, no database; prints `ALL CHECKS PASSED`; it cannot prove real Angel One, IndianAPI or Postgres behaviour). Ask AI Stage 3a (the action branch: planner, `chat_actions` audit, confirm/execute with rollback, typed yes, `POST /chat/confirm`, prompt-injection and wording checks): `venv/Scripts/python.exe verify_chat_actions.py` (exit code 1 on failure; fake models, in-memory fake session with real savepoint/rollback semantics, no network, no database; prints `ALL CHECKS PASSED`; it cannot prove PostgreSQL row locks or CHECK constraints, which need a live smoke test). Ask AI fixes of 2026-12-20 (ranked questions with no stock and ask-at-most-once, trade review of all closed trades, the resolution note and "my <stock> trace" routing, the narrower under-review scope, the sale price from the day's close, with in-process mutation checks): `venv/Scripts/python.exe verify_chat_fixes.py` (exit code 1 on failure; fake models, fake repository, SQL compiled against the PostgreSQL dialect on a recording session, no network, no database; prints `ALL CHECKS PASSED`; it cannot prove real Postgres behaviour, which a read-only live smoke covers). Ask AI writer quality (Unicode normalisation and table flattening in the verifier, cut-off and empty replies as failed attempts, retry order, low reasoning effort and token cap, the D7 prompts, the compact safe template, the ranked-answer first sentence, the indicator-gap labels, split-letter banned-word folding and sentence-drop repair): `venv/Scripts/python.exe verify_writer_quality.py` (exit code 1 on failure; fake models and clients, no network, no database; prints `ALL CHECKS PASSED`). Ask AI trade flow (D8 record-or-analyse question labelled by the router model's `trade_statement` field, D9 analysis only of saved closed trades, "Add this trade" with one confirmation and an atomic holding-plus-sale save, with in-memory mutation checks): `venv/Scripts/python.exe verify_chat_trades.py` (exit code 1 on failure; scripted router model, fake repository, in-memory fake session with real savepoint/rollback semantics, no network, no database; prints `ALL CHECKS PASSED`; it cannot prove PostgreSQL row locks or CHECK constraints, which need a live smoke test). Ask AI robustness (D10 to D14: the structural discovery rule over the router model's labels, the buttons card when the router model is down, the code-built verdict line and the cannot-forecast sentence, the resolver's confidence tiers, plain-word filter and the "Do you mean?" card, criteria requests, the Twitter 410 skip, the `asks_to_act` line scope, the 174-question no-mention corpus, router field caps and criteria-echo advice filter, the router evaluation set and its offline mode, with in-process mutation checks): `venv/Scripts/python.exe verify_chat_robustness.py` (exit code 1 on failure; fake models, fake HTTP, no network, no database; prints `ALL CHECKS PASSED`; set `ASK_AI_SYMBOL_ROWS_JSON` to a SELECT export of `symbol_mapping` to also run the corpus on the full table; the real-model router evaluation is `agent_testing/run_router_eval.py --mode model`, which stops at the first rate limit and reports "not run"). Ask AI answer experience v3, stage V3-1 (answer blocks built from facts, importance ordering recomputed from the `services/scoring.py` weight constants, digit-free prose with the `prose_digit` allow-list and auto-repair, `block_trace` dropping, chips and the chip gate, the SSE `blocks`/`chips` events and the persisted payload, the old-client fallback, the horizon behaviour, the digit-free card fields, with in-process mutation checks): `venv/Scripts/python.exe verify_chat_blocks.py` (exit code 1 on failure; fake models and repository, in-memory limiter, no network, no database writes; the stored-score honesty check reads the live database with SELECT only when `DATABASE_URL` is set and prints SKIP otherwise; prints `ALL CHECKS PASSED`). Ask AI plain-language gate (Flesch-Kincaid estimate over every card field, fixed template and block caption; fails above grade 7 or a sentence over 18 words; reports the mean, target 5.5 or lower): `venv/Scripts/python.exe verify_plain_language.py` (exit code 1 on failure; offline). Chat service reads (find_chip owner scoping, client_payload, context text without block text, on a throw-away SQLite file): `venv/Scripts/python.exe verify_chat_service.py` (exit code 1 on failure; prints `ALL CHECKS PASSED`). The batch scripts that touch the changed batch code (`verify_batch_concurrency.py`, `verify_batch_perf_stage_a.py`, `verify_batch_split.py`, `verify_quota_plan.py`, `verify_sentiment_fallback.py`, `verify_tail_mode.py`, `verify_price_adjustment_batch.py`) run through a stub runner where the machine blocks `finvader`/`trafilatura`. Data Foundations (Nifty history, daily score snapshot, listing events): `venv/Scripts/python.exe verify_data_foundations.py` (exit code 1 on failure; fake Angel One rows, fake stores, SQL compiled against the PostgreSQL dialect, no network, no database; prints `ALL CHECKS PASSED`; it cannot prove real PostgreSQL behaviour) and `venv/Scripts/python.exe verify_scoring_golden.py` (existing score values unchanged, tolerance 1e-9; offline). Read-only live checks: `venv/Scripts/python.exe -m scripts.verify_nifty_index_live` (database and Angel One), `venv/Scripts/python.exe -m scripts.backfill_nifty_index --dry-run` (Angel One), `venv/Scripts/python.exe -m scripts.sync_listing_status --dry-run` (NSE download and database) and, only after the DDL, `venv/Scripts/python.exe -m scripts.snapshot_scores --dry-run` (runs the insert in a transaction and rolls it back). Probability-score training harness (offline, never deployed): `python verify_training.py` with a Python that has `training/requirements.txt` (scikit-learn is not in the service venv; synthetic prices, no network, no database; prints `ALL CHECKS PASSED`). Scores card price levels and the live price (rule 72: the ₹0.05 level formula, `base_close`, the probability response fields, `GET /stocks/{symbol}/live-price` with a fake quote client): `venv/Scripts/python.exe verify_probability_levels.py` through the stub runner (exit code 1 on failure; no network; prints `ALL CHECKS PASSED`). Home top 10 by rank (rule 73: `GET /stocks/top-ranked`, ordering by rise then rank, tie-break, the 10 cap, null base price, cache): `venv/Scripts/python.exe verify_top_ranked.py` through the stub runner (prints `ALL CHECKS PASSED`). Otherwise no general test runner is confirmed as wired up — `apps/api/test_*.py` / `verify_*.py` files exist at the root but per the main `README.md`'s own note, these are "developer probes, not part of the running service." **Before claiming a passing test for `apps/api`, confirm what (if anything) is the real test command — do not assume `pytest` just runs cleanly.** | `apps/api` |

## Session Start Checklist

- [ ] Read `spec/roadmap.md` — know what's built, what's a known gap, what's next
- [ ] If working on a specific capability, read its file in `spec/capabilities/`, plus `spec/api.md`/`spec/data.md`/`spec/agent.md`/`spec/ui.md` as relevant
- [ ] Run `git status` — working tree must be clean before starting, and you must be on (or branching cleanly from) `staging`, never `main`
- [ ] To find code, query the graphify map first (`CLAUDE.md` -> graphify); specs and rules are still read directly
- [ ] Confirm which surface(s) you're touching (`apps/web`, `apps/api`, `apps/mobile`) and use that surface's package manager / working directory per the table above

## Spec-First Rule

**No code change without a spec backing it.** If asked to implement something not in `spec/`, stop, tell the user what's missing, propose adding it to the relevant `spec/capabilities/*.md` (or a new file) first, and wait for confirmation before writing code. See `harness/patterns/spec-driven.md`.

## Test Before Claiming Done

A change is not done until its surface's real test path (or a manual smoke run, if no test runner is confirmed) has actually been executed and shown passing output. "It looks right" is not verification.

## Error Resilience

Every external call (API, database, LLM) must have:
- Error handling that doesn't crash the request/batch job
- Logged failures
- Graceful degradation matching the existing pattern in this codebase — e.g. `tool_comprehensive_stock_analysis`'s per-tool try/except, or the batch job's per-stock `data_status` degradation, rather than failing the whole operation

## No Gold-Plating

Build what the spec says, nothing more. No extra features "while you're in there," no refactoring outside the current task's scope, no premature abstractions.

## When Stuck

If requirements are unclear or the spec is ambiguous: stop, state the specific question or ambiguity, propose an interpretation if you have one, and wait for confirmation rather than guessing.

## Closing a Session

Before ending a session:
- [ ] Working tree is clean, committed and pushed to `staging`
- [ ] Whatever surface(s) you touched have been smoke-tested per the table above
- [ ] `spec/` updated if you changed behavior that a capability file, `api.md`, `data.md`, or `agent.md` describes
