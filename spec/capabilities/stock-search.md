# Capability: Stock Search (instant, typo-tolerant, name-aware)

Spec'd 2026-11-28; **built, verified, pending deploy + first name sync** (the `company_name`/`aliases` DDL is applied to Supabase as of 2026-11-28; the code is QA-verified but not yet committed/deployed, and `symbol_mapping.company_name` is still NULL until `scripts.sync_company_names` runs once — see `spec/roadmap.md` -> "Built (pending deploy) — Stock Search"). Surfaces: `apps/api` (new endpoint, new script, additive field), `apps/mobile` (new on-device index + matcher, Home search UX). `apps/web` is a static prototype and is explicitly untouched.

## What It Does
Lets a mobile user find any tracked NSE stock instantly, from the first keystroke, by ticker, current company name, former name or well-known nickname, tolerating typos, by matching against a compact name index cached on the device (no network call per keystroke, works offline).

## Problem This Replaces
Search was `stock_symbol ILIKE '%Q%'` on `stock_scores` only (top 10 by score, 2-char minimum, 300 ms debounce, a spinner replacing the list on every request). No company names exist in the DB, so "zomato" (former name of ETERNAL), "reliance industries" and typos like "relience" returned nothing, and the UI flickered.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| query | string (any length >= 1) | user typing in the Home search field | yes |
| timeframe | enum `short`\|`medium`\|`long` | existing global timeframe toggle (`useAppStore`) | yes (selects which overall score is shown on each row) |
| search index | `{schema, items: [[symbol, company_name\|null, aliases[], tier, priority?]]}` (`priority` optional; a 4-element tuple means 0) | `GET /stocks/search-index` (`spec/api.md`), cached on device | yes (matching) |
| all-overall-scores map for the timeframe | `{symbol: overall_score\|null}` | direct Supabase read of `stock_scores`, API fallback `GET /stocks/top`, cached on device | no (rows show no score if absent) |
| NSE `EQUITY_L.csv` | CSV (`SYMBOL`, `NAME OF COMPANY`, `SERIES`, `DATE OF LISTING`, `PAID UP VALUE`, `MARKET LOT`, `ISIN NUMBER`, `FACE VALUE`) | `https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv` | yes (sync script only) |
| NSE `symbolchange.csv` | CSV (`NAME OF THE COMPANY`, `OLD SYMBOL`, `NEW SYMBOL`, `EFFECTIVE DATE`) | `https://nsearchives.nseindia.com/content/equities/symbolchange.csv` | yes (sync script only) |
| curated nicknames | JSON `{"version":1,"aliases":{"<alias>": "<SYMBOL>" \| ["<SYMBOL>" \| {"symbol":"<SYMBOL>","priority":<int>}, ...]}}` (priority optional, default 0, higher ranks first; per symbol = max over entries) | checked-in `apps/api/config/stock_aliases.json` | yes (sync script only) |

## Outputs
| Output | Type | Destination |
|---|---|---|
| `symbol_mapping.company_name`, `symbol_mapping.aliases` populated | DB columns (`spec/data.md`) | Supabase Postgres, written only by `scripts/sync_company_names.py` |
| Search index payload | JSON + `ETag` | `GET /stocks/search-index` -> mobile device cache |
| Ranked matches (max 10): symbol, company name, matched-via alias (if any), overall score for the timeframe | list | Home screen search results (`spec/ui.md` -> "Screen: Home") |
| `company_name` on each `GET /stocks/search` row (additive) | nullable string | web / fallback path |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| `nsearchives.nseindia.com` (`EQUITY_L.csv`, `symbolchange.csv`) | download, manual script only, browser `User-Agent` + `Referer: https://www.nseindia.com` | script exits non-zero with **no DB writes** (fail closed) |
| Supabase Postgres `symbol_mapping` | read (index endpoint); write `company_name`/`aliases` only (script) | endpoint: `500`; script: rollback, exit non-zero |
| `GET /stocks/search-index` (from device) | download / conditional revalidation (`If-None-Match`) | keep the cached index and keep searching from it; no cache -> see rule 22 |
| Supabase `stock_scores` / `GET /stocks/top` (from device) | one fetch of all overall scores per timeframe | keep cached scores; no cache -> rows render without a score, never blank |

## Business Rules

