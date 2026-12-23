# Ask AI review: tools, questions, what users asked, and the best design

Date: 23 Dec 2026. Written for the owner. Plain words first, details after.

Sources: the agent code (`apps/api/agent/`), the use-case list in `spec/capabilities/ask-ai-chatbot.md` (rows 1-17), every
question asked in the new chat (97 questions, 3 people, 20-23 Dec; raw text kept off the repo), a replay of the questions
that went wrong against the real router model and real data, and the stored scores-card table (`stock_probability_daily`).

## The short answer

1. **The chat has the model's numbers but shows only one of them.** For every stock and period the daily job stores the move
   (rise or fall reached in 60 of 100 past cases) with its track record, how often similar cases beat most stocks, how often
   they beat the Nifty 50, the rank, and more. The chat's scores card shows only the move and the rank. "Beat most stocks"
   and "beat Nifty 50" were moved to the deeper answer as text, and the new tile view does not draw that text, so they are
   now shown nowhere. That is why "what about the other probability scores" and "deeper analysis" never gave them.
2. **Most past failures are fixed.** Of the 13 problem questions replayed with today's code, 10 now answer correctly; 3 still
   fail ("half", "VI", "does it beat Nifty").
3. **Four kinds of problems remain:** the other model numbers are missing; follow-up questions that ask for one thing
   ("does it beat Nifty") are misread; short names and aliases ("VI", "half") are not found; and the chat has no single
   memory of what the conversation is about.
4. **The fix is one design, not more one-off rules:** a full stock record, a question reader that says what is wanted, a
   fixed set of visual blocks, and a conversation state. Details in "The design" below.

## 1. What the chat can read today (its tools)

| Tool | What it reads | Status |
|---|---|---|
| price | last close (or live quote), change | works |
| scores | overall, technical, safety, sentiment for 3 periods, plus 10 days of technical history | works |
| probability | the scores card row per period | works, but only part of it is shown (section 4) |
| indicators | RSI, MACD, CCI, moving averages (daily, weekly, monthly) | read, but no block shows them |
| fundamentals | PE, market cap, sales, EPS, margins, ROCE, ROE, debt, FII holding | works (zeros now hidden) |
| news | stored headlines with tone, live news when the quota allows | works; often "older than usual" |
| twitter | social chatter | **dead** (provider answers 410) |
| filings | recent NSE filings | read, but no block shows them |
| portfolio, portfolio_health | the user's holdings and the portfolio score | works |
| market | live Nifty 50 | works; no Nifty history stored |
| ranked | highest overall scores per period | works, now with each stock's move |
| trade_facts, impulse | the user's closed trades, Impulse Analyzer view | works |
| actions | add / edit / remove holdings, record a sale, alerts | works (with a confirm card) |
| patterns, sector, base rates | chart patterns, sector strength, "what happened last time" | **not built** |
| quarterly results | company results from NSE filings | data is being loaded (backfill about 40% done); no tool yet |

## 2. What people asked (97 questions)

