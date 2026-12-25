# Capability: Impulse Analyzer

## What It Does
Quantifies the rupee cost of a user's emotionally-driven ("impulse") trades by comparing the actual buy/sell timing of losing trades against the nearest date where the technical score would have been "right," and reporting the avoidable cost. Available both against the user's real sold portfolio history (`/analyzer/impulse`) and against arbitrary hypothetical trades a visitor submits (`/analyzer/custom-impulse`).

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| (impulse) authenticated user's sold holdings | — | `portfolio_holdings` where `status='sold'` | — |
| (custom-impulse) trades: stock_symbol, buy_price, buy_date, sell_price, sell_date, quantity, intended_holding_period? | list of objects | user submission | yes |

## Outputs
| Output | Type | Destination |
|---|---|---|
| total_cost | number | sum of rupee cost across all flagged impulse trades |
| monthly_costs | map (YYYY-MM → cost) | aggregated by sell month |
| trades | list, sorted by rupee_cost descending | per-trade actual vs. counterfactual breakdown |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| `stock_historical_scores` table | dated score lookup at buy/sell date and nearest qualifying date | trade skipped (returned as `None`) if historical data is missing for either date |
| `stock_candles` table | price lookup on the nearest qualifying date, for counterfactual profit calculation | counterfactual falls back to using the actual date's price if no candle found |

## Business Rules
- Only losing trades are analyzed — profitable trades are automatically Not Impulse with no further processing
- Timeframe bucket is derived from actual days held, not the user's stated `intended_holding_period`: <30 days = short, <180 days = medium, else long
- Good buy = technical score ≥80 (for the trade's bucket) at time of buy; good sell = technical score ≤-80 at time of sell — fixed absolute bands, not percentile-relative
- Buy-right + sell-right → always Not Impulse, no further analysis
- For the 3 "wrong" combinations: find the nearest date (before OR after the actual trade date, no lookback/lookforward window limit) where the wrong side's score would have been right; recompute the trade outcome using the corrected date(s) and price(s), holding capital deployed constant
- Impulse Trade flag = counterfactual profit is greater than actual profit (`rupee_diff > 0`); otherwise Not Impulse
- Note (2026-12-20): this capability's REST behaviour (losing trades only) is unchanged. Ask AI's trade review now covers all closed trades with its own facts and uses this evaluation only as an extra fact for a losing trade (`ask-ai-chatbot.md` rule 26).
- Requires `stock_historical_scores` to be dated, append-only history — shared infrastructure requirement with the chatbot's (currently unbuilt) backtest tool, see `spec/capabilities/ask-ai-chatbot.md`

## Known Gap (found during this spec migration)
**Closed 2026-12-25 (owner):** `/analyzer/custom-impulse` now needs a signed-in user, takes at most 100 trades a call and at most 20 calls per user in 10 minutes (`spec/api.md`). The mobile app already sends the login token on every call, so the Impulse screen is unchanged. (Before: unauthenticated, accepting arbitrary trade data from any caller.)

## Mobile Impulse Analyzer redesign pass (2026-08-25) — return-shape check

During the mobile redesign, `evaluate_single_trade` (`apps/api/routers/analyzer.py`) was suspected of a code path that omits the `actual`/`counterfactual` keys for a buy-right+sell-right-but-still-losing case, which would have crashed `apps/mobile`'s Impulse Analyzer screen (`impulse.tsx`, which reads `trade.actual.buy_date`). **Re-checked against the actually-committed version on `staging`: this is not the case.** For every trade with `capital_deployed > 0`, `evaluate_single_trade` unconditionally returns the full shape — `id`, `stock_symbol`, `quantity`, `is_impulse`, `actual`, `counterfactual`, `rupee_cost` — with no early-return that omits `actual`/`counterfactual`; the only early return (`capital_deployed <= 0`, i.e. a non-positive buy price) yields `None`, which callers already skip. `impulse.tsx` still carries a `hasTimingComparison` guard against a missing `actual`/`counterfactual` shape — harmless defensive code, not currently load-bearing against any committed API behavior. (There is a separate, unrelated, uncommitted local working-tree diff on `analyzer.py` that does change this function's shape — not part of `staging`, not evaluated here, and outside this file's job to track until/unless it's actually committed.)

## Success Criteria
- [x] A losing trade with buy-right+sell-right is classified Not Impulse with no counterfactual computed
- [x] Counterfactual profit is computed at the same capital deployed as the actual trade, not the same share quantity
- [x] A trade missing historical score data at either date is excluded from analysis, not defaulted to a guess
- [x] `/analyzer/custom-impulse` auth: decided 2026-12-25, login required and rate limited (see Known Gap)