### Data and sync
1. **Columns.** `symbol_mapping.company_name` (nullable text) and `symbol_mapping.aliases` (nullable text holding a JSON array of strings, e.g. `["zomato"]`; NULL = none). JSON text, not a `' | '`-separated string: no delimiter can ever collide with a name, it parses unambiguously in Python and TypeScript, and it matches the repo's existing "JSON in a text column" convention (`stock_fundamentals.safety_components`). Not a Postgres `text[]`, to keep the SQLAlchemy model and PostgREST shape simple and identical across clients. DDL: `spec/data.md` -> Migrations.
2. **`company_name`** is stored as NSE publishes it (`NAME OF COMPANY`, whitespace collapsed and trimmed, e.g. `ETERNAL LIMITED`). Display casing is an app concern (`spec/ui.md`).
3. **Sync script** `apps/api/scripts/sync_company_names.py`, run `cd apps/api && python -m scripts.sync_company_names [--dry-run]`. Manual, run once after the DDL and then roughly monthly (or after a known rename); NOT part of any cron. Modeled on `scripts/sync_news_tiers.py` (same layout: module docstring with usage, `download_csv`, pure parse/derive functions, a custom abort exception, `main()` returning an exit code, DB imports deferred until after downloads validate). `--dry-run` runs everything except the DB write and logs the would-be changes.
4. **Fail closed, no DB writes** (exit code 1) if: either download raises / is non-200; `EQUITY_L.csv` lacks the `SYMBOL` or `NAME OF COMPANY` header (headers are trimmed and compared case-insensitively — the real file has `" SERIES"` with a leading space) or parses to fewer than `MIN_EQUITY_ROWS` (1,500) symbols; `symbolchange.csv` lacks `OLD SYMBOL`/`NEW SYMBOL` or parses to fewer than `MIN_SYMBOLCHANGE_ROWS` (500) data rows (the real file is ~1,100; a truncated file must not strip aliases); `stock_aliases.json` is missing, malformed, or has an unknown `version`; the match rate of `symbol_mapping` symbols against `EQUITY_L` symbols is below `MIN_MATCH_RATE` (0.80; real data is ~84.8%, guards against a wrong/shifted file). Thresholds are named constants at the top of the script. Download uses a browser `User-Agent` plus `Referer: https://www.nseindia.com`, 30 s timeout, redirects followed, body decoded as `utf-8-sig`.
5. **Matching DB rows to sources.** Compare trimmed, upper-cased symbols. A DB row is "matchable" if its symbol is in `EQUITY_L` or is the target of a curated alias.
6. **Full reassignment for matchable rows only.** For each matchable row, `company_name` is set to the `EQUITY_L` name (left untouched if the symbol is only matchable via a curated alias) and `aliases` is set to the freshly derived list (NULL if empty), replacing any previous value, so removed/renamed aliases disappear. Unmatchable rows (symbols not in `EQUITY_L` and not curated) are left completely untouched, not NULLed, and are listed in the log. **Only `company_name` and `aliases` are ever written** — never `news_tier`, `last_news_check`, tokens or anything else. One transaction; rollback and non-zero exit on any DB error. Idempotent. Only updates existing `symbol_mapping` rows — it never inserts a row (adding the ~466 missing NSE listings / removing ~93 stale rows is a separate future Universe-sync spec; this design must keep working when rows are added later: a new row simply has NULL name/aliases until the next script run and is still searchable by ticker).
7. **Alias derivation from `symbolchange.csv`:**
   - Trim and upper-case all fields (some rows have leading spaces). Skip rows with an empty old or new symbol, or `old == new`.
   - Build a graph `old -> new` and resolve each old symbol to its **terminal current symbol** by following the chain (`A -> B -> C` resolves `A` and `B` to `C`), with a visited-set cycle guard and a depth cap of 10 (a cycle or overlong chain is dropped and counted).
   - Keep an old symbol as an alias only if its terminal symbol is a matchable DB row. This single rule also removes the mutual-fund/ETF noise rows (their terminals are not equity symbols in `symbol_mapping`).
   - **Never alias a symbol that is currently listed** in `EQUITY_L` (a reused ticker belongs to its current company), and drop an old symbol that resolves to more than one distinct terminal (ambiguous), counting both in the log.
   - Also add the row's `NAME OF THE COMPANY` as an alias of the terminal symbol when its normalized form (rule 12) differs from the current `company_name`'s (picks up prior company names). **Assumed:** that column holds the name at the time of the change (consistent with the verified example `ETERNAL LIMITED,ZOMATO,ETERNAL`) — confirm against more rows when building.
