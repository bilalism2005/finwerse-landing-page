# Ask AI agent: updated technical architecture (v2, for review)

Status: proposal for the owner to confirm, 2026-12-19. Not spec, not built. Replaces section 3 of `research/ask-ai-agent-evaluation.md` after the owner's product answers. Once confirmed, it becomes `spec/agent.md` and `spec/capabilities/ask-ai-chatbot.md` updates, then a build plan.

## 0. Rule changes this design depends on (owner decisions, 2026-12-19)

1. **Platform rule 4 is scrapped** ("raw data is backend reasoning material only"). The agent shows real numbers when useful and always explains what each number means in the real world. Aim: educate while guiding.
2. **Platform rule 5 is scrapped** ("no live computation at request time"). Replaced by a request-time work policy: live fetches and bounded calculations are allowed, but only inside separate budgets, rate limits, short caches, circuit breakers, and writes that go through a queue (section 5).
3. Unchanged: never say buy, sell, avoid or invest as a recommendation (rule 1); scores keep their agreed scales; three fixed holding-period buckets (rule 3).
4. Both rule changes must be written into `CLAUDE.md`, `spec/roadmap.md` and the capability specs when the spec is written, and are reviewed by Sai Krishna in the PR. Nothing is edited until the owner confirms this document.

## 1. The agent graph (LangGraph, or a hand-written state machine of the same shape)

```
START
  1. Gate            verified login (or anonymous with lower limits), per-user and per-IP rate limit,
  |                  daily AI budget, input size limit
  2. Intent router   structured output; can return several intents for one message
  |                  (stock question, decision question, portfolio, trade review, market, sector,
  |                   ranked list, news, price, pattern, compare, past performance, action,
  |                   education, out-of-scope such as F&O)
  3. Resolve         stock names with the app's fuzzy matcher; "my stock" from the portfolio;
  |                  "that stock" from the conversation; trade from the user's trade list
  4. Missing info    list what is needed to answer (which stock, when bought, buy price, which trade);
  |                  if something is missing: PAUSE and ask, then resume with the answer
  5. Plan + tools    agent loop with a step limit (for example 6): choose tools, run them in
  |                  parallel with timeouts, look at results, choose more if needed
  6. Fallbacks       per data type chain (section 3): database, then live fetch, then second source,
  |                  then say plainly that it is missing
  7. Annotate        every fact gets: value, as-of date, source, status
  |                  (fresh, stale, missing, under review such as a split not yet confirmed)
  8. Compose         answer from the facts only, with the answer shape (direct answer, what data
  |                  says, what it means in plain words, what would change it, limits) and a
  |                  conclusive summary
  9. Verify          every number in the answer must exist in the facts; banned wording check;
  |                  horizon check; one regeneration, then a safe template
  10. Stream + save  stream to the app, save the conversation, update the user profile
Branches:
  Action             add or edit or remove a holding, create or delete an alert:
                     propose, PAUSE for explicit confirmation, execute through the same services
                     the API uses, return the result. The user id always comes from the verified
                     login, never from the AI's arguments.
  Trade review       list the user's trades, ask "which trade?", run the Impulse Analyzer
  Education          separate mode: answers from a curated glossary/book index (retrieval with
                     citations); no stock-specific advice
  Out of scope       F&O and other assets: a clear "outside what I cover"
```

## 2. What changed from the earlier proposal

| Earlier | Now | Why |
|---|---|---|
| Intent, resolve, tools, data check, compose, rule check | Adds an entry gate, a missing-information step, a fallback manager with live fetch and write-back, a number-verifier, an action branch with confirmation, and an education mode | Your product answers: strict no-hallucination, ask for what is missing, act for the user, separate education chat |
| "No live computation" kept | Replaced by a request-time work policy with budgets | Owner scrapped rule 5 |
| Hide raw numbers | Show numbers with their meaning | Owner scrapped rule 4 |
| Reply streams as one text | Event stream: tokens, tool status, choice lists, confirmation cards, done | Needed for pausing, picking a stock or trade, and confirming actions |

## 3. Tools and their data rules

Every tool returns the same shape: `{data, status, as_of, source, cost}` so the writing step can state dates and gaps.

| Tool | Source order | Notes |
|---|---|---|
| Price and quote | Latest stored candle, then live Angel One quote (cached 60 s in market hours, 15 min after) | Included in every stock answer, with its date |
| Scores and history | Database | Annotates stocks under a split review as "under review" |
| Probability scores (profit, beat Nifty 50) | Database (when built) | Explained as "out of 100 similar past cases..." |
| Indicators | Database | |
| Patterns | Precomputed pattern features from the daily job (candlesticks, breakouts), later also a bounded on-demand calculation from prices | Depends on the strategy work |
| Fundamentals | Database | Shows as-of date; no history yet |
| News | Database, then live IndianAPI for that stock (saved through the queue), then Twitter, then "none found" | IndianAPI is exhausted until about 28 Dec, so the chain must handle "blocked" |
| Twitter | Live | Short cache |
| Filings | Semantic search over stored filings (needs the feed repaired and vectors created), then live NSE fetch if empty | Today 0 of 3,825 filings have vectors |
| Market | Nifty 50 price, trend, pattern, scores | Needs Nifty daily data stored |
| Sector strength | Computed by the daily job (needs sector data, which we lack today) | Research first: NSE sector index constituents; Angel One sector index prices (unchecked) |
| Ranked lists | Daily job writes top N per timeframe from the probability scores (liquid, eligible stocks only) | Wording: "highest Finwerse scores, not recommendations" |
| Base rates ("what happened last time") | Daily job or on-demand query over dated score history and adjusted prices | |
| Portfolio, Portfolio Health | Existing services | |
| Holdings add/edit/remove, alerts | Existing services, confirmation required | Idempotency key per confirmed action; audit log |
| Impulse Analyzer | Existing service; trade list for "which trade?" | |
| Compare | Runs the stock tools for each stock, writing step builds a side-by-side | |