| Kind of question | Count | Share | Today |
|---|---|---|---|
| One stock: "tell me about X", "X analysis", or just the name ("Trent", "Belrise") | 32 | 33% | works; bare names work |
| Holdings and sales (add, sell, remove, with follow-up answers like share count and date) | 20 | 21% | works; repeated "Done" replies did **not** save duplicates (checked: no duplicate rows) |
| Stock ideas: "best stock for 6 months", "give me a stock for a short trade", "suggest 1-2 stocks" | 12 | 12% | works (highest scores list, moves, top two in detail) |
| Probability: "fall scores", "chances of going up", "the probabilities", "other probability scores" | 10 | 10% | partly: the move is shown, **beat most / beat Nifty are not** |
| Deeper analysis (button) | 8 | 8% | works for a stock; for the list it is now "Top two in detail" |
| "Should I buy X" | 3 | 3% | works (cannot advise + scores + scores card) |
| Portfolio health / bottlenecks (the app's button text) | 3 | 3% | worked for 2 of 3; one turned into a stock overview |
| Past trades review | 2 | 2% | works |
| Alerts ("alert when a stock crosses 95 technical") | 2 | 2% | was answered with the top list; now routed to the alert flow |
| Compare (2), price (1), education (1), chit-chat (1) | 5 | 5% | works |

What stands out:
- **One stock is the main use (33%).** One frequent user types only stock names, many in a row. The answer for a stock is the
  product's most important screen.
- **The model's numbers are the second thing people chase.** The owner asked for them 9 times in 2 days, in 6 different
  wordings, and only the move ever appeared.
- **People pick stocks in two steps:** a list ("best for 6 months"), then one stock from it ("tell me about HAL", "deeper").

Replay of the questions that went wrong (real router, real data, today's code):

| Question (as typed) | Then | Now |
|---|---|---|
| "Tell me about hal" | "What would you like to know?" | HAL overview |
| "Tell me about half" | same | **still fails** (typo of HAL not caught) |
| "VI" | "What would you like to know?" | **asks "which one: Vedanta Iron and Steel ..."**: VI = Vodafone Idea is not a known alias |
| "What are the chances of reliance going up in next 30 days" | answered about a different stock (Cohance) | Reliance scores card + can't-forecast line |
| "Give me a stock for a short term trade" / "best stock for 6 months" | "Which stock do you mean?" | highest scores list |
| "Set an alert when a stock crosses 95 technical score" | the top list | alert flow |
| "Sun pharma" | "What would you like to change?" | Sun Pharma overview |
| "Tell me about the probabilities" / "fall scores" (after a stock) | "Which stock?" / "not available" | scores card of that stock |
| "What about the other probability scores" | the same card again | **the same card again** (beat most / beat Nifty missing) |
| "Does it beat nifty" (after a stock) | (new) | **"Which stocks would you like to compare?"** (misread as compare) |
| Deeper analysis on the top list | the same list again | "Top two in detail" |

## 3. What the model produces vs what the chat shows

Stored per stock, per period (Short, Medium, Long) in `stock_probability_daily`:

| Number | Meaning | Stock page | Chat today |
|---|---|---|---|
| move up / move down | the rise or fall reached in 60 of 100 similar past cases, with came-true and single-year range | yes (one of the two) | yes (one of the two) |
| beat most stocks | how often similar cases did better than most stocks, vs the average stock | yes | **no** |
| beat Nifty 50 | how often similar cases beat the Nifty 50, vs the average stock | yes | **no** |
| rank of 2,014, group (Top 5% ... ) | where the stock stands today | yes | rank only |
| went up / went down models, "rose/fell X% at some point" | older readings, kept for history | partly | no |
| model score, confidence, live-trial flag | the raw model output | no | no |

The chat should show what the stock page shows: the move, beat most stocks and beat Nifty 50, with the rank.

## 4. The design

### 4.1 One stock record
Every stock the answer talks about gets one record, filled from the tools: scores (3 periods), scores card (move, beat most,
beat Nifty, rank, track records), score parts, price, company numbers, news, indicators. Blocks only draw from this record.
This removes today's scattering (the list reads moves one way, the card another, compare not at all).

### 4.2 The question reader says what is wanted
Already started (`wants`): price, scores, card, parts, news, fundamentals. Extend it:
- **card** splits into what it holds: `move` (rise / fall), `beat_most`, `beat_nifty`. "Does it beat Nifty" = beat_nifty;
  "fall scores" = move, fall side; "other probability scores" / "all probabilities" = the whole scores card.
- **indicators** ("RSI of TCS") and **filings** become wants too, since the data is already read.
- A follow-up that names no stock uses the stock in focus (done), and a follow-up that names no want reuses the last one
  only when it says so ("and for 6 months?").

### 4.3 A fixed set of visual blocks, each with one job
| Block | Shows | Look |
|---|---|---|
| Score tiles | overall score per period | three coloured tiles (done) |
| **Scores card (full)** | per period: ▲/▼ move with came-true, beat most stocks, beat Nifty 50, rank | a small 3 x 3 table: periods across, the three numbers down, each cell coloured better / worse than the average stock |
| Score parts | technical, safety, sentiment | one line each with a bar (done) |
| Price | price and change | one line (done) |
| Company numbers | the few key figures | two-column grid instead of a long list |
| News | latest 3 headlines | title, date, tone chip |
| Indicators | RSI, MACD, CCI with what each means | one line each (new) |
| Ranked list | top stocks with score and move | done |
| Compare | scores and moves side by side | table (add the move and beat rows) |

The full scores card replaces today's move-only tiles everywhere a scores card is shown, so the other model numbers are
always there without asking.

### 4.4 What each question shows (defaults; a specific ask overrides)
| Question | Blocks |
|---|---|
| "Tell me about X" / a bare name | score tiles, full scores card, score parts, price |
| "Should I buy X" | can't-advise line, score tiles, full scores card |
| "Will X fall" / "fall scores" | full scores card with the fall side, score tiles |
| "Does X beat Nifty" | full scores card (beat Nifty row first) |
| "Price of X" | price |
| "X fundamentals" | company numbers |
| "RSI of X" | indicators |
| "News on X" | news |
| "Best stocks" | ranked list with moves; then "Top two in detail" |
| "Compare X and Y" | compare table with scores, moves and beat rows |
| Deeper analysis (a stock) | everything for that stock: all score parts, company numbers, indicators, news |

### 4.5 Conversation state (one record per chat)
Stock(s) in focus, period asked, the side asked (rise or fall), the last answer's blocks, and the open question if any.
The question reader sees it every turn; the code safety net uses it when the model misses. This replaces today's separate
"remembered stock", window and summary pieces for these decisions.

### 4.6 Names and aliases
Add common short forms to the stock list (VI, Vodafone, Airtel, HUL, M&M, L&T and the like) and let a close typo of a
short ticker ("half" for HAL) be offered as "Did you mean HAL?" instead of the generic help text.

### 4.7 Keep watching real use
The query log is on. Each week: list the questions that ended in the generic help text, a question card, or "not
available", and add the worst ones to the test set before fixing them.

## 5. Build order

1. **Full scores card** (move, beat most, beat Nifty, rank; 3 x 3 table) in the chat, and "does it beat Nifty" / "other
   probability scores" / "all probabilities" understood. Fixes what the owner hit today.
2. **Aliases and short-ticker typos** (VI, half).
3. **Indicators and company numbers as visual blocks**, and those wants.
4. **Conversation state** (spec first, for review).
5. **Compare table** with moves and beat rows.

Each step ships with the owner's real failing questions as tests.
