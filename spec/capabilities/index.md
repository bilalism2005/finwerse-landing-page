# Capabilities Index

## What Is a Capability?

A capability is a single, discrete action or behavior finwerse performs. Examples: "compute the four scores for a stock," "let a user answer a free-text question about a stock via the AI chatbot," "quantify the rupee cost of a user's impulse trades."

## Capabilities in This Project

| Capability | File | Status |
|---|---|---|
| Stock Analytics Dashboard | [stock-analytics-dashboard.md](stock-analytics-dashboard.md) | Built |
| Portfolio Connect | [portfolio-connect.md](portfolio-connect.md) | Built |
| Portfolio Health | [portfolio-health.md](portfolio-health.md) | Built |
| Ask AI Chatbot (rebuild as a LangGraph agent: logged-in only, grounded answers, actions with confirmation; design in `spec/agent.md`) | [ask-ai-chatbot.md](ask-ai-chatbot.md) | Old two-call design built; **rebuild spec'd 2026-12-19, not built** (22 decisions at the top of the file, 21 of 22 closed by the owner on 2026-12-19; still open: C10 only (the "what usually happens" and horizon wording, needs Sai Krishna and possibly legal advice); depends on strict login verification and, for some answers, on data products that do not exist yet) |
| Explainer Cards (our own plain-language card for every signal, number, label and term the chatbot can show; `missing_card` tracking) | [explainer-cards.md](explainer-cards.md) | Spec'd 2026-12-19, not built (card texts are written and owner-reviewed during the build) |
| Ask AI Query Log, Analytics, Improvement Loop and Privacy (the five chat tables, views, consent, retention; needs the owner, Sai Krishna and possibly legal advice) | [ask-ai-query-log.md](ask-ai-query-log.md) | Spec'd 2026-12-19, not built (no legal conclusions stated) |
| NSE Filings RAG (sub-component of Ask AI Chatbot) | [nse-filings-rag.md](nse-filings-rag.md) | Built |
| Alerts | [alerts.md](alerts.md) | Built (1 known gap — see file) |
| Impulse Analyzer | [impulse-analyzer.md](impulse-analyzer.md) | Built (1 known gap — see file) |
| Sentiment Feed | [sentiment-feed.md](sentiment-feed.md) | Built; sentiment re-scoring, tagging and freshness fix built on staging 2026-12-27 (not on main), with the AI scorer switch off (validation failed, O-N6), the re-score not applied and the one-row-per-stock key (phase 2) pending |
| Daily Batch Data Refresh (IndianAPI quota governance; supports all scoring capabilities) | [daily-batch-data-refresh.md](daily-batch-data-refresh.md) | Spec'd 2026-11-28, not yet built |
| Batch Performance (Part 2 of the daily batch: timing, rate limiter, technical tail mode, concurrency, split cron) | [batch-performance.md](batch-performance.md) | Spec'd 2026-11-28, not yet built |
| Stock Search (instant, typo-tolerant, name-aware; mobile on-device index) | [stock-search.md](stock-search.md) | Built, verified, pending deploy + first name sync (2026-11-28) |
| Price Adjustment for Corporate Actions + ETF exclusion from the training universe (supports all price-derived scores; step 1 of the probability-scores plan) | [price-adjustment.md](price-adjustment.md) | Spec'd 2026-12-19; built and run on staging (2026-12-20), production waits for the staging-to-main PR (fully automatic, NSE-sourced, quarantine for the unproven) |
| Data Foundations for the Probability Models (Phase 1: Nifty 50 history, daily history of all four scores, listing events, training-universe and cost rules) | [data-foundations-for-models.md](data-foundations-for-models.md) | Spec'd 2026-12-20, approved to build by the owner, not built (`apps/api` only, one manual DDL migration) |
| Probability Scores and Strategy Library (programme: profit and beat-Nifty-50 scores, walk-forward framework, locked final exam, pass marks, phases 2-4) | [probability-scores.md](probability-scores.md) | Spec'd 2026-12-20, not built; Phase 1 is the file above; open decisions O1-O6 in the file |
| Strict Login Token Verification (security hardening of `apps/api` auth; prerequisite for a login-required chatbot) | [login-verification.md](login-verification.md) | Spec'd 2026-12-19, not built (staged rollout via temporary `AUTH_MODE=shadow` on staging; open decisions in the file) |
| Account Deletion (in-app "Delete my account", `DELETE /account`, public deletion page for the app stores) | [account-deletion.md](account-deletion.md) | Endpoint and in-app delete built on staging 2026-12-27 (not on main); returns `503` until the owner sets `SUPABASE_SERVICE_ROLE_KEY` in Render; public web page not built (owner actions: support email, public page location, O-A1) |
| Chart Analyzer | [chart-analyzer.md](chart-analyzer.md) | Not built — placeholder only |

See `spec/roadmap.md` → Build Status for the full picture including drift found during this migration (2026-08-23).

## How to Add a New Capability

Once `/zero-shot-build` is ported (see `CLAUDE.md`), run it with the capability description. The `spec-writer` sub-agent will:
1. Create a new file in this directory (`<name>.md`, no number prefix)
2. Update this index
3. Flag any dependencies on existing capabilities (see `spec/roadmap.md` → Cross-Feature Dependencies pattern: several capabilities share `portfolio_holdings` and `stock_historical_scores` as prerequisites)
4. Self-review that it fits `spec/architecture.md` and `spec/data.md` before returning

## Capability File Template

Each capability file answers:
- **What it does** (one sentence)
- **Inputs** (what data it receives)
- **Outputs** (what it produces)
- **External calls** (APIs, LLMs, databases it touches)
- **Business rules** (the locked decisions from the original PRDs — thresholds, formulas, edge cases)
- **Success criteria** (checked `[x]` where verified against running code during the 2026-08-23 migration, unchecked `[ ]` where unverified or a known gap)