8. **Curated nicknames** (`apps/api/config/stock_aliases.json`, next to `config/holidays.py`): alias string -> one symbol or a list of symbols; the alias is added to every listed symbol that exists in `symbol_mapping`; a listed symbol not in the DB is logged as a WARNING and skipped (not an abort). Initial contents are in "Initial curated list" below.
9. **Alias hygiene before storing:** trim, collapse whitespace, drop aliases whose normalized form equals the symbol's or the company name's normalized form, de-duplicate case-insensitively, sort alphabetically (deterministic output keeps the index `ETag` stable), cap at 12 per symbol.
10. **Log summary:** DB rows matched / unmatched (list unmatched symbols), names set, rows with aliases, aliases from symbol changes vs curated, chains resolved, cycles/ambiguous/currently-listed olds dropped, curated targets missing from the DB.

### Matching and ranking (on device, pure function)
11. `search(index, query) -> Match[]` is a pure, deterministic, synchronous function in a module with no React Native imports (so it is unit-testable in plain Node). It returns at most 10 matches. Same input -> same output, always.
12. **Normalize** (applied to query, tickers, names, aliases): Unicode NFKD, strip combining marks (diacritics), lower-case; the character `&` between spaces becomes `and`, any other `&` is removed (`L&T` -> `lt`, `M&M` -> `mm`, `Larsen & Toubro` -> `larsen and toubro`); every other character outside `a-z0-9` becomes a space; collapse runs of spaces, trim. The **compact** form removes all spaces (used for ticker comparison: `bajaj auto` -> `bajajauto` == normalized ticker `BAJAJ-AUTO`).
13. **Noise-suffix stripping, for matching only, never display.** A *stripped* form drops the trailing run of noise words `{limited, ltd, industries, industry, corporation, corp, company, co, inc, pvt, private}` from a normalized name/alias/query, but never to empty. Each name/alias is matched in both its full and stripped forms, and the query in both its full and stripped forms; a candidate's tier is the best over all (query form x candidate form) pairs. (So `reliance industries` and `reliance ind` both work: the former equals the stripped name `reliance`, the latter is a prefix of the full name `reliance industries limited`.)
14. **Tiers, strict order — a lower tier always outranks a higher one regardless of score/tier tie-breaks:**

| Tier | Rule | Applies when query length (normalized, spaces counted) is |
|---|---|---|
| 1 | exact ticker: compact query == normalized ticker | >= 1 |
| 2 | ticker prefix: normalized ticker starts with compact query | >= 1 |
| 3 | exact alias or name: a name/alias form == query form | >= 1 |
| 4 | name or alias prefix: a form starts with the query form | >= 2 |
| 5 | word-start: some word of a form starts the query form (query is a prefix of the form starting at any word boundary; multi-word queries must match consecutive words) | >= 2 |
| 6 | substring: a form (or normalized ticker) contains the query | >= 3 |
| 7 | fuzzy (rule 16) | >= 4 |

15. **One-character queries** show tier 1-2 only (tickers beginning with that letter or digit); two-character queries use tiers 1-5; three-character queries add substring; fuzzy starts at four characters (below that, a one-edit budget matches too much noise). **Assumed**, flagged in open questions: a 3-character typo such as `sbn` (meant `sbi`) therefore finds nothing, since `sbn` is neither a prefix nor a substring of any ticker/name and fuzzy is off below four characters.
16. **Fuzzy tier (7).** Edit distance = optimal-string-alignment (Damerau-Levenshtein restricted: insertion, deletion, substitution, and adjacent transposition each cost 1), computed on normalized strings, with early termination once a DP row's minimum exceeds the budget `k` (a pure optimisation; results must equal the unbounded computation). Budget `k = 1` if the query (spaces counted) has <= 5 characters, else `k = 2`. A candidate string `c` (a compact normalized ticker, or any name/alias form, full or stripped) fuzzy-matches when, for some word-start suffix `c_i` of `c` (`c_0 = c`, then each later word-start; a ticker has only `c_0`) and some `L` in `{|q|-1, |q|, |q|+1}` with `L <= |c_i|`, `distance(q, c_i[0..L]) <= k`. The match distance is the minimum such value. Fuzzy is evaluated **only when tiers 1-6 produced fewer than 10 results** (it would rank last anyway), and fuzzy results fill the remaining slots.
17. **Ordering (as built, `compare` in `matcher.ts`):** match tier -> (tier 7 only: smaller edit distance) -> **priority** descending -> `news_tier` ascending (1 = Nifty 100, 2 = Nifty 101-500, 3 = rest — `symbol_mapping.news_tier`, a popularity proxy) -> shorter matched string (e.g. for `sbi`, `SBIN` before `SBILIFE`/`SBICARD`) -> symbol alphabetically. Priority comes from `stock_aliases.json`, is **per symbol** (max over the curated entries targeting it) and is carried as the **optional 5th tuple element** of `/stocks/search-index` (default 0; a 4-element tuple means 0; higher first). It applies to every match of that symbol in a tier, since the tuple does not say which alias is curated. This puts TMPV before TMCV for `tata motors` (both news_tier 1). The shorter-matched-string step is an addition to the originally approved "tier then alphabetical" order (decided 2026-11-28); it makes `sbi` -> `SBIN` first and `rel` -> `RELIANCE` first.
18. Each match carries `matchedVia` = `ticker` | `name` | `alias` (+ the matched alias string) so the UI can explain why `ETERNAL` appeared for `zomato`.
19. **Query-empty** (after trim/normalize) returns no search results (the Home screen then shows its normal ranked list).

