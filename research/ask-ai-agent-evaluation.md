# Ask AI chatbot: evaluation, and what it should become

Status: evaluation done 2026-12-19, nothing decided or built yet. This is research, not spec; `spec/` stays the source of truth.
Basis: read `apps/api/routers/chatbot.py`, `apps/api/services/tools.py`, `apps/api/auth.py`, `apps/mobile/app/(tabs)/chat.tsx`, `apps/mobile/src/store/chatStore.ts`, `spec/agent.md`, `spec/capabilities/ask-ai-chatbot.md`. The chatbot was not run against live questions, so statements about what the AI model will do come from reading its prompts, not from testing.

## 0. Urgent, separate from the design: a security finding in the login check

A weakness in how the API checks login tokens was found while reading `apps/api/auth.py`. It is old code, not part of the price-adjustment work, and it is not fixed yet. Its details are deliberately NOT recorded in this file or anywhere in the repo until the fix is merged; the owner has them from the evaluation conversation. It needs its own small change, spec note and test, and comes first in the phases below.

## 1. Product: what users ask vs what it can do

How the user wants the agent to behave (decided in conversation):
- Never say buy or sell (platform rule 1), but ALWAYS answer the question: explain what the scores and indicators mean in the real world, what usually happens (with sample sizes, from real history), what would change the picture, and the limits of the data.
- Fully agentic: access to everything we hold (scores, prices with dates, fundamentals, news, filings, portfolio) plus actions (add or remove a holding, analyse the portfolio, run Impulse Analyzer on the user's trades).
- No dedicated pattern tool is required; the agent should be able to work out patterns from prices across timeframes, and handle lenient requests that have no tool.

Answer shape for every question: (1) direct answer first, (2) what the data says now by Short/Medium/Long, (3) what that means in the real world, (4) what would change the picture, (5) honest limits (data date, missing pieces, unusual events).

| What users ask | Today (verified in code) | Gap and proposed behaviour |
|---|---|---|
| "Tell me about X", "how is X long term" | Works: `tool_comprehensive_stock_analysis` fetches scores, indicators, news, tweets, filings in one call | Keep; add price, dates ("as of"), data-quality notes |
| "Should I buy/sell X?" | Routed to the same tool; synthesis prompt forbids buy/sell and gives a descriptive mood summary. No horizon handling | Answer the question descriptively using the answer shape. Map the user's horizon to Short (7-30 days), Medium (1-4 months), Long (4-12 months); under 7 days say it is outside what we cover; for holdings use the stored `intended_holding_period` |
| "Should I sell my stock?" (no name) | Portfolio tool returns each holding's overall scores and profit/loss only; one round of tool calls, no follow-up per holding | Resolve in order: stock just discussed, single holding, several holdings (short read on those most needing a look), none, or not signed in |
| "What is the price of X?" | Cannot answer: `tool_stock_data` returns scores and indicators but no price; only the portfolio tool has `current_price` | Price and date tool; prices with dates and change |
| "What pattern is X showing?" | No pattern tool; only RSI/CCI/MACD states | Agent works out patterns from price history (see rule 5 issue in section 3) |
| "News on X?" | Returns the 3 newest stored headlines. News exists for only about a third of stocks (tiers 1-2) and has been stale since 1 Dec (IndianAPI quota) | Say so plainly ("no news stored for this stock" vs "none exists") |
| "How is the market / which sector is strong / best stocks today?" | No tool: no Nifty, no sectors, no ranked lists | Market tool (needs Nifty 50 daily data, now confirmed available from Angel One) and a ranked-list tool |
| "Compare X and Y" | Works through per-symbol de-duplication; the writing prompt is written for one stock | Comparison answer shape |
| "Why is my portfolio weak?" (one of its own suggestion chips) | Only per-holding overall scores; Portfolio Health (diversification, sector mix, bottleneck report) exists in the API but is not connected | Connect Portfolio Health as a tool |
| "Set an alert", "add this to my portfolio", "was my trade good?" | Cannot act. Alerts, portfolio edits and Impulse Analyzer are not connected | Write tools with an explicit confirmation step |
| "What is RSI?", general chat, "is investing good?" | Routing model answers directly (chatbot.py 257-262) and that reply skips the writing step, so the buy/sell rule is not applied | Rule check on every path |
| Options, F&O, other assets | No refusal logic, though F&O is a product non-goal | Clear scope message |
| Hinglish / Hindi | Writing prompt says simple English; no language handling | Reply in the user's language where possible |
| "What happened last time at this score?" | Known open gap in `spec/capabilities/ask-ai-chatbot.md` | Base-rate tool (same engine as the probability scores) |

Smaller product defects found:
- Stale or missing data is not mentioned. Sentiment is "Not Available" for almost every stock, news is stale, and stocks with unadjusted splits (for example TECHM) have distorted scores; the writing prompt says "never be vague", which pushes toward confident answers on bad data.
- Stock name matching uses a hand-written dictionary of about 40 aliases (`tools.py` 12-44) plus fuzzy matching. The 2,068 company names and aliases synced into `symbol_mapping` for search are not used.
- `tool_nse_filings_rag` ignores the question and returns the two newest filings (`tools.py` 418-442); the vector column is unused. The filings feed has also been broken since 12 Nov.
- `round(x, 2) if x else None` (`tools.py` 153-156, 203-217) turns a real score of 0 into "no data".
- Mobile app: the chat waits for the whole reply (`chatStore.ts` 58-63, `responseType: 'text'`), so nothing streams on screen; history lives only in memory and includes error messages; input limited to 500 characters; no markdown rendering.

## 2. Technical architecture: what is weak

| Area | Weakness (evidence) | Impact |
|---|---|---|
| Shape | One function `ask_chatbot()` (chatbot.py 218-398), two AI calls, no state object, no agent loop. The model chooses tools once and cannot look at results and then choose more | Cannot do "find my weakest holding, then analyse it"; hard to test; hard to extend |
| Speed | Tools are `async def` but use ordinary synchronous database calls (`tools.py`); `asyncio.gather` gives no real parallelism for them, and each call blocks the whole API event loop | One slow question slows every user; "parallel" is mostly untrue |
| Mid-answer failure | In `stream_synthesis` (chatbot.py 379-396), if a model fails after already streaming some text, the loop moves to the next model and streams a second answer into the same response | Two half-answers glued together |
| Streaming | App does not stream (see above) | Slower feel than the spec promises |
| Grounding | No check that claims match the data; "decisive, never vague" instruction even when data is missing | Confident wrong answers |
| Safety | Input validation and abuse-control gaps on the request (details kept out of the repo until fixed); the direct-answer path skips the writing rules | Rules bypassable; cost exposure |
| Memory | History is client-side, in memory only, windowed to the last 4 turns (routing) and 2 (writing); no profile, horizon or watchlist | Forgets the user |
| Observability | No logging of question, tools used, answer, timing, cost; no fixed test set | Failures invisible; no way to tell if a change helps |
| Cost | Two AI calls for every question, even simple lookups; identical questions not cached | Waste and latency |
| Spec drift | Spec lists the writing step's fallback order as 120b, 20b, qwen; code uses 120b, qwen, 20b | Minor |

## 3. What the architecture should be, and why

Not LangGraph for its own sake. The need is: explicit state, branches, pause-and-resume (for clarifying questions and confirmations), stored conversations, and tracing. LangGraph provides these (graph state, conditional edges, interrupts, a Postgres checkpointer, streaming events, tracing). A small hand-written state machine of the same shape would also work; the shape matters more than the library.

```
START
  -> Intent + safety        (greeting, education, stock question, decision question, portfolio,
  |                          market, price, news, compare, action, out-of-scope)
  -> Resolve the stock       (company-name index, "my stock", earlier turns)
  |      unclear -> PAUSE and ask -> resume with the answer
  -> Plan the tools          (portfolio: first holdings, then fan out per holding)
  -> Run tools in parallel   (real async database access, timeouts)
  -> Data check              (age of data, missing pieces, split quarantine flags, coverage)
  -> Compose the answer      (answer shape above, horizon applied, dates and gaps stated)
  -> Rule check              (no buy/sell wording on EVERY path)
  -> Stream, then save the conversation and user profile
Actions (add/remove holding, alerts): a separate branch that always PAUSES for explicit
confirmation and requires a verified login.
```

Memory layers:
- Conversation state in Postgres (checkpointer).
- A small user profile (usual horizon, risk comfort, watchlist) as plain database fields.
- Vector memory only where it earns its place: the filings search, once the filings feed works and embeddings are populated.
- Graph memory: not now; it needs sector and peer data we do not have.

Tools the agent should have (all read from data prepared by the daily batch):
price and dates, scores with history, indicators, fundamentals, news with coverage flags, filings, Nifty and market view, ranked lists, portfolio, Portfolio Health, Impulse Analyzer, alerts, base rates (what happened after similar scores; needs adjusted prices and the dated score history), and write tools with confirmation.

Platform rule 5 (no live computation at request time) conflicts with "the agent works out patterns from prices on the fly". Options: an explicit exception for a small bounded calculation tool, or precomputed pattern features written by the daily batch. This needs a deliberate decision.

Impact: faster and cheaper answers (deterministic lookups for simple intents, caching), fewer wrong or overconfident answers (data check, grounded writing), compliance on every path, real memory, and measurable quality through logging and a fixed test set.

## Phases
1. Urgent: the security finding in section 0.
2. Quick fixes inside today's design: price and market tools, company-name index for stock matching, rule check on the direct path, mid-stream failover fix, "as of" dates and data-gap wording, zero-score bug, request validation and rate limiting, request logging.
3. Re-architecture to the graph, with memory, actions with confirmation, and a fixed set of about 50 real user questions with a description of a good answer each, used to test every change.

## Decisions needed
1. Horizon mapping and the sub-7-day message (see section 1).
2. "My stock" with several holdings: short read on the top three, or always ask.
3. Wording of "what usually happens" statements under India's advisory rules: needs sign-off from the user and Sai Krishna.
4. Rule 5: exception for an on-the-fly pattern calculation, or precomputed pattern features.
5. Confirmation design for write actions.
6. LangGraph or a hand-written state machine.
