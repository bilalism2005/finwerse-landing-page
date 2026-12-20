# Capability: Explainer Cards (how every Ask AI answer teaches)

## Status
**Spec'd 2026-12-19; 14 cards built and approved as reviewed 2026-12-20 (see "Library status").** A library of short, plain-language cards that Finwerse writes itself, one per signal, number, label or term a user can see in an Ask AI answer. The agent attaches the right card to each fact and may take meaning only from card text. Used by `spec/agent.md` (nodes `annotate`, `compose`, and the education branch) and described to the user in `ask-ai-chatbot.md`. Source: `research/ask-ai-langgraph-design.md` sections 4, 10 and 15 and the owner's coverage decision of 2026-12-19. The cards themselves (the actual texts) are written during the build phases, not in this spec.

Wording note: public repository. Card texts are our own and carry no third-party material.

## Library status (updated 2026-12-20)
The 14 cards built so far exist as files in `apps/api/agent/cards/`. **The owner approved marking all 14 as `reviewed` on 2026-12-20 (R3, `ask-ai-chatbot.md` C26)**, so the writer now receives their meanings and the education answer carries no draft note. The build sets `status = reviewed`, `reviewed_by` (the owner) and `reviewed_at` (2026-12-20) on each file, using the wording decided below for `label.under_review` and the indicator gap labels, and bumps `version`. The colour band of every score fact is still computed in code as a safety net (`ask-ai-chatbot.md` rule 10g).

| Card file | Inventory group | Status |
|---|---|---|
| `score_overall`, `score_technical`, `score_safety`, `score_sentiment` | A. Scores | reviewed 2026-12-20 |
| `indicator_rsi`, `indicator_cci`, `indicator_macd`, `indicator_average_gap` | B. Technical indicators (average_gap carries the gap labels below) | reviewed 2026-12-20 |
| `label_as_of`, `label_stale`, `label_missing`, `label_under_review` | M. Data-quality labels | reviewed 2026-12-20 |
| `basics_timeframes`, `basics_not_a_recommendation` | O. Basics | reviewed 2026-12-20 |

Groups C to L and N (volume, Safety parts, fundamentals, news, filings, patterns, market, portfolio, trade review, alerts, base rates) are not yet written; a value with no card is still shown without an explanation and logged as `missing_card` (rule 6, rule 7). `label_stale` text follows the 3-weekday threshold (`ask-ai-chatbot.md` rule 12, R2).

## Open Decisions

| # | Decision | Status | Owner | Recommendation / resolution |
|---|---|---|---|---|
| E1 | Where the card library lives | Proposal | Owner | Checked-in files in the repository (one file per card, reviewed through the normal pull request), loaded at API start; **no database table**. Git history is the version history and Sai sees every change in the staging-to-main PR. Alternative: a table, which adds an editing path with no review |
| E2 | Who reviews card text | **Closed: the owner** (2026-12-19) | - | Every card is reviewed by the owner before it is live. Any statement of "what usually happens" additionally needs the sign-off route in E3 |
| E3 | Wording of "what it usually implies" and base-rate statements under India's advisory rules | Proposal | Owner + Sai (possibly legal advice) | Cards say what a reading describes and what it has usually been followed by only when Finwerse has its own measured base rate with a sample size; no textbook claims of what "usually happens"; no buy/sell wording. Needs sign-off from the owner and Sai (the research flagged this) |
| E4 | Education sources | **Closed: own cards only** (2026-12-19) | - | Nothing from Zerodha Varsity, NISM workbooks, SEBI material or Wikipedia is copied or indexed. "Learn more" links out are allowed. Asking those bodies for written permission is optional and may run in parallel; it changes nothing until a permission arrives |
| E5 | How the education branch finds the right card | Proposal | Owner | v1: match on card name, aliases and `applies_to` keys (code, no vectors). A pgvector index over cards is a later increment, only if matching misses on the question set |
| E6 | Cards for data products that do not exist yet (probability scores, patterns, sector, base rates) | Proposal | Owner | Write and review them when the data product is specced, mark them `dormant` (not matched until the tool returns data), so the day the data lands the explanations exist |
| E7 | Where the daily "cards to write" list is surfaced | Proposal | Owner | A database view plus one log line per day from the daily maintenance stage; no email or dashboard infrastructure in v1 |
| E8 | Language of cards | **Closed: English first** (follows C15) | - | Hinglish cards are a later phase |
| E9 | Card drafting help | Closed | - | AI help is allowed for drafting (offline, Claude Opus 5.5) from standard, well-known definitions (formulas and basic definitions are not protected); the owner's review is mandatory and the text must be rewritten to be our own wording, never pasted from a source |

