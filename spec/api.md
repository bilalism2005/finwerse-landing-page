# API

## API Style

REST (FastAPI). All routers mounted in `apps/api/main.py`. CORS currently open (`allow_origins=["*"]`) — flagged in code as needing restriction to real app domains in production.

## Authentication

Supabase JWT via `Authorization: Bearer <token>` header (`apps/api/auth.py`):
- `get_current_user` — **required**. Used by `portfolio.py`, `alerts.py`, `analyzer.py` (impulse), `health.py` (portfolio health).
- `get_current_user_optional` — same verification, but returns `"anonymous"` instead of raising when no token is present. Used by `chatbot.py` (`/ask`) and `sentiment.py` (`/portfolio`) so those endpoints degrade gracefully for anonymous users.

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
**Query params:** `score_type` (`overall`\|`technical`\|`safety`\|`sentiment`, required), `timeframe` (`short`\|`medium`\|`long`, required), `limit` (default 10)
**Response:** `[{"symbol": str, "score": float, "sector": str}]`
**Error cases:** `400` invalid score_type/timeframe combination.
**Notes:** excludes `"Not Available"` rows when `score_type=sentiment`. For `timeframe=short`, a stock whose short sentiment is the stored medium-value fallback is included like any other (`spec/capabilities/daily-batch-data-refresh.md` rule 12).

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
**Error cases:** `404` if not found or not owned by the caller.

### `DELETE /portfolio/holdings/{holding_id}` (auth required)
**Purpose:** Remove a holding.
**Response:** `204`
**Error cases:** `404` if not found or not owned.

### `POST /portfolio/holdings/{holding_id}/sell` (auth required)
**Purpose:** Record a full or partial sell.
**Request:** `{sold_quantity, sold_price, sold_date}`
**Response:** list of 1 (full sell) or 2 (partial — original row closed, remainder split into a new `held` row) holdings.
**Error cases:** `400` if `sold_quantity` exceeds held quantity; `404` if no matching held position.

### `GET /portfolio/health` (auth required)
**Purpose:** Weighted portfolio health — backs Portfolio Health screen (Feature 3).
**Query params:** `timeframe` (required)
**Response:** `PortfolioHealthResponse` — overall/technical/safety/sentiment scores (weighted by position size), green/red split scores, HHI-based diversification score, sector breakdown, per-holding detail sorted worst-to-best.
**Error cases:** `400` invalid timeframe. Empty portfolio returns all-zero response, not an error.

### `POST /portfolio/health/bottleneck-report` (auth required)
**Purpose:** LLM-generated narrative report naming the worst-performing holdings — the one place the platform's no-buy/sell-advice rule is explicitly waived ("one-time exception").
**Request:** `{timeframe}`
**Response:** `{"report": str}`
**External call:** Groq (`openai/gpt-oss-120b`, falls back to `openai/gpt-oss-20b` on failure).
**Error cases:** `500` if `GROQ_API_KEY` unset or the LLM call fails after fallback.

### `GET /analyzer/impulse` (auth required)
**Purpose:** Impulse-trading cost analysis over the user's own historical sold trades (Feature 6).
**Response:** `{"total_cost", "monthly_costs": {YYYY-MM: cost}, "trades": [...]}`
**Logic:** for each losing sold trade, compares actual buy/sell timing against the nearest date where the historical technical score was ≥80 (good buy) / ≤-80 (good sell), computes a counterfactual profit at equal capital deployed, and reports the rupee cost of the gap. Only losing trades are evaluated; trades missing historical score data are skipped.

### `POST /analyzer/custom-impulse` (no auth)
**Purpose:** Same impulse analysis for arbitrary user-submitted trades — the "Custom Trade Analyzer" (not limited to the user's real portfolio).
**Request:** `{trades: [{stock_symbol, buy_price, buy_date, sell_price, sell_date, quantity, intended_holding_period?}]}`
**Response:** same shape as `/analyzer/impulse`, but includes non-losing trades too (`is_impulse: false, rupee_cost: 0.0` when buy+sell timing was already good).
**Note:** unauthenticated by design — lets a visitor test hypothetical trades. If this is intentional, keep; if not, it's a spec-vs-code gap worth flagging (`spec/roadmap.md` → Open Decisions).

### `POST /alerts` (auth required)
**Purpose:** Create a threshold alert.
**Request:** `{alert_type, stock_symbol?, score_type, timeframe, threshold_value, direction}`
**Error cases:** `400` if `alert_type=specific_stock` and no `stock_symbol` given.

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

### `GET /sentiment-feed/portfolio` (optional auth)
**Purpose:** News for the caller's held stocks; falls back to the market feed if anonymous or no holdings (screen is never blank).
**Response:** same lightweight shape and the same `full_text`/`summary` exclusion as `/market` above.

### `GET /sentiment-feed/search`
**Purpose:** Search news by stock symbol/company name/keyword, with fuzzy symbol resolution (`resolve_symbol`).
**Query params:** `q` (required)
**Response:** same lightweight shape and the same `full_text`/`summary` exclusion as `/market` above.

### `GET /sentiment-feed/article/{id}` (no auth — added 2026-08-31)
**Purpose:** Fetch-on-tap full detail for a single article — backs the mobile in-app article reader (`spec/capabilities/sentiment-feed.md` → In-App Article Reading). Deliberately a separate endpoint rather than bundled into the list endpoints above, so list payloads stay lightweight.
**Response:** `{id, stock_symbol, article_date, polarity, source_url, headline, full_text, summary}` — `full_text`/`summary` may both be null (older row, or extraction failed at scoring time and IndianAPI supplied no summary either).
**Error cases:** `404` if no `StockNews` row exists with that `id`.

### `POST /chatbot/ask` (optional auth, streaming)
**Purpose:** The Ask AI Chatbot — see `spec/agent.md` for the full tool-calling design.
**Request:** `{query: str, history: [{role, content}]}`
**Response:** `text/plain` streamed response.
**External call:** Groq, two-node pattern (routing → tool execution → synthesis).
