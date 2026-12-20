# Agent

> **Status: Spec'd 2026-12-19; Stages 1, 2a, 2b and 3a built on `staging` 2026-12-20 (switch `CHAT_V2_ENABLED` on for staging only; production still runs the old chatbot).** Not built from this design: the AI planner for open questions (the `AgentDeps.ai_planner` hook exists; Stage 1 uses the deterministic planner), the education retrieval index (education uses the explainer cards only), patterns, sector strength, probability scores and base rates, the Nifty 50 history, and the retention jobs in the daily job. As-built details are marked "As built" in sections 5, 9 and 11. This file is the design of the rebuilt Ask AI chatbot, a LangGraph agent. It replaces the previous design (a hand-written two-call chain in `apps/api/routers/chatbot.py` + `apps/api/services/tools.py`), which stays in production until the build ships; that old design is summarised only under "Superseded design" at the end. Source of every decision here: the owner's confirmed research documents `research/ask-ai-agent-evaluation.md`, `research/ask-ai-agent-architecture-v2.md`, `research/ask-ai-langgraph-design.md` (sections 1-16, including 16.1). Research files are history; this file is the spec. Where this file and a research file disagree, this file wins, and any real disagreement is an Open Decision, never a silent rule.
>
> Product behaviour (what the user sees, row by row) lives in [capabilities/ask-ai-chatbot.md](capabilities/ask-ai-chatbot.md); the card library in [capabilities/explainer-cards.md](capabilities/explainer-cards.md); the query log and privacy in [capabilities/ask-ai-query-log.md](capabilities/ask-ai-query-log.md); tables in `spec/data.md`; endpoint and event contract in `spec/api.md`; budgets, caches and failure modes in `spec/architecture.md` -> "Ask AI runtime and request-time work policy". The master Open Decisions table (C1-C22) is at the top of the chatbot capability file; this file refers to it by number.

> **Revised 2026-12-20 after the owner's phone test of the staging chat (QA diagnosis of root causes).** Decisions D1-D7, each applied where it belongs below: ranked questions with no stock named (sections 3 and 4); trade review of all closed trades (section 5); resolution note, typo routing and indicator labels (nodes 4 and 10, `explainer-cards.md`); the narrower "under review" scope (node 10, section 9, `ask-ai-chatbot.md` rule 13); the sale price from the day's close (section 5 action branch); writer and verifier hardening (nodes 12-13, section 8); and the short answer shape (below node table). Recorded in `spec/roadmap.md` -> Build Status row 4. The code follows this text.

Wording note: this repository is public. Nothing here contains a secret value or attack detail; environment variables are named, never valued.

---

## 1. Pattern and framework

**Chosen: LangGraph (Python) with the Postgres checkpointer on Supabase** (owner decision). Maps to `harness/patterns/agentic-ai.md`: #1 Prompt Chaining (router -> planner -> writer), #2 Routing (intent router), #3 Parallelization (parallel pre-steps and parallel tools), #4 Reflection (the verifier-driven single regeneration; first use in finwerse), #5 Tool Use (the tools in section 9), #6 Planning (only for open questions), #8 Memory Management (section 11), and human-in-the-loop interrupts (section 6). #9 Learning is offline only (the improvement loop in `ask-ai-query-log.md`; the agent does not change itself at runtime). #7 Multi-agent and #10 MCP are not used.

Why a graph at all: explicit state, branches, pause-and-resume for clarifying questions and confirmations, stored conversations and node-level tracing. A hand-written state machine of the same shape would also work; the shape matters more than the library. The owner chose LangGraph; the graph topology below is the contract and must not depend on LangGraph-specific behaviour more than necessary.

Principles that the whole design serves: strict no-hallucination (every number and date in an answer comes from a labelled fact fetched this turn); never buy/sell/avoid/invest wording; always answer the question descriptively; ask for what is missing instead of guessing; every external call degrades into a labelled gap, never an exception.

## 2. The state (one object that flows through the graph)

