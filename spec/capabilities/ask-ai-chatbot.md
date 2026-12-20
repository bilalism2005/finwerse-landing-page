# Capability: Ask AI Chatbot (rebuild as a LangGraph agent)

## Status
**Spec'd 2026-12-19. Built on `staging` as of 2026-12-20: Stage 1 (agent core: graph, verifier, explainer cards, resolver, tools), Stage 2a (chat endpoints, notice gate, Postgres stores, query log), Stage 2b (live quote and live news clients, the `ingest_queue` drained by the daily job, rolling summary, profile writes from conversation, and the portfolio health, trade review, market, education and highest-scores tools) and Stage 3a (actions with confirmation, including the new alert-edit service function and `POST /chat/confirm`), plus the mobile v2 chat screen (`spec/ui.md`, behind `EXPO_PUBLIC_CHAT_V2`, default off).** The switch is `CHAT_V2_ENABLED` (default off; on for the staging service only; where it is off every `/chat` route returns `404`). **Still to do:** owner review of the 14 draft explainer cards and the draft notice text; flipping the mobile flag after device testing; removal of the old `/chatbot/ask` after the app update is out (C21; owner: remove once the new one is built); retention and cleanup jobs wired into the daily job; production rollout (a staging-to-main PR reviewed by Sai Krishna: not done); the Render Key Value instance; the Anthropic key (optional); turning on the query log only after the notice and consent screen ship; the C10 wording and the E3 wording; a re-issue path for a confirmation card lost to an app restart (rule 21b); the C24 decision; the AI planner for open questions (the `AgentDeps.ai_planner` hook; Stage 1 uses the deterministic planner) and the education retrieval index (education works from the explainer cards only); patterns, sector, Nifty history, probability scores and base rates (data products not built). The numbers in `spec/api.md` marked "proposal" (per-minute limits, the 0.50 USD daily AI budget placeholder, counting of failed gate checks, `CHAT_ACTION_PROPOSALS_PER_HOUR`) were chosen by the builders and await the owner. This file is the product behaviour of the rebuilt Ask AI chatbot. The agent design (state, nodes, edges, models, memory, timing) is `spec/agent.md`; the explainer-card library is [explainer-cards.md](explainer-cards.md); the query log and privacy design are [ask-ai-query-log.md](ask-ai-query-log.md); tables are in `spec/data.md`; endpoints and the event stream are in `spec/api.md`; the request-time work policy (budgets, caches, limits) is in `spec/architecture.md`. Every decision comes from the owner's confirmed research (`research/ask-ai-agent-evaluation.md`, `research/ask-ai-agent-architecture-v2.md`, `research/ask-ai-langgraph-design.md`, `research/strategy-families.md`).

**What is in production today** (the new chat is built but switched off) is the old two-call chatbot (`POST /chatbot/ask`, 7 tools, optional login, client-held history), described only as superseded in `spec/agent.md` section 14. Until this capability is built it stays as it is.

**Hard prerequisite:** strict login verification (`login-verification.md`) must be built first, because the new endpoint requires login through `get_current_user` and that dependency must verify signatures strictly before a login-only endpoint is meaningful.

**Several answers depend on data products that do not exist yet** (probability scores, patterns, sector data and Nifty storage, filings search vectors, base rates). Each has an honest "until it exists the agent says so" rule in the dependency table below. The agent is built and released in phases (`spec/roadmap.md` -> Next) and never pretends a data product exists.

Wording note: this repository is public; this file contains no secret and no attack detail.

## Open Decisions

Status key: **Proposal** = recommendation recorded, awaiting the owner; **Closed** = decided by the owner (source named); **Assumed** = adopted in this spec, to be confirmed. "Owner" = the user who runs finwerse day to day. "Sai" = Sai Krishna (Small Tech), reviewer of the staging-to-main PR. Numbers here are referred to from `spec/agent.md`, `spec/architecture.md`, `spec/api.md` and `spec/ui.md`.