### Delivery and caching
20. The index is a **static read** of `symbol_mapping` (`GET /stocks/search-index`); no score or computation is involved (Standing Platform Rule 5 untouched). It deliberately carries nothing that changes intraday: symbol, company name, aliases, news tier. It does **not** carry scores (they change daily and would force the index to change daily; see rule 24).
21. **Device cache and refresh.** The index is stored in `AsyncStorage` (the mechanism `getTopStocks` already uses for its cache, `@finwerse/...` key prefix) as `{schema, etag, fetchedAt, items}`. On Home mount the cache is loaded immediately and search works at once. If the cache is missing, or `fetchedAt` is older than 24 h, the app revalidates in the background with `If-None-Match: <etag>`: `304` only updates `fetchedAt`; `200` replaces the cache and the in-memory index (the next keystroke uses it; the visible list is never cleared). A failed refresh keeps the existing cache silently and is retried at most once per app foreground. A cache whose `schema` differs from what the app expects, that is malformed (every tuple is validated: 4 or 5 elements, string symbol, string|null name, string[] aliases, finite numeric tier and optional priority), or that is **empty**, is discarded and re-fetched. An **empty index** (cached or downloaded) is treated as unavailable: the app uses the legacy path and shows the "Couldn't load the full stock list" message.
22. **No cache yet (first launch):** the search field is usable immediately. While the very first download is in flight, a typed query shows a spinner row with the message "Getting the stock list…" — the only time a spinner is allowed in search. If the download fails or takes longer than 15 s (Render free tier cold start), search degrades for that session to the legacy `searchStocks` path (ticker substring, min 2 chars, no names — `spec/api.md` `GET /stocks/search`) while keeping its previous results on screen during requests, and shows "Couldn't load the full stock list. Name search will be back when you're connected." The index download is retried in the background on the next foreground. With no cache and no network at all, the same message is shown and the legacy path (also offline) returns nothing, with the friendly empty state, never an error body.
23. **Offline:** with a cached index, search is fully functional offline (matching is local). Scores come from the cached score map; opening a stock's detail screen still needs the network exactly as today.
24. **Row scores without per-keystroke network calls:** one fetch of every stock's `overall_score_<timeframe>` for the selected timeframe — direct Supabase read of `stock_scores` (the same direct-read path `getTopStocks`/`searchStocks` use today, so it is known to be readable by the app; paginated in 1,000-row ranges because Supabase's default max-rows is 1,000, an assumed default; `fetchAllPages` advances by rows actually received and stops on the first **empty** page, on a page whose first key repeats the first page's (server ignoring ranges), or at a **100-page cap** — a short page is not the end), falling back to `GET /stocks/top?score_type=overall&timeframe=<tf>&limit=5000` (existing endpoint, no new API). Cached per timeframe in `AsyncStorage` with a `fetchedAt`; loaded from cache first, refreshed in the background on Home mount and on timeframe change when older than 6 h, and on pull-to-refresh. About 2,440 symbols x one float is roughly 60-100 KB per timeframe. Chosen over (a) a lazy per-visible-row fetch, which is a network request on nearly every keystroke (the thing being removed) or at best per distinct result set, and (b) putting scores in the index, which would make the cached index stale or churn its `ETag` every trading day and force three timeframes into it. A symbol with no score (null/missing) shows its row with "—" and "No score yet" and no status label (`spec/ui.md` -> Empty-score state). The legacy `searchStocks` path returns `overall_score` as `number | null` (never coerced to 0), and such rows also show "No score yet".
25. **`GET /stocks/search` stays** as the web / fallback path (rule 22), its existing request/response fields unchanged and its 2-char minimum unchanged. It gains simple name matching: additionally `ILIKE` on `symbol_mapping.company_name` and on `symbol_mapping.aliases` (the JSON text), via a left join on `stock_symbol`, and an additive nullable `company_name` field on each row. It remains substring-based and typo-intolerant by design; typo tolerance server-side is the later `pg_trgm` option (non-goal). It is not the primary mobile path.

