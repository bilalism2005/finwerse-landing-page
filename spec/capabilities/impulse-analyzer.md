# Capability: Impulse Analyzer

## What It Does
Quantifies the rupee cost of a user's emotionally-driven ("impulse") trades by comparing the actual buy/sell timing of losing trades against the nearest date where the technical score would have been "right," and reporting the difference (shown to users as the "timing cost by the score rule" since 2026-12-27, rule I5). Available both against the user's real sold portfolio history (`/analyzer/impulse`) and against arbitrary hypothetical trades a visitor submits (`/analyzer/custom-impulse`).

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

## Clarity and wording fixes (2026-12-27; audit item 5, owner approved; built on staging 2026-12-27 (not on main))

Facts checked in code 2026-12-27 (`routers/analyzer.py`): only losing trades are analysed; a "matching" purchase date is a technical score of 80 or more and a matching sale date -80 or less for the trade's bucket; the nearest matching date is searched with **no distance limit** and may lie before or after the trade date; when no better outcome comes out, `rupee_cost` is 0 with no reason given; custom trades' dates are not checked (a Sunday is accepted and the score of the day before is used); `resolve_symbol` turns ZOMATO into ETERNAL (and can also correct typos) without telling the user. The endpoint contract stays additive (`spec/api.md` -> analyzer endpoints). **The 80 / -80 rule itself is not changed in this pass** (open item O-I1).

