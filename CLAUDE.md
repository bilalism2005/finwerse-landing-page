# Claude Code — Entry Point

Finwerse is a spec-driven product. Read this file first, then follow the instructions below.

## What This Repo Is

An AI-powered trading-intelligence platform for retail Indian equity cash-market traders — web (`apps/web`), API (`apps/api`), and mobile (`apps/mobile`), sharing auth/DB access via `packages/shared` + Supabase. The product is already built and running in production; `spec/` is its single source of truth, migrated 2026-08-23 from `PRODUCT_CONTEXT.md` + `prds/*.md` (kept in the repo as historical design narrative, no longer authoritative) using the structure demonstrated by `smallTechOrg/zero-shot-claude-boilerplate`, adapted for finwerse's real 3-surface stack.

## Your First Action Every Session

1. Read `harness/rules/ai-agents.md` — mandatory rules for all sessions in this repo.
2. Read `harness/rules/git.md` — this repo's git workflow is a **standing, non-negotiable rule**: all commits/pushes go to `staging`, never `main`; shipping to `main` happens only via a PR that **Sai Krishna (Small Tech)** reviews and merges — never you.
3. Run `git status` — confirm you're on (or branching cleanly from) `staging`, not `main`, and the tree is clean before starting.

## Spec Manifest (read what's relevant to your task)

```
spec/roadmap.md          ← what's built, known gaps, next increments — read this first
spec/architecture.md     ← system design, data flow, ## Stack
spec/capabilities/       ← one file per capability — read the one(s) you're touching
spec/data.md             ← the 10-table schema
spec/api.md              ← the REST surface
spec/ui.md               ← web + mobile screens
spec/agent.md            ← the Ask AI Chatbot's tool-calling design (finwerse's only agentic surface)

harness/rules/ai-agents.md          ← session rules, per-surface test commands
harness/rules/git.md                ← staging-only workflow (see above)
harness/rules/secret-hygiene.md     ← secrets discipline (has a live finding — read it)
harness/patterns/spec-driven.md     ← spec-first discipline
harness/patterns/tech-stack.md      ← finwerse's real stack rules (no Alembic, Postgres-only testing, per-surface deploy notes)
harness/patterns/code.md            ← naming, structure, framework notes per surface
harness/patterns/engineering-practices.md
harness/patterns/test-driven.md
harness/patterns/ui-ux.md
harness/patterns/agentic-ai.md      ← pattern catalogue, with finwerse's actual usage noted inline
```

## Standing Platform Rules (from `spec/roadmap.md` — repeated here because they're easy to violate by accident)

> Rules 1, 2, 4 and 5 were changed by the owner on 2026-12-19, and rule 5 again on 2027-01-02 (see `spec/roadmap.md` → "Standing rule changes decided by the owner on 2026-12-19" and "Standing rule change decided by the owner on 2027-01-02"). Sai Krishna reviews these changes in the staging→main PR.