### Platform rules
26. Score display uses the existing -100..100 value and the standard bands/labels; no buy/sell/avoid/invest language anywhere in search UI copy (Standing Platform Rules 1-2). Search results show no raw sub-scores.

## Initial curated list (`apps/api/config/stock_aliases.json`)

Only nicknames/old names that cannot be derived from the NSE name or the symbol-change file belong here. All entries were verified against the real `symbol_mapping` and NSE `EQUITY_L.csv` on 2026-11-28 (the script's missing-target warning catches a symbol that doesn't exist, but not one that exists and is the wrong company; future additions need the same check).

| Alias | Symbol(s) | Note |
|---|---|---|
| zomato | ETERNAL | verified example; also arrives from `symbolchange.csv` |
| blinkit | ETERNAL | subsidiary brand |
| paytm | PAYTM | company name is One97 Communications |
| policybazaar | POLICYBZR | PB Fintech (verified) |
| nykaa | NYKAA | FSN E-Commerce Ventures (verified; the alias equals the ticker so hygiene drops it at sync time, ranking-neutral) |
| ril | RELIANCE | |
| hul | HINDUNILVR | |
| hindustan lever | HINDUNILVR | old name |
| sbi | SBIN | ranking-neutral (ticker prefix already wins) but documents intent |
| hdfc | HDFCBANK | HDFC Ltd merged into HDFC Bank; ranking-neutral for the same reason |
| bob | BANKBARODA | |
| l and t | LT | |
| mindtree | LTM | merged into LTIMindtree, now `LTM Limited` (corrected from LTIM, which no longer exists in `symbol_mapping`) |
| l and t infotech | LTM | corrected from LTIM |
| ola | OLAELEC | Ola Electric (verified) |
| firstcry | FIRSTCRY | Brainbees Solutions (corrected from BRAINBEES, which does not exist; the NSE symbol is FIRSTCRY; alias equals the ticker so hygiene drops it, ranking-neutral) |
| mamaearth | HONASA | Honasa Consumer (verified) |
| tata motors | TMPV, TMCV | demerger: **decided 2026-11-28** — maps to both (TMPV, Tata Motors Passenger Vehicles, listed first; TMCV is `Tata Motors Limited`); both symbols exist in `symbol_mapping` |

Fewer than the ~30 first suggested: padding with entries already covered by name/ticker matching adds nothing. More may be added later through the same list with the same verification step.

## Success Criteria
Matching (a unit test over the pure function with a fixture index; fixture must include the rows each example needs, e.g. `ETERNAL` with alias `zomato`):
- [ ] `zomato` -> `ETERNAL` is the first result (needs the alias in the data)
- [ ] `eternal` -> `ETERNAL` first (tier 1)
- [ ] `relience` -> `RELIANCE` is the first result (fuzzy, distance 1)
- [ ] `reliance ind` and `reliance industries` -> `RELIANCE` first
- [ ] `tata mot` -> the Tata Motors symbol(s) per the open-question decision appear in the results
- [ ] `hdfc` -> `HDFCBANK` is among the results
- [ ] `sbi` -> `SBIN` is the first result
- [ ] `qxzvb` -> empty list
- [ ] a one-character query returns only tickers beginning with that character
- [ ] a three-character query never returns a fuzzy-only match; a four-character query can
- [ ] an adjacent-transposition typo (`relaince` for `reliance`) finds `RELIANCE` (transposition costs 1 edit)
- [ ] strict tier order holds: for a fixture where a tier-3 and a tier-2 candidate both match, the tier-2 candidate is first even if the tier-3 candidate has `tier` 1
- [ ] ties inside a tier resolve by `tier`, then shorter matched string, then symbol alphabetical; results are identical across repeated calls
- [ ] `M&M`, `L&T` style tickers and diacritic/punctuation/case variants of a query return the same results as the plain form
- [ ] display name keeps `Limited`/`Industries` (suffix stripping is matching-only)
- [ ] the result list never exceeds 10 entries