## What It Does
Gives every signal, number, label and term that Ask AI can show a reviewed, plain-language explanation (what it is, how to read it, what it usually implies, what would change it, a common mistake), so each answer teaches while it guides, and records every shown value that has no card so the gap is written next.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| card files | text, one per card (format below) | the repository (E1) | yes |
| tool output fields | `{tool, field, value, band}` | the `annotate` node, per fact | yes |
| measured base rates | value + sample size | the base-rate tool, when it exists | no |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Attached card (name, reading for the value's band, implication, what would change it) | in-state `cards[]` | the `compose` node (the only source of meaning) |
| `missing_card` event | `{field, tool, count}` per run | `chat_runs.missing_cards` |
| Daily "cards to write" list | rows | `v_chat_cards_to_write` view + one log line per day |
| Build-time gap listing | stdout, non-blocking | a script run at build/CI that lists tool output fields with no card |
| Card library version | string | `chat_runs.cards_version` |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| none at request time | cards are loaded from the repository at API start into memory | a card file that fails to parse is skipped, logged at ERROR with its path, and counted as a missing card at run time; the API still starts |
| Claude Opus 5.5 (offline) | optional drafting help while authoring | not a runtime dependency |

## The Card Format
Each card has these fields (the file serialisation is chosen at build):

| Field | Meaning |
|---|---|
| `card_id` | Stable id, for example `rsi.value_band` |
| `name` | The plain name shown to users ("RSI") |
| `kind` | `signal` \| `score` \| `label` \| `term` \| `status` |
| `what_it_is` | One plain line |
| `how_to_read` | The value ranges (bands): for each band, `band_id`, the range, and the plain-language reading. Score bands use platform rule 2 (Red under 40, Amber 41-65, Green 66-100) and name the band in words |
| `usually_implies` | What the reading usually means in the real world. Descriptive only, never advice; any "what usually happened next" claim is allowed only by pointing to `base_rate_ref` |
| `would_change_it` | What would change the picture |
| `common_mistake` | One line on a common misreading |
| `base_rate_ref` | Our own measured base rate and its sample size, or empty when we have none |
| `applies_to` | The `(tool, field[, band selector])` keys this card explains; used by `annotate` |
| `aliases` | Other names a user might type (for education matching) |
| `learn_more` | Optional links to public sources (links only, nothing copied) |
| `version` | Integer, bumped on any text change |
| `status` | `draft` \| `reviewed` \| `dormant` \| `retired` |
| `reviewed_by`, `reviewed_at` | The owner and date |
| `text_origin` | Always `own` (attestation that the text is ours) |
| `language` | `en` |

## Business Rules
1. **Own text only.** Card text is written by Finwerse (formulas and basic definitions may be explained; no wording is copied from Zerodha Varsity, NISM, SEBI, Wikipedia or any other source). `text_origin` is `own` on every card.
2. **Owner review.** Only cards with `status = reviewed` are matched at run time. A `draft` card is never shown; `dormant` cards (E6) are reviewed but not matched until their data product exists; `retired` cards are never matched.
3. **No advice wording in cards.** Card text contains none of buy, sell, avoid or invest (checked by the same banned-wording rule as answers, as an authoring-time check). "What it usually implies" describes; it never tells the user what to do.
4. **Measured claims only.** A statement about what usually happens next comes only from `base_rate_ref` with its sample size; absent one, the card describes the reading and says nothing about the future (E3).
5. **Meaning comes from cards.** The writer takes meaning only from card text and may add numbers only from facts. A numeric band shown in an answer must be one of the card's bands.
6. **Coverage rule (owner, 2026-12-19): a value with no card is still shown** to the user, only without an explanation. It is never hidden because a card is missing.
7. **`missing_card` runtime event.** For every fact shown with no matching reviewed card, `annotate` records `{field, tool}` in the run's `missing_cards` (deduplicated per run) and the run still completes normally. The same event is logged when the education branch finds no card for a topic.
8. **Daily "cards to write" list.** Every day the view `v_chat_cards_to_write` (and one `CARDS_TO_WRITE` log line from the daily maintenance stage) lists, for the last 24 hours, each missing `(tool, field)` with the number of runs and one example question (the stored, PII-scrubbed query text, for runs where the text still exists). Sorted by count, descending. Where it is surfaced is E7.
9. **Build-time listing, non-blocking.** A script lists every tool output field (from the tool definitions, including `dormant` data products) that has no `reviewed` or `dormant` card. It always exits 0 and never fails a build; its output is visible in the build log so gaps are seen before release.
10. **Versioning.** Each card has an integer `version`, bumped on any text change; the library version (`cards_version`, derived from the repository commit of the card directory) is stored on every `chat_runs` row, so any answer can be traced to the exact card texts that explained it. A retired card keeps its file.
11. **Size.** Each band reading and each other field is short (proposal: at most two sentences per field) so the card fits the writer's context; the whole library is loaded in memory and its stable text sits first in the prompt so provider prompt caching can work.
12. **Education.** The education branch answers only from cards (E4, E5); with no match it says so, logs the `missing_card` and offers a related card.
13. **Cards feed the "what these mean" section and the block rows (D15, D16; spec'd 2026-12-20).** Answer prose contains no digits (`ask-ai-chatbot.md` rule 10k), but a card's `how_to_read` states numeric ranges. So each band of a card gets an optional field `plain_reading`: the same reading in plain words with **no digit and no figure in words** (for example "weak: most of the signals point down, which the Finwerse score reads as a low reading"), plus the name's `short_meaning` (one plain line, no digit) used as the one-line meaning of a block row. The code-built meaning section and the block rows use `plain_reading` and `short_meaning` only; a card without them is used only if its reading already contains no digit; otherwise the row is shown without a meaning and `missing_card` is logged with reason `card_has_digits` (the daily list then shows which cards to rewrite). The numeric ranges stay in the card for the education branch, which may state them in the product's own form (`7-30 days`, `-100 to 100`, the band ranges in `ask-ai-chatbot.md` rule 7) because those are allow-listed constants. The influence words (Large, Medium, Small) are not card text: they are set in code from the score weights (`spec/agent.md` 15.4). The 14 reviewed cards need `plain_reading` and `short_meaning` added by the build (a text change: version bump and the owner's review, rule 2).

## The Inventory (design section 15; every signal, number, label and term a user can see)
"Exists today" = the data is already produced and shown by finwerse; "later" = the card is written and kept `dormant` (E6) until the data product exists.

| Group | Cards | Exists today |
|---|---|---|
| **A. Scores** | Overall, Technical, Safety, Sentiment (each Short, Medium, Long); the new probability of profit and probability of beating Nifty 50; score colour bands; "data status" and "as of"; what "Not Available" means | Existing scores today; probability scores later |
| **B. Technical indicators** | RSI (value bands, its 9-period average, "RSI minus its average", slope); CCI (30 and 60 settings, bands, "CCI minus its average"); MACD (line, signal, histogram, above or below zero, "MACD gap (MACD line minus signal line)"); each on Daily, Weekly and Monthly charts. See "Indicator gap labels" below: the stored `*_crossover` fields are not a crossover age in days. Later: moving-average trend, ADX, Bollinger bands, ATR, volatility, relative strength vs Nifty, 52-week-high distance | RSI, CCI, MACD today; the rest later |
| **C. Volume** | RVOL (relative volume); later: OBV and accumulation, delivery percentage | RVOL today; the rest later |
| **D. The 11 Safety parts** | FII activity, PE ratio, RVOL, 52-week high gap, operating profit margin, EPS 3-year growth, revenue growth, ROCE, ROE, debt to equity, market cap; each with its banding and weight in plain words | Today |
| **E. Fundamentals** | PE, EPS, sales, operating margin, ROCE, ROE, debt to equity, market cap, FII holding, reporting period; later: dividend yield, promoter holding, mutual fund holding, analyst view if used | Core today; extras later |
| **F. News and sentiment** | Sentiment polarity bands; the 3, 15 and 30 day windows; headline and source; Twitter chatter; how many articles; "no news stored" vs "no news exists" | Today (news data partial) |
| **G. Filings and events** | Each filing type (results, board meeting, dividend, regulatory disclosure, insider or takeover filings); results date and what a results day means for risk; corporate actions (split, bonus, dividend, demerger, rights, buyback); surveillance lists (ASM, GSM); F&O ban; circuit limits | Filings partly today; events later |
| **H. Patterns** | Each candlestick pattern (Marubozu, Engulfing, Hammer, Shooting Star, Doji, Morning Star, Evening Star and others added later); breakouts; gaps; volume surges; support and resistance; trend states | Later |
| **I. Market and sector** | Nifty 50 trend, drawdown, volatility, breadth; India VIX when added; sector strength measures; FII and DII flows when added | Later |
| **J. Portfolio** | Average price, quantity, profit or loss, intended holding period, position weight, diversification (HHI), sector concentration, green and red split scores, each item of the Bottleneck Report | Today |
| **K. Trade review** | Impulse score, the what-if comparison, what "good trade" means here and what it does not | Today |
| **L. Alerts** | Each alert type, score type, threshold and direction; what "triggered" means | Today |
| **M. Data-quality labels** | As-of date, stale, missing, under review (for example a split not yet confirmed), limited history, thin trading, ETF exclusion | Today and with price adjustment |
| **N. Base rates** | "In N similar past cases over this period"; sample size; what the number does and does not promise | Later |
| **O. Basics** | Short, Medium and Long timeframes and why they are fixed; market cap classes; bull and bear; candle anatomy; what a score band colour means; the standing statement that scores describe past patterns and are not a recommendation | Today |

## Card text decided by the owner (2026-12-20): `label.under_review`
"Under review" now covers a stock's scores, indicators **and** price history (a split or bonus not yet fully processed: an applied action awaiting re-score, or a quarantined split or bonus-type action with an ex-date in the last 120 days; it does not apply to old, `other` or `unexplained` quarantines, D4, confirmed by the owner 2026-12-20, `ask-ai-chatbot.md` rule 13 and C25); its live quote and news are unaffected. The card file `apps/api/agent/cards/label_under_review.json` is to be updated by the `code-generator` to this wording and its `version` bumped to 2 (the owner approved it as `reviewed` on 2026-12-20 together with the other 13 cards; rule 10):

| Field | Wording |
|---|---|
| `what_it_is` | "A stock is under review when Finwerse is checking its price history, for example after a share split or other company action that has not been confirmed or fully processed." |
| `usually_implies` | "Until the review finishes, anything calculated from its price history is held back and labelled: its scores, its indicators and its past prices. Today's live price and its news can still be read normally." |
| `would_change_it` | "Once the check is finished and the numbers are recalculated, the label is removed and the scores, indicators and price history are shown again." |
| `common_mistake` | "Relying on the scores, indicators or past prices of a stock that is under review." |

`how_to_read`, `base_rate_ref`, `applies_to`, `aliases` (add "price history review" as an alias), `learn_more` are unchanged.

## Indicator gap labels (decided 2026-12-20, D3; label fix)
The facts and the cards for `rsi_crossover`, `cci_crossover` and `macd_crossover` (`spec/data.md` -> StockIndicatorValue) used to call them a "crossover age in days". That is wrong: they are **value minus average** for RSI and CCI (the indicator value minus its own moving average) and **MACD line minus signal line** for MACD, and they have **no unit** (not days). The labels and readings become:

| Stored field | Label shown | Reading (plain words) |
|---|---|---|
| `rsi_crossover` | "RSI minus its average" | Positive: RSI is above its own average. Negative: it is below. The size says how far apart the two are; it is a number on the RSI scale, not a count of days |
| `cci_crossover` | "CCI minus its average" | Positive: CCI is above its own average. Negative: below. The size is on the CCI scale, not days |
| `macd_crossover` | "MACD gap (MACD line minus signal line)" | Positive gap: the MACD line is above its signal line. Negative gap: it is below. It has no unit and is not days |

The card library notes for group B carry this fix: the cards for these three fields (card ids to be updated by the `code-generator`, `version` bumped, status `reviewed` per the owner's 2026-12-20 approval) use the labels and readings above, and no card or fact label calls them an age or a number of days. The writer may state a threshold or a count of days for them only if it is a fact or card text (`agent.md` node 12).

## Standing Platform Rules
1. No buy / sell / avoid / invest wording in card text (rule 1; there is no exception anywhere since 2026-12-19, C9). Cards for the Bottleneck Report items (group J) describe what each item means, not what to do.
2. Score bands use -100..100 and Red under 40, Amber 41-65, Green 66-100 (rule 2); the two probability scores use 0-100 with proposed bands red under 40, amber 40-60, green above 60, and replace the technical score only once their models are trained and validated (`ask-ai-chatbot.md` C3); until then every card uses the -100..100 bands.
3. Timeframes are the three fixed buckets only (rule 3).
4. Rules 4 and 5 are replaced by the request-time work policy (`spec/roadmap.md`); cards exist precisely so numbers shown are always explained.

## Success Criteria
- [ ] Every card in the library has all required fields, `text_origin = own`, `language = en`, a `status`, and (for `reviewed`) a `reviewed_by` and `reviewed_at` (library validation test).
- [ ] No card contains buy, sell, avoid or invest (automated check over the whole library).
- [ ] A `draft`, `dormant` (data not yet available) or `retired` card is never attached to a fact at run time.
- [ ] Every score band in a card matches platform rule 2 (Red under 40, Amber 41-65, Green 66-100) and names the band in words.
- [ ] For each of the inventory groups A, B, D, E, F, J, K, L, M and O (data that exists today), at least the listed items have a `reviewed` card before launch; the remaining items are either `dormant` or listed by the build-time script.
- [ ] No fact label or card text calls `rsi_crossover`, `cci_crossover` or `macd_crossover` a "crossover age" or a number of days; they read "RSI minus its average", "CCI minus its average" and "MACD gap (MACD line minus signal line)", and a positive gap is described as the line being above its signal line (or its average).
- [ ] A fact with a matching `reviewed` card gets that card attached, and the answer's meaning for it uses only card text (checked on the fixed question set).
- [ ] A shown fact with no card is still shown, the run completes, and `chat_runs.missing_cards` contains its `(tool, field)` exactly once for that run.
- [ ] After a day with missing cards, `v_chat_cards_to_write` returns each `(tool, field)` with a run count and an example question, ordered by count, and the daily log line is emitted.
- [ ] The build-time listing prints every tool output field with no card, always exits 0, and does not fail the build.
- [ ] Changing a card's text without bumping `version`, or a retired card still referenced by `applies_to`, is flagged by the library validation test.
- [ ] Every `chat_runs` row carries `cards_version`, and two runs with different card texts have different values.
- [ ] A statement of "what usually happens" appears in an answer only when a `base_rate_ref` with a sample size exists (checked on the fixed set).
- [ ] Every reviewed card used by the "what these mean" section or a block row has `plain_reading` for each band and a `short_meaning`, none containing a digit (library validation test); a card lacking them logs `missing_card` with reason `card_has_digits` and its row is shown without a meaning (rule 13).

## Non-Goals
- Third-party content in cards or an index of third-party books (E4).
- Hinglish or Hindi cards in v1 (E8).
- A card-editing web interface or a database table for cards (E1).
- Writing the card texts in this spec; they are produced and reviewed in the build phase.
- Cards for data that will never be shown to users.