1. Never use buy/sell/avoid/invest wording as a recommendation **anywhere, with no exception.** The former single exception (Portfolio Health's Bottleneck Report) was removed on 2026-12-19; that report is being rewritten in descriptive wording until then it remains a tracked gap.
2. All scores -100 to +100, same color bands everywhere (Red <40, Amber 41-65, Green 66-100) — **except** the two new probability scores (profit, beat Nifty 50), which are 0–100 with their own colour bands and replace the technical score only once their models are trained and validated. Until then every score stays as it is today.
3. Three fixed holding-period buckets everywhere: Short (7-30 days), Medium (1-4 months), Long (4-12 months).
4. Real numbers may be shown to users, **always together with a plain-language explanation of what they mean** (replaces the old "raw data is backend-only" rule).
5. **Request-time work policy** (replaces "no live computation at request time"). Scores, indicators, probability scores and ranked lists are still computed by the daily batch (Render cron, 3:45 PM IST / 10:15 UTC weekdays). The Ask AI agent may fetch live data (price, news) and do small bounded calculations at request time, and (owner 2027-01-02) the stock page may fetch one live price for one stock when the user taps "Check the live price" (`GET /stocks/{symbol}/live-price`), both only inside the budgets, caches, rate limits, circuit breakers and write-back queue defined in `spec/architecture.md`; request code never writes directly into batch-owned tables.

## Known Gaps (tracked deliberately — don't silently "fix" these without surfacing the decision first)

See `spec/roadmap.md` → Build Status for the full list, including: the Ask AI Chatbot's missing historical/backtest tool. (The unauthenticated `/analyzer/custom-impulse` endpoint previously tracked here was closed 2026-12-25: login required and rate limited.) (The hardcoded Twitter API key fallback in `apps/api/services/tools.py` previously tracked here was fixed 2026-08-26 — see `harness/rules/secret-hygiene.md` for the one remaining unconfirmed item: whether the exposed key value was ever rotated at the provider.)

## Skills (entry points)

| Skill / command | Purpose |
|---|---|
| `/zero-shot-build [idea]` | New capability, or a substantial change to an existing one — intake → `spec-writer` → build across whichever surface(s) it touches. |
| `/zero-shot-fix [target]` | Diagnose + fix a bug, error, failing test, or spec/code drift, then verify. |
| `/zero-shot-sync [scope]` | Reconcile `spec/` ↔ code so they match (spec wins, except where spec itself is wrong — surfaced, never silently rewritten). |
| `/design-review [screen or scope]` | HIG-grounded UI/UX audit (accessibility, contrast, platform conventions, motion) — vendored from `github.com/dickwu/apple-design-skill`, generalized for `apps/mobile`'s React Native (and `apps/web`, once wired to a real backend). Complements `harness/patterns/ui-ux.md`, which wins on any disagreement. |
| `/layout-review` | Spacing, alignment, symmetry and card rules with exact numbers (`apps/mobile/src/theme/layout.ts`), distilled from `ui-ux-pro-max` (MIT) + HIG layout. Use together with `/design-review` on any UI change. |

**Auto-invocation is the default.** Analyze every prompt for whether it calls for one of these — a described feature/change → `/zero-shot-build`; a reported bug/error/failing test → `/zero-shot-fix`; a request for an audit, drift check, or "does spec match code" (or your own uncertainty after a change) → `/zero-shot-sync`; a request for a design/UI audit or accessibility check, **or any UI/visual design change** to `apps/mobile`/`apps/web` → also invoke `/design-review` (scoped to only the reference docs relevant to what actually changed — a pure logic/bug fix with no visual change doesn't need it). Invoke the matching skill(s) yourself; the user does not need to type the slash command. Each skill still only acts on the user's own words for what the idea/problem actually is — you supply `$ARGUMENTS` from what they said, you don't invent the idea or the diagnosis yourself. All four also work as an explicit `/slash-command` when the user does type one.

## Sub-agents (the team)

| Agent | Role |
|---|---|
| `spec-writer` | Single design authority — writes/updates `spec/` for a capability, self-reviews. |
| `code-generator` | Implements ONE surface (`apps/web` \| `apps/api` \| `apps/mobile`) per invocation, plus its tests. Spawned once per touched surface for a multi-surface change. |
| `qa-auditor` | Independent, read-only: reviews + runs tests/smoke for a change (Mode A), and audits whole-tree spec↔code drift (Mode B). Classifies SPEC-vs-CODE root cause and routes fixes by surface in `/zero-shot-fix` and `/zero-shot-sync`. |
| `agent-builder` | Orchestrator for a change spanning multiple surfaces or needing staged delivery — fans out `code-generator` per surface in parallel, gates each with `qa-auditor`, owns git/PR. Skip for a single-surface, well-scoped change — call `spec-writer`/`code-generator`/`qa-auditor` directly instead. |

Pattern: `spec-writer` designs → `agent-builder` (or you, directly, for small changes) fans out `code-generator` per surface → `qa-auditor` gates each independently and audits drift. Nobody but the orchestrating skill/agent (or you) touches git — always to `staging`, always with an immediate push, never to `main`.

## For a task that doesn't fit any of the above

Not every change needs the multi-agent orchestration machinery — a small, well-scoped, single-surface fix can be done directly instead of spinning up separate `spec-writer`/`code-generator`/`qa-auditor` dispatches. **"Direct" scales down the orchestration, never the rigor.** Every change, regardless of size, still means: read the relevant `spec/` file(s) and `harness/rules/ai-agents.md` first, make the change, **actually run the real test/smoke command for that surface and show the output** (per rule 2 — "never claim a test passed if you didn't run it" has no size exception), update `spec/` if behavior changed, commit and push to `staging`. Reach for `/zero-shot-fix`/`/zero-shot-build`/`agent-builder` when the task is big enough, ambiguous enough, or multi-surface enough that the orchestration overhead itself earns its keep — not as a signal for when verification suddenly becomes required.

## graphify (code map)

A map of the code lives in `graphify-out/` (local, git-ignored). **The map is for finding code. `spec/` and `harness/` decide things.**

1. **Read the required harness, spec and rule files directly and in full**, as the sections above say. The map never replaces them.
2. **To find code, or see what a change affects, query the map first**, then read what it points to:
   `"$HOME/.graphify-venv/Scripts/graphify.exe" query "<words>"` (also `explain "<symbol>"`, `affected "<symbol>"`, `path "<a>" "<b>"`).
   Prefer exact symbol, file or table names over sentences; `affected` and `explain` are more reliable than free-text `query`.
3. **The map is a guide, not proof.** Verify anything important in the code, especially `INFERRED` links. An empty or odd answer is not evidence that something does not exist.
4. Put rule 2 in every sub-agent prompt that explores code.
5. A gate (`.claude/hooks/graphify_gate.py`, registered per machine in `.claude/settings.local.json`) blocks code search and code reading until the map has been queried in the last 30 minutes. Do not work around it.
6. Before every map query the gate runs `.claude/hooks/graphify_fresh.py`: code entries are rebuilt, and document entries whose file changed, was deleted or is ignored are removed. When it reports documents "NOT in the map", read those files directly; re-extracting them costs tokens, so do it only when the user asks ("update the map docs"). Superseded notes (`PRODUCT_CONTEXT.md`, `prds/`) stay in `.graphifyignore`.
7. Never install or upgrade graphify without the user asking. Pinned: `graphifyy==0.9.125` in `~/.graphify-venv`. Do not use Graphify Cloud.