- **I1. Trading days only (custom trades).** Before evaluating, the API checks each custom trade: a Saturday or Sunday date, a date with no stored NSE daily candle for the resolved symbol, or a date after the newest stored candle is rejected with `422 not_trading_day`, naming the nearest trading days before and after (the nearest stored candles); a sale before the purchase is `422 sell_before_buy`. Messages (plain, dates as "12 Jan 2025"):
  - weekend: "12 Jan 2025 was a Sunday, so the market was closed. Try 10 Jan 2025 or 13 Jan 2025."
  - no candle: "We have no NSE price for ETERNAL on 26 Jan 2025. The market may have been closed. Try 24 Jan 2025 or 27 Jan 2025."
  - after the newest candle: "We have no price for 30 Dec 2026 yet. The latest day we have is 26 Dec 2026."
  - when one side has no trading day, that part of the sentence is left out.
  Sold portfolio trades (`/analyzer/impulse`) are not rejected (they are the user's saved data); they keep today's behaviour.
- **I2. Why the cost is 0.** Every trade carries `zero_cost_reason` when `rupee_cost` is 0, and the app shows one sentence for it:
  - `matched_rule`: "Your purchase and sale dates already matched the score rule, so there is no timing cost."
  - `no_rule_date`: "The score never reached the rule's level for this stock in the history we have, so there is nothing to compare and no timing cost."
  - `rule_dates_not_better`: "The dates the score rule picks would not have done better here, so there is no timing cost."
  The matched-rule case also returns `actual` and `counterfactual` (equal to `actual`) so every trade has one shape.
- **I3. The rule, said once and neutrally.** The screen has a "How this works" line that opens a short text: "We look at the Finwerse price-trend score for how long you held the stock (Short 7-30 days, Medium 1-4 months, Long 4-12 months). The rule counts a purchase day as matching when that score was 80 or more, and a sale day as matching when it was -80 or less. When a day did not match, we take the nearest day that did, before or after, however far away, and work out what the same money would have made on those days. The difference is the timing cost by the score rule. It is not what you should have done. The score can be wrong, and judging dates after the fact is easy." The bucket used is shown on each trade ("Checked as Medium (1-4 months)"). (Note: the bucket comes from days held, with under 30 days as Short; this pass keeps that rule.)
- **I4. Renamed stocks.** Each trade returns `input_symbol`; when it differs from `stock_symbol` (after trimming and upper-casing) the trade shows "You entered ZOMATO. Results are for ETERNAL." (This wording is true both for a renamed company and for a corrected typo; "ZOMATO is now ETERNAL" would be wrong for a typo.)
- **I5. Neutral words.** "Avoidable", "impulse loss" and "data-backed" are not used in any text on the screen; the total is "Timing cost by the score rule" and the per-trade figure "Timing cost". Exact copy in `spec/ui.md` -> "Screen: Impulse Analyzer". The screen keeps its name "Impulse Analyzer" for now (open item O-I2).
- **I6. Dates on mobile.** No date picker package is installed in `apps/mobile` (checked `package.json` 2026-12-27), and this pass adds none: dates stay typed text (`YYYY-MM-DD`) with checks in the app before sending (real date, not a weekend, not in the future, sale not before purchase), each error under its field; the server's check (I1) is the final word.

### Success Criteria (2026-12-27)
- [ ] A custom trade dated on a Sunday, or on a weekday with no stored candle for that symbol, returns `422 not_trading_day` with the nearest earlier and later stored trading days, and no trade is evaluated (test on a recording PostgreSQL-dialect session with fake candles).
- [ ] A sale dated before the purchase returns `422 sell_before_buy`.
- [ ] Each `rupee_cost` of 0 carries exactly one `zero_cost_reason`: buy and sale both matching gives `matched_rule`; no matching date anywhere gives `no_rule_date`; a matching date found but no better outcome gives `rule_dates_not_better`; a cost above 0 has `null`.
- [ ] The matched-rule trade object has `actual` and `counterfactual` keys.
- [ ] `input_symbol` "zomato" returns `stock_symbol` "ETERNAL" and the app shows "You entered ZOMATO. Results are for ETERNAL."
- [ ] Every score value and rupee value is unchanged from today for the same input (golden comparison over a fixed set of trades).
- [ ] The screen shows no "Avoidable", "impulse loss" or "data-backed" text (grep of `impulse.tsx` and its copy), and the result scrolls into view when it loads (manual smoke).

### Open items (Impulse Analyzer)
- **O-I1** The 80 / -80 rule, the unlimited search distance and the "under 30 days = Short" bucket are unchanged; whether they are the right rule (for example, a limited search window) is a separate decision.
- **O-I2** Whether to rename the screen from "Impulse Analyzer" (the word "impulse" judges the user) to a neutral name such as "Trade timing check".

## Mobile Impulse Analyzer redesign pass (2026-08-25) — return-shape check

> **Correction 2026-12-27:** the code on `staging` does have the early return described below as "not the case": `evaluate_single_trade` returns `{id, stock_symbol, quantity, is_impulse: false, rupee_cost: 0.0}` with no `actual` / `counterfactual` when both dates matched the rule (`routers/analyzer.py`, the `is_buy_right and is_sell_right` branch). The mobile `hasTimingComparison` guard is therefore load-bearing for custom trades today. Rule I2 above closes it. The paragraph below is kept as history.

During the mobile redesign, `evaluate_single_trade` (`apps/api/routers/analyzer.py`) was suspected of a code path that omits the `actual`/`counterfactual` keys for a buy-right+sell-right-but-still-losing case, which would have crashed `apps/mobile`'s Impulse Analyzer screen (`impulse.tsx`, which reads `trade.actual.buy_date`). **Re-checked against the actually-committed version on `staging`: this is not the case.** For every trade with `capital_deployed > 0`, `evaluate_single_trade` unconditionally returns the full shape — `id`, `stock_symbol`, `quantity`, `is_impulse`, `actual`, `counterfactual`, `rupee_cost` — with no early-return that omits `actual`/`counterfactual`; the only early return (`capital_deployed <= 0`, i.e. a non-positive buy price) yields `None`, which callers already skip. `impulse.tsx` still carries a `hasTimingComparison` guard against a missing `actual`/`counterfactual` shape — harmless defensive code, not currently load-bearing against any committed API behavior. (There is a separate, unrelated, uncommitted local working-tree diff on `analyzer.py` that does change this function's shape — not part of `staging`, not evaluated here, and outside this file's job to track until/unless it's actually committed.)

## Success Criteria
- [x] A losing trade with buy-right+sell-right is classified Not Impulse with no counterfactual computed
- [x] Counterfactual profit is computed at the same capital deployed as the actual trade, not the same share quantity
- [x] A trade missing historical score data at either date is excluded from analysis, not defaulted to a guess
- [x] `/analyzer/custom-impulse` auth: decided 2026-12-25, login required and rate limited (see Known Gap)
