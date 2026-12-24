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
- **The Bottleneck Report is NOT an exception to the never-say-buy/sell rule any more (owner decision 2026-12-19: buy, sell, avoid and invest wording is not allowed anywhere in Finwerse).** The former single exception is removed. The report must be descriptive: what is weak and why, what to watch, and no instruction to buy, sell, exit, add, hold or avoid. **The shipped system prompt still permits hold/sell framing and must be rewritten in a later code change (spec'd 2026-12-19, not built; Known Gap below).**
- Holdings are sorted worst-to-best by overall score in the response (Serial Position Effect — worst issues seen first)

## Success Criteria
- [x] `GET /portfolio/health?timeframe=...` returns correct weighted scores excluding Sentiment-absent stocks from that one average only
- [x] Diversification score matches the documented HHI formula (verified against `compute_portfolio_health` in `routers/health.py`)
- [x] Empty portfolio returns an all-zero response, not a 4xx/5xx
- [x] Holdings with no sector are left out of the mix, never shown as "Unknown" (`verify_sectors.py`)
- [x] (as shipped, superseded 2026-12-19) Bottleneck Report is the only endpoint in the product whose system prompt explicitly permits hold/sell language
- [ ] **Acceptance criterion for the rewrite (spec'd 2026-12-19, not built):** the Bottleneck Report's system prompt no longer permits buy/sell/avoid/invest framing, and the same deterministic banned-wording check used on chatbot answers (`spec/agent.md` node 13) finds none of the banned words in the report's output across a test set of portfolios (including all-weak, all-strong, one-holding and empty portfolios), with a real Groq call.

## Known Gap, found 2026-12-19 — Bottleneck Report wording (spec'd, not built)
Owner decision 2026-12-19: no buy/sell/avoid/invest wording anywhere in Finwerse; the Bottleneck Report's former exception is removed. **Build task (`apps/api`, `routers/health.py`):** rewrite the report's prompt to descriptive wording (what is weak and why, what to watch; no instruction to buy, sell, exit, add, hold or avoid) and add the wording check to its output path. Until done, the shipped report still uses hold/sell language and the gap stands. Because no banned wording will remain, the report may be handed off into the Ask AI chat (`spec/ui.md`, `ask-ai-chatbot.md` C9): the agent treats it as ordinary context and its own answer still passes its own wording check.

## Known Gaps / Future Work (mobile Health redesign, 2026-08-25)

`apps/mobile`'s Portfolio Health screen (`spec/ui.md` → "Screen: Portfolio Health") was redesigned presentation-only against the existing `GET /portfolio/health` response above. Two design elements had no backing data:

- **"Health over time" trend line chart** — no historical portfolio-health-score time series exists anywhere in `spec/data.md`; nothing computes or stores a dated, portfolio-level health score (only per-stock `StockHistoricalScore` exists, and only for the technical score). Would need a new dated, append-only "portfolio health snapshot" table plus daily-batch computation before this could be real. Removed entirely from the redesign rather than stubbed.
- **Ranked "Diagnostics" list** (numbered issues with severity + suggested action per item) — the API returns only the single `sector_summary_sentence` string, not discrete, severity-ranked diagnostic items. Simplified to displaying that one real sentence prominently (existing behavior, restyled only) rather than fabricating a multi-item list. A real ranked-diagnostics feature would need the backend to compute and return discrete issue objects (e.g. `{severity, description}[]`), not a client-side reformatting of the existing sentence.
