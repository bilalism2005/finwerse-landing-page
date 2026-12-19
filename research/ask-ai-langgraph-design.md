# Ask AI: LangGraph design (nodes, state, memory, edge cases, query log)

Status: design for owner review, 2026-12-19. Not spec, not built. Builds on `research/ask-ai-agent-architecture-v2.md`. Owner decisions already taken: LangGraph; logged-in users only; real numbers shown with their meaning; live fetches allowed under budgets; strict no-hallucination; descriptive answers, never buy/sell wording; Render Key Value (Redis-compatible) for cache and rate limits, Postgres for queue, logs and conversation state; every query is stored for analytics and improvement.

## 1. The state (one object that flows through the graph)

| Field | Meaning |
|---|---|
| `thread_id`, `user_id`, `turn_id` | Identity, from the verified login only |
| `messages` | Conversation so far (windowed plus rolling summary) |
| `intents[]` | One or more: stock_overview, decision_question, portfolio_review, trade_review, news, price, pattern, compare, market, sector, ranked_list, past_performance, action, education, out_of_scope |
| `entities` | `stocks[]` (resolved symbol, how it was matched, confidence), `trades[]`, `holdings[]` |
| `horizon` | Bucket (short/medium/long), where it came from (user words, holding's intended period, profile, default all three) |
| `slots` | `required`, `filled`, `missing` (what must be known to answer) |
| `plan` | Tool steps chosen, step count, budget used |
| `facts[]` | Each: id, tool, field, value, as-of date, source, status (fresh, stale, missing, under_review) |
| `gaps[]`, `fallbacks_used[]` | What was missing and what was tried |
| `draft`, `verifier` | Answer draft; check results and issues |
| `pending` | An open question to the user: type (choice, free text, confirm), options, expiry |
| `action` | Proposed write action, idempotency key, confirmation token |
| `budget` | AI tokens, external calls, cost, time used this turn |
| `trace` | Node-by-node log for the query log |

## 2. Nodes

| # | Node | Kind | Does | If it fails |
|---|---|---|---|---|
| 1 | `gate` | code | Verified login required; per-user and per-IP limits; daily AI budget; input length and shape checks | Clear refusal message; logged |
| 2 | `load_context` | code | Load thread, rolling summary, profile, last entities | Start fresh and say nothing |
| 3 | `intent_router` | AI (small, strict JSON output) | Classify one or several intents; detect follow-ups to an open question | Fall back to a keyword router; else ask "what would you like to know?" |
| 4 | `resolve_entities` | code + AI extraction | Stock mentions to symbols using the app's fuzzy matcher and the company-name index; "my stock" from holdings; "that one" from entity memory; trade mentions | None found: ask. Several close: choice list |
| 5 | `slot_check` | code | For the intents, list required slots and which are missing (see section 5) | Missing: go to `ask_user` |
| 6 | `ask_user` | interrupt | Pause with a question or choice list or confirmation card, save state, wait | Expires after a set time; next message may start fresh |
| 7 | `plan` | code (+AI for open questions) | Pick tools per intent (fixed templates for common intents, AI-planned for open ones); step limit | Template only |
| 8 | `run_tools` | code | Parallel async calls with timeouts, per-provider circuit breakers, budget checks | A tool error becomes a labelled gap, never an exception |
| 9 | `fallbacks` | code | Per data type: stored data, then live fetch, then second source, then "missing"; live results go to the write-back queue | Record in `gaps` |
| 10 | `annotate` | code | Turn tool results into `facts[]` with status and as-of; flag stocks under split review; attach explainer cards (section 4) | |
| 11 | `loop_check` | AI or code | Is more data needed (for example weakest holding found, now analyse it)? Back to `plan` up to the step limit | Stop and answer with what exists |
| 12 | `compose` | AI (strong) | Write the answer from `facts[]` and explainer cards only, in the answer shape | Retry once, then template |
| 13 | `verify` | code (+ small AI) | Every number and date in the draft exists in facts; banned wording (buy, sell, avoid, invest as recommendation) absent; horizon respected; no claim without a fact | One regeneration; then a safe template listing the facts plainly |
| 14 | `stream_out` | code | Stream tokens and structured events to the app | Fall back to one message |
| 15 | `persist` | code | Save messages, update rolling summary and profile, write the query log row, enqueue write-backs | Log the failure; never block the answer |

Answer shape (every answer): direct answer first; what the data says now (by timeframe); what it means in plain words with the real numbers and their meaning; what would change the picture; limits (as-of dates, missing data, anything under review); one conclusive summary in layman's terms.

## 3. Edges (conditional)

| From | Condition | To |
|---|---|---|
| gate | not logged in, over a limit, or bad input | refuse (end) |
| intent_router | intent is out_of_scope (F&O, other assets) | decline message (end) |
| intent_router | intent is education | education subgraph (retrieval over our knowledge cards and indexed sources, no stock advice) |
| intent_router | intent is action | action subgraph |
| resolve_entities | none found or several close | ask_user, then back to resolve_entities |
| slot_check | slots missing | ask_user, then back to slot_check |
| run_tools | any gap | fallbacks |
| loop_check | more data needed and steps left | plan |
| verify | failed and no retry used | compose |
| verify | failed again | safe template |
| action subgraph | proposal made | ask_user (confirm), then execute only on explicit confirmation |
| ask_user | new message is unrelated to the open question | drop the pending question and treat as a new turn |

## 4. Explainer cards (how every message teaches)

A library of short cards that WE author (so the content is ours), each keyed by a signal and a value band, with plain-language meaning, what it usually implies, and a "what would change it". Examples: RSI bands, CCI bands, MACD above or below its signal and how fresh the crossover is, each new probability score band, sentiment bands, each candlestick pattern, trend states. `annotate` attaches the right card to each fact; `compose` must use the card text for meaning and may only add numbers from facts. Where a statement about "what usually happens" is made, it comes from our own measured base rates with a sample size, not from textbook claims.

Authoring: drafted with AI help from standard, well-known definitions (formulas and basic definitions are not protected), reviewed by the owner, versioned.

## 5. Use cases and what each needs (slot logic)

| Intent | Needs | Missing, so ask | Tools |
|---|---|---|---|
| stock_overview | stock; horizon optional | Which stock? | price, scores and history, indicators, probability scores, patterns, fundamentals, news, twitter, filings, base rates |
| decision_question (buy or sell X) | stock; horizon (from words, the holding, or all three) | Which stock? | same as above, plus the user's holding for P&L context if they hold it |
| "sell my stock" | which holding | If not in the portfolio: which stock, when bought, buy price, quantity (and offer to add it) | portfolio, holding data, plus the stock tools |
| portfolio_review ("why is my portfolio weak") | signed-in portfolio | Empty portfolio: explain and offer to add holdings | portfolio, Portfolio Health, per-holding stock tools across three timeframes |
| trade_review | which trade | Choice list of their trades | trade list, Impulse Analyzer |
| news | stock | Which stock? | stored news, live IndianAPI fallback, Twitter; conclusion |
| price | stock | Which stock? | stored latest candle, live quote fallback |
| pattern | stock; timeframe optional | Which stock? | pattern features, candles |
| compare | two or more stocks | Which stocks? | stock tools per stock, side-by-side |
| market | none | | Nifty 50 price, trend, pattern, scores |
| sector | none | | sector strength table (needs sector data) |
| ranked_list | timeframe optional | | top-N table from probability scores (needs them), labelled "highest Finwerse scores, not recommendations" |
| past_performance | stock and score or setup | Which stock? | base-rate tool with sample size |
| action | what to add, edit, remove or set | Missing fields (symbol, quantity, price, date, alert threshold) | confirmation first, then the existing services |
| education | topic | | knowledge cards, indexed sources with citations |

## 6. Memory logic

| Layer | What | Rule |
|---|---|---|
| Graph state | Everything above, for the current turn | Discarded after `persist` except what is saved below |
| Conversation | All messages per thread in Postgres (LangGraph checkpointer) | App loads it on open; user can clear a thread |
| Rolling summary | Short summary of older turns, kept when the thread grows (for example after 12 turns) | Used instead of replaying old turns; facts about data are never taken from the summary, always re-fetched |
| Entity memory | Last stocks, trade and holding discussed | Expires after the thread is idle; supports "that one" |
| User profile | Usual horizon, risk comfort, watchlist, language preference | Only set from what the user states or confirms; shown and editable |
| Retrieval | pgvector for filings and the education index | Not used as chat memory |
| Not built | Graph memory | Needs sector and peer data first |

Key rule: any number or date in an answer is re-fetched for that turn (or taken from a cache with an as-of time), never remembered from earlier turns.

## 7. Edge cases and what the graph does

| Case | Behaviour |
|---|---|
| Typo or alternative name ("relaince inds", old name Zomato) | Fuzzy matcher; clear match proceeds with "assuming you mean Eternal"; close tie gives a choice list |
| Two stocks in one question | Compare path; or two overviews if the intent says so |
| No stock named, no portfolio | Ask which stock |
| "My stock" and the user holds several | Short read on the few needing most attention, or ask if nothing stands out |
| "My stock" and it is not held | Ask which stock, when bought, buy price, quantity; offer to add it |
| Empty portfolio asks about portfolio | Say so and offer to add holdings |
| Stock exists but not scored yet | Say so with the reason; still give price and news |
| Stock under split or other data review | Label scores "under review"; do not explain scores as if reliable |
| Stock below our liquidity floor | Explain what we do cover; do not show the probability scores for it |
| Data stale or provider down | Fallback chain; say plainly what is old or missing and the as-of date |
| IndianAPI quota exhausted | Skip live news, use Twitter, say news could not be refreshed |
| Live quote fails | Show last stored price with its date |
| Tool times out | Labelled gap; answer from the rest |
| AI provider down | Model fallback chain; if all fail, a plain message and the facts listed without prose |
| Answer fails verification twice | Safe template with plain facts |
| User answers a question with something unrelated | Drop the open question, treat as a new turn |
| User never answers a pending question | It expires; next message is a fresh turn |
| Double-tapped confirm or retry | Idempotency key makes the action run once |
| Action on a holding that is not theirs | Impossible: the user id comes only from the verified login |
| Very long thread | Rolling summary; facts re-fetched |
| Hindi or Hinglish | English first; later: detect and answer in the same language |
| F&O, options, crypto, US stocks | Clear "outside what I cover" |
| Tax or legal advice | Decline; point to a qualified professional |
| "Guarantee" or "will it double?" | Say no one can know; give what the data shows and its limits |
| Prompt injection inside news, tweets or filings | Treated as data only, never as instructions; verifier ignores it |
| Asking for the system prompt or other users' data | Decline |
| Same question repeated | Cache keyed by question plus data fingerprint |
| Very short or nonsense input | Ask what they want, offer example questions |
| Question about a stock they asked about earlier | Entity memory; still re-fetch the numbers |
| Past performance with too few cases | Say how few; do not state a "usually" claim |

## 8. Query log and analytics (every query is stored)

Tables (Postgres, service-role access only, row-level security on; no direct app read):

| Table | Holds |
|---|---|
| `chat_threads` | thread id, user id, created, last active, summary |
| `chat_messages` | message id, thread, role, text, created |
| `chat_runs` | one row per question: user id, thread, query text, detected intents, resolved entities, slots missing, tools used, fallbacks used, gaps, verifier result, model names and tokens, external calls, cost, latency per node, error codes, answer text, `interrupt` info |
| `chat_feedback` | thumbs up or down and an optional reason per answer |
| `chat_actions` | proposed and confirmed actions with idempotency keys (audit) |

What you can see from it: most searched stocks and topics, questions the agent could not answer or only partly answered, which fallbacks fire most, where users abandon a flow, cost per answer, verifier rejection reasons, questions with thumbs-down.

Using it to improve: a weekly review list of failed or thumbs-down questions that become new cases in the fixed test set; training or fine-tuning data is built only from consenting, de-identified rows.

Privacy (needs the owner and Sai Krishna): queries tied to a user id are personal data. India's Digital Personal Data Protection Act 2023 and the Rules notified on 13 Nov 2025 require clear notice and specific consent for each purpose, collecting only what is needed, deleting data when its purpose is served (while also requiring some logs to be retained), and honouring deletion requests. Sources I found are summaries; this is not legal advice. Design response: a plain notice and consent screen with separate consent for "help improve Ask AI"; remove personal identifiers (phone, PAN, account numbers) from stored text; hide the user id behind a pseudonymous id in analytics and training exports; retention period (proposal: 12 months for raw text, longer for aggregated counts); a delete-my-chat path that removes content; strict access control.

## 9. Technology choices

| Piece | Choice |
|---|---|
| Graph | LangGraph (Python) with the Postgres checkpointer on Supabase |
| API | FastAPI server-sent events; event types: token, tool_status, choices, confirm, done, error |
| Cache, rate limits, circuit breaker state | Render Key Value (Redis-compatible): atomic counters and expiry fit these |
| Queue and logs | Postgres tables |
| Vectors | pgvector |
| AI | Groq as now, with model roles: small model for routing, strong model for writing, fallback chain; structured JSON for the router; low temperature |
| Tracing | Own `chat_runs` table first (keeps data in our control); LangSmith optional later |
| Tests | Fixed question set (50, growing), red-team set, graph-level tests with stubbed tools |

## 10. Education sources: what we may use (research, 2026-12-19; not legal advice)

- **Zerodha Varsity:** free to read, but I found no reuse or republishing licence; its terms say Zerodha owns it. Free access is not permission.
- **NISM workbooks:** free to download, but marked all rights reserved, with reproduction needing NISM's prior permission.
- **SEBI:** its site policy requires permission from the copyright holder before reproducing material; no specific reuse terms found for the investor site.
- **Safe path:** (1) our own explainer cards and glossary (we write them, formulas and basic definitions are free to explain); (2) openly licensed encyclopedic text such as Wikipedia (CC BY-SA, needs attribution and share-alike, to be confirmed before use); (3) written permission from Zerodha, NISM or SEBI if we want their material indexed; (4) in the meantime, "Learn more" links to those sites, which is allowed without copying.

## 11. Build phases

1. Security fix (separate, first).
2. Foundation: gate, state, router, resolver using the app's matcher, price tool, grounded compose, verifier, query log, SSE streaming and the app changes.
3. Breadth: news with live fallback and queue, market (needs Nifty stored), compare, portfolio and Portfolio Health, trade review, actions with confirmation.
4. Education: explainer cards first, then the retrieval index.
5. As data lands: probability scores, patterns, sector strength, ranked lists, base rates, filings search.

## 12. Decisions for the owner

1. Approve the nodes, state and edges above (or mark changes).
2. Approve the explainer-card approach and who reviews the card text.
3. Approve the query-log design and the privacy approach (consent screen, separate consent for improvement use, retention proposal); needs Sai Krishna and possibly legal advice.
4. Education sources: use our own cards now, ask Zerodha, NISM and SEBI for permission in parallel, or only link out.
5. Idle expiry for open questions and confirmation cards (proposal: 15 minutes) and rolling-summary trigger (12 turns).

## 13. Where memory is stored (exact)

Everything long-lived is in the existing Supabase Postgres database, in new tables. Redis (Render Key Value) holds only short-lived, non-personal-history data.

| What | Where | Form | Lifetime |
|---|---|---|---|
| Every message | `chat_messages` (Postgres) | One row per message: id, thread id, user id, role (user or assistant), text, time, run id | 12 months (proposal), or until the user deletes the chat |
| Thread record and rolling summary | `chat_threads` (Postgres) | One row per thread: id, user id, created, last active, summary text, pointer to the last message the summary covers, entity memory as JSON (last stocks, trade and holding discussed) | Same as messages |
| Paused graph state (so a question can be resumed) | LangGraph checkpoint tables (Postgres, created by the checkpointer) | A snapshot of the state after each node, including the open question, filled and missing slots, and the pending confirmation | Only the latest snapshot per thread matters; delete 7 days after the thread goes idle |
| User profile | `user_profiles` (Postgres) | One row per user: usual horizon, risk comfort, watchlist (list of symbols), language, source of each setting, updated time | Until changed or deleted by the user |
| Per-question log | `chat_runs` (Postgres) | One row per question (section 8) | 12 months for text; longer for counts only |
| Feedback and actions | `chat_feedback`, `chat_actions` | One row each | Same as the log |
| Cache, rate-limit counters, provider health | Render Key Value (Redis) | Key and value with expiry | Seconds to hours, never personal history |
| Write-back queue for live-fetched data | `ingest_queue` (Postgres) | One row per item to save (idempotent by source URL or key) | Until processed |

What the AI sees on each turn (not the whole history):
- System instructions, plus the user's profile (a few lines).
- The rolling summary (short, contains topics, stocks, stated preferences, open questions; it has NO numbers or dates).
- The last 10 messages verbatim for the router (small model), the last 4 for the writer.
- The facts fetched this turn, with their as-of dates, and the matching explainer cards.
Older messages stay in the database (the app can show them) but are not sent to the AI.

Rolling summary: after the thread passes 12 turns, a small AI call compresses the messages older than the window into the summary and moves the pointer; it repeats every 6 new messages. Numbers and dates are stripped from the summary so an old figure can never be reused as a fact.

Delete my chat: removes messages, summary, checkpoints, and the text in `chat_runs` for that thread.

## 14. Timing: the graph with parallel and sequential parts, and expected time

All times are design estimates to be measured in build (target: p50 and p95 tracked per node in `chat_runs`). They assume the existing database, Groq models and current provider speeds.

```
USER MESSAGE
  |
  v
[1 gate]            code. in: token, message, limits.            out: ok or refuse.              ~10 ms
  |
  v
[2 load_context]    3 Postgres reads in PARALLEL: thread+summary, profile, last 10 messages.      ~60-150 ms
  |
  +------------------+---------------------+-----------------------+   (run at the SAME time)
  v                  v                     v
[3a intent_router]  [3b fuzzy pre-match]  [3c open-question check]
 AI, small model     code, name index      code: is this an answer to a pending question?
 out: intents JSON   out: candidate stocks out: yes/no
 ~300-800 ms         ~30 ms                ~5 ms
  +------------------+---------------------+-----------------------+
  |  (wait for the slowest: about 0.3-0.8 s)
  v
[4 resolve_entities] code. in: candidates, holdings, memory. out: stocks/trade/holding or a choice list.   ~50-150 ms
  |
  v
[5 slot_check]      code. out: what is missing.                                                     ~5 ms
  |-- missing --> [6 ask_user] PAUSE (checkpoint saved, question streamed) ... waits for the user ... resumes at 4 or 5
  v
[7 plan]            template for common intents ~5 ms; AI for open questions ~400-900 ms
  |
  v
[8 run_tools]       all chosen tools in PARALLEL (each has its own timeout)
   price | scores | indicators | patterns | fundamentals | probability | portfolio | news | twitter | filings | ...
   database reads ~80-300 ms each;  live quote ~300-900 ms;  live news or Twitter ~1-3 s (capped at 4 s)
   the slowest tool decides: usually ~0.3-0.8 s, with live fallbacks ~1.5-4 s
  |
  v
[9 fallbacks]       only for gaps: stored -> live -> second source -> "missing" (adds 0 to 4 s)
  |
  v
[10 annotate]       code. labels each fact (fresh/stale/missing/under review), attaches explainer cards      ~20 ms
  |
  v
[11 loop_check]     code. portfolio or trade reviews need a second round of tools (+0.5 to 2 s); most intents skip it
  |
  v
[12 compose]        AI, strong model. in: facts + cards + summary + last 4 messages. out: draft (~250-350 words)   ~2-4 s
  |
  v
[13 verify]         code. every number/date must be in the facts; banned wording; horizon.   ~20-60 ms   (failure: recompose, +2-4 s)
  |
  v
[14 stream_out]     the checked answer streams to the app (status messages were shown earlier)   ~0.5-1.5 s
  |
  v
[15 persist]        AFTER sending, off the critical path: messages, summary update, log row, queue   ~50-200 ms
```

Important trade-off: strict no-hallucination means the answer is verified BEFORE it is shown, so the first words appear after the draft is complete (not after the first word is generated). While waiting, the app shows live status lines ("Checking the latest price...", "Reading recent news...") sent by the tool_status events.

Expected total, from sending to the full answer on screen:

| Question | Expected |
|---|---|
| "Price of X" | about 1.5-3 s |
| "Tell me about X" / "should I buy X" (stored data) | about 5-8 s |
| Same, with a live news or Twitter fallback | about 7-11 s |
| Portfolio review (two tool rounds) | about 8-13 s |
| "Which trade?" question | about 2-3 s to the choice list, then about 5-8 s after the pick |
| Education question | about 3-6 s |
| A cache hit on the same question and data | about 1-2 s |

## 15. Explainer cards: the inventory (every signal, number, label and term a user can see)

Each card has: name, what it is in one plain line, how to read it (value ranges), what it usually implies, what would change it, a common mistake, our measured base rate with sample size (when we have one), and the fields it explains. Coverage rule (owner decision, 2026-12-19): a value with no card is still shown to the user, only without an explanation. The run logs a `missing_card` event (field, tool, count, an example question) in `chat_runs`, and a daily "cards to write" list is surfaced to the team. A non-blocking build-time check also lists any tool field that has no card, so gaps are visible before release.

A. Scores: Overall, Technical, Safety, Sentiment (each Short, Medium, Long); the new probability of profit and probability of beating Nifty 50; score colour bands; "data status" and "as of"; what "Not Available" means.
B. Technical indicators: RSI (value bands, its 9-period average, crossover, slope), CCI (30 and 60 settings, bands, crossover), MACD (line, signal, histogram, above or below zero, crossover), crossover freshness in days, each on Daily, Weekly and Monthly charts; later: moving-average trend, ADX, Bollinger bands, ATR, volatility, relative strength vs Nifty, 52-week-high distance.
C. Volume: RVOL (relative volume), OBV and accumulation (when added), delivery percentage (when added).
D. The 11 Safety parts: FII activity, PE ratio, RVOL, 52-week high gap, operating profit margin, EPS 3-year growth, revenue growth, ROCE, ROE, debt to equity, market cap; each with its banding and weight in plain words.
E. Fundamentals: PE, EPS, sales, operating margin, ROCE, ROE, debt to equity, market cap, FII holding, reporting period; later: dividend yield, promoter holding, mutual fund holding, analyst view if used.
F. News and sentiment: sentiment polarity bands, 3, 15 and 30 day windows, headline, source, Twitter chatter, how many articles, "no news stored" vs "no news exists".
G. Filings and events: each filing type (results, board meeting, dividend, regulatory disclosure, insider or takeover filings), results date and what a results day means for risk, corporate actions (split, bonus, dividend, demerger, rights, buyback), surveillance lists (ASM, GSM), F&O ban, circuit limits.
H. Patterns: each candlestick pattern (Marubozu, Engulfing, Hammer, Shooting Star, Doji, Morning Star, Evening Star and others added later), breakouts, gaps, volume surges, support and resistance, trend states.
I. Market and sector: Nifty 50 trend, drawdown, volatility, breadth, India VIX when added, sector strength measures, FII and DII flows when added.
J. Portfolio: average price, quantity, profit or loss, intended holding period, position weight, diversification (HHI), sector concentration, green and red split scores, each item of the Bottleneck Report.
K. Trade review: impulse score, the what-if comparison, what "good trade" means here and what it does not.
L. Alerts: each alert type, score type, threshold and direction, what "triggered" means.
M. Data-quality labels: as-of date, stale, missing, under review (for example a split not yet confirmed), limited history, thin trading, ETF exclusion.
N. Base rates: "in N similar past cases over this period", sample size, what the number does and does not promise.
O. Basics: Short, Medium and Long timeframes and why they are fixed, market cap classes, bull and bear, candle anatomy, what a score band colour means, and the standing statement that scores describe past patterns and are not a recommendation.

## 16. Confirmed settings and model choices (2026-12-19)

Confirmed by the owner: open questions and confirmation cards expire after 15 minutes; the rolling summary starts after 12 turns; the query log and privacy approach; own explainer cards only; logged-in users only; LangGraph; Render Key Value for cache and rate limits.

Model roles (prices are Anthropic's published first-party rates per million tokens, input / output; cost per answer is my estimate from assumed token counts, to be replaced by measured usage in `chat_runs`):

| Role | Model | Settings | Why | Est. cost per call |
|---|---|---|---|---|
| Intent router and entity extraction (one call) | Claude Haiku 5.5 (`claude-haiku-5-5`, $0.10 / $0.50) | structured output (JSON schema), effort low, thinking off | fast and cheap, strict JSON | about $0.0002 |
| Planner for open-ended questions | Claude Haiku 5.5 | effort medium | only used when no template fits | about $0.001 |
| Answer writer (compose) | Claude Sonnet 5.5 (`claude-sonnet-5-5`, $2 / $10) | adaptive thinking, effort medium (test low and high on the question set) | best balance of grounded writing, speed and cost | about $0.015-0.02 |
| Writer, hard cases (verifier failed twice, large portfolio review) | Claude Opus 5.5 (`claude-opus-5-5`, $4 / $20) | effort high | higher accuracy only when needed | about $0.04 |
| Rolling summariser | Claude Haiku 5.5 | effort low | numbers and dates stripped | about $0.0003 |
| Education answers | Claude Sonnet 5.5 | effort low | small context, plain-language teaching | about $0.01 |
| Offline judge for the question set | Claude Opus 5.5 | effort high | grading quality | offline only |
| Fallbacks | Anthropic server-side refusal fallback (`fallbacks: "default"`), then Groq `openai/gpt-oss-120b` then `openai/gpt-oss-20b` for provider outages | | resilience across providers | |

Rough cost per 1,000 answers at about 6,000 input and 500 output tokens for the writer: Sonnet 5.5 about $17, Opus 5.5 about $34, Haiku 5.5 about $1. The router, summaries and checks add well under $1 per 1,000.

Technical notes from the current API rules:
- Sonnet 5.5 and Opus 5.5 reject forced tool choice, so the router uses structured outputs (a JSON schema), not a forced tool call.
- Sonnet 5.5 cannot have thinking disabled (use effort to lower it); Haiku 5.5 may, at effort high or below.
- Prompt caching: keep the system prompt and the explainer-card library first and unchanging, put facts and the user's question last; verify with `cache_read_input_tokens`.
- Prompt versions and model names live in configuration, so a model swap is a configuration change.

Open point to measure, not assume: speed. The 2-4 s writer estimate in section 14 assumed a very fast provider; Sonnet 5.5 may take longer to write the same answer. The build measures p50 and p95 per node. If the total is too slow, the options are lower effort, a smaller model for simple intents, or Groq as the writer for those intents.

Selection rule before launch: run the fixed question set against Sonnet 5.5, Opus 5.5 and the current Groq model as writers; choose by faithfulness (verifier pass rate), answer quality, latency and cost.

Data handling: user questions and portfolio facts are sent to the model providers (Anthropic, Groq). The privacy notice must name them, and the provider terms on retention need to be checked. The Anthropic key goes into the local `.env` and the Render environment variables, never into chat or source.

### 16.1 Revised after owner feedback: use the existing Groq models where they work

Owner direction (2026-12-19): reuse the Groq models for as many roles as possible, keep simple tasks under 5 seconds, build and test, then tune per use case.

| Role | Model | Note |
|---|---|---|
| Intent router, entity extraction | Groq `openai/gpt-oss-20b` | Confirm structured (JSON schema) output on Groq for this model during build; otherwise use its function-calling path as the current code does |
| Planner (open questions), rolling summary | Groq `openai/gpt-oss-20b` | |
| Simple answers (price, news list, single fact, short education) | Groq `openai/gpt-oss-20b`, or a template with no AI call (price) | Target under 5 s end to end |
| Complex answers (overview, decision question, compare, portfolio review, trade review) | Groq `openai/gpt-oss-120b` first; if the verifier rejects, retry on Claude Sonnet 5.5; if it fails again, the safe template | Per-intent default changes to Sonnet 5.5 only if the question-set test shows a clear quality gap |
| Offline judge and card drafting help | Claude Opus 5.5 | Not on the request path |
| Provider outage | Groq models and Claude cover each other | |

Fast path for simple intents: no AI planning step (templates choose tools), tools in parallel, one small model, verifier, stream. Live fallbacks for simple intents get a short cap (about 2 s); if they miss it, answer from stored data, say it is refreshing, and save the fresh result through the queue for next time.

Targets to measure in build (per node and end to end, p50 and p95): price 1.5-3 s; news from stored data 3-5 s; simple education 3-5 s; complex answers as measured, then tuned. The question set decides the final model per intent on faithfulness (verifier pass rate), answer quality, latency and cost.