Experience:
- [ ] Typing on Home never shows a spinner in the results area once an index is cached, and previously shown results stay on screen until the next result set is ready
- [ ] No network request is issued while typing (verify with network inspection / request log) when the index and scores are cached
- [ ] Target: matching + render under 50 ms per keystroke on a low-end Android device with 2,440 index rows (a target to verify on a real device, not a measured fact; expected matcher cost is a few ms)
- [ ] With the cached index, airplane-mode search returns results; first launch with no cache and no network shows the friendly message, not an error body
- [ ] First launch with no cache shows the spinner + "Getting the stock list…" only until the download finishes or the 15 s fallback triggers
- [ ] The index refreshes when the cache is older than 24 h, and a `304` does not replace it; a new `ETag` replaces it
- [ ] Each result row shows symbol, company name (title-cased, full legal name including `Limited`), the overall score for the selected timeframe in the standard band colors, and "Also known as {alias}" when matched via an alias; tapping a row opens the existing Stock Detail screen
- [ ] Changing the timeframe re-scores visible results without re-running the match or clearing the list
- [ ] No buy/sell/avoid/invest wording in any search copy

API / data / script:
- [ ] `GET /stocks/search-index` returns `200` with `schema`, every `symbol_mapping` row sorted by symbol, `ETag`, `Cache-Control`; `If-None-Match` with the current ETag returns `304` with an empty body; rows with NULL `company_name` appear with `null`
- [ ] `GET /stocks/search-index` performs no `stock_scores` read and no computation
- [ ] `GET /stocks/search?q=<2+ chars>&timeframe=...` still returns the existing `symbol`/`overall_score` fields for symbol queries (no regression), now also finds a stock by company name/alias and includes `company_name`
- [ ] `sync_company_names.py` on a bad download, a non-200, a missing header, too few rows, a malformed curated JSON, or a < 80% match rate exits non-zero with **zero** DB writes (verified with a test double / mocked download, as `sync_news_tiers.py` is)
- [ ] After a successful run `symbol_mapping.company_name` for `ETERNAL` is `ETERNAL LIMITED` and its aliases include `zomato`; a second run changes nothing (idempotent)
- [ ] A chain `A -> B -> C` in `symbolchange.csv` makes both `A` and `B` aliases of `C`; a currently-listed old symbol and a mutual-fund-noise row produce no alias
- [ ] The script updates only `company_name` and `aliases` (other columns of every row byte-identical before/after), updates no rows it cannot match, and inserts no rows; unmatched symbols are logged

## Non-Goals
- Wiring `apps/web` (static prototype, `spec/roadmap.md`), any chatbot change (`resolve_symbol` is separate).
- The Universe sync (adding ~466 missing NSE listings, removing ~93 stale ones) — a separate future spec; this design must keep working when rows are added.
- Server-side `pg_trgm` / trigram fuzzy search (the later option if the universe outgrows on-device matching), external search services (Algolia etc.).
- Live price, day change, sector or any other field in search results (`spec/capabilities/stock-analytics-dashboard.md` rule: no live price on the search dropdown).

## Open Questions
See `spec/roadmap.md` -> "Built (pending deploy) — Stock Search" for remaining steps and open items. Mobile tests now exist and run via `npm run test:search` in `apps/mobile` (resolves item 8). History: (1) RESOLVED 2026-11-28: the Tata Motors alias maps to both TMPV and TMCV (both exist in `symbol_mapping`); (2) RESOLVED 2026-11-28: the `(?)` entries were verified, LTIM corrected to LTM and BRAINBEES to FIRSTCRY; (3) RESOLVED 2026-11-28: the closeness tie-break (rule 17c) is kept; (4) RESOLVED 2026-11-28: fuzzy starts at 4 characters (rule 15) as written; (5) RESOLVED 2026-11-28: real data matches 2,068 of 2,440 symbols (84.8%; the rest are ETFs, `*NSETEST` and delistings), so the match-rate guard is 80%; (6) display title-casing of acronyms; (7) whether `symbol_mapping` is readable by the app's Supabase role (not verified — hence the API endpoint); (8) mobile has no automated test runner today.