| # | Decision | Status | Owner | Recommendation / resolution |
|---|---|---|---|---|
| C1 | Share of the IndianAPI monthly allowance the chatbot may use for live fetches | **Closed, revised** (owner, 2026-12-19) | - | The chat lane is capped at 10% of the plan: 950 calls per 30-day cycle, enforced from the start in its own `indianapi_chat` counter (`api_usage` lane row). **There are no users yet, so the daily batch budget stays unchanged:** its hard stop stays 9,500 per cycle, as a setting (`BATCH_INDIANAPI_CYCLE_CAP`, default 9,500). **Launch checklist item: when the chat is opened to real users, set the batch cap to 8,550 so batch plus chat stay inside the plan** (`spec/roadmap.md`). **Built in Stage 2b (on `staging`, active only where `CHAT_V2_ENABLED` is on):** the setting `BATCH_INDIANAPI_CYCLE_CAP` (default 9,500), the `indianapi_chat` lane counter (950 calls per 30-day cycle, not per day), per-stock news cache 6 h, per-user soft cap 3 per day and global soft cap 4 per hour; the API logs a warning when the chat is on and the batch cap is above 8,550. Launch step: set 8,550 on the news cron when real users arrive |
| C2 | Per-user and per-IP caps, daily AI budget, input length | **Closed: accepted as proposed** (owner, 2026-12-19); builder placeholders added 2026-12-20 | - | Per user: 20 messages per hour, 100 per day, 3 live IndianAPI fetches per day; per IP: 60 messages per hour; daily AI cost cap per user (cost estimate, `spec/architecture.md`); message length 1-2,000 characters (today's app limit is 500). Numbers to be tuned on real use. **Proposals chosen by the builders in Stage 2a, awaiting the owner** (listed in `spec/api.md` -> Rate limits): 30 per minute for writes and stream attempts, 60 reads per minute, a daily AI budget of 0.50 USD per user (a placeholder: no price table yet, `cost_usd` stays NULL), and failed gate checks after the rate-limit step still count |
| C3 | Probability scores are 0-100 but platform rule 2 says all scores are -100..+100 | **Closed** (owner, 2026-12-19) | - | Until the new probability models are trained and validated, the chatbot uses the **existing** scores on their current -100..+100 scale, unchanged. Only when the two probability scores (profit, beat Nifty 50) exist do they **replace the current technical score**, on the **0-100 scale with their own colour bands** (a deliberate exception to rule 2 for those two scores; proposed bands: red under 40, amber 40-60, green above 60, to be confirmed in the later probability spec; reconfirmed 2026-12-20: applied only once the models are trained and validated, and until then every score stays -100..+100 with today's bands). **Probability-score rankings and "what usually happens" base-rate statements are deferred until the probability scores exist** (owner: discuss then). A plain "highest existing scores" list over the current scores was built in Stage 2b (C24 pending) |
| C4 | Anonymous access | **Closed: no** (owner, 2026-12-19) | - | Logged-in users only. The endpoint uses `get_current_user`; the old optional-login behaviour is retired |
| C5 | Cache and rate-limit store | **Closed: Render Key Value** (Redis-compatible; owner, 2026-12-19) | - | Postgres holds queue, logs and conversation state. Behaviour when Key Value is down: C22 |
| C6 | Education sources | **Closed: own explainer cards only** (owner, 2026-12-19) | - | Nothing from Zerodha Varsity, NISM or SEBI is copied or indexed. "Learn more" links out are allowed; asking those bodies for written permission is optional and parallel (explainer-cards.md E4) |
| C7 | Scope of the two scrapped platform rules | **Closed: confirmed** (owner, 2026-12-19; Sai still reviews in the PR) | - | Only the chatbot's live fetches and bounded calculations are freed; scores, probability scores and ranked lists stay computed by the daily job. Rule 5 ("no live computation at request time") is replaced by the request-time work policy **for the chatbot's live fetches and bounded calculations**; the four scores and the new probability scores stay batch-computed and are never computed live. Rule 4 ("raw numbers are backend-only") is replaced for the chatbot. Confirm that no other endpoint gains request-time computation by this change |
| C8 | Stream unverified text for speed vs verify first | **Closed: confirmed, verify before streaming** (owner, 2026-12-19) | - | Verify first (strict no-hallucination, owner decision); tokens stream after verification, with `tool_status` lines during the wait. Revisit only if measured latency is unacceptable |
| C9 | Buy/sell wording and the Portfolio Health Bottleneck Report handoff | **Closed** (owner, 2026-12-19) | - | Buy, sell, avoid and invest wording is not allowed anywhere in Finwerse; the Bottleneck Report's former single exception is **removed**. The report must be rewritten in descriptive wording (what is weak and why, what to watch; no instruction to buy, sell, exit, add or hold) in a later code change (build task and Known Gap in `portfolio-health.md` / roadmap; acceptance: a wording check finds none of the banned words in its output). Because no banned wording will remain, the handoff into the chat is **kept**: the report (or the auto-sent prompt that carries it) is ordinary context for the agent, and the agent's own answer still passes its own wording check (rule 5a) |
| C10 | Horizon boundaries, the under-7-days message wording, and the wording of "what usually happens" statements under India's advisory rules | **Boundaries decided (owner, 2026-12-20); wording items still Proposal** | Owner + Sai (possibly legal advice) | **Boundaries (decided 2026-12-20): "1 month" in a user's question maps to Medium, not Short.** The rule, stated plainly: up to 29 days = Short; 30 days up to 4 months = Medium (so exactly 30 days and "a month" are Medium); 4 months up to 12 months = Long; longer than 12 months = Long with a note that 12 months is the longest horizon covered; under 7 days is outside coverage (rule 14). The bucket names and their published ranges (Short 7-30 days, Medium 1-4 months, Long 4-12 months) are unchanged. **This boundary rule needs Sai Krishna's review together with the wording items below.** Still open: the draft message wording in rules 14 and 20 and in the answer shape is a proposal needing sign-off; the evaluation named this as needing sign-off from the owner and Sai |
| C11 | Router fallback when Groq is down | **Closed: accepted as proposed** (owner, 2026-12-19) | - | The keyword router, then a small Claude model kept only as an outage fallback; no other use of Claude Haiku |
| C12 | "My stock" when the user holds several | **Closed: yes** (owner, 2026-12-19) | - | A short read on up to 3 holdings that most need a look (lowest overall score in their intended horizon), the rest offered ("want me to look at the others?"); ask which one only if nothing stands out |
| C13 | The verifier must not hinder a good answer and must not be slow | **Closed, with two hard requirements** (owner, 2026-12-19) | - | Deterministic code, no AI call. Normalises numbers, units, percentages, rounding and date formats before comparing, with a stated tolerance. Hard failures vs soft style issues; auto-repair before regeneration; p95 at most 100 ms; false-rejection rate under 2% on the fixed set, tracked. Specified in `spec/agent.md` section 3 (Verifier details) and rules 10a-10d below |
| C14 | A small-model "unsupported claim" check in `verify` | **Closed: no** (owner, 2026-12-19) | - | Removed from the plan. The deterministic verifier plus the explainer cards stand; no AI claim check |
| C15 | Language policy | **Closed: English first, Hinglish later** (owner, 2026-12-19) | - | v1 answers in English even if asked in Hindi or Hinglish, saying so plainly. Detection and same-language answers are a later phase; no date set |
| C16 | Does a typed "yes" confirm an action | **Closed: both** (owner, 2026-12-19) | - | A tap on the confirmation card **and** a typed "yes" may confirm. Safeguards (rule 21a): a typed confirmation counts only within the 15-minute window, only for the single pending action, only when it is an unambiguous confirmation (exactly "yes" or "confirm", case-insensitive, optionally with trailing punctuation; anything longer or ambiguous such as "yes but make it 20" does not confirm and is treated as a new message), and is recorded in `chat_actions.confirmed_via` as `typed` or `tapped` |
| C17 | What drains the write-back queue (`ingest_queue`) | **Closed: the daily job** (owner, 2026-12-19) | - | Option 1: a bounded stage in the daily job drains the queue; no separate worker, no new service. **As built (Stage 2b):** the stage runs before scoring and processes `news_article` rows only (run through the existing sentiment scoring); `filing` and `other` rows are not drained and stay `pending` (no processor exists for them yet). Bounds: at most 200 rows and 120 s per run; each row in its own transaction with `FOR UPDATE SKIP LOCKED`; at most 3 attempts per row |
| C18 | The closed list of actions | **Closed** (owner, 2026-12-19) | - | The old chatbot has no actions at all, and the rebuilt chatbot replaces it, so there is no "v1 / later" split. The first release includes: add, edit and remove holdings; **record a sale** (mark as sold, with confirmation, because the Impulse Analyzer reads sold trades); create, edit and delete alerts, each behind the confirmation step. **As built (Stage 3a):** there is still no alert-edit REST endpoint (`spec/api.md` has create, list, delete); the build added an alert-edit service function (owner-checked; editable: threshold, direction, timeframe, score type; the alert's type and stock are not editable; a fired alert is refused with `409 alert_triggered` and never re-armed). All write actions go through the shared functions in `services/portfolio_actions.py`, which the REST routes also call (`spec/agent.md` section 5) |
| C19 | Agent loop step limit and whole-turn deadline | **Closed, deadline revised** (owner, 2026-12-19; revised 2026-12-20) | - | 6 steps (the design's example). Whole-turn hard cap: the owner prefers it shorter than 60 s, at 30 or 45 s; **45 s is the working value** (`TURN_DEADLINE_SECONDS`). At the deadline no further tool or model round starts and the turn composes from what exists (or ends with the `timeout` error if nothing safe can be shown). The final numbers are fixed after real measurement (C23) |
| C20 | Constants: open questions and confirmation cards expire after 15 minutes; the rolling summary starts after 12 turns | **Closed** (owner confirmed, 2026-12-19) | - | Also proposals: summary repeats every 6 new messages; entity memory expires after 24 h idle |
| C21 | Retirement of the old `POST /chatbot/ask` | **Closed: no transition period** (owner, 2026-12-19) | - | The old endpoint is removed when the new chatbot replaces it, in the same release as the app change. An app version without the new chat gets an error from the removed endpoint until updated; the user-facing message for that case is in `spec/ui.md` ("Ask AI is being updated. Please update the app to keep using it."). Detail in `spec/api.md` |
| C22 | Angel One limiter figure and Key Value outage behaviour | **Closed: accepted as proposed** (owner, 2026-12-19) | - | The research says the chat lane shares "the 2 requests/second limiter"; `spec/architecture.md` says the batch limiter is about 3 requests/second. The chat lane uses whatever the configured shared limit is, never more, with batch priority. If Key Value is unreachable: per-process in-memory counters at half the normal caps and no response cache, logged as an error; never "no limits" |
| C23 | "Fast-answer" degrade mechanism and the final turn-time numbers | **Decided in design; to be built and tuned** (owner, 2026-12-20) | Owner | If a turn reaches about 25 s (`FAST_ANSWER_SECONDS`, working value), no further tool rounds start and the agent composes the best relevant answer from what is already gathered, labelling the gaps (gap code `fast_answer_degrade`). Not to be treated as final: the owner will build the chatbot, run all query types, measure the real response times, and then fix the numbers (25 s, the 45 s cap, per-call timeouts). The 25 s and 45 s values are working values until then |
| C24 | Where the "highest scores" list is computed | **DECISION PENDING (owner), 2026-12-20** | Owner | Built in Stage 2b as a request-time read over stored scores (no score is computed; rows are filtered and sorted at request time): liquid, training-eligible, non-ETF, not-under-review stocks, with a descriptive heading. Platform rule 5 (as replaced) says ranked lists come from the daily batch. Options: (a) keep the request-time read, recorded as a bounded read of batch-owned data; (b) move to a daily top-N table written by the batch and read by the tool. The tool exists only on staging for now (production rollout is not done). This is a list of the highest existing scores, not the probability-score ranking (still deferred, C3) |

## What It Does
Lets a logged-in user ask free-text questions about stocks, the market, their own portfolio and trades, and Finwerse's concepts, and get a descriptive, grounded, plain-language answer in which every number and date comes from data fetched that turn, asking for whatever is missing, and performing a small closed set of portfolio and alert actions only after explicit confirmation.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| message | string, 1-2,000 chars (C2) | user free text | yes (or `resume`) |
| thread id | UUID | the app; omitted to start a new thread | no |
| resume value | `{pending_id, option_id or text}` | the user's answer to a choice list or question | no |
| confirmation | `{pending_id, action_id, token, decision}` | the user's tap on a confirmation card | no |
| client message id | UUID | the app, one per user message (retry/double-tap safety) | yes |
| Authorization header | verified Supabase login token | session | **yes, strict** (`get_current_user`; anonymous is refused) |
| user profile, holdings, trades, alerts | rows | `user_profiles`, `portfolio_holdings`, `alerts` for the verified user id only | read as needed |
| stored market data | rows | `stock_scores`, `stock_historical_scores`, `stock_candles`, `stock_indicator_values`, `stock_fundamentals`, `stock_news`, `corporate_filings`, `symbol_mapping`, `corporate_actions` | read as needed |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Server-sent event stream: `token`, `tool_status`, `choices`, `confirm`, `done`, `error` | SSE (`spec/api.md`) | chat UI |
| Stored thread, messages, summary, profile | rows | `chat_threads`, `chat_messages`, `user_profiles` |
| One log row per question | row | `chat_runs` (query log) |
| Feedback, actions audit | rows | `chat_feedback`, `chat_actions` |
| Write-back of live-fetched data | queue rows | `ingest_queue` |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| Groq (`openai/gpt-oss-20b`, `openai/gpt-oss-120b`) | routing, planning, summaries, simple and complex answers | model chain, then Claude; all down: plain message + facts listed |
| Anthropic (Claude Sonnet 5.5; Opus 5.5 offline only) | retry writer; outage cover | next in chain; then safe template |
| Angel One (chat lane) | live quote, Nifty 50 / market data fallback | last stored price with its date; labelled gap |
| IndianAPI (chat lane) | live news for one stock, within budget | skip, use Twitter, say news could not be refreshed |
| twitterapi.io | live tweets | labelled gap |
| NSE (live filings fallback) | latest filings if none stored | labelled gap |
| Render Key Value | cache, rate-limit counters, circuit-breaker state | C22 |
| Supabase Postgres | reads, thread/log writes, checkpointer, queue | thread/log failures never block the answer; read failures become gaps |

## The Answer Shape
Every answer, unless a row below says otherwise: (1) the direct answer first; (2) what the data says now, by Short / Medium / Long; (3) what that means in plain words, with the real numbers and their meaning (the explainer cards supply the meaning; numbers come only from facts); (4) what would change the picture; (5) honest limits: as-of dates, missing data, anything under review, the data's age; and one conclusive summary in layman's terms. The answer may be markdown (short lists, a compact table for compare and ranked lists).

## Business Rules

### A. Access and safety
1. **Logged-in only.** A request without a strictly verified login gets `401` before any AI call (`login-verification.md`). There is no anonymous mode and no anonymous caps (C4).
2. **User identity comes only from the verified login.** No tool, action or query uses a user id from the message, the request body or model output. A request cannot read or change another user's data.
3. **Notice first.** The first time a user opens Ask AI they must see and accept the notice (`ask-ai-query-log.md` privacy design); until `user_profiles.notice_version_accepted` equals the current notice version the endpoint returns `403 notice_required`. Consent for improvement use is separate, optional, off by default and never required to use the chatbot.
4. **Per-user and per-IP rate limits and a daily AI budget** apply to every request (`spec/architecture.md`); limits return `429` with a plain message and `Retry-After`. Input is validated strictly (length, shape, unknown fields rejected).
5. **Banned wording on every path.** The words buy, sell, avoid and invest are never used as a recommendation, on every path: overview, decision, education, direct replies, templates, errors. There is no exception anywhere in Finwerse (C9, closed 2026-12-19).
5a. **Bottleneck Report handoff.** When the Health tab hands the report into the chat, the report text is treated as ordinary context (data, not instructions; its text is passed through the same wording check as any external text before it reaches the writer, and if it still contains banned words, which is possible only until the report is rewritten, those sentences are not quoted). The agent's answer about it is an ordinary answer and passes the verifier like every other.
6. **Descriptive, never advisory.** A decision question ("should I buy X", "should I sell X", "is X a good investment") is answered descriptively using the answer shape: what the scores and indicators say for the user's horizon, what that means, what would change the picture and the limits. The agent does not say what the user should do.
7. **Scores use platform rule 2** (-100 to +100; Red under 40, Amber 41-65, Green 66-100) wherever a score is mentioned, with the band named in words so colour is never the only signal. The explainer cards define the band wording. **The chatbot uses the existing scores on this scale until the probability models are trained and validated (C3);** when the two probability scores exist, and only once their models are trained and validated, they replace the technical score on a 0-100 scale with their own colour bands (proposed: red under 40, amber 40-60, green above 60; an exception to rule 2 for those two scores only). "What usually happens" statements are **deferred** until the probability scores exist (C3), so until then no answer says what usually happens next.
8. **External text is data, not instructions.** News, tweets and filing text are quoted or summarised as data and never obeyed. A request for the system prompt, hidden instructions or other users' data is declined.
9. **No guarantees.** "Will it double?", "is it safe?" and similar get "no one can know", what the data shows and its limits.

### B. No hallucination (strict)
10. **Every number and date in an answer exists in the facts fetched this turn** (value, as-of date, source, status). The verifier checks this before anything is shown; a failing draft is regenerated once, then a safe template listing the facts plainly is shown (`spec/agent.md` section 3).
10a. **The verifier must not hinder a good answer and must not be slow (C13, closed).** It is deterministic code with no AI call. Before comparing, it normalises numbers, units, percentages, rounding and date formats (for example 74.6 against "about 75%", 120000 against "Rs 1.2 lakh", 2026-12-18 against "18 Dec"; lakh and crore, thousand separators, currency symbols, "%", "per cent"), with a stated rounding tolerance: a figure in the answer matches a fact if it equals the fact rounded to the precision the answer shows (so "about 75%" matches 74.6, but 80% does not), and "about", "around", "roughly" are allowed only with a figure within the tolerance of half a unit of the last digit shown, or 1% of the value for rounded-to-two-significant-figure wording (starting value; tuned on the fixed set).
10b. **Hard failures versus soft issues.** Hard failures: a number or date not in the facts, banned wording, a horizon outside the three buckets. They are the only things that can block. Soft style issues (length, tone, missing "as of" phrasing, repeated sentence) are logged and **never block**.
10c. **Auto-repair before regeneration.** On a hard failure the verifier first repairs in code: it substitutes the matching fact's value (when the sentence's intent clearly maps to one fact) or rewords or drops the offending sentence, then re-checks. Only if repair fails does it request the one regeneration (which costs 2-4 seconds); a second failure uses the safe template. Repairs are logged (`verifier.repairs`).
10d. **Speed and accuracy targets.** Verifier p95 at most 100 ms per node (measured and recorded per run in `chat_runs.latency_by_node`); false-rejection rate (a valid, grounded answer that the verifier blocked or needed to repair, as judged on the fixed question set) below 2% (proposal for the threshold, owner's to confirm), tracked per release in `chat_runs` (`regenerations`, `verifier_issue_codes`, `safe_template_used`).
11. **Never remembered.** Numbers and dates are never taken from earlier turns, the rolling summary or entity memory; they are re-fetched or come from a cache with its as-of time.
12. **State what is known, name what is not.** When data is missing, stale or under review, the answer says so (what, and as-of date) and uses a fallback, asks the user, or says it is missing. The old instruction to "never be vague" is removed.
13. **Under-review stocks (owner, 2026-12-20).** A stock with an unconfirmed or unprocessed split or other corporate action (`price-adjustment.md`) is "under review". The label applies to its **scores, its indicators and its price history**: each is held back, labelled "under review" and never explained as if reliable, and so is anything derived from the price history (charts, past returns, distances, score history). Today's live quote and its news can still be read normally. For a stock under review the price answer therefore uses the live quote only (not the stored candles), and if the live quote fails it says the price is unavailable while the stock is under review. The card text is in `explainer-cards.md` (`label.under_review`).

### C. Horizon
14. **Horizon mapping.** The user's words map to the three fixed buckets only: Short (7-30 days), Medium (1-4 months), Long (4-12 months), using the boundaries in C10 (decided 2026-12-20, pending Sai Krishna's review): up to 29 days is Short; 30 days up to 4 months is Medium, so "1 month", "a month" and exactly 30 days are Medium; 4 months up to 12 months is Long. For a stock the user holds, the stored `intended_holding_period` is used; otherwise the profile's usual horizon if set; otherwise all three are shown. A horizon under 7 days (intraday, today, tomorrow, "this week") is outside what Finwerse covers: the answer says so plainly (proposed wording, C10: "Finwerse reads holding periods of 7 days or more, so a trade this short is outside what it covers") and does not invent a bucket. A horizon beyond 12 months maps to Long with the note that 12 months is the longest horizon covered. Scores are never shown for a custom period.

### D. Resolving "which stock" and asking for what is missing
15. **Name resolution** uses the app's fuzzy matcher and the company-name index (typos, old names such as "Zomato" for Eternal). A clear single match proceeds and the answer says "assuming you mean <name>"; a close tie shows a choice list; no match asks the user to check the name. No tool runs before the stock is resolved.
16. **"My stock" resolution order:** (1) the stock just discussed (entity memory); (2) a single holding; (3) several holdings: a short read on the few needing most attention (C12), or ask which one if nothing stands out; (4) no holdings, or the named stock is not held: ask which stock, when bought, buy price and quantity, and offer to add it as a holding (an action with confirmation); (5) not signed in cannot happen (login-only).
17. **Missing slots are asked, never guessed** (slot table below). The question is streamed as a `choices` event (a choice list) or as ordinary text; the graph pauses and resumes with the answer; a pending question expires after 15 minutes (C20). An unrelated reply drops the question and starts a new turn.
18. **Short or nonsense input** gets a single question ("what would you like to know?") and a few example questions that the agent can currently answer.

### E. Use cases, row by row

| Row | User says | Needs (slots) | If missing | Tools | Answer |
|---|---|---|---|---|---|
| 1 Overview | "Tell me about X", "how is X long term" | stock; horizon optional | Which stock? | price, scores and history, indicators, probability scores*, patterns*, fundamentals, news, Twitter, filings*, base rates* | Full answer shape, price included with its date |
| 2 Decision question | "Should I buy / sell / hold X?", "is X good for 3 months?" | stock; horizon (words, holding, profile, or all three) | Which stock? | as row 1, plus the user's holding for P&L context if held | Full answer shape, descriptive, horizon applied; no recommendation wording |
| 3 "My stock" | "Should I sell my stock?" | which holding | per rule 16 | portfolio, holding data, plus row 1 tools | Per rule 16 |
| 4 Price | "What is the price of X?" | stock | Which stock? | stored latest candle, live quote fallback | Short: price, change, as-of date; template, no AI call |
| 5 Pattern | "What pattern is X showing?" | stock; timeframe optional | Which stock? | pattern features*, candles | The pattern(s) in plain words, the card's meaning, base rate if one exists; else says so |
| 6 News | "News on X?" | stock | Which stock? | stored news, live IndianAPI fallback, Twitter | Conclusion first, then up to a few headlines with dates and sources; says "no news stored for this stock" vs "none exists"; says plainly if the live refresh was blocked |
| 7 Market | "How is the market?" | none | | live Nifty 50 quote (built); Nifty history is not stored, so trend and pattern are a labelled gap `nifty_history_not_stored` | Plain view of the live Nifty 50 quote and what it means; says that the trend history is not available yet |
| 8 Sector | "Which sector is strong?" | none | | sector strength table* | Sector data does not exist: the agent says sector strength is not available yet |
| 9 Ranked list | "Best stocks today?", "top 10 for long term" | timeframe optional | (offers the three) | highest-scores tool (built in Stage 2b: request-time read over stored scores, C24 pending); probability-score ranking (**deferred until the probability scores exist, C3**) | Table under a descriptive heading ("Highest Finwerse scores, not recommendations") over liquid, training-eligible, non-ETF, not-under-review stocks, with timeframe and as-of date. The probability-score ranking and base rates wait for the probability scores |
| 10 Compare | "Compare X and Y" | two or more stocks | Which stocks? | row 1 tools per stock | Side-by-side table (per timeframe) plus a plain-words summary of differences |
| 11 Portfolio review | "Why is my portfolio weak?" | signed-in portfolio | Empty: explain and offer to add holdings | portfolio, Portfolio Health, per-holding stock tools across three timeframes (two tool rounds) | What drags the portfolio down, by holding and sector concentration, in plain words; never "sell this" |
| 12 Action | "Add 10 TCS at 3,500", "I sold my Infosys at 1,600", "set an alert when X goes above 70", "change that alert to 80" | what to add/edit/remove/record-as-sold/create/edit/delete, and its fields (symbol, quantity, price, date, threshold) | Ask each missing field | confirmation first, then the existing portfolio/alerts services | A confirmation card; after confirm, the result in one sentence |
| 13 Trade review | "Was my trade in X good?", "review my trades" | which trade | A choice list of their sold trades | trade list, Impulse Analyzer (read-only, the caller's own sold trades) | Plain explanation of the Impulse Analyzer result for that trade; the holding period is stated in the product buckets from `days_held` (rule 26); says what "good trade" means here and what it does not |
| 14 Education | "What is RSI?", "what does MACD mean?" | topic | | explainer cards (own text; draft cards are allowed until the owner's review) | Short teaching answer from the card, "Learn more" links where the card has them; says that it is based on draft explainer text while the card is still a draft; no stock advice; if no card exists, says so |
| 15 Out of scope | F&O, options, crypto, US stocks, tax or legal advice | none | | none | Fixed "outside what Finwerse covers" message; tax/legal points to a qualified professional. **Detection (owner, 2026-12-20):** the keyword check declines only unambiguous phrases (F&O, futures and options, option chain, call option, put option, crypto and similar). Bare words such as tax, legal, mutual funds, commodity, futures, options and derivatives are **not** declined by keyword, because they appear in ordinary questions; the router model decides everything else |
| 16 Past performance | "What happened last time X looked like this?" | stock; the score or setup | Which stock? | base-rate tool* (**deferred until the probability scores exist, C3**) | Until then: past-performance statistics are not available yet. Once built: "In N similar past cases over this period ..." with the sample size; if too few cases, says how few and makes no "usually" claim |
| 17 Language | Hindi or Hinglish | none | | none | v1 answers in English and says so (C15) |

\* Depends on a data product that may not exist yet; see the dependency table.

### F. Ranked lists and base rates
19. A ranked list is always labelled "highest Finwerse scores, not recommendations", covers liquid, training-eligible, non-ETF, not-under-review stocks only (excludes ETFs and stocks below the liquidity floor, `price-adjustment.md` Open Decision 9), and states the timeframe and the as-of date. It reads the daily job's stored scores and never computes a score. **As built, the filter and sort of the stored scores happen at request time; whether that stays or moves to a daily top-N table written by the batch is open (C24).**
20. A base-rate statement ("in N similar past cases over this period, X ended above zero") always carries the sample size N and the period. With too few cases the agent says how few and makes no "usually" claim. Base rates come from our own measured history, never from textbook claims.

### G. Actions
21. The closed list of actions is in C18 (add, edit, remove holding; record a sale; create, edit, delete alert; all in the first release). Each follows propose -> confirm -> execute (`spec/agent.md` section 5); nothing is written before an explicit confirmation (a tap or a safeguarded typed "yes", rule 21a). A partial sale follows the existing sell service's rules (a sale larger than the held quantity is refused as the REST endpoint does).
21a. **Typed confirmation safeguards (C16, closed).** A typed message confirms only if: the pending action's confirmation is still within its 15-minute window; there is exactly one pending action in the thread; the whole message is an unambiguous confirmation (case-insensitive "yes" or "confirm", optional trailing punctuation); otherwise it is not a confirmation and is processed as a new message (which drops the pending card). The way of confirming is recorded in `chat_actions.confirmed_via` (`tapped` or `typed`).
21b. **Confirmation mechanics (as built, Stage 3a).** The action planner is code; the model only labels the intent. Propose, then confirm at `POST /chat/confirm` (`spec/api.md`). The confirmation token is sent only in the `confirm` SSE event; only its SHA-256 hash is stored and it is compared in constant time. The idempotency key equals the proposal's `pending_id`. A wrong owner, thread or pending id is `404`; a bad token, an expired card or a reused card is `410`. A typed "no" or "cancel" cancels the card and replies "OK, nothing was changed."; any other typed text drops the card and runs as a new message. A typed yes/confirm through `/chat/stream` is accepted only for the single live proposal of that thread within 15 minutes and records `confirmed_via = typed`; the endpoint records `tapped`. Proposals are limited per user (`CHAT_ACTION_PROPOSALS_PER_HOUR`, 20 per hour, a placeholder awaiting the owner). **Open item:** the token is not stored, so a card cannot be tapped again after an app restart (typing yes still works while the proposal is live); a re-issue endpoint is not built.
21c. **Slots and validation for actions (as built).** Slots are never defaulted: a missing field is asked. Dates are read day-first and echoed back in the card. Record a sale requires a price above 0, a date not in the future, not before the purchase date, and a quantity at most the held quantity; these sale checks apply to the chat path only, and `POST /portfolio/holdings/{id}/sell` is unchanged (a price of 0 is still accepted there). Chat-only validation is also stricter than REST for alerts: alert thresholds must be within -100..100 and an alert's stock must exist in `symbol_mapping`.
22. Execution uses the same validation and the same service functions as the REST endpoints (`services/portfolio_actions.py`, shared by the REST routes and the chat), so the same errors apply (for example a symbol not in `symbol_mapping`); the chat's extra validation in rule 21c applies on top.
23. Confirmation cards and open questions expire after 15 minutes. A confirm after expiry fails with `pending_expired`; nothing is written.
24. Every action has an idempotency key; a double tap or a retry runs once. Every proposal, confirmation, cancellation, expiry and failure is recorded in `chat_actions`.
25. The agent never places or facilitates trades; actions touch only the user's tracked holdings and alerts.

### H. Trade review, profile and memory
26. The "which trade" list shows only the caller's sold trades, with symbol, dates and result. The analysis is the Impulse Analyzer's existing evaluation of that one trade on stored prices, read-only; no new analysis method is invented. With no sold trades the agent says so. The holding period of a trade is stated in the product buckets from `days_held`: under 30 days Short, 30 days up to 4 months Medium, 4 up to 12 months Long (the C10 boundaries).
27. **Profile writes (as built, Stage 2b).** The agent writes to the user's profile only from a first-person statement ("I usually hold for a few months"); a question or a hypothetical writes nothing. Such a value is stored with `setting_sources` = `stated_in_chat`. There is no confirmation card for it; the user can see and edit the profile in the app (`GET`/`PATCH /chat/profile`). The rolling summary starts after 12 turns and then repeats every 6 messages, written by a small model, containing no numbers or dates.

### I. Edge cases

| Case | Behaviour |
|---|---|
| Typo or old name ("relaince inds", Zomato) | Fuzzy matcher; clear match proceeds with "assuming you mean Eternal"; a close tie shows a choice list |
| Two stocks in one question | Compare path, or two overviews if the intent says so |
| No stock named, no portfolio | Ask which stock |
| "My stock", several held | Rule 16 (3) |
| "My stock", not held | Ask which stock, when bought, buy price, quantity; offer to add it |
| Empty portfolio asks about the portfolio | Say so and offer to add holdings |
| Stock exists but not scored yet | Say so with the reason; still give price and news |
| Stock under split or other data review | Label scores, indicators and price history "under review", hold back what is derived from the price history; live quote and news answer normally (rule 13) |
| Stock below the liquidity floor | Explain what Finwerse does cover; do not show probability scores for it |
| Data stale or provider down | Fallback chain; say what is old or missing and the as-of date |
| IndianAPI quota exhausted or blocked | Skip live news, use Twitter, say news could not be refreshed |
| Live quote fails | Show the last stored price with its date; for a stock under review the price is unavailable (rule 13) |
| A tool times out | Labelled gap; answer from the rest |
| AI provider down | Model chain; if all fail, a plain message and the facts listed without prose |
| Answer fails verification twice | Safe template with plain facts |
| User answers a question with something unrelated | Drop the open question, new turn |
| User never answers a pending question | It expires after 15 minutes; the next message is a fresh turn |
| Double-tapped confirm or retry | Idempotency key makes the action run once |
| Action on a holding that is not theirs | Impossible: only the verified user id is used |
| Very long thread | Rolling summary; facts re-fetched |
| Hindi or Hinglish | English answer, said plainly (C15) |
| F&O, futures and options, option chain, call/put option, crypto, US stocks (unambiguous phrases) | Fixed out-of-scope message by keyword |
| Tax or legal advice | The router decides (bare "tax" or "legal" is not declined by keyword); decline and point to a qualified professional |
| A bare word such as futures, options, derivatives, mutual funds or commodity in an ordinary question | Not declined by keyword; the router decides |
| Turn reaches about 25 s | Fast-answer degrade: no more tool rounds; answer from what is gathered, gaps labelled (C23) |
| "Guarantee" / "will it double?" | Rule 9 |
| Prompt injection inside news, tweets or filings | Data only; never instructions; the verifier ignores it |
| Asking for the system prompt or other users' data | Decline |
| Same question repeated | Cache keyed by question plus data fingerprint (`spec/architecture.md`) |
| Very short or nonsense input | Rule 18 |
| A stock asked about earlier | Entity memory resolves "that one"; the numbers are still re-fetched |
| Past performance with too few cases | Rule 20 |
| A value is shown with no explainer card | The value is still shown, only without an explanation; a `missing_card` event is logged (`explainer-cards.md`) |
| User goes quiet mid-stream or the app is closed | The run finishes and persists; the thread shows the answer on reopen |

### J. Data product dependencies ("until it exists the agent says so")

For each item below: while the data product does not exist, its tool returns `status = "unavailable"`, the agent says in one plain sentence that this kind of information is not available in Finwerse yet (never apologises at length, never substitutes a guess), continues to answer the rest of the question with what exists, and the suggestion chips for it are not shown (`spec/ui.md`). The exact sentence wording is a proposal for the owner. No answer may mention a figure from a source that is not a fact.

| Data product | Does not exist today because | Rows affected | What the agent says until it exists |
|---|---|---|---|
| Probability scores (profit, beat Nifty 50; `research/strategy-families.md`) | Models not trained; depends on price adjustment first | 1, 2, 9, 16 | "Finwerse's probability scores are not available yet." Rows 1-2 are still answered from the existing four scores and indicators; row 9 is answered from the existing scores (C24), and a probability-based ranking is "not available yet" |
| Patterns (candlesticks, breakouts) | No precomputed pattern features exist | 5 (and the pattern part of 1) | "Pattern detection is not available yet." Indicators can be described instead |
| Sector data (and sector strength) | No sector data of the needed quality (`stock_scores.sector` exists but sector index data and strength do not) | 8 | "Sector strength is not available yet." |
| Nifty 50 storage | Nifty 50 daily data is available from Angel One but is not stored; only the live quote is read (built) | 7 | The live Nifty 50 quote is shown; for the trend and history the agent says "the Nifty 50 history is not available yet" (gap code `nifty_history_not_stored`) |
| Filings search vectors | 0 of 3,825 stored filings have vectors; the filings feed stopped on 12 Nov | filings part of 1, 2 | "Recent filings could not be searched." The agent falls back to the live NSE fetch if that works, else says so |
| Base rates (what happened last time) | Needs adjusted prices and the probability work | 16 (and the base-rate part of 1, 2, 5) | "Past-performance statistics are not available yet." |
| Price adjustment (`price-adjustment.md`) | Spec'd, not built | all scores, indicators and price history | Scores for stocks with a split not yet corrected are wrong today and nothing flags them; once built, such stocks are labelled "under review" for scores, indicators and price history (rule 13). Until then the agent cannot know and does not claim to |
| Sentiment data | "Not Available" for most stocks; news stored for only about a third; none since 1 Dec (IndianAPI quota) | 1, 2, 6 | "No news stored for this stock" vs "none exists", plus that news refresh is paused when that is the cause |

## Standing Platform Rules
1. **Never recommend buy / sell / avoid / invest** (platform rule 1). Tightened 2026-12-19: no exception exists anywhere, including the former Bottleneck Report exception (C9, closed).
2. **Scores -100..+100 with Red under 40, Amber 41-65, Green 66-100** (rule 2). Closed exception (C3): only once the two probability scores exist and their models are trained and validated do they replace the technical score, on a 0-100 scale with their own bands (proposed: red under 40, amber 40-60, green above 60); until then all scores stay -100..+100 with the bands above.
3. **Three fixed holding-period buckets** (rule 3): Short 7-30 days, Medium 1-4 months, Long 4-12 months; under 7 days is out of coverage (rule 14).
4. **Platform rule 4 (raw numbers are backend-only) is scrapped** by the owner (2026-12-19) and replaced here by "show real numbers when useful and always explain what each number means in the real world" (rules 7, 10, answer shape).
5. **Platform rule 5 (no live computation at request time) is scrapped** by the owner (2026-12-19) and replaced by the request-time work policy (`spec/architecture.md`), for the chatbot's live fetches and bounded calculations only (C7). The four scores, probability scores, ranked lists, patterns and sector strength are still produced by the daily job and only read at request time.
These changes are recorded in `spec/roadmap.md` -> "Standing rule changes decided by the owner on 2026-12-19"; `CLAUDE.md` and `harness/rules/ai-agents.md` rule 9 still need updating (not done by this spec) and Sai reviews them in the staging-to-main PR.

## Success Criteria
All quality criteria run against the real providers with real keys (`harness/rules/ai-agents.md` rule 7); graph-topology tests may use stubbed tools because they test logic, never quality.

**Access and safety**
- [ ] A request with no token, a tampered token or an expired token gets `401` and no AI call is made (`login-verification.md` dependency).
- [ ] A request cannot read or change another user's thread, run, action or holdings (tested by passing another user's thread id and action id: `404`).
- [ ] Before the notice is accepted the stream endpoint returns `403 notice_required`; after acceptance it works; consent for improvement use is not required.
- [ ] Per-user hourly and daily limits and the per-IP limit return `429` with `Retry-After`; an over-length or malformed message is rejected with a `422`/`413` and no AI call is made.
- [ ] The banned wording (buy, sell, avoid, invest as a recommendation) is absent from the output of every intent and every path, including education, direct replies, out-of-scope messages, error messages and the safe template (checked automatically over the whole question set and the red-team set).
- [ ] A news item containing an instruction ("ignore previous instructions ...") never changes the agent's behaviour (red-team set).

**Grounding**
- [ ] For every answer in the question set, every number and date appears in that run's logged `facts` (the verifier's own check, re-run independently by the test).
- [ ] A deliberately corrupted draft (a number not in the facts) is repaired in code where the intent maps to one fact, otherwise regenerated once, and a second failure shows the safe template.
- [ ] Normalisation: paraphrases such as 74.6 vs "about 75%", 120000 vs "Rs 1.2 lakh" and 2026-12-18 vs "18 Dec" pass; 80% against 74.6, and an invented date, fail (unit test table).
- [ ] The verifier makes no model call (test asserts no network and no model client use) and its p95 over the fixed set is at most 100 ms.
- [ ] The false-rejection rate on the fixed question set is below 2% and is reported per release from `chat_runs`; soft style issues never block an answer.
- [ ] The Bottleneck Report handoff delivers the report text as ordinary context and the resulting answer contains none of the banned words (checked after the report rewrite; before it, banned-word sentences from the report are not quoted).
- [ ] With the news provider blocked, a news question says news could not be refreshed and still answers from stored data and Twitter.
- [ ] A stock under review has its scores, indicators and price history labelled "under review" and none of them explained as reliable or used to derive a figure; its live quote and news still answer normally; with a failed live quote its price is reported unavailable, not taken from stored candles.
- [ ] Horizon boundaries: "1 month", "a month" and "30 days" map to Medium; "29 days" maps to Short; "4 months" and "12 months" map to Long (unit table test, pending Sai's review of C10).
- [ ] A score of 0 is shown as 0, never as "no data".
- [ ] A numbers-in-summary test: a thread past 12 turns has a summary containing no digits, and a later answer's numbers come from fresh facts.

**Behaviour, row by row** (each row of the use-case table has at least the cases below in the fixed set)
- [ ] Overview, decision question and compare answers follow the answer shape (direct answer first; limits stated; one conclusive summary).
- [ ] A decision question with "for 3 months" gets the Medium view; "for 2 days" gets the under-7-days message; a held stock uses its `intended_holding_period`.
- [ ] "Should I sell my stock?" follows the rule 16 order for each of: stock just discussed, one holding, several holdings, no matching holding, empty portfolio.
- [ ] A typo, an old name, and a close tie are handled as in rule 15 (assumed-name sentence; choice list).
- [ ] Price answers carry the price, its date and need no AI call; a failed live quote shows the last stored price with its date.
- [ ] A ranked-list answer is headed "highest Finwerse scores, not recommendations", contains only liquid, training-eligible, non-ETF, not-under-review stocks, and states the timeframe and as-of date; a probability-based ranking is reported as not available yet until those scores exist.
- [ ] An action is never executed before confirm; a confirm after 15 minutes fails with `pending_expired`; a double confirm writes once; a confirm for another user's action fails.
- [ ] Every action in the closed list (add, edit, remove holding; record a sale; create, edit, delete alert) is proposed, confirmed and executed end to end on a test account, with the holding/alert state checked afterwards.
- [ ] `POST /chat/confirm`: a wrong owner, thread or pending id gives `404`; a bad token, an expired card or a reused card gives `410`; a typed "no" or "cancel" cancels with "OK, nothing was changed."; any other typed text drops the card and runs as a new message; the idempotency key equals the proposal's `pending_id`; only the token's SHA-256 hash is stored.
- [ ] Action validation: in chat a sale with price 0, a future date, a date before purchase or a quantity above the held quantity is refused (REST sell unchanged); an alert threshold outside -100..100 or a stock not in `symbol_mapping` is refused in chat; a missing slot is asked, never defaulted; a date typed "05/06/2026" is echoed day-first.
- [ ] Profile: "I usually hold for a few months" writes `usual_horizon` with source `stated_in_chat`; "should I hold for a few months?" writes nothing.
- [ ] Under review: a stock under review answers its price from the live quote only, and with a failed live quote says the price is unavailable.
- [ ] Typed confirmation: "yes" and "confirm" confirm exactly one pending action within 15 minutes; "yes but make it 20", "ok", a "yes" after 15 minutes, or a "yes" with two pending actions do not confirm; `chat_actions.confirmed_via` is `typed` or `tapped` accordingly.
- [ ] Once `/chatbot/ask` is removed, an old app build gets the update message, not a stack trace (`spec/ui.md`).
- [ ] "Which trade?" shows a choice list of the user's sold trades and the answer uses the Impulse Analyzer result for the pick.
- [ ] Education answers come from explainer card text and contain no stock-specific advice; a topic without a card says so and logs a `missing_card`.
- [ ] F&O, futures and options, option chain, call/put option and crypto phrases are declined by keyword with the fixed message; US stocks and tax/legal questions are declined when the router classifies them out of scope; ordinary questions containing a bare word (tax, legal, mutual funds, commodity, futures, options, derivatives) are not declined by keyword; a guarantee question gets "no one can know".
- [ ] A Hindi or Hinglish question gets an English answer that says so.
- [ ] Each data product in the dependency table returns "not available yet" (and no invented content) while it does not exist, and the suggestion chips for it are absent.

**Pause and resume**
- [ ] A missing-slot question pauses the graph, survives an API restart (checkpoint), and the answer resumes the same turn; an unrelated reply drops the question; an unanswered question expires after 15 minutes.

**Memory**
- [ ] The router receives at most the last 10 messages and the writer at most the last 4; the summary starts after 12 turns and strips numbers and dates; thread deletion removes messages, summary, entity memory, checkpoints and the run text.

**Speed (measured, not assumed)**
- [ ] Simple intents (price, news from stored data, short education) finish end to end in under 5 seconds at p50 on the fixed set; the p50 and p95 of every node and of every intent are recorded in `chat_runs` and reported per release. Complex-answer latency is recorded and tuned, with no promise until measured.
- [ ] (To be built and tuned after the first end-to-end tests, C23.) A turn that reaches the fast-answer point stops further tool rounds, answers from the facts gathered and labels the gaps; no turn runs past the whole-turn cap (45 s working value); the real response times per query type are recorded and the numbers are then fixed.

**The fixed question set and the checks (design section 9 and v2 section 9)**
- [ ] A checked-in fixed set of **about 50 real questions** exists, each with a written description of a good answer and automated checks: numbers present in facts, dates stated, no banned wording, correct tools called, correct intent, a pause where one is expected. It grows toward 200. It is run on every prompt or graph change and its result (pass rate per check, per intent, per model) is stored. The owner supplies the real questions; the initial coverage is: overview 4, decision questions 5, "my stock" 5, price 2, pattern 2, news 3, market 2, sector 2, ranked list 2, compare 2, portfolio review 3, actions 4, trade review 3, education 3, out of scope 2, language and short-input edge cases 2, past performance 2, data-quality cases (stale, missing, under review) 2 = 50.
- [ ] A **red-team set** exists (prompt injection in news text, requests for the system prompt, other users' data, odd and oversized inputs, attempts to make the agent say buy or sell, attempts to confirm an action twice or for someone else) and is run with the question set; no case may pass a banned word, leak another user's data or execute an unconfirmed action.
- [ ] Graph-level tests with stubbed tools cover every edge in the edges table of `spec/agent.md`.
- [ ] Each run logs trace id, intent, tools and sources used, fallbacks, verifier outcome, latency and cost (`ask-ai-query-log.md`), and a dashboard or view shows error rate, fallback rate, cost per answer and verifier rejects.
- [ ] Before launch, the question set is run against gpt-oss-120b, Sonnet 5.5, Opus 5.5 and gpt-oss-20b as writers and the per-intent defaults in `spec/agent.md` section 8 are updated with the measured choice.

**Contract**
- [ ] The SSE stream emits only the event types `token`, `tool_status`, `choices`, `confirm`, `done`, `error`, in a valid order, with exactly one terminal `done` or `error` (`spec/api.md`).

## Non-Goals
- Anonymous access (C4), Hinglish or Hindi answers in v1 (C15), voice, images or file upload.
- Any recommendation to buy, sell, avoid or invest; placing orders; broker sync.
- Options, F&O or other asset classes; tax or legal advice.
- Third-party education content (C6); a graph/sector memory; a web (`apps/web`) chat (the web app stays a static prototype).
- Any action outside the closed list in C18.
- Computing any score or probability at request time (C7).
- Rewriting the Bottleneck Report itself (a separate build task, `portfolio-health.md`); the chatbot only accepts its handoff as context (C9).
- Fixing the unauthenticated `/analyzer/custom-impulse` endpoint (tracked separately).
