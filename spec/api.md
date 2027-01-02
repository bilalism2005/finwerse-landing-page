# API

## API Style

REST (FastAPI). All routers mounted in `apps/api/main.py`. CORS currently open (`allow_origins=["*"]`) — flagged in code as needing restriction to real app domains in production.

## Authentication

Supabase JWT via `Authorization: Bearer <token>` header (`apps/api/auth.py`):
- `get_current_user` — **required**. Used by `portfolio.py`, `alerts.py`, `analyzer.py` (impulse), `health.py` (portfolio health), `GET /stocks/{symbol}/live-price` (built on staging 2027-01-02, 3dfbf8f; switch off until the owner turns it on), and (built on `staging` 2026-12-20 behind `CHAT_V2_ENABLED`, on for the staging service only) every `/chat/*` endpoint of the rebuilt Ask AI chatbot (see "Ask AI chatbot (rebuild)" below).
- `get_current_user_optional` — same verification, but returns `"anonymous"` instead of raising when no token is present. Used by `chatbot.py` (`/ask`, **to be superseded**, `ask-ai-chatbot.md` C21) and `sentiment.py` (`/portfolio`) so those endpoints degrade gracefully for anonymous users.

**Required behaviour (spec'd 2026-12-19, not built — `spec/capabilities/login-verification.md`, which is the authority for every detail):**
- A token is accepted only after strict verification: algorithm allowlist (ES256 against the project's published key set, selected by `kid`; HS256 only when `SUPABASE_JWT_SECRET` is configured; anything else rejected), valid signature, unexpired `exp` (10 s leeway), non-empty `sub`, `aud` = `authenticated`, `iss` = `SUPABASE_URL` + `/auth/v1`. No code path reads claims without verifying the signature.
- `get_current_user`: missing or invalid token gives `401` with a generic body. `get_current_user_optional`: a missing token is anonymous; an **invalid** token is also anonymous (never the claimed user) and a reason code is logged. Tokens, claims and secrets are never logged.
- New non-secret config `SUPABASE_URL`; temporary `AUTH_MODE` (`shadow` on staging during rollout, then removed).

**Current behaviour, until built (verified 2026-12-19):** verification checks HS256 against `SUPABASE_JWT_SECRET` only (audience check disabled) and, when that does not succeed or the secret is unset, falls back to reading claims without verifying the signature. Signatures of current Supabase tokens (which are signed with ES256) are therefore not reliably verified; verification is being made strict and fail-closed per the capability file. No endpoint shape in this file changes.

## Endpoints

### `GET /` (main.py, no prefix)
**Purpose:** Render health check.
**Response:** `{"status": "healthy"}`

### `GET /stocks/top`
**Purpose:** Ranked list of stocks by a given score/timeframe — backs the Discover screen.

`liquid=true` (default false; the mobile home screen sends it) leaves out thinly traded stocks, the same rule as the chat's ranked list (`services/liquidity.py`, owner decision 2026-12-21). Search's full score map does not send it. **ETFs are left out too** (owner 2026-12-22: the home list shows company stocks only; `symbol_mapping.instrument_type = 'etf'`). The chat's ranked list is unchanged.
**Query params:** `score_type` (`overall`\|`technical`\|`safety`\|`sentiment`, required), `timeframe` (`short`\|`medium`\|`long`, required), `limit` (default 10)
**Response:** `[{"symbol": str, "score": float, "sector": str}]`
**Error cases:** `400` invalid score_type/timeframe combination.
**Notes:** excludes `"Not Available"` rows when `score_type=sentiment`. For `timeframe=short`, a stock whose short sentiment is the stored medium-value fallback is included like any other (`spec/capabilities/daily-batch-data-refresh.md` rule 12).
**Legacy for the Home list (2027-01-02, `probability-scores.md` rule 73):** unchanged in every way and kept working for app versions that still call it for Home; the new Home list reads `GET /stocks/top-ranked` below. Search's score map (`limit=5000`, no `liquid`) keeps using it.

### `GET /stocks/top-ranked` (no auth; owner 2027-01-02, `probability-scores.md` rule 73; spec'd, building on staging 2027-01-02)
**Purpose:** the Home top 10 for one period: the 10 best-ranked stocks of the latest probability run, in rise-level order. Picking and ordering rules: `probability-scores.md` rule 73b-c (not restated here).
**Query params:** `timeframe` (`short`\|`medium`\|`long`, required). Validated like `GET /stocks/top` (`Query(..., regex="^(short|medium|long)$")`), so a missing or bad value gets FastAPI's `422`. No `limit`, no filter parameters.
**One timeframe per call, why:** Home already loads, caches and warms each period separately (`index.tsx` loads the shown period first, then the other two quietly), and `GET /stocks/top` is per timeframe too, so the app's list code, its per-period cache and the "never show another period's rows" rule stay as they are; each answer is small and is cached on the server per timeframe.
**Response `200`:**
```json
{
  "timeframe": "medium",
  "horizon_days": 30,
  "score_date": "2027-01-01",
  "mv_conf": 60,
  "rank_total": 1857,
  "items": [
    {"symbol": "ABC", "name": "Abc Limited", "score_rank": 4, "base_close": 1234.55, "up_pct": 4.2, "up_price": 1286.40, "mv_conf": 60}
  ]
}
```
| Field | Type | Meaning |
|---|---|---|
| `timeframe` | string | echo of the request |
| `horizon_days` | integer \| null | the rows' `horizon_days` (10 / 30 / 126); null when there are no rows |
| `score_date` | ISO date \| null | the latest `score_date` of that timeframe's rows; null when there are no rows |
| `mv_conf` | integer \| null | the `mv_conf` every item shares; null when items differ or there are no items (rule 73e) |
| `rank_total` | integer \| null | added 2027-01-02 (rule 73h, additive): `MAX(stock_probability_daily.rank_total)` over that timeframe's rows on `score_date` (every row of one run stores the same count; MAX only makes the value deterministic). Not reduced by the limited-history or liquidity filters (it is how many stocks were ranked that day). Null when the timeframe has no rows or every row's `rank_total` is null. Returned as stored, not rounded: the app rounds it for the "How this list works" text (`spec/ui.md` -> Home) |
| `items` | array, 0 to 10, in display order | already ordered (rule 73c); the app does not re-sort |
| `items[].symbol` | string | ticker |
| `items[].name` | string \| null | `symbol_mapping.company_name` (null before the name sync; the app then shows the ticker only) |
| `items[].score_rank` | integer | the stored rank; **exposed for ordering checks and tests only; the tile must not show it** |
| `items[].base_close` | number \| null | rule 72b: the stored daily close on `score_date`, 2 decimals; null with no candle that day |
| `items[].up_pct` | number \| null | the stored `mv_up_pct` (non-negative, one decimal) |
| `items[].up_price` | number \| null | `probability_levels.levels(base_close, mv_up_pct, mv_dn_pct)[0]` (rule 72c, the same function as `GET /stocks/{symbol}/probability`); null when `base_close` or `up_pct` is null |
| `items[].mv_conf` | integer \| null | the row's stored `mv_conf` |
No fall level, came-true number, score or confidence field is returned (the tile shows none).
**Empty:** no rows for the timeframe, or none left after the filters, gives `200` with `items: []` (and `score_date`, `horizon_days`, `mv_conf`, `rank_total` null when there are no rows at all; with rows but none passing the filters, `score_date`, `horizon_days` and `rank_total` are still filled and `mv_conf` is null); never `404`.
**Reads:** one SQL statement per uncached request (no N+1): the latest `score_date` of the timeframe as a sub-query; `MAX(rank_total)` over that date's rows of the timeframe, as a scalar sub-query on the same latest-date sub-query, in the same statement; the candidate rows of that date and timeframe with `limited_history = false`, best `score_rank` first; the liquidity check on those candidates in the same statement (the rule of `services/liquidity.py`: median close x volume over the last `LIQUIDITY_DAYS` daily candles at or above `LIQUIDITY_FLOOR_RS`, at least 20 candles), over a bounded candidate set (the 50 best-ranked; if fewer than 10 of those pass, fewer than 10 items are returned); the base close (`probability_levels.base_close_column`) and `symbol_mapping.company_name` joined in. Batch-owned tables only; writes nothing. Request-time work: the rule 72c level arithmetic and that liquidity filter, nothing else.
**Caching:** the answer is kept in server memory for 10 minutes per timeframe (an empty answer for 1 minute), like `GET /stocks/{symbol}/probability`. Weak `ETag` and `Cache-Control: private, no-cache` from the shared middleware (the path starts with `/stocks/`, see "ETag on read endpoints" below); a matching `If-None-Match` gets an empty `304`.
**Route order note:** a one-segment path; it does not collide with the `/{symbol}/…` routes.

### `GET /stocks/search`
**Purpose:** Server-side search — the web path and the mobile app's degraded fallback. **Not** the primary mobile path since 2026-11-28 (mobile matches on-device against `GET /stocks/search-index`; `spec/capabilities/stock-search.md`).
**Query params:** `q` (min length 2, required), `timeframe` (required) — unchanged
**Response:** `[{"symbol": str, "overall_score": float, "company_name": str|null}]` (top 10). `company_name` is **additive** (2026-11-28; built, verified, pending deploy); existing fields unchanged.
**Matching (changed 2026-11-28; built, verified, pending deploy):** case-insensitive `ILIKE '%q%'` on `stock_scores.stock_symbol` OR `symbol_mapping.company_name` OR `symbol_mapping.aliases` (JSON text), via a left join `stock_scores` -> `symbol_mapping` on `stock_symbol`; rows whose symbol starts with `q` first, then `overall_score_<timeframe>` descending (nulls last). Still substring-only and typo-intolerant — typo tolerance server-side is the later `pg_trgm` option. A request that matched before still matches.

### `GET /stocks/search-index` (no auth — spec'd 2026-11-28; built, verified, pending deploy + first name sync)
**Purpose:** The compact, static name index the mobile app caches on-device for instant local search (`spec/capabilities/stock-search.md`). Plain read of `symbol_mapping` — **no `stock_scores` read, no computation**.
**Query params:** none.
**Response `200`:** `{"schema": 1, "items": [[symbol, company_name|null, aliases, tier, priority], ...]}` — every `symbol_mapping` row, sorted by `symbol`; `aliases` is a (possibly empty) array parsed from `symbol_mapping.aliases` (a malformed value is treated as empty and logged); `tier` is `symbol_mapping.news_tier` (1/2/3); `priority` is an integer (default 0, higher ranks first among equal match tiers on the device) read from the checked-in `config/stock_aliases.json` (static config, e.g. TMPV 1, TMCV 0), per symbol. The 5th element is optional for clients: a 4-element tuple means priority 0. Tuple arrays rather than objects to keep the payload small (~150 KB uncompressed for ~2,440 rows; app-wide gzip is deliberately not enabled because it could interfere with the chatbot's streamed response).
**Caching:** `ETag` = quoted SHA-1 of the response body (stable because rows and aliases are sorted); `Cache-Control: public, max-age=3600, stale-while-revalidate=86400`. A request with a matching `If-None-Match` returns `304` with an empty body. The handler may keep the serialized body in a process-local cache for up to 5 minutes.
**Error cases:** `500` if the `company_name`/`aliases` DDL (`spec/data.md` -> Stock Search) has not been applied (it is applied to Supabase as of 2026-11-28). Until `scripts.sync_company_names` has run once, every `company_name` is `null` and aliases are empty.

### `GET /stocks/{symbol}/score`
**Purpose:** Full score breakdown for one stock — backs StockDetail.
**Query params:** `timeframe` (required)
**Response:** `{"symbol", "timeframe", "overall", "technical", "safety", "sentiment", "last_updated", "safety_as_of", "sentiment_available"}`
- `safety_as_of` (added 2026-11-28, additive): ISO datetime = `stock_fundamentals.updated_at` — when the stock's fundamentals were last genuinely refreshed. `null` if the stock has no `stock_fundamentals` row or its `safety_components` is NULL (no real refresh yet; the Safety score is then a carried-forward/neutral value). Safety is recombined daily with fresh price-driven indicators, so `last_updated` (daily) and `safety_as_of` (up to ~90 days old) intentionally differ.
- `sentiment_available` (added 2026-11-28, additive): `true` iff the requested timeframe's `sentiment` value is not `"Not Available"` (e.g. tier-3 stocks, which get no news checks, or no articles in the window).
- **Short-timeframe fallback (decided 2026-11-28):** for `timeframe=short`, `sentiment` may be the batch's medium (15-day-window) value when no article fell in the last 3 days (`spec/capabilities/daily-batch-data-refresh.md` rule 12); `sentiment_available` is then `true`. **No `sentiment_short_is_fallback` field is exposed.** Knowing it would need a new nullable `stock_scores` column set by the batch (it cannot be derived at request time without re-reading `stock_news` and recomputing, which is forbidden), and there is no user-facing need: the UI shows only a plain-language label for the sentiment pillar (`spec/ui.md`), never article age, and the stored value is a legitimate score on the same -100..100 scale. Additive-only, so it can be added later with a DDL + one field if a real need appears (open question in the spec change summary).
- Both are plain reads of stored values; no request-time computation. All pre-existing fields are unchanged — no breaking change, `apps/mobile` needs no change.
- **2027-01-02 (`probability-scores.md` rule 73a):** unchanged; still returns `overall`, `technical` and `safety`. The mobile stock page now shows only `sentiment` from it (the other scores are hidden there for now); Ask AI and older app versions still use every field.
**Error cases:** `404` if symbol not found.

### `POST /portfolio/holdings` (auth required)
**Purpose:** Add a holding.
**Request:** `{stock_symbol, quantity, avg_price, purchase_date, intended_holding_period}`
**Response:** `201` + the created holding (id, user_id, status="held", ...)
**Error cases:** `400` if `stock_symbol` isn't in `SymbolMapping`.

### `GET /portfolio/holdings` (auth required)
**Purpose:** List the user's holdings.
**Query params:** `status_filter` (optional — `held`\|`sold`)
**Response:** list of holdings, newest first.

### `PATCH /portfolio/holdings/{holding_id}` (auth required)
**Purpose:** Partial update to a holding (quantity/avg_price/purchase_date/intended_holding_period).
**Error cases:** `404` if not found or not owned by the caller; `400` if `quantity` or `avg_price` is sent as null.
**Ask AI "add this trade" (2026-12-20, D9, `ask-ai-chatbot.md` rule 21f):** saving a closed trade from chat (a holding plus its sale in one confirmation, atomic) adds no REST endpoint and changes no behaviour of the `/portfolio` routes below; it is a chat action through `POST /chat/confirm`.
**Implementation note:** the holding and alert write routes are thin wrappers over the shared functions in `apps/api/services/portfolio_actions.py`, which the Ask AI actions also call (`ask-ai-chatbot.md` rule 22), so behaviour is identical on both paths, except the stricter chat-only validation (`ask-ai-chatbot.md` rule 21c) and the sell endpoint below, which keeps its own looser checks.

### `DELETE /portfolio/holdings/{holding_id}` (auth required)
**Purpose:** Remove a holding.
**Response:** `204`
**Error cases:** `404` if not found or not owned.

### `POST /portfolio/holdings/{holding_id}/sell` (auth required)
**Purpose:** Record a full or partial sell.
**Request:** `{sold_quantity, sold_price, sold_date}`
**Response:** list of 1 (full sell) or 2 (partial — original row closed, remainder split into a new `held` row) holdings.
**Error cases:** `400` if `sold_quantity` exceeds held quantity, unchanged by the Ask AI build (a `sold_price` of 0 is still accepted here). The stricter sale checks (price above 0, date not in the future, date not before the purchase date, quantity at most the held quantity) apply to the Ask AI chat path only (`ask-ai-chatbot.md` rule 21c); `404` if no matching held position.

### `GET /portfolio/health` (auth required)
**Purpose:** Weighted portfolio health — backs Portfolio Health screen (Feature 3).
**Query params:** `timeframe` (required)
**Response:** `PortfolioHealthResponse` — overall/technical/safety/sentiment scores (weighted by position size), green/red split scores, HHI-based diversification score, sector breakdown, per-holding detail sorted worst-to-best.
**Error cases:** `400` invalid timeframe. Empty portfolio returns all-zero response, not an error.

### `POST /portfolio/health/bottleneck-report` (auth required)
**Purpose:** LLM-generated narrative report naming the worst-performing holdings. **Decided 2026-12-19: the former "one-time exception" to the no-buy/sell rule is removed; buy, sell, avoid and invest wording is not allowed anywhere. The report is rewritten in descriptive wording (what is weak and why, what to watch; no instruction to buy, sell, exit or add): built on staging 2026-12-27 (not on main); production on `main` still runs the old hold/sell prompt until the staging-to-main PR ships (`spec/capabilities/portfolio-health.md` H5).**
**Status note (2026-12-27):** `routers/health.py` on `staging` holds the descriptive `BOTTLENECK_SYSTEM_PROMPT` and runs the `services/banned_wording` check on every report; a failing report is regenerated once with the fallback model, then replaced by a fixed descriptive text built from the scores (H5). The mobile app now calls the correct path `POST /portfolio/health/bottleneck-report` from the Health screen (`spec/ui.md`).
**Request:** `{timeframe}`
**Response:** `{"report": str}`
**External call:** Groq (`openai/gpt-oss-120b`, falls back to `openai/gpt-oss-20b` on failure).
**Error cases:** `500` if `GROQ_API_KEY` unset or the LLM call fails after fallback.

### `GET /analyzer/impulse` (auth required)
**Purpose:** Impulse-trading cost analysis over the user's own historical sold trades (Feature 6).
**Response:** `{"total_cost", "monthly_costs": {YYYY-MM: cost}, "trades": [...]}`
**Logic:** for each losing sold trade, compares actual buy/sell timing against the nearest date where the historical technical score was ≥80 (good buy) / ≤-80 (good sell), computes a counterfactual profit at equal capital deployed, and reports the rupee cost of the gap. Only losing trades are evaluated; trades missing historical score data are skipped.

### `POST /analyzer/custom-impulse` (auth required since 2026-12-25)
**Purpose:** Same impulse analysis for arbitrary user-submitted trades — the "Custom Trade Analyzer" (not limited to the user's real portfolio).
**Request:** `{trades: [{stock_symbol, buy_price, buy_date, sell_price, sell_date, quantity, intended_holding_period?}]}`
**Response:** same shape as `/analyzer/impulse`, but includes non-losing trades too (`is_impulse: false, rupee_cost: 0.0` when buy+sell timing was already good).
**Additions (2026-12-27, built on staging 2026-12-27 (not on main); rules in `spec/capabilities/impulse-analyzer.md` rules I1-I6; additive for the response):**
- Every trade object (both endpoints) gains `input_symbol` (the symbol as entered or stored), `bucket` (`short` \| `medium` \| `long`, the one the rule used) and `zero_cost_reason` (`null` when `rupee_cost > 0`; else `"matched_rule"` \| `"no_rule_date"` \| `"rule_dates_not_better"`). `stock_symbol` stays the resolved symbol. The buy-right and sell-right case now also returns `actual` and `counterfactual` (equal to `actual`), so every trade object has the same shape.
- **New `422` for custom trades only** (before any trade is evaluated): `{"detail": {"code": "not_trading_day", "trade": <1-based index>, "field": "buy_date" | "sell_date", "date": "YYYY-MM-DD", "previous_trading_day": "YYYY-MM-DD" | null, "next_trading_day": "YYYY-MM-DD" | null, "message": "<plain sentence>"}}` when a date is a Saturday or Sunday, has no stored NSE daily candle for that (resolved) symbol, or is after the newest stored candle; and `{"detail": {"code": "sell_before_buy", "trade": n, "message": "The sale date is before the purchase date."}}`. Messages are listed in the capability file.

**Note (owner 2026-12-25):** needs a signed-in user (`auth.get_current_user`, 401 without a token), takes at most 100 trades a call (422 above), and at most 20 calls per user in 10 minutes (429 "Too many trade checks in a short time. Please try again in a few minutes.", kept in the server process). Previously unauthenticated (the tracked gap, now closed).

**All endpoints (2026-12-25):** answers of 1 KB or more are gzip-compressed when the client asks for it (`services/compression.py`, outside the ETag check); the live-streamed chat routes (`/chat`, `/chatbot`) are never compressed.

### `DELETE /account` (auth required — built on staging 2026-12-27, not on main; needs `SUPABASE_SERVICE_ROLE_KEY` set)
**Purpose:** Delete the caller's account: all their data and their login (`spec/capabilities/account-deletion.md`, the authority for every rule). Served whether or not `CHAT_V2_ENABLED` is on.
**Request:** `{"confirm": "DELETE"}` (exactly; anything else, or a body with `user_id`, is `422`).
**Response:** `204` with no body, after the data deletion has committed and the Supabase login is deleted. Idempotent: a repeat call returns `204` and changes nothing more.
**Error cases** (as built in `apps/api/routers/account.py`):
| Status | Body | When |
|---|---|---|
| `401` | FastAPI's `{"detail": ...}` from `auth.get_current_user` | no or invalid token |
| `422` | FastAPI's validation body `{"detail": [...]}` | body is not exactly `{"confirm": "DELETE"}`, or has any other field (for example `user_id`) |
| `503` | `{"code": "not_configured", "message": "Account deletion is not available right now. Nothing was changed. Please try again later."}` | `SUPABASE_SERVICE_ROLE_KEY` or `SUPABASE_URL` is missing; checked first, nothing is deleted |
| `409` | `{"code": "thread_busy", "message": "Ask AI is still answering. Wait for it to finish, then try again."}` | a chat turn is running (only checked while `CHAT_V2_ENABLED` is on) |
| `500` | `{"code": "internal", "message": "We could not delete your account. Nothing was changed. Please try again."}` | the database step (or the checkpoint removal before it, or the thread lookup or lock) failed |
| `502` | `{"code": "login_not_deleted", "message": "Your data is deleted, but we could not close your login. Please try again."}` | the data is deleted but the login could not be deleted (a repeat call finishes it) |

The `503`, `409`, `500` and `502` bodies are `{"code", "message"}`, **not** FastAPI's `{"detail": ...}` shape. The app shows the `message` sentence (it also reads a `detail` string); for the `422` list it shows its own fixed sentence instead of the raw body.
**Configuration:** `SUPABASE_SERVICE_ROLE_KEY` (**secret**, API services only) is declared in `render.yaml` with `sync: false` and listed in `harness/rules/secret-hygiene.md`; **the owner must set its value in the Render dashboard** (until then the endpoint returns `503`). `SUPABASE_URL` is already set in `render.yaml`.

### `POST /alerts` (auth required)
**Purpose:** Create a threshold alert.
**Request:** `{alert_type, stock_symbol?, score_type, timeframe, threshold_value, direction}`
**Error cases:** `400` if `alert_type=specific_stock` and no `stock_symbol` given; `400` for an unknown value of `alert_type`, `score_type`, `timeframe` or `direction`, and for a non-finite `threshold_value`. There is no REST endpoint to edit an alert; the Ask AI chat edits one through a service function (owner-checked; editable fields: threshold, direction, timeframe, score type; alert type and stock are not editable; a fired alert is refused with `409 alert_triggered` and never re-armed).

### `GET /alerts` (auth required)
**Purpose:** List the user's active alerts plus alerts triggered in the last 5 days.

### `DELETE /alerts/{alert_id}` (auth required)
**Error cases:** `404` if not found or not owned.

### `POST /users/push-token` (auth required)
**Purpose:** Register an Expo push token for alert notifications.
**Request:** `{expo_push_token}`
**Note:** idempotent — returns "already registered" if the token exists for that user.

### `GET /sentiment-feed/market`
**Purpose:** Latest 50 news articles across all tracked stocks — anonymous-friendly.
**Response:** list of `{id, stock_symbol, article_date, polarity, source_url, headline}` — deliberately lightweight. **Must NOT include `full_text` or `summary`** (added 2026-08-31, see `spec/data.md`'s `StockNews.full_text`/`summary`); a caller wanting an article's full body calls `GET /sentiment-feed/article/{id}` below instead. Implementation note: since this endpoint returns ORM rows without an explicit field projection, adding `full_text`/`summary` as model columns would otherwise leak them into this response by default — the handler must explicitly project only the lightweight field set (e.g. an explicit dict/schema), not `return` the raw query result as-is.

**Sentiment fix additions (2026-12-27, built on staging 2026-12-27 (not on main); rules in `spec/capabilities/sentiment-feed.md` N3, N15-N19; all additive). Until the AI scorer is switched on and stored rows are re-scored, `sentiment_label` and `relevance` are `null` on every row (`sentiment-feed.md` O-N6):**
- Every list item (`/market`, `/portfolio`, `/search`) gains `sentiment_label` (`"positive"` \| `"neutral"` \| `"negative"` \| `null`; `null` = show no label; option A, owner 2026-12-27: non-null only when `relevance` is `"subject"` and the row is at the current scorer version, so a `mentioned` row always has `null`, here and on the article endpoint) and `relevance` (`"subject"` \| `"mentioned"` \| `null` for a row not yet re-scored). `polarity` stays in the payload for old app builds but has no meaning for new clients.
- `/market` returns each story once (deduplicated by `source_url`), from `subject` rows and rows with `relevance` `null` only, and adds `other_symbols` (list, at most 2: other stocks the same story is a subject for). Still the latest 50 stories.
- `/search` (when `q` resolves to a symbol) and `/portfolio` (per held stock) return that stock's `subject` and `null` rows, plus its `mentioned` rows with `relevance: "mentioned"`; the app puts the mentioned rows under "Also mentioned". A keyword search that resolves to no symbol matches as today and deduplicates by `source_url`.
- `not_relevant` rows are never returned by any endpoint.

### `GET /sentiment-feed/freshness` (no auth — built on staging 2026-12-27, not on main)
**Purpose:** The date of the newest story, for the News screen's "Newest story: <date>" line and its paused note (`sentiment-feed.md` N19).
**Response:** `{"newest_article_date": ISO datetime | null}` = the latest `article_date` over rows whose `relevance` is `subject` or `null`. A plain read (one `max()`), no computation; weak ETag as the other read endpoints; may be kept in server memory for 10 minutes.

### `GET /sentiment-feed/portfolio` (optional auth)
**Purpose:** News for the caller's held stocks; falls back to the market feed if anonymous or no holdings (screen is never blank).
**Response:** same lightweight shape and the same `full_text`/`summary` exclusion as `/market` above.

### `GET /sentiment-feed/search`
**Purpose:** Search news by stock symbol/company name/keyword, with fuzzy symbol resolution (`resolve_symbol`).
**Query params:** `q` (required)
**Response:** same lightweight shape and the same `full_text`/`summary` exclusion as `/market` above.

### `GET /sentiment-feed/article/{id}` (no auth — added 2026-08-31)
**Purpose:** Fetch-on-tap full detail for a single article — backs the mobile in-app article reader (`spec/capabilities/sentiment-feed.md` → In-App Article Reading). Deliberately a separate endpoint rather than bundled into the list endpoints above, so list payloads stay lightweight.
**Response:** `{id, stock_symbol, article_date, polarity, source_url, headline, full_text, summary}` — `full_text`/`summary` may both be null (older row, or extraction failed at scoring time and IndianAPI supplied no summary either). **Additive 2026-12-27 (built on staging 2026-12-27, not on main):** `sentiment_label`, `relevance` (as in the list items), `also_mentioned` (symbols of this story's `mentioned` rows) and `other_symbols` (other `subject` rows). A `not_relevant` row returns `404`.
**Error cases:** `404` if no `StockNews` row exists with that `id`.

### `POST /chatbot/ask` (optional auth, streaming) — **SUPERSEDED 2026-12-19 by `/chat/stream` below; unchanged until the rebuild ships**
**Purpose:** The current Ask AI Chatbot (a two-call chain; see `spec/agent.md` section 14 for what it was).
**Request:** `{query: str, history: [{role, content}]}`
**Response:** `text/plain` streamed response (the mobile app currently waits for the whole text).
**External call:** Groq, two-node pattern (routing → tool execution → synthesis).
**Retirement (C21, closed 2026-12-19): no transition period.** The endpoint is removed in the same release in which the new chatbot replaces it and the app changes. An app build without the new chat then calls a route that no longer exists and receives `404`/`410` (the build returns `410 Gone` with `{"detail": "Ask AI has been updated. Please update the app."}` from a stub route if the owner wants a clean message; Assumed); the app shows its own plain message (`spec/ui.md`: "Ask AI is being updated. Please update the app to keep using it.") instead of a raw error, which only works for app versions that already contain that handling, so older builds will simply show their existing "Sorry, I encountered an error" message until updated. Until that release, the endpoint is unchanged. Its text-stream behaviour is not carried into the new contract: the new endpoint sends typed server-sent events, holds history on the server, and takes no `history` field.

## Ask AI chatbot (rebuild) — Stages 1, 2a, 2b and 3a built on `staging` 2026-12-20 (switch on for staging only)

**Status.** Every endpoint below exists in `apps/api` on `staging` behind the switch `CHAT_V2_ENABLED` (default off; on for the staging service only; see "Configuration" at the end of this section). The whole `/chat` family returns `404` while the switch is off, before authentication is checked. The old `POST /chatbot/ask` is unchanged and still in use (production and the shipped app); it is removed after the app update is out (C21; owner: once the new chat is built).

Design: `spec/agent.md`; behaviour: `spec/capabilities/ask-ai-chatbot.md`; log/privacy: `spec/capabilities/ask-ai-query-log.md`; tables: `spec/data.md` -> Ask AI rebuild. Path names are **Assumed** (the research fixes the behaviour and event types, not the URLs); change them here first if the owner prefers others.

**Authentication (all `/chat/*` endpoints): strict login required** through `get_current_user` (`spec/capabilities/login-verification.md`; that capability must be built first). A missing or invalid token gives `401` with `{"detail": "Not authenticated"}` and `WWW-Authenticate: Bearer`; there is no anonymous mode (`ask-ai-chatbot.md` C4). The user id is always the verified token's `sub`; no request field carries a user id. A thread, message, run, pending item or action that is not the caller's returns `404` (never `403`, so existence is not revealed).

**Notice gate.** Every endpoint that runs the agent (`/chat/stream` and `/chat/confirm`) returns `403 {"code": "notice_required", "current_notice_version": "..."}` until the caller's `user_profiles.notice_version_accepted` equals the current notice version (`PUT /chat/consent`). Read-only list/load/delete/feedback/profile/consent endpoints work without it, so a user can always delete their data. The default notice version is `draft-1` (setting `CHAT_NOTICE_VERSION`; a proposal, the real text and version need the owner and Sai Krishna, `ask-ai-query-log.md` Q2).

**Ids and bodies.** Every id (path, query or body) is normalised to a lower-case UUID; an id that is not a UUID gives `422`. A request body that contains `user_id` is rejected with `422` (the user is always the verified login).

**Endpoint summary (as built, Stages 1, 2a, 2b and 3a):**
| Endpoint | Status |
|---|---|
| `POST /chat/stream` (a reply to a pending question is sent inside it as `resume`) | built |
| `GET /chat/threads`, `GET /chat/threads/{thread_id}` | built |
| `DELETE /chat/threads/{thread_id}`, `DELETE /chat/threads` | built |
| `DELETE /chat/data` (an alias of `DELETE /chat/threads`, delete-all) | built |
| `POST /chat/feedback` | built |
| `GET /chat/profile`, `PATCH /chat/profile` | built |
| `GET /chat/consent`, `PUT /chat/consent` | built |
| `POST /chat/confirm` | built (Stage 3a) |

### `POST /chat/stream` (auth required, server-sent events)
**Purpose:** Send a message, or answer an open question, and receive the agent's progress and answer as a stream.
**Request (JSON; unknown fields are rejected with `422`):**
| Field | Type | Rules |
|---|---|---|
| `message` | string | 1-2,000 characters after trimming (`ask-ai-chatbot.md` C2); control characters stripped; required unless `resume` or `chip` is given; must not be given together with `resume` or `chip` |
| `thread_id` | UUID | optional; omitted starts a new thread; must belong to the caller |
| `client_message_id` | UUID | required; one per user message; a repeat of an already-answered id replays the stored answer and runs nothing twice. This covers replies to an open question too (`resume`, or a message typed while a card is open): the reply is stored as its own user message under its id (2026-12-21) |
| `resume` | object `{pending_id: UUID, option_id?: string, text?: string (max 2,000)}` | answers an open `choices` question (exactly one of `option_id`/`text`); a `confirm` card is answered at `/chat/confirm`, not here |
| `blocks_v` | integer, optional | **v3 (below).** `1` declares that the client renders `blocks` and `chips`; absent means an older client (plain-text answer) |
| `chip` | object `{message_id: UUID, chip_id: string}`, optional | **v3 (below).** A tap on an answer chip; exactly one of `message`, `resume`, `chip` per request |

There is no `history` field: history is held on the server.
**Response `200`:** `Content-Type: text/event-stream`, `Cache-Control: no-cache`, `X-Accel-Buffering: no`, headers `X-Thread-Id` and `X-Run-Id`. Each event is `event: <type>` + `data: <json>` + blank line; every payload has an increasing integer `seq`. A comment line `: keepalive` is sent about every 15 seconds while the agent works (not an event). **App-wide response compression must stay off** for this route so events are not buffered (`GET /stocks/search-index` note).

**Event types (the closed set; v3 adds `blocks` and `chips`, and an optional `part` on `token`, see "Answer experience v3" below):**
| Event | Payload | When |
|---|---|---|
| `tool_status` | `{seq, step, label, state}` — `label` is plain text ("Checking the latest price..."), `state` is `started` \| `done` \| `failed` | before and after each tool/fallback, so the app can show live status lines while the answer is being verified |
| `token` | `{seq, text}` — a piece of the **already verified** answer (markdown) | after `verify` passes (or the safe template is chosen); never before (`spec/agent.md` section 10, C8) |
| `choices` | `{seq, pending_id, kind, prompt, options: [{id, label, sublabel?}], allow_free_text, expires_at}` — `kind` is `stock` \| `holding` \| `trade` \| `option` | the agent paused for a missing slot or ambiguity; the stream then ends with `done` |
| `confirm` | `{seq, pending_id, action_id, confirmation_token, summary, fields: [{label, value}], expires_at}` | an action was proposed; the stream then ends with `done`; answered at `/chat/confirm` |
| `done` | `{seq, run_id, thread_id, message_id, outcome, data_as_of}` — `outcome` is a `chat_runs.outcome` value; `data_as_of` is the oldest as-of date among the facts the answer used (a label for the UI, not a second copy of the answer) | exactly once, last, on every normal end |
| `error` | `{seq, code, message, retryable}` — plain-language `message` | exactly once, last, instead of `done`, when the run cannot continue |

**Valid event orders:** `tool_status* token+ done` (answer) \| `tool_status* choices done` (question) \| `tool_status* confirm done` (action proposed) \| `... error`. Exactly one terminal event (`done` or `error`). A run that falls back to the safe template or to listing facts is still an answer (`token+ done`, `outcome` `partial`), not an `error`.

**Error codes (`error` event, and the matching HTTP status when the failure happens before the stream starts):**
| Code | HTTP before stream | Meaning |
|---|---|---|
| `unauthenticated` | `401` | no or invalid token |
| `notice_required` | `403` | notice not accepted |
| `thread_not_found` | `404` | not the caller's / does not exist |
| `thread_busy` | `409` | the thread already has a run in progress (also returned by `DELETE` on that thread or on delete-all while a turn is running) |
| `invalid_request` | `422` (`413` if the body exceeds a hard size cap, proposal 16 KB) | bad shape, length, unknown field, a body `user_id`, a bad id (not a UUID) or a bad cursor |
| `rate_limited` | `429` + `Retry-After`, body `{code, scope: "user_minute" \| "user_hour" \| "user_day" \| "ip_hour" \| "ai_budget", retry_after_seconds}` | a limit in the table below |
| `pending_expired` | `410` | the open question or card is older than 15 minutes, or already used |
| `not_configured` | `503` | a required server setting is missing; the message names no setting or variable |
| `timeout` | - | the turn deadline passed with nothing safe to show |
| `provider_unavailable` | - | every model failed and no facts could be listed |
| `internal` | `500` | unexpected failure; no stack trace or internals in the message |

**Other statuses of the family, as built:** `404` for **every** `/chat` route while `CHAT_V2_ENABLED` is off (decided before authentication, so an unauthenticated caller also sees `404`); `404` for a thread, message or pending item that is not the caller's. `DELETE /chat/threads/{id}` returns `204` for an orphan id (below).

**Rate limits (starting values, Open Decision C2 for the first three; counted in Render Key Value, `spec/architecture.md`).** The values marked **proposal** were chosen by the builders as placeholders and are to be tuned on real use; the owner has not confirmed them:
| Scope (`scope` value) | Limit | Status |
|---|---|---|
| per user, turns (`user_hour`, `user_day`) | 20 per hour, 100 per day | C2, owner-accepted |
| per IP, turns (`ip_hour`) | 60 per hour | C2, owner-accepted |
| per user write endpoints (feedback, profile, consent, delete) and `/chat/stream` attempts (`user_minute`) | 30 per minute | **proposal** |
| read endpoints (`GET /chat/threads*`, `GET /chat/profile`, `GET /chat/consent`) (`user_minute`) | 60 per minute per user | **proposal** |
| per user daily AI budget (`ai_budget`) | 0.50 USD per user per day, a placeholder: there is no price table yet, so `chat_runs.cost_usd` stays NULL and the budget cannot trip until costs are recorded | **proposal** |
| per user live IndianAPI fetches | 3 per day soft cap, plus a global soft cap of 4 per hour and the chat lane's 950 calls per 30-day cycle (`spec/architecture.md`); live news is built (Stage 2b) | C2 |
| per user action proposals (`CHAT_ACTION_PROPOSALS_PER_HOUR`) | 20 per hour | **proposal** (placeholder) |

A gate check that fails after the rate-limit step (for example the notice check, an unconfigured server, or a busy thread) **still counts** against the turn limits (proposal). A `429` carries a `Retry-After` header.

### `POST /chat/confirm` (auth required, server-sent events) — built (Stage 3a)
**Purpose:** Answer a `confirm` card by a tap: execute or cancel the proposed action. A typed "yes" is the other way to confirm (C16, closed): it is sent as an ordinary `/chat/stream` message and the agent treats it as a confirmation only under the safeguards in `ask-ai-chatbot.md` rules 21a-21b (the single live proposal of that thread, within 15 minutes, exactly "yes" or "confirm"); this endpoint records `confirmed_via = tapped`, the typed path records `typed`. There is no `via` field in the request.
**Request:** `{thread_id: UUID, pending_id: UUID, action_id: UUID, confirmation_token: string, decision: "confirm" | "cancel"}`. The token is delivered only in the `confirm` SSE event; only its SHA-256 hash is stored and the comparison is constant-time. The action's idempotency key equals the proposal's `pending_id`.
**Response `200`:** the same event stream as `/chat/stream` (`tool_status`, a short result sentence as `token`, `done`; or `error`). The action runs at most once (idempotency key); a repeat returns the stored result without re-executing. The card itself is stored as a `chat_messages` row of kind `confirm`.
**Error cases:** `404` wrong owner, thread or pending id; `410 pending_expired` (a bad token, older than 15 minutes, or already used); `422` bad shape; `429`.
**Typed replies to a live card (via `/chat/stream`):** "no" or "cancel" cancels the card and replies "OK, nothing was changed."; any other typed text drops the card and is processed as a new message.
**Known limit:** the token is not stored, so a card cannot be tapped again after an app restart (typing yes still works while the proposal is live); a re-issue endpoint is an open item.

### `GET /chat/threads` (auth required)
**Purpose:** List the caller's threads, newest activity first.
**Query params:** `limit` (default 20, max 50), `cursor` (opaque, from `next_cursor`).
**Response `200`:** `{threads: [{id, title, last_active_at, has_pending}], next_cursor | null}`.

### `GET /chat/threads/{thread_id}` (auth required)
**Purpose:** Load a thread's history when the app opens it.
**Query params:** `limit` (default 50, max 100), `before` (message cursor for older pages).
**Response `200`:** `{id, title, messages: [{id, role, kind, content, payload, created_at, feedback: "up"|"down"|null}], pending: {pending_id, kind, expires_at} | null, next_before | null}`. A `pending` whose time has passed is returned as `null`. `kind` is `text`, `choices` or `confirm`; for the last two `payload` carries what the app needs to re-render the card.
**Error cases:** `404`.

### `DELETE /chat/threads/{thread_id}` (auth required), `DELETE /chat/threads` and `DELETE /chat/data` (alias of `DELETE /chat/threads`)
**Purpose:** Delete-my-chat: one thread, or all of the caller's data (`ask-ai-query-log.md` rule 9; owner confirmed 2026-12-20). Removes the chats, their messages, the feedback content, summary, entity memory and checkpoints, and **redacts** the matching `chat_runs` rows: `query_text`, `answer_text`, `entities`, `interrupt` and `gaps` are nulled, `user_id` and `thread_id` are set NULL and `content_deleted_at` is set. A counts-only pseudonymous row remains (its legal status is an open question, `ask-ai-query-log.md` Q6). The user's `chat_actions` rows keep the audit row but have `params`, `summary` and `result` nulled (Stage 3a default, pending owner and legal confirmation, `ask-ai-query-log.md` Q1). The notice and consent record in `user_profiles` is **kept** (proof of consent). Takes effect immediately.
**Failed first turns:** a turn that failed before its thread was created leaves a `chat_runs` row with `thread_id` set and no `chat_threads` row (an orphan id). Delete-all covers these rows. `DELETE /chat/threads/{id}` for such an orphan id (a run of the caller's with no thread row) redacts it and returns `204`.
**Response:** `204`, returned only after the deletion has committed. **Error cases:** `404` (single thread not the caller's and no run of the caller's with that id); `409 thread_busy` if a turn is running on the thread (single) or on any of the caller's threads (delete-all). Idempotency: a second delete of the same thread is `404`.
**Delete-account:** built on staging 2026-12-27 (not on main): `DELETE /account` above reuses this deletion and removes more (`account-deletion.md`).

### `POST /chat/feedback` (auth required)
**Purpose:** Thumbs up or down on an assistant message.
**Request:** `{message_id: UUID, rating: "up" | "down", reason_code?: string, reason_text?: string (max 500)}`. `reason_code` is a closed set (Assumed: `wrong_info`, `unclear`, `missing_data`, `too_long`, `other`); `reason_text` is scrubbed before storage.
**Response:** `200 {ok: true}`. One rating per user per message (a repeat updates it). **Error cases:** `404` (message not the caller's or not an assistant message); `422`. **When the query log is off** (`CHAT_QUERY_LOG_ENABLED` off): the rating and reason code are stored and `reason_text` is dropped (not stored).

### `GET /chat/profile`, `PATCH /chat/profile` (auth required)
**Purpose:** Show and edit what the agent remembers about the user's preferences.
**`GET` response:** `{usual_horizon: "short"|"medium"|"long"|null, risk_comfort: "low"|"moderate"|"high"|null, watchlist: [symbol], language: "en", setting_sources: {...}}`.
**`PATCH` request:** any subset of `usual_horizon`, `risk_comfort`, `watchlist` (each symbol must exist in `symbol_mapping`; max 50, Assumed), `language` (only `en` in v1). A value set here is recorded with source `user_edited`; a value the agent wrote from a first-person statement in chat carries source `stated_in_chat` (questions and hypotheticals write nothing; no confirmation card, `ask-ai-chatbot.md` rule 27).

### `GET /chat/consent`, `PUT /chat/consent` (auth required)
**Purpose:** The notice and the separate consent for improvement use (`ask-ai-query-log.md`).
**`GET` response:** `{current_notice_version, notice_version_accepted | null, improvement_consent: bool, improvement_consent_version | null}`.
**`PUT` request:** `{accept_notice_version?: string, improvement_consent?: bool}`. `accept_notice_version` must equal the current version; `improvement_consent` may be set or withdrawn at any time and is independent of the notice. Each change stores the version and time; withdrawing also updates the caller's retained runs (`ask-ai-query-log.md` rule 8).
**Response:** `200` with the same shape as `GET`. **Error cases:** `422` if the version is not the current one.

### Resume and typed replies (inside `POST /chat/stream`)
A reply to a pending question is sent as `resume` in `/chat/stream`; there is no separate resume endpoint. A typed reply to a pending question (`resume.text`) is stored only as part of the run; it is **not** stored as its own `chat_messages` row.

### Answer experience v3: blocks, chips and the part field (D15-D19; spec'd 2026-12-20, not built; field and event names are builders' proposals, C38)

Design: `spec/agent.md` section 15; behaviour: `spec/capabilities/ask-ai-chatbot.md` rules 10j-10p and section E2; screen: `spec/ui.md` -> "Ask AI answer experience v3". Everything here is **additive**: a client that sends nothing new gets the old stream.

**Request additions (`POST /chat/stream`).** `blocks_v: 1` (optional) and `chip: {message_id, chip_id}` (optional), as in the request table. A `chip` request is validated against the **caller's own stored assistant message**: the message must belong to the caller and the thread, and `chip_id` must be one of that message's `payload.chips`; otherwise `404` (never `403`). The server runs the stored intent and records the chip's label as the user message; no client text is used. A chip counts as a turn for the rate limits. `message`, `resume` and `chip` are mutually exclusive (`422` otherwise).

**New and changed events (only sent to a client that declared `blocks_v: 1`, except the `part` field which is harmless to every client):**
| Event | Payload | When |
|---|---|---|
| `token` (changed) | `{seq, text, part?: "summary" \| "meaning"}`: `summary` carries the summary and the fixed not-advice line, `meaning` carries the "what these mean" section and the limits line | after `verify`, as before (the text is already verified) |
| `blocks` (new) | `{seq, blocks: [{id, type, v, title, caption, as_of \| null, status, data, text, a11y}]}` at most 8 per answer; types `score_strip`, `driver_list`, `price_card`, `ranked_list`, `compare_grid`, `holdings_list`, `trade_card`, `news_list`, `fact_list` (`spark_line` is reserved, never sent until adjusted price history exists); the `data` contract of each type is `spec/agent.md` 15.3 | once, between the summary `token` events and the meaning `token` events; absent when the answer has no numbers (education without bands, fixed messages) |
| `chips` (new) | `{seq, chips: [{id, label, kind}]}` at most 4 (`kind`: `deeper`, `explain_term`, `alert`, `compare`, `next`); the stored intent is not sent to the client | once, after the meaning text and before `done`; absent on errors, rate limits, refusals, question cards, confirmation cards and out-of-scope answers |

**Valid event orders (v3, capable client):** `tool_status* token(part=summary)+ blocks? token(part=meaning)* chips? done` (answer), plus the unchanged question, action and error orders. Exactly one terminal `done` or `error` still holds; `blocks` and `chips` never follow `done`. A run on the safe template is the same order (a code-built summary, `outcome` `partial`).

**Client reading of the parts (apps/mobile, V3-1).** The wire has no separate field for the not-advice line or the limits line, so the client splits them off the **end** of the concatenated `summary` part (a final paragraph or sentence of the form "This is analysis ... not trade advice.") and the **end** of the `meaning` part (its last paragraph when that paragraph is not a list item). A server that wants them recognised must keep them in that position; history carries them separately (`payload.prose.advice`, `payload.prose.limits`) and needs no splitting.

**As built (V3-1, 2026-12-21), differences from the text above, all additive:** (1) `POST /chat/confirm` also accepts an optional `blocks_v: 1`; a tapped Confirm of an add-this-trade save then streams a `chips` event with one chip `{id: "analyse_trade", label: "Analyse this trade", kind: "next"}` after the result sentence (the plain "Ask me to analyse this trade whenever you like." sentence is dropped for such a client), and the result message is stored with the chip so a tap on it (`/chat/stream`, `chip: {message_id: <done.message_id>, chip_id: "analyse_trade"}`) reviews exactly the saved rows. (2) Each score cell in a block carries `score_text` (the score formatted once, one decimal) beside `score`; a missing score has `band_label` "No score yet", a 'Not Available' sentiment "Not available", a held-back one "Under review". (3) Dates inside block `data` and the envelope `as_of` are ISO `YYYY-MM-DD`; the client formats them ("18 Dec 2026"); `text` and `a11y` already carry the formatted date. (4) `price_card` for the Nifty 50 has `currency: null` and `unit: "points"`. (5) `driver_list` rows are the three pillars (technical, safety, sentiment); technical-cell and safety-component rows are V3-3. (6) `trade_card.impulse` also carries `avoidable_cost` (formatted rupee text or null); `range.low/high` are null (high and low prices never become facts). (8) **Closed 2026-12-21:** the middle band word is **Okayish** (labels Weak / Okayish / Strong); a cell with no band carries the server's `band_label` verbatim ("No score yet", "Not available", "Under review") and the client shows it as is; trade `direction` is `gain` / `loss` / `flat` and price `direction` is `up` / `down` / `flat` on both sides; the band is read on the one-decimal score that is shown (39.96 shows 40.0 and is Okayish; 65.04 and 65.05 show 65.0 and are Okayish; 65.1 is Strong); with three or four stocks the compare answer is the `compare_grid` alone (a `score_strip` per stock only for exactly two). (7) The stored payload also holds `chip_intents` server-side; `GET /chat/threads/{id}` and replays remove it before the payload is returned.

**Older clients (no `blocks_v`).** No `blocks` and no `chips` event. The `token` stream carries, in order: the summary and the not-advice line, then each block's plain-text fallback (`text`, one line per row, numbers included, no table), then the meaning section and limits line, then a plain line "You can also ask: ..." naming the chips. The answer is complete and readable with no new client code.

**`data_as_of`** in `done` is unchanged (the oldest as-of date among the facts used). Each block also carries its own `as_of`.

**History.** `GET /chat/threads/{thread_id}` already returns `payload` for every message. For an assistant answer of v3, `kind` stays `text`, `content` is the **complete plain version** (the old-client text above), and `payload` is `{v: 3, prose: {summary, advice, meaning, limits}, blocks: [...], chips: [{id, label, kind}], workflow, depth ("default" \| "deep"), data_as_of}` (no table change, `spec/data.md`). A client that knows blocks renders `payload`; a client that does not renders `content`. The payload is stored whole (a typical v3 answer is a few KB; no cap is built in V3-1). Blocks in history are snapshots with their own as-of dates and are never refreshed.

**Errors.** `404` for a chip that is not the caller's or not on that message; `422` for `blocks_v` other than `1`, a `chip` combined with `message` or `resume`, or an unknown field inside `chip`; `410 pending_expired` is unchanged for question cards (chips do not expire, but the thread must still exist).

**Configuration (names only):** `CHAT_MAX_CHIPS` (4), `BLOCKS_MAX` (4), `BLOCKS_MAX_DEEP` (8), `ROUTER_CONF_RUN`, `ROUTER_CONF_ASK`, `ROUTER_MARGIN`, `PLANNER_OPEN_QUESTIONS_ENABLED` (default off), `PROSE_DIGIT_ALLOWLIST`; values in `spec/agent.md` 15.10.

### Configuration (names only; no values in this repository)
| Name | Kind | Meaning |
|---|---|---|
| `CHAT_V2_ENABLED` | setting, default off | master switch; off means the whole `/chat` family returns `404` |
| `CHECKPOINT_DATABASE_URL` | **secret** | the checkpointer's connection: a session connection on port 5432, never the 6543 transaction pooler; falls back to `DATABASE_URL` only if that is not a transaction pooler |
| `REDIS_URL` or `KEY_VALUE_URL` | **secret** | Render Key Value connection (cache, rate-limit counters) |
| `CHAT_QUERY_LOG_ENABLED` | setting, default off | the query log; stays off until the notice and consent screen ship |
| `CHAT_ACTION_PROPOSALS_PER_HOUR` | setting, default 20 (placeholder) | per-user action proposals per hour |
| `BATCH_INDIANAPI_CYCLE_CAP` | setting, default 9,500 | the batch's IndianAPI cap per cycle; set 8,550 on the news cron when the chat opens to real users (the API logs a warning while the chat is on and the cap is above 8,550) |
| `CHAT_PSEUDO_SECRET` (also reads `ANALYTICS_PSEUDONYM_KEY`) | **secret** | pseudonymisation key; no default, logging fails closed without it |
| `CHAT_NOTICE_VERSION` | setting | current notice version, default `draft-1` |
| `CHAT_DAILY_AI_BUDGET_USD`, `CHAT_COST_PER_1K_IN_USD`, `CHAT_COST_PER_1K_OUT_USD` | settings | daily AI budget (placeholder 0.50) and the cost price table (not yet filled) |
| `CHAT_TEXT_RETENTION_MONTHS`, `CHAT_ACTION_RETENTION_MONTHS`, `CHAT_CHECKPOINT_RETENTION_DAYS`, `CHAT_QUEUE_PRUNE_DAYS` | settings | retention periods (`ask-ai-query-log.md` Q1); the cleanup jobs are not yet wired into the daily job |
| `CHAT_TRUSTED_PROXY_HOPS` | setting | how many proxy hops are trusted when reading the client address for the per-IP limit |

**ETag on read endpoints (2026-12-22):** GET `/stocks/top`, `/stocks/top-ranked` (2027-01-02, by the same `/stocks/` prefix), `/stocks/search`, `/portfolio/health`, `/portfolio/holdings`, `/alerts`, `/sentiment-feed/*`, `/analyzer/impulse` carry a weak `ETag` (hash of the JSON body) and `Cache-Control: private, no-cache`; a matching `If-None-Match` gets an empty `304`. `/chat/*` and `/stocks/search-index` (own ETag) are untouched (`services/etag.py`, `verify_etag.py`).

**GET /stocks/{symbol}/probability (2026-12-22, probability-scores.md rule 62):** no login (like `/stocks/{symbol}/score`). The latest `stock_probability_daily` rows for the stock: `{symbol, score_date, timeframes: [{timeframe, horizon_days, model_score, score_fifth, beats_most, nifty_fifth, beat_nifty, beat_nifty_avg, went_up, went_up_big, fell_big, usual_move_pct, usual_loss_pct, confidence, shadow, limited_history, model_version, score_rank, rank_total, score_group, nifty_group, beats_most_avg, went_up_avg, went_up_big_avg, usual_loss_avg_pct, groups_version}]}` (the last nine added 2026-12-22, rule 65; `fell_big` is null from then on); rule 69 adds `up_model, down_model, dir_shown, dir_n, dir_came_true, dir_cases, dir_lowest_year, dir_highest_year`; rule 70 adds `touch_pct, tup_n, tup_came_true, tup_lowest_year, tup_highest_year, tdn_n, tdn_came_true, tdn_lowest_year, tdn_highest_year`; rule 71 adds `mv_conf, mv_up_pct, mv_up_came_true, mv_up_lowest_year, mv_up_highest_year, mv_dn_pct, mv_dn_came_true, mv_dn_lowest_year, mv_dn_highest_year` in Short, Medium, Long order; `beat_nifty` and `went_up` are null at Long (corrected 2027-01-02: the move fields `mv_*` are filled at Long too; the live table had them for 1,857 stocks in every timeframe on 2027-01-01). **Rule 72 (owner 2027-01-02, additive, no DDL; built on staging 2027-01-02, 3dfbf8f):** the top level adds `base_close` (number, the stored daily close in `stock_candles`, timeframe `D`, on `score_date`) and `base_date` (= `score_date`); each timeframe adds `mv_up_price = tick(base_close × (1 + mv_up_pct / 100))` and `mv_dn_price = tick(base_close × (1 − mv_dn_pct / 100))`, where `mv_up_pct` and `mv_dn_pct` are both non-negative sizes and `tick` rounds half up to the nearest 0.05 in decimal arithmetic (2 decimals). All four are null when there is no candle on `score_date` (both prices also null when the row's `mv_*_pct` is null). Computed by one shared function that the chat's `probability` tool also uses (`probability-scores.md` rule 72c); read in the same query as the rows. 404 when the stock has no rows yet. A plain read; ETag as above. One query (the latest date as a sub-query); the answer is kept in server memory for 10 minutes per stock (a 404 for 1 minute), since the rows change once a day (owner 2026-12-24: the card loaded slower than the scores).

### `GET /stocks/{symbol}/live-price` (auth required; owner 2027-01-02, `probability-scores.md` rule 72e; built on staging 2027-01-02 (3dfbf8f api, 35e41d5 mobile), switch off until the owner turns it on)
**Purpose:** one live price for the stock on the stock page, fetched only when the user taps "Check the live price". The only request-time live fetch outside Ask AI (platform rule 5 as changed 2027-01-02, `spec/roadmap.md`).
**Auth:** `get_current_user` (401 without a valid token), to protect the provider quota.
**Source:** Ask AI's Angel One live-quote client (`apps/api/agent/live_quote.py`) with the same quote cache (same key as the chat, so a chat price question and a tap share one provider call: 60 s in market hours, 15 min when the market is closed), the same chat-lane rate slot in Key Value (1 request per second overall, 0.5 while today's batch runs, the batch has priority), the same circuit breaker (5 failures, 120 s) and the same credentials from the environment. Time cap 4 s per request. Works whether or not `CHAT_V2_ENABLED` is on; switch `STOCK_LIVE_PRICE_ENABLED` (default off; on for staging first).
**Per-user limit:** 30 calls per minute per user, counted in Key Value under its own key `stock:live:{hash}` (as built; separate from the chat's `user_minute` counter, so taps and chat messages do not share a count); in-process at half the cap when Key Value is unreachable. **Proposal**, builder placeholder to be tuned; the owner has not confirmed the number.
**Response `200`:** `{"symbol": str, "price": number, "as_of": ISO datetime with +05:30 (the exchange's time of the last trade, or the fetch time when the provider gives none), "market_open": bool (the regular 09:15-15:30 IST session on an NSE trading day, the same check the quote cache uses, `agent/live_support.py market_is_open`), "source": "live:angel_one"}`. Outside market hours `price` is the last traded price and `market_open` is false. `Cache-Control: private, no-store`; no ETag.
**Errors** (bodies are `{"code", "message"}`, like `DELETE /account`):
| Status | Body | When |
|---|---|---|
| `401` | generic | no or invalid token |
| `404` | `{"code": "not_found", "message": "Stock not found."}` | the symbol is not in `symbol_mapping` |
| `429` + `Retry-After` | `{"code": "rate_limited", "message": "Too many checks. Please try again in a minute."}` | the per-user limit |
| `503` | `{"code": "not_configured", "message": "Live price is not available right now."}` | the switch is off or the Angel One credentials are missing (the message names no setting) |
| `503` | `{"code": "live_price_unavailable", "message": "Live price is not available right now."}` | provider error, circuit open, no rate slot in time, no quote for the instrument, or the 4 s cap passed |
**Writes nothing** (no `stock_candles`, no score table, no `ingest_queue`); nothing is recomputed. Logged: symbol, outcome code, latency, cache hit; never the user's token.