Fallback rule: a fallback fetched live is saved to the database through the queue, so the next user does not trigger it again.

## 4. No hallucination, how it is enforced

1. Tools return labelled facts (status and as-of date).
2. The writing step may use only those facts; the "never be vague" instruction is removed. In its place: state what you know, name what you do not, then use a fallback, ask the user, or say it is missing.
3. An automatic check extracts every number and date from the answer and requires it in the facts list; a failure regenerates once, then falls back to a safe template.
4. Banned-wording check on every path (including education and direct replies).
5. Low temperature for routing and writing; prompts versioned.
6. Prompt-injection hygiene: external text (news, tweets, filings) is data only, wrapped and never given instruction authority.

## 5. Request-time work policy (replaces rule 5)

| Control | Design |
|---|---|
| Separate budgets | IndianAPI chat lane: a capped share of the 30-day plan (proposal: 10%), per-user daily cap, global hourly cap, respects the existing "blocked" marker. Angel One chat lane: shares the 2 requests/second limiter with the batch, batch has priority |
| Caching | Price 60 s (market hours) or 15 min (closed); news per stock 6 h; Twitter 5 min; cache of identical question and identical data fingerprint to save AI cost. Store: Render Key Value (Redis) or a Postgres table |
| Rate limits | Per user and per IP; anonymous gets read-only tools and lower caps; portfolio and actions need a verified login |
| Circuit breakers | A provider that fails repeatedly is skipped for a cool-down period |
| Write-back queue | Request code only appends to an ingest queue (idempotent by source URL or key); the daily job (or a small worker) writes to the real tables. Keeps "only the batch writes" in spirit and protects the database |
| Cost accounting | Per request: AI tokens, external calls, latency, written to a log table |

## 6. Memory

| Layer | Design |
|---|---|
| Conversation | Stored server-side per user and thread (Postgres checkpointer), loaded by the app on open; replaces memory-only history |
| User profile | Plain fields: usual horizon, risk comfort, watchlist, preferred language |
| Entity memory | Last stock and last trade discussed, for "that one" |
| Retrieval | pgvector for filings and the education index only |
| Graph memory | Not now |

## 7. App changes needed

Real streaming (fetch or server-sent events; axios waiting for the whole text is not enough), event types for choice lists and confirmation cards, server-held history, markdown rendering, a longer input limit, "as of" labels, and suggestion chips that match what the agent can do.

## 8. Security and abuse

- Login verification must be strict and fail closed. This is a separate urgent fix (see `research/ask-ai-agent-evaluation.md` section 0); it comes first.
- Tools get the user id only from the verified login, never from the AI's output.
- Strict validation of everything the client sends.
- Per-user limits and a daily AI budget; actions require confirmation; every action is audit-logged.

## 9. Quality and observability

- Log per request: trace id, intent, tools and sources used, fallbacks triggered, verifier outcome, latency, cost.
- A fixed set of about 50 real questions to start (growing to 200), each with a description of a good answer and checks (numbers present, dates stated, no banned wording, correct tools). Run on every prompt or graph change.
- A red-team set (prompt injection in news text, odd inputs).
- Dashboard: error rate, fallback rate, cost per answer, verifier rejects.

## 10. Build order (proposal)

1. Security fix (separate).
2. Foundation: graph skeleton, gate, router, resolver, price tool, grounded writing, verifier, logging, streaming protocol.
3. Breadth: news fallback with queue, market, compare, portfolio and Portfolio Health, trade review, actions with confirmation.
4. Education mode and its index.
5. As data products land: probability scores, patterns, sector strength, ranked lists, base rates, filings search.

## 11. Trade-offs, stated plainly

- Live fetches reduce missing-data answers but add delay and failure cases; budgets and caches limit both.
- The number-verifier may reject valid paraphrases at first and needs tuning against the test set.
- LangGraph adds a dependency and a learning curve; a hand-written state machine avoids that but must be disciplined. The shape matters more than the library.
- Some tools depend on work that is not built yet (probability scores, patterns, sector data, filings vectors); the agent must say so honestly until they exist.

## 12. Decisions for the owner

1. Confirm the two rule changes in section 0.
2. LangGraph or hand-written state machine.
3. IndianAPI chat share (10%?) and per-user daily caps.
4. Cache store: Render Key Value or Postgres table.
5. Education source: which books or notes may be indexed (licensing).
6. Whether anonymous users may use the chatbot at all, and with what limits.