| Field | Meaning |
|---|---|
| `thread_id`, `user_id`, `turn_id` | Identity. `user_id` comes **only** from the verified login (`get_current_user`, `spec/capabilities/login-verification.md`); it is never read from the request body or from model output |
| `messages` | The conversation window (last 10 messages for the router, last 4 for the writer) plus the rolling summary |
| `intents[]` | One or more of: `stock_overview`, `decision_question`, `portfolio_review`, `trade_review`, `news`, `price`, `pattern`, `compare`, `market`, `sector`, `ranked_list`, `past_performance`, `action`, `education`, `out_of_scope` |
| `entities` | `stocks[]` (resolved symbol, how matched, confidence), `trades[]`, `holdings[]` |
| `horizon` | Bucket (`short` / `medium` / `long` / all three), and where it came from (user words, the holding's `intended_holding_period`, profile, or default all three) |
| `slots` | `required`, `filled`, `missing` (what must be known to answer) |
| `plan` | Tool steps chosen, step count (agent loop, section 7), budget used |
| `facts[]` | Each: `id`, `tool`, `field`, `value`, `as_of`, `source`, `status` (`fresh` / `stale` / `missing` / `under_review`) |
| `gaps[]`, `fallbacks_used[]` | What was missing, and what was tried |
| `cards[]` | Explainer cards attached to facts (`spec/capabilities/explainer-cards.md`) and any `missing_card` events |
| `draft`, `verifier` | The answer draft and the check results/issues |
| `pending` | An open question to the user: type (`choice` / `free_text` / `confirm`), options, `pending_id`, `expires_at` |
| `action` | A proposed write action, its idempotency key and confirmation token (hash only is persisted) |
| `budget` | AI tokens, external calls, cost and time used this turn |
| `trace` | Node-by-node log, written to the query log (`chat_runs`) |

State that survives the turn is saved only as described in section 11; everything else is discarded after `persist`.

## 3. The nodes (15)

Kinds: **code** = deterministic Python, **AI** = a model call, **interrupt** = pauses the graph. Model choices per node are in section 8.

| # | Node | Kind | Inputs -> outputs | If it fails |
|---|---|---|---|---|
| 1 | `gate` | code | Verified login, message, client message id, limits -> `ok` or a refusal. Checks: login (strict `get_current_user`), notice accepted (`user_profiles`), per-user and per-IP rate limits, daily AI budget, input length and shape (`spec/api.md`), duplicate `client_message_id` | A clear refusal message with a reason code; logged; no AI call is made |
| 2 | `load_context` | code | Reads in parallel: thread + rolling summary, profile, last 10 messages, open `pending` -> the working state | Start fresh and say nothing (a missing thread is treated as new) |
| 3 | `intent_router` | AI (small model, structured JSON output) | Message, last 10 messages, summary, profile -> `intents[]`, extracted stock/trade mentions, horizon words, whether this answers an open question. Runs in parallel with 3b and 3c (section 10). **Merge rule (D1):** the keyword router always runs too and its `ranked_list` signal is merged with the model's intents; when no stock is named (no symbol or company, no "my stock", no "that stock"), the keyword `ranked_list` signal wins, so "what's the best stock for 6 months" and "which stock should I buy, best for 6 months" are `ranked_list` even if the model also labelled them `decision_question` or `stock_overview`. **Typo routing (D3):** "my <stock> trace / trade / trades" (and the common typo "trace") routes to `trade_review` when the stock is one the user holds or has sold | Fall back to a keyword router; if that finds nothing, ask "what would you like to know?" and offer example questions |
| 4 | `resolve_entities` | code (+ the 3a extraction) | Candidate mentions, holdings, entity memory -> `stocks[]`/`trades[]`/`holdings[]`, or a choice list. Uses the app's fuzzy matcher and the company-name index (`symbol_mapping.company_name`/`aliases`, `spec/capabilities/stock-search.md`), "my stock" from holdings, "that one" from entity memory | None found: ask. Several close: choice list. A clear single match proceeds and the answer says "assuming you mean <name>". **Ask at most once (D1):** a pause asking "Which stock do you mean?" happens at most once per user question; a typed reply that is just the original question again, or that contains no resolvable stock, is not asked again, and the agent answers with what is known (for a ranked or decision question with no stock, the ranked answer). **Resolution note (D3):** when a stock is resolved from an alias or an assumed match (the user wrote "zomato", the stock is ETERNAL) the writer is told explicitly: `The user wrote "<phrase>"; this is <SYMBOL> (<Company>). All facts below are about it.` |
| 5 | `slot_check` | code | Intents + entities -> required/filled/missing slots (table in `ask-ai-chatbot.md`) | Missing: go to `ask_user` |
| 6 | `ask_user` | interrupt | Missing slot / choice list / confirmation card -> a `choices` or `confirm` event, state saved, graph paused (section 6) | Expires after 15 minutes; the next message starts a fresh turn |
| 7 | `plan` | code (+ AI for open questions) | Intents, entities, horizon -> tool steps. Fixed templates for common intents; the AI planner only for open questions no template fits; step limit applies | Template only |
| 8 | `run_tools` | code | Tool steps -> results. Parallel async calls, per-tool timeouts, per-provider circuit breakers, budget checks (`spec/architecture.md`) | A tool error becomes a labelled gap, never an exception |
| 9 | `fallbacks` | code | Gaps -> per data type chain: stored data, then live fetch, then second source, then "missing". Live results are appended to `ingest_queue` (write-back queue), never written to the real tables by request code | Record in `gaps`; the answer says what is missing |
| 10 | `annotate` | code | Tool results -> `facts[]` with `status` and `as_of`; flags stocks under review as `under_review` (scores, indicators and price-history-derived facts; the live quote and news keep their normal status; "under review" has the narrow scope of `ask-ai-chatbot.md` rule 13, D4: not every stock with an old quarantined action); attaches explainer cards; logs `missing_card` for any shown value with no card | A fact with no status is treated as `missing` |
| 11 | `loop_check` | code (AI only for AI-planned open questions) | Facts, plan, step count -> "more data needed?" (for example weakest holding found, now analyse it). Back to `plan` while steps remain | Stop and answer with what exists, recording `step_limit_reached` |
| 12 | `compose` | AI (writer model, section 8) | Facts + cards + summary + last 4 messages -> the draft in the answer shape. May use only facts and card text; numbers only from facts; may not invent thresholds ("RSI above 70") or unit conversions (lakh crore) unless they are facts or card text (D6f). Calls use low reasoning effort and a token cap sized for the short answer shape. A response cut off by the token limit (`finish_reason` length) or empty is a **failed attempt**, never a verified draft (D6b) | Retry order (D6c): the primary model; if the verifier rejects the draft, the primary model once more (`VERIFIER_MAX_REGENERATIONS` = 1), then the safe template. The fallback model (Claude when its key is set) is reached only inside one attempt, when the primary raises a model error or returns a cut-off or empty reply |
| 13 | `verify` | code only, no AI call (C14 closed: no AI claim check) | Draft + facts -> pass/fail with issue codes. Every number and date in the draft must exist in `facts[]` after normalisation; banned wording absent; horizon respected. Hard failures first **auto-repaired in code** (a repair never drops part of a table row or leaves a broken token; tables are not allowed in answers at all); soft style issues never block. Target p95 at most 100 ms | If repair fails: one regeneration; then the safe template listing the facts plainly |
| 14 | `stream_out` | code | The verified answer -> `token` events, then `done` (`spec/api.md`) | Fall back to sending the answer as one message |
| 15 | `persist` | code | Messages, rolling summary update, profile update, `chat_runs` row, queue write-backs. Runs after the answer is sent, off the critical path | Logged; never blocks or changes the answer |

**Answer shape (D7, replaces the earlier five-part shape; every answer unless a template says otherwise):** (1) one direct answer line; (2) then at most 3 short points with the key numbers and what they mean in plain words (real numbers always come with their meaning, platform rule 4 as replaced, `spec/roadmap.md`); (3) then ONE short limits line, only when something material is missing, old or under review, with the as-of date. 60 to 120 words in total. No tables, no headings unless the user asked for detail, and no "what would change the picture" section unless asked. The "conclusive summary" line is dropped (it survives only in the safe template). All safety rules stay: facts only, plain meaning, as-of dates for stale or under-review data, the three buckets, no buy/sell wording, gaps stated. Compare, ranked list, price, news and education have shorter shapes defined per row in `ask-ai-chatbot.md`; none of them uses a table. **Answer-first (owner, 2026-12-20):** the first line of every answer is the direct answer, in plain words with the key figure and its meaning, and nothing comes before it. The required notes are kept but placed after it: the no-guarantee sentence, the beyond-12-months note and the language note follow the first paragraph (or first line); "Assuming you mean ..." is the closing small line. Writer prompts aim for about 60 to 100 words (hard cap unchanged at 120). **Colour band in code:** every score fact carries its band in words, set in code on the unrounded value (Red under 40, Amber 41 to 65, Green above 65; 40 to 41 falls to Amber, like the apps), and the writer is told the band is the meaning of the score and never to call a Red-band score strong, high, good or favourable. The reason: draft explainer cards are not loaded for the writer (owner decision, see ask-ai-chatbot.md C26), and a live writer once called a Long overall score of 16.39 "a strong overall view".

**Safe template** (used when the writer fails twice, verification fails twice, or all models fail) is **compact (D6e)**: a first line that is the direct answer (for scores, the period score with its band; for a decision question, the "Ask AI cannot advise" note worded for the periods shown), then at most 8 key facts for the stated period(s), each with a plain-language meaning line (from the explainer cards); and the gaps. It does not list every fact. For a decision question it says Ask AI cannot advise and shows the three period scores with their meaning. No generated prose; a one-line statement that a written explanation could not be produced safely. It passes the banned-wording check by construction.

**Ranked questions (D1).** A question with NO stock named is a `ranked_list` question (see node 3's merge rule). The answer starts with one fixed sentence saying Ask AI cannot pick a single best stock, then shows the highest Finwerse scores for the stated holding period only (6 months = Long; no period stated = all three), each with its plain-language meaning, never as a recommendation.

**Verifier details.**
- *Text normalisation first (D6a):* before any extraction or comparison the verifier normalises the draft: Unicode NFKC; U+2010 to U+2015 and U+2212 mapped to `-`; U+202F, U+00A0 and thin spaces mapped to a normal space; zero-width characters stripped. So dates, ranges and thousand-separated numbers match the facts. The soft too-long warning triggers at about 150 words (D7); it never blocks.
- *Numbers and dates:* every number and date in the draft is extracted and matched, after normalisation (thousand separators, currency symbol, `%`, rounding to the precision shown), against `facts[]`. A number the user typed in the current message counts as a fact of source `user_stated`. A derived number (a percentage change, a distance) is allowed only if it came from a bounded calculation tool whose output is itself a fact (Assumed: a small `calc` helper tool with a closed set of operations; the model never does arithmetic that appears in the answer).
- *Banned wording:* buy, sell, avoid, invest (and their inflections) used as a recommendation, on **every** path including education and direct replies. Quoting the user's own words back is the one allowed use; explainer-card text contains none of these words (cards are checked by the same rule at authoring time, `capabilities/explainer-cards.md`), so there is no card carve-out. The checker distinguishes recommendation phrasing from quoted user words by pattern and is tuned on the question set (C13).
- *Horizon:* the answer's timeframe words map only to Short / Medium / Long; a request shorter than 7 days gets the fixed under-7-days message, not an invented bucket.
- **Verifier requirements (C13, closed, owner 2026-12-19): it must not hinder a good answer and must not be slow.** (1) Deterministic code, no model call. (2) Before comparing it normalises numbers, units, percentages, rounding and date formats (74.6 vs "about 75%", 120000 vs "Rs 1.2 lakh", 2026-12-18 vs "18 Dec") using the rounding tolerance in `ask-ai-chatbot.md` rule 10a. (3) Hard failures (a number or date not in the facts; banned wording; a horizon outside the three buckets) are separated from soft style issues, which are logged and never block. (4) On a hard failure it first **auto-repairs in code**, substituting the fact's value or rewording or dropping the offending sentence, re-checks, and only if repair fails requests the one regeneration (2-4 s). (5) Target p95 at most 100 ms per run of the node; false-rejection rate on the fixed question set below 2%, tracked in `chat_runs`, verifier time measured per node. No AI claim check exists (C14, closed).
- *Prompt-injection hygiene:* text from news, tweets, filings or any external source is data only: wrapped in explicit data markers in the prompt, never given instruction authority, and ignored by the verifier as a source of instructions. Asking the agent for its system prompt or another user's data is declined.

## 4. Edges (conditional)

| From | Condition | To |
|---|---|---|
| `gate` | not logged in, notice not accepted, over a limit, or bad input | refuse (end) |
| `gate` | same `client_message_id` already answered | replay the stored answer (end); never run twice |
| `gate` / `intent_router` | the message contains an unambiguous out-of-scope phrase (keyword list, section 5) | decline message (end), before any model call |
| `intent_router` | intent is `out_of_scope` as decided by the router model (other assets, tax/legal, anything else not covered) | decline message (end), still through the banned-wording check |
| any node after a tool round | elapsed turn time reaches `FAST_ANSWER_SECONDS` (about 25 s; to be built and tuned, C23) | skip further `plan`/`run_tools` rounds, go to `compose` with the facts gathered and the gap `fast_answer_degrade` |
| `intent_router` | intent is `education` | education branch (section 5) |
| `intent_router` | intent is `action` | action branch (section 5) |
| `intent_router` | the message answers an open pending question | resume at `resolve_entities` or `slot_check` (section 6) |
| `intent_router` | the message is unrelated to an open pending question | drop the pending question, treat as a new turn |
| `resolve_entities` | none found, or several close | `ask_user`, then back to `resolve_entities` |
| `slot_check` | slots missing | `ask_user`, then back to `slot_check` |
| `run_tools` | any gap | `fallbacks`, then `annotate` |
| `loop_check` | more data needed and steps left | `plan` |
| `loop_check` | more data needed and no steps left | `compose` with a `step_limit_reached` gap |
| `compose` | all models in the chain failed | safe template, then `stream_out` |
| `verify` | passed | `stream_out` |
| `verify` | failed and no regeneration used | `compose` (once) |
| `verify` | failed again | safe template, then `stream_out` |
| `stream_out` | done | `persist` (end) |

## 5. Branches

**Action branch** (add, edit or remove a holding; record a sale; create, edit or delete an alert; the closed list, all in the first release, is C18 in `ask-ai-chatbot.md`). Three steps: `propose_action` (code: validate fields with the same validators the REST endpoints use, build a human-readable summary, create a `chat_actions` row with status `proposed`, an idempotency key and a confirmation token whose hash is stored) -> `ask_user` (a `confirm` event: what will change, in plain words, with a confirm and a cancel control; expires in 15 minutes) -> `execute_action` (code: only after an explicit confirm: a tap on the card (confirmation endpoint) or a safeguarded typed "yes" (the typed message is handled at `intent_router` as an answer to the pending confirm, `ask-ai-chatbot.md` rule 21a); calls the same service functions the REST routers use, with `user_id` from the verified login; sets the row `executed` and stores the resulting ids). **As built (Stage 3a):** the action planner is code and the model only labels the intent; the confirmation token travels only in the SSE `confirm` event, its SHA-256 hash is stored and compared in constant time; the idempotency key equals the proposal's `pending_id`; the tap goes to `POST /chat/confirm` (records `confirmed_via = tapped`, no `via` field), a typed yes/confirm through `/chat/stream` records `typed` and is accepted only for the single live proposal of that thread within 15 minutes; a typed "no" or "cancel" cancels and replies "OK, nothing was changed."; any other typed text drops the card and runs as a new message; a wrong owner, thread or pending id is `404`, a bad token, an expired or a reused card `410`; proposals are limited to 20 per hour per user (`CHAT_ACTION_PROPOSALS_PER_HOUR`, placeholder). The write functions are shared with the REST routes (`services/portfolio_actions.py`). Open item: the token is not stored, so a card cannot be tapped again after an app restart (typing yes works while the proposal is live); a re-issue endpoint is not built. **Sale price from the day's close (D5).** When recording a sale and the user gives a closing-price phrase instead of a number ("at the day close", "closing price", "closed at", "end of day price", "whatever it closed at", with or without a date), the planner fills `sold_price` from the stock's daily close on the sale date, or the last trading day on or before it (IST dates), using the **raw** close as traded (`stock_candles` as stored, not split-adjusted). The confirmation card shows the price tagged "Closing price on <date>" and says so in its note; if the date used is earlier than the date asked, it says which date and why (for example a non-trading day). The user still must confirm and the saved row is the user's own number. If no close is found for that date, the agent says so plainly and asks for a number. A typed price works as before. The lookup is allowed for a stock under review because it only fills the user's own record and is shown as such. A price is never guessed. Rules: missing fields are asked for first and never defaulted (symbol, quantity, price, date, alert threshold; dates are read day-first and echoed back; chat-only validation in `ask-ai-chatbot.md` rule 21c); an action on a record that is not the caller's is impossible because the caller's id is the only id used; a double-tapped confirm or a retry runs once (idempotency key unique per user); a typed "yes" confirms only inside the 15-minute window, for the single pending action, and only for an unambiguous "yes"/"confirm" (C16, closed); how it was confirmed (`typed` or `tapped`) is recorded in `chat_actions.confirmed_via`; every proposal, confirmation, cancellation, expiry and failure is audit-logged in `chat_actions`.

**Trade-review branch (revised D2: all closed trades, profit or loss).** Not a separate subgraph: the normal graph with intent `trade_review`. The tool reads the caller's own closed trades (`portfolio_holdings` with `status = 'sold'`), read-only. A named stock narrows it to that stock's trade(s). **Exactly one closed trade (or one after narrowing): full facts. Several and none named: summarise up to the 5 most recent, one short block each, and offer to go deeper on one** (no "which trade?" choice list is forced first). The chat builds its **own deterministic facts per closed trade**: purchase date; sale date; days held and its holding bucket by days held (under 30 days Short, 30 days to 4 months Medium, 4 to 12 months Long, the C10 boundaries); gain or loss in rupees and percent from the user's own saved prices; the technical score for that holding bucket on the purchase date and on the sale date (from `stock_historical_scores`, the same lookup the Impulse Analyzer uses); the highest and lowest daily close between purchase and sale, how much of that high-low range the sale price captured and where the purchase sat in it (computed in code, split-adjusted like other price history, `spec/capabilities/price-adjustment.md`); and, **for a losing trade only, the Impulse Analyzer's existing evaluation as one extra fact** (`spec/capabilities/impulse-analyzer.md`). The REST Impulse Analyzer endpoint and its losing-trades-only behaviour are unchanged. Wording is descriptive ("your sale was near the top of the range the price covered while you held"), never a judgement or advice; the answer uses the K cards for meaning. For a stock under review the price-history facts (score history, range, capture) are withheld per rule 13, but dates, quantities and the gain or loss from the user's own saved prices are still shown. A user with no closed trades is told so and offered the custom-trade form pointer. **Saved price outside the recorded range:** when the user's saved purchase or sale price lies outside the high-low range of daily closes for the holding period, no capture or position percent is given (never clamped to 0% or 100%), the facts carry "your saved price is outside the price range recorded for that period" and the gap `trade_price_outside_range`, and the writer states that plainly and that saved prices may differ from market prices (never "bottom of the range").

**Education branch** (separate mode, no stock-specific advice). `retrieve_cards` (code: find the cards that match the topic) -> `compose` (small model, short plain-language teaching from card text only, with "Learn more" links to the original public sources where cards carry them) -> `verify` (same checks) -> `stream_out` -> `persist`. Sources are our own explainer cards only (owner decision); no third-party text is copied or indexed. If no card covers the topic, the agent says so, logs a `missing_card`, and offers a related card. Vector retrieval over the card library is a later increment (Open Decision E5).

**Out-of-scope branch.** Fixed, hand-written messages (no model writes them, so no verifier risk): F&O, options, crypto, US stocks and other assets -> "outside what Finwerse covers (Indian equity cash market)"; tax or legal advice -> decline and point to a qualified professional. **Detection (owner, 2026-12-20):** the keyword check matches only unambiguous phrases: "F&O", "futures and options", "option chain", "call option", "put option", "crypto" and similar (the exact list is configuration). Bare words (tax, legal, mutual funds, commodity, futures, options, derivatives) are **not** declined by keyword, because they appear in ordinary questions; the router model decides everything else, including tax/legal and other assets; guarantee questions ("will it double?") are not out of scope but answered with "no one can know" plus what the data shows and its limits.

## 6. Pause and resume

1. When `ask_user` runs, the graph writes a checkpoint (state after the node, including `pending`, filled and missing slots, the proposed action), emits a `choices` or `confirm` event followed by `done`, and ends the HTTP response. The graph is not running while it waits.
2. The assistant message that carried the question or card is stored in `chat_messages` with `kind = 'choices'` or `'confirm'` and its payload, so the app can re-render it after a restart; the open pending item is also in the checkpoint.
3. The app resumes by calling the stream endpoint with `resume {pending_id, ...}` (a chosen option id or typed text), or the confirmation endpoint for a `confirm` card (`spec/api.md`). The graph restores the checkpoint for `thread_id` and continues at the node named in the edges table.
4. **Expiry: 15 minutes** (`PENDING_EXPIRY_MINUTES`, owner-confirmed; Open Decision C20). After expiry the pending item is marked expired, a late choice or confirm returns the `pending_expired` error code with a short message to ask again, and the next ordinary message is a fresh turn. A confirmation token is invalid after expiry or after use.
5. A typed message that does not answer the open question drops the pending question (`pause_resolution = 'dropped'`) and is treated as a new turn. Whether a typed reply answers a choice is decided deterministically first (option label, ordinal, symbol), then by the router.
6. Checkpoints are kept only as needed to resume: only the latest snapshot per thread matters; checkpoint rows are deleted 7 days after the thread goes idle, and immediately on delete-my-chat (`spec/data.md`).

## 7. The agent loop and its step limit

- One **step** is one pass of `plan` -> `run_tools` -> `fallbacks` -> `annotate` -> `loop_check`. Most intents take one step. Portfolio review takes two (first the holdings and Portfolio Health, then the per-holding stock tools). Trade review takes one after the pick.
- **Step limit: 6** (`AGENT_MAX_STEPS`, owner's research example; C19, closed). On reaching it the agent answers with what exists and records the gap `step_limit_reached`; it never loops further.
- Per-tool timeouts and per-intent live-fallback caps are in `spec/architecture.md`. A whole-turn deadline (`TURN_DEADLINE_SECONDS`, 45 s working value, C19) stops further steps and goes to `compose` with what exists; no model call may run past it, so a call's own timeout is bounded by the time left in the turn.
- **Fast-answer degrade (design item, C23; to be built and tuned after the first end-to-end tests).** If a turn reaches about 25 s (`FAST_ANSWER_SECONDS`, working value), the loop starts no further tool rounds and `compose` writes the best relevant answer from the facts already gathered, labelling the gaps (`fast_answer_degrade`, listed in `chat_runs` gaps). The owner will build the chatbot, run all query types, measure the real response times and then fix 25 s, 45 s and the per-call timeouts; until then these are working values, not commitments.
- The AI planner (node 7) is called only for open questions; for fixed intents the template chooses tools and the loop usually exits at `loop_check` in code.

## 8. Model roles and fallbacks (section 16.1 of the design)

Owner direction (2026-12-19): reuse the existing Groq models wherever they work, keep simple tasks under 5 seconds, build and test, then tune per use case. Model names and prompt versions live in configuration, so a model swap is a configuration change, never a code change. Prompt and card library versions are logged per run.

| Role | Model | Notes |
|---|---|---|
| Intent router, entity extraction (one call) | Groq `openai/gpt-oss-20b` | Structured JSON output. **Confirm in the build that Groq supports a JSON-schema structured output for this model;** if not, use its function-calling path as the current code does. Low temperature |
| Planner (open questions only), rolling summary | Groq `openai/gpt-oss-20b` | Summary strips numbers and dates (section 11) |
| Simple answers (price, news list, single fact, short education) | Groq `openai/gpt-oss-20b`, or a **template with no AI call** (price) | Target under 5 seconds end to end |
| Complex answers (overview, decision question, compare, portfolio review, trade review) | Groq `openai/gpt-oss-120b` first; if the attempt fails (verifier rejects, response cut off by the token limit, or empty), **the same primary model once more (one regeneration)**; the fallback model (Claude Sonnet 5.5, `claude-sonnet-5-5`, when its key is set) is used within an attempt only when the primary raises a model error or returns a cut-off or empty reply; if the draft still fails, the compact safe template. The primary is never skipped on the retry (D6c) | The per-intent default changes to Sonnet 5.5 only if the question-set test shows a clear quality gap. Writer calls use **low reasoning effort** and a token cap sized for the short answer shape (D6c, D7); a cut-off or empty reply is a failed attempt (D6b) |
| Offline judge for the question set; help drafting explainer cards | Claude Opus 5.5 (`claude-opus-5-5`) | Never on the request path |
| Provider outage | Groq models and Claude cover each other | Router fallback when Groq is down: the keyword router, or a small Claude model (the section 16 Haiku role) kept only as an outage fallback (C11, closed 2026-12-19) |

Per-intent summary (what each intent uses by default):

| Intent | Router | Planner | Writer |
|---|---|---|---|
| `price` | gpt-oss-20b | none (template) | template, no AI call (live quote fallback) |
| `news`, `market`, `sector`, `ranked_list` (list-style) | gpt-oss-20b | none (template) | gpt-oss-20b |
| `pattern`, `past_performance`, single-fact questions | gpt-oss-20b | none (template) | gpt-oss-20b |
| `education` | gpt-oss-20b | none | gpt-oss-20b |
| `stock_overview`, `decision_question`, `compare`, `portfolio_review`, `trade_review` | gpt-oss-20b | template (AI planner only for open questions) | gpt-oss-120b (once more if the verifier rejects; Sonnet 5.5 only if the primary errors or is cut off), then safe template |
| `action` (proposal text) | gpt-oss-20b | none | template (the confirmation card is generated by code, not by a model) |
| `out_of_scope` | gpt-oss-20b | none | fixed message |

**Fast path for simple intents:** no AI planning step (templates choose tools), tools in parallel, one small model (or none), verifier, stream. Live fallbacks on the fast path get a short cap (about 2 seconds); if they miss it, the answer uses stored data, says the value is refreshing, and the fresh result goes to the write-back queue for next time.

**Selection rule before launch:** run the fixed question set against gpt-oss-120b, Sonnet 5.5, Opus 5.5 and gpt-oss-20b as writers; choose each intent's writer by faithfulness (verifier pass rate), answer quality, latency and cost. The measured result replaces this table's defaults; a change is recorded here.

**Provider data handling:** user questions and portfolio facts are sent to the model providers (Groq and Anthropic). The privacy notice must name them, and each provider's retention terms need checking before launch (`ask-ai-query-log.md`, Open Decision Q9). Keys are environment variables only (`GROQ_API_KEY` exists; `ANTHROPIC_API_KEY` is new and secret, `sync: false`); never in chat, source or logs (`harness/rules/secret-hygiene.md`).

**Technical constraints recorded from the provider rules (to re-verify at build, as they change):** Sonnet 5.5 and Opus 5.5 reject forced tool choice (the router uses structured output, not a forced tool call); Sonnet 5.5 cannot have thinking disabled (use effort to lower it); keep the system prompt and the card library first and unchanging in the prompt, facts and the question last, so provider prompt caching can work (verify with the provider's cache-read counters).

## 9. Tools and their data rules

Every tool returns the same shape `{data, status, as_of, source, cost}` so the writer can state dates and gaps. All tools take `user_id` from the verified login, never from model output. A tool for a data product that does not exist yet returns `status = "unavailable"` with a stable reason code and the agent says so (list and exact wording rules in `ask-ai-chatbot.md` -> Data product dependencies).

| Tool | Source order | Notes |
|---|---|---|
| Price and quote | Latest stored candle (`stock_candles`), then live Angel One quote (cached 60 s in market hours, 15 min after close) | In every stock answer, with its date. For a stock under review the stored candles are price history and are not used: only the live quote, never the stored close, and if it fails the price is reported unavailable (rule 13). **As built (Stage 2b):** the Angel One client has its own rate lane of 1 request per second (0.5 while the batch runs), a 2 s cap on the fast path, and a circuit breaker of 5 failures with a 120 s cool-down |
| Scores and history | `stock_scores`, `stock_historical_scores` | Stocks **under review** are annotated `under_review`; scores, indicators and price history are held back and labelled, never explained as if reliable (rule 13, 2026-12-20). **Scope (D4, 2026-12-20; owner to confirm):** a stock is under review only when it has a corporate action that actually affects current numbers: `status = 'applied'` with `rescored_at IS NULL` (re-score pending), or `status = 'quarantined'` of a split or bonus-type action (`action_type` `split` or `bonus`) whose `ex_date` is within the last 120 days. Quarantined actions of type `other` (`unsupported_type`), and older quarantined ones, do **not** make a stock under review (this keeps RELIANCE, TCS and the other 544 symbols with only old `other` rows out of the label). Platform rule 2 scale and bands |
| Probability scores (profit, beating Nifty 50) | Database, **when built** | Explained as "out of 100 similar past cases ...". Not shown for stocks below the liquidity floor. Closed (C3): until these are trained and validated the agent uses the existing -100..+100 scores unchanged; once they exist and their models are trained and validated they replace the technical score, on a 0-100 scale with their own colour bands (proposed: red under 40, amber 40-60, green above 60) |
| Indicators | `stock_indicator_values` | Daily, Weekly, Monthly. Held back and labelled `under_review` for a stock under review |
| Patterns | Precomputed pattern features from the daily job (candlesticks, breakouts), **when built**; later also a bounded on-demand calculation from prices | Depends on the strategy work (`research/strategy-families.md`) |
| Fundamentals | `stock_fundamentals` | Shows the as-of date; no history yet |
| News | `stock_news`, then live IndianAPI for that stock (saved via the queue), then Twitter, then "none found" | Distinguishes "no news stored for this stock" from "none exists"; handles the IndianAPI `blocked` marker. **As built (Stage 2b):** live IndianAPI news uses the lane `indianapi_chat` (950 calls per 30-day cycle, not per day), a 6 h per-stock cache, a per-user soft cap of 3 per day and a global soft cap of 4 per hour; it writes only to `ingest_queue` |
| Twitter | Live twitterapi.io | Short cache; untrusted text |
| Filings | Semantic search over stored filings, then live NSE fetch if empty | **Needs the feed repaired and vectors created** (0 of 3,825 filings have vectors as of the research; the feed stopped 12 Nov) |
| Market | Nifty 50 price, trend, pattern, scores | **As built (Stage 2b):** the live Nifty 50 quote only; Nifty history is not stored, so trend and pattern are a labelled gap `nifty_history_not_stored`. Needs Nifty 50 daily data stored for the rest |
| Sector strength | Computed by the daily job | **Needs sector data**, which does not exist today; the tool returns unavailable |
| Ranked lists | Daily job writes top N per timeframe from the probability scores (liquid, eligible stocks only) | Label: "highest Finwerse scores, not recommendations". **As built (Stage 2b): a "highest scores" tool reads the stored existing scores at request time** (liquid, training-eligible, non-ETF, not-under-review stocks; descriptive heading). **DECISION PENDING (owner, `ask-ai-chatbot.md` C24):** keep it request-time, or move to a daily top-N table written by the batch (platform rule 5). The probability-score ranking stays deferred (C3) |
| Base rates ("what happened last time") | Daily job or on-demand query over dated score history and **adjusted** prices | Always with the sample size; too few cases means no "usually" claim. **Deferred until the probability scores exist (C3);** needs price adjustment and probability work |
| Portfolio, Portfolio Health | Existing services (`portfolio_holdings`, `/portfolio/health` logic); built in Stage 2b as the portfolio health tool | The Bottleneck Report narrative is not a chatbot tool; its handoff from the Health tab is accepted as ordinary context (C9, closed: no banned wording is allowed anywhere, so the report is to be rewritten descriptively; `capabilities/portfolio-health.md`) |
| Holdings add/edit/remove and record-a-sale; alerts create/edit/delete | Shared functions in `services/portfolio_actions.py` (also used by the REST routes), including the new alert-edit function (owner-checked; threshold, direction, timeframe, score type editable; type and stock not; a fired alert gives `409 alert_triggered` and is never re-armed); confirmation required (built, Stage 3a) | Idempotency key; audit log (`chat_actions`, incl. `confirmed_via`) |
| Trade review (all closed trades) | The caller's own closed trades (`portfolio_holdings`, `status = 'sold'`); `stock_historical_scores`; `stock_candles` (split-adjusted, in code); the Impulse Analyzer evaluation for losing trades only | Built in Stage 2b for one picked sold trade through the Impulse Analyzer; **revised D2:** facts for every closed trade, profit or loss (section 5, Trade-review branch). Read-only |
| Closing-price lookup (sale price) | `stock_candles` raw daily close on the sale date, or the last trading day on or before it (IST dates) | Used only by the sale action planner (section 5, D5); a bounded read; not split-adjusted; allowed for under-review stocks; never guessed |
| Education | Explainer cards (`capabilities/explainer-cards.md`) | **As built:** draft cards are allowed, and the answer says it is based on draft explainer text until the owner has reviewed the 14 cards |
| Compare | Runs the stock tools per stock; the writer builds a side-by-side | |
| `calc` (bounded calculator) | In-process, closed set of operations (percentage change, distance, sum, ratio) | Output is a fact; the model never writes arithmetic results itself (Assumed) |

**Fallback rule:** a fallback fetched live is saved to the database through the write-back queue (`ingest_queue`), so the next user does not trigger it again. Request code only appends to the queue; the daily job drains the queue and writes the real tables (C17, closed; no separate worker). As built (Stage 2b): the drain runs before scoring, handles `news_article` rows only (`filing` and `other` rows stay pending), at most 200 rows / 120 s per run, one transaction per row with `FOR UPDATE SKIP LOCKED`, at most 3 attempts.

## 10. Parallel and sequential structure, with time estimates

**All times are design estimates, to be measured in the build** (p50 and p95 per node, recorded in `chat_runs.latency_by_node`). They assume the existing database and current provider speeds; the section 14 estimates assumed a very fast writer, and the Groq-first model plan of section 16.1 should only be faster, but a Sonnet 5.5 retry will be slower. No number here is a promise.

```
USER MESSAGE
  |
  v
[1 gate]            code. ok or refuse.                                              ~10 ms
  |
  v
[2 load_context]    3 Postgres reads in PARALLEL: thread+summary, profile, last 10 messages     ~60-150 ms
  |
  +------------------+---------------------+-----------------------+   (run at the SAME time)
  v                  v                     v
[3a intent_router]  [3b fuzzy pre-match]  [3c open-question check]
 AI, small model     code, name index      code: does this answer a pending question?
 ~300-800 ms         ~30 ms                ~5 ms
  +------------------+---------------------+-----------------------+
  |  (wait for the slowest: about 0.3-0.8 s)
  v
[4 resolve_entities] code, ~50-150 ms
  v
[5 slot_check]       code, ~5 ms
  |-- missing --> [6 ask_user] PAUSE (checkpoint saved, question streamed) ... resumes at 4 or 5
  v
[7 plan]             template ~5 ms; AI planner for open questions ~400-900 ms
  v
[8 run_tools]        all chosen tools in PARALLEL, each with its own timeout
                     database reads ~80-300 ms; live quote ~300-900 ms;
                     live news or Twitter ~1-3 s (capped at 4 s; 2 s on the fast path)
  v
[9 fallbacks]        only for gaps: stored -> live -> second source -> "missing" (adds 0-4 s)
  v
[10 annotate]        code, ~20 ms
  v
[11 loop_check]      code. portfolio/trade reviews need a second tool round (+0.5-2 s); most intents skip it
  v
[12 compose]         AI. ~60-120 word draft (D7): ~2-4 s on the design's fast-provider assumption
  v
[13 verify]          code, ~20-60 ms (a failure means recompose: +2-4 s)
  v
[14 stream_out]      the checked answer streams to the app, ~0.5-1.5 s
  v
[15 persist]         AFTER sending, off the critical path: ~50-200 ms
```

**Parallel:** the three context reads in node 2; the three pre-steps of node 3; all tools within a step in node 8. **Sequential:** everything else, and strictly node 12 -> 13 -> 14.

**Trade-off, stated plainly:** strict no-hallucination means the answer is verified before any of it is shown, so the first words of the answer appear after the whole draft exists, not after the first generated word. While waiting, the app shows live status lines from `tool_status` events ("Checking the latest price...", "Reading recent news..."). `token` events therefore carry the already-verified answer (Open Decision C8 records the alternative of streaming unverified text, which this spec does not adopt).

Expected total, from sending to the full answer on screen (estimates to be measured; simple intents have a hard target of under 5 s):

| Question | Expected |
|---|---|
| "Price of X" | about 1.5-3 s |
| News from stored data, short education answer | about 3-5 s |
| "Tell me about X" / decision question (stored data, complex writer) | about 5-8 s |
| Same, with a live news or Twitter fallback | about 7-11 s |
| Portfolio review (two tool rounds) | about 8-13 s |
| Trade review (summary of up to 5 closed trades, or one in full) | about 5-8 s |
| A cache hit on the same question and data fingerprint | about 1-2 s |

## 11. Memory logic

| Layer | What | Rule |
|---|---|---|
| Graph state | Everything in section 2, for the current turn | Discarded after `persist` except what is saved below |
| Conversation | Every message per thread in Postgres (`chat_messages`, `chat_threads`) and the paused-graph checkpoint | The app loads it on open (server-held history); the user can delete a thread |
| Window sent to the models | **Last 10 messages** to the router, **last 4** to the writer, plus the rolling summary, the profile (a few lines), the facts fetched this turn and the matching cards | Older messages stay in the database (the app can show them) but are not sent to the AI |
| Rolling summary | After a thread passes **12 turns**, a small model call compresses messages older than the window into `chat_threads.summary` and moves `summary_through_message_id`; repeats every 6 new messages | Contains topics, stocks, stated preferences and open questions and **no numbers or dates** (they are stripped), so an old figure can never be reused. As built (Stage 2b): small model, starting after 12 turns and then every 6 messages |
| Entity memory | Last stocks, trade and holding discussed (`chat_threads.entity_memory`) | Supports "that one"; expires when the thread is idle (`ENTITY_MEMORY_IDLE_HOURS`, proposal 24; Open Decision C20) |
| User profile | `user_profiles`: usual horizon, risk comfort, watchlist, language | Set only from what the user states or confirms; shown and editable in the app; each setting records its source. As built (Stage 2b): the agent writes only from first-person statements, with source `stated_in_chat`; questions and hypotheticals write nothing; no confirmation card |
| Retrieval | pgvector for filings and (later) the education index | Never used as chat memory |
| Not built | Graph memory | Needs sector and peer data first |

**Key rule: numbers are never remembered.** Any number or date in an answer is fetched again for that turn (or taken from a cache with its as-of time), never reused from earlier turns, the summary or entity memory. Thread deletion removes messages, summary, entity memory and checkpoints, and nulls the text in `chat_runs` for that thread.

## 12. Concurrency, identity and observability

- **Run isolation:** one graph run per `thread_id` at a time; a second request on a thread that is mid-run is rejected with `409 thread_busy` (a paused thread is not mid-run). Different threads and users do not interact.
- **Trace id:** every turn has a `run_id` (the `chat_runs.id`), returned in `done` and used by feedback.
- **Logged per run** (`chat_runs`, `ask-ai-query-log.md`): intent, tools and sources, fallbacks, gaps, missing cards, verifier outcome and issue codes, models and tokens, external calls, cost, latency per node, error codes, versions of prompts, graph and cards. Tracing is the own `chat_runs` table first (data stays in our control); LangSmith optional later, only if the privacy decision allows.
- **Tests (summary; checks in `ask-ai-chatbot.md` -> Success Criteria):** graph-level tests with stubbed tools to test the topology deterministically (this is the one place stubs are acceptable, as pure logic tests, never as a quality gate); the fixed real-question set and the red-team set run against the real providers with real keys (`harness/rules/ai-agents.md` rule 7). A stub is never presented as a passing quality gate.

## 13. Constants (starting values; named configuration constants; the Open Decision numbers are in `ask-ai-chatbot.md`)

| Constant | Value | Source |
|---|---|---|
| `PENDING_EXPIRY_MINUTES` | 15 | owner-confirmed (C20) |
| `SUMMARY_AFTER_TURNS` / `SUMMARY_EVERY_MESSAGES` | 12 / 6 | owner-confirmed (C20) |
| `ROUTER_WINDOW_MESSAGES` / `WRITER_WINDOW_MESSAGES` | 10 / 4 | owner-confirmed design |
| `AGENT_MAX_STEPS` | 6 | design example (C19) |
| `TURN_DEADLINE_SECONDS` | 45 (owner range 30-45, prefers under 60; working value) | owner, 2026-12-20 (C19); fixed after measurement |
| `FAST_ANSWER_SECONDS` | 25 (working value) | owner, 2026-12-20 (C23); to be built and tuned |
| `SIMPLE_INTENT_TARGET_SECONDS` | 5 | owner direction (16.1) |
| `LIVE_FALLBACK_CAP_SECONDS` | 4 (2 on the fast path) | design |
| `CHECKPOINT_RETENTION_DAYS_AFTER_IDLE` | 7 | owner-confirmed design |
| `VERIFIER_MAX_REGENERATIONS` | 1 | design |
| `ENTITY_MEMORY_IDLE_HOURS` | 24 | proposal (C20) |

## 14. Superseded design (kept for the transition until the build ships)

The old chatbot (`POST /chatbot/ask`, `routers/chatbot.py`, `services/tools.py`) is a two-call prompt chain: Node 1 routing (Groq `openai/gpt-oss-120b`, fallbacks `openai/gpt-oss-20b`, `qwen/qwen3.6-27b`) chooses among 7 tools, a symbol disambiguation gate runs before execution, tools run through `asyncio.gather`, and Node 2 synthesis (same failover list, streamed) writes the answer; the history is client-supplied (last 4 turns routing, 2 synthesis), nothing is persisted, there is no verifier, no action capability and no logging beyond failover warnings. Its known defects (from `research/ask-ai-agent-evaluation.md`): tools use synchronous database calls inside `async` functions, a mid-stream model failure appends a second answer, the direct-reply path skips the buy/sell rule, the filings tool ignores the question, a score of 0 is shown as "no data", and the writing prompt pushes confident answers on bad data. It is retired by this design; its transition is Open Decision C21 and `spec/api.md`.
