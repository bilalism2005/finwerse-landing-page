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
