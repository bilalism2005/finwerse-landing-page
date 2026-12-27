# Capability: Portfolio Health

## What It Does
Shows which holdings are strongest and weakest and answers "am I diversified" for a user's existing manually-entered portfolio — weighted score aggregation plus a sector-concentration diversification metric, with an optional LLM-generated narrative report naming the worst-performing holdings.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| timeframe | enum (`short`\|`medium`\|`long`) | global page toggle — **overrides** each position's own saved `intended_holding_period** | yes |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Portfolio-level Overall/Technical/Safety/Sentiment scores | numbers | weighted by `invested_value_i / total_invested_value` across Held rows only |
| Green/Red split scores | numbers | weighted avg of only positive-scoring / only negative-scoring holdings |
| Diversification score | number (0-100) | sector-grouped HHI, see formula below |
| Sector breakdown + summary sentence | list + string | two pie charts (actual vs. ideal split) + one plain-language sentence; no raw HHI number shown to the user |
| Bottleneck Report | string | LLM narrative, user-triggered (tappable), not automatic |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| `portfolio_holdings` (Held only) joined against `stock_scores` | read, request-time aggregation — no new pipeline | Empty portfolio → all-zero response, not an error |
| Groq (Bottleneck Report only) | LLM call, `openai/gpt-oss-120b` → `openai/gpt-oss-20b` fallback | `500` if both fail or `GROQ_API_KEY` unset |

## Business Rules
- Sector comes from `stock_scores.sector` (NSE classification, `spec/data.md`). **A holding with no sector on record is left out of the sector mix and the diversification score; it is never shown as an "Unknown" sector** (2026-12-24). Its share of the money is returned as `no_sector_weight` (0-1), and the summary sentence adds "N% of your money is in stocks with no sector on record, so it is left out." When no holding has a sector: `sectors` is empty, `diversification_score` is 0, the sentence is "No sector is on record for your holdings yet.", and the mobile screen hides the score and the bars and shows only the sentence.
- Diversification formula (Herfindahl-Hirschman Index over sector-grouped invested value, holdings with a sector only):
  ```
  sector_weight_i = sector_total_invested_value / total_invested_value_of_holdings_with_a_sector
  HHI = Σ(sector_weight_i²)
  Diversification Score = 100 × (1 - (HHI - 0.10) / (1.0 - 0.10)), clipped to 0-100
  ```
- A stock with no Sentiment data ("Not Available") is excluded from the Sentiment portion of the weighted average only — its absence does not penalize or drag down the other weights
- **The Bottleneck Report is NOT an exception to the never-say-buy/sell rule any more (owner decision 2026-12-19: buy, sell, avoid and invest wording is not allowed anywhere in Finwerse).** The former single exception is removed. The report must be descriptive: what is weak and why, what to watch, and no instruction to buy, sell, exit, add, hold or avoid. **The descriptive rewrite is built on staging 2026-12-27 (not on main): descriptive prompt, the banned-wording check on every report, one regeneration with the fallback model, then a fixed descriptive text (H5). Production on `main` still runs the old hold/sell prompt until the staging-to-main PR ships (Known Gap below).**
- Holdings are sorted worst-to-best by overall score in the response (Serial Position Effect — worst issues seen first)

## Success Criteria
- [x] `GET /portfolio/health?timeframe=...` returns correct weighted scores excluding Sentiment-absent stocks from that one average only
- [x] Diversification score matches the documented HHI formula (verified against `compute_portfolio_health` in `routers/health.py`)
- [x] Empty portfolio returns an all-zero response, not a 4xx/5xx
- [x] Holdings with no sector are left out of the mix, never shown as "Unknown" (`verify_sectors.py`)
- [x] (as shipped, superseded 2026-12-19) Bottleneck Report is the only endpoint in the product whose system prompt explicitly permits hold/sell language
- [ ] **Acceptance criterion for the rewrite (built on staging 2026-12-27, not on main; the box stays open until the real-Groq run over the test set is recorded):** the Bottleneck Report's system prompt no longer permits buy/sell/avoid/invest framing, and the same deterministic banned-wording check used on chatbot answers (`spec/agent.md` node 13) finds none of the banned words in the report's output across a test set of portfolios (including all-weak, all-strong, one-holding and empty portfolios), with a real Groq call.

## Known Gap, found 2026-12-19 — Bottleneck Report wording (built on staging 2026-12-27, not on main: descriptive prompt + `banned_wording` check + regenerate once + fixed descriptive text, H5 below)
Owner decision 2026-12-19: no buy/sell/avoid/invest wording anywhere in Finwerse; the Bottleneck Report's former exception is removed. **Build task (`apps/api`, `routers/health.py`):** rewrite the report's prompt to descriptive wording (what is weak and why, what to watch; no instruction to buy, sell, exit, add, hold or avoid) and add the wording check to its output path. Done on staging; the gap stays open in production until the staging-to-main PR ships. Because no banned wording will remain, the report may be handed off into the Ask AI chat (`spec/ui.md`, `ask-ai-chatbot.md` C9): the agent treats it as ordinary context and its own answer still passes its own wording check.

## Health screen fixes (2026-12-27; audit item 8, owner approved; built on staging 2026-12-27 (not on main))

Facts checked in code 2026-12-27: the empty state tells the user to go to the Portfolio tab with no button; the timeframe starts at Medium whatever the holdings' own periods; the button "See what's holding your portfolio back" does not call the report endpoint at all, it sends a chat message ("...What should I do to improve diversification, safety, and technical scores?") through the old chat store, which asks for advice and, with the v2 chat on, lands in a store the v2 screen does not show; the mobile store's report call uses the wrong path (`spec/api.md`). (Those were the facts before the build; all are fixed on staging 2026-12-27.) `routers/health.py` on `staging` carries the descriptive prompt and the wording check (H5).

- **H1. Empty state with a button.** "You haven't added any holdings yet" plus a primary button "Add your first stock" that opens the same Add Holding form the Portfolio tab uses (the existing `AddHoldingModal` component, opened on the Health screen itself, so no cross-tab navigation is needed). On a successful add the health data is fetched again and the screen fills in.
- **H2. Name.** The feature is called "What's holding your portfolio back" everywhere a user sees it (button, card title, empty-state text); the words "AI Bottleneck Report" and "Bottleneck" are not shown to users (the endpoint path keeps its name).
- **H3. Which period it uses: the selected one, said out loud.** The timeframe still starts at Medium, and one line under the Short / Medium / Long control says: "Scores here use Medium (1-4 months) for every holding. Your own holding periods are not used." (the period name and range follow the selection). **Reason:** the scores and the report use one period for the whole portfolio (`timeframe` overrides each holding's `intended_holding_period`, Inputs above); a default picked from the holdings would need a new field in the response and would change silently as holdings change, while the line makes the rule visible at no cost. (Open item O-H1: default to the most common holding period instead.)
- **H4. The report on the Health screen.** The button calls `POST /portfolio/health/bottleneck-report` with the selected timeframe (correct path) and shows the report in a card titled "What's holding your portfolio back · Medium (1-4 months)" with a loading state ("Reading your portfolio…"), a plain error with "Try again", and the footer "Not advice. This describes your scores; it does not tell you what to do." **Assumed (confirm, O-H2):** this replaces the automatic chat handoff, because the old chatbot (still live in production) does not check its wording and the old prompt asked "What should I do". Under the card, an "Ask AI about this" link opens Ask AI with the question "What is weak in my portfolio for Medium (1-4 months), and why?" filled into the message box, not sent (the prefill rule in `ask-ai-chatbot.md` K2).
- **H5. Report wording (completes the 2026-12-19 rewrite).** The report describes what is weak and why and what to watch; it never tells the user to buy, sell, exit, add, hold (as a verb), trim, reduce or avoid. The deterministic banned-wording check (the same one used on chat answers, `spec/agent.md` node 13) runs on every report before it is returned; a report that fails it is regenerated once with the fallback model, and if it fails again the endpoint returns a short fixed descriptive text built from the scores (the weakest 1 to 3 holdings and their weakest part, no verbs of action) rather than the failing text. The acceptance criterion above is the test.

### Success Criteria (2026-12-27)
- [ ] With no holdings, the Health screen shows "Add your first stock"; tapping it opens the Add Holding form on the Health screen; after a successful add the health data reloads without leaving the screen.
- [ ] No user-visible text on the Health screen contains "Bottleneck" (grep of `health.tsx` strings).
- [ ] The period line under the control names the selected period and its range, and changes when the selection changes.
- [ ] The report button calls `POST /portfolio/health/bottleneck-report` (not `/portfolio/bottleneck-report`) and shows the result on the Health screen; it sends no chat message.
- [ ] A report text containing a banned word (fake model) is never returned: the fallback is tried once, then the fixed descriptive text is returned (unit test, plus the acceptance criterion above with real Groq calls).

### Open items (Health)
- **O-H1** Default the period to the one holding the most money (needs `intended_holding_period` per holding in the response) instead of Medium plus the explaining line.
- **O-H2** Confirm that the report is shown on the Health screen instead of being auto-sent to Ask AI (this changes the handoff kept by `ask-ai-chatbot.md` C9); the Ask AI link stays as the optional next step.

## Known Gaps / Future Work (mobile Health redesign, 2026-08-25)

`apps/mobile`'s Portfolio Health screen (`spec/ui.md` → "Screen: Portfolio Health") was redesigned presentation-only against the existing `GET /portfolio/health` response above. Two design elements had no backing data:

- **"Health over time" trend line chart** — no historical portfolio-health-score time series exists anywhere in `spec/data.md`; nothing computes or stores a dated, portfolio-level health score (only per-stock `StockHistoricalScore` exists, and only for the technical score). Would need a new dated, append-only "portfolio health snapshot" table plus daily-batch computation before this could be real. Removed entirely from the redesign rather than stubbed.
- **Ranked "Diagnostics" list** (numbered issues with severity + suggested action per item) — the API returns only the single `sector_summary_sentence` string, not discrete, severity-ranked diagnostic items. Simplified to displaying that one real sentence prominently (existing behavior, restyled only) rather than fabricating a multi-item list. A real ranked-diagnostics feature would need the backend to compute and return discrete issue objects (e.g. `{severity, description}[]`), not a client-side reformatting of the existing sentence.
