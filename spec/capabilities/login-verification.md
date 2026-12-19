# Capability: Strict Login Token Verification (apps/api)

## Status
**Spec'd 2026-12-19, not built.** Scope is `apps/api` only (`apps/api/auth.py`, `requirements.txt`, `render.yaml`, new tests). No endpoint is added or removed, no table changes, and `apps/web`, `apps/mobile` and `packages/shared` need no change (they already send the Supabase access token as `Authorization: Bearer <token>`). Wording note: this repository is public, so this file states the current behaviour and the required behaviour in plain terms and nothing more.

**Current behaviour (verified 2026-12-19, facts only).** The project's Supabase Auth signs login tokens with ES256 (EC P-256); its public key set (JWKS) is published at `https://zamjqukgoolsqxllnfvs.supabase.co/auth/v1/.well-known/jwks.json` and currently lists one key (`kty` EC, `alg` ES256, `use` sig, `crv` P-256, one `kid`). `get_current_user` and `get_current_user_optional` in `apps/api/auth.py` verify HS256 against `SUPABASE_JWT_SECRET` only (audience check disabled) and, when that does not succeed or the secret is unset, read the token's claims without verifying the signature. Signatures of current Supabase tokens are therefore not reliably verified. Because the project signs with ES256, the shared-secret check cannot succeed for current tokens, so production login today probably depends on the fallback. **Verification is being made strict and fail-closed.** Removing the fallback in one step would reject every logged-in user, so the rollout (rules 24-31) is part of this capability, not an afterthought.

Dependencies today: PyJWT 2.8.0 is installed; the `cryptography` package is not installed on Render (needed for ES256 and for JWKS key parsing). `render.yaml` lists `SUPABASE_JWT_SECRET` only; no `SUPABASE_URL` variable exists yet (the project URL is public, not a secret).

## What It Does
Makes `apps/api` accept a login token only after its signature, expiry, audience, issuer and subject have been verified against the Supabase project's published key (or, for legacy tokens, the shared secret), and treat everything else as unauthenticated.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| `Authorization: Bearer <token>` header | string | `apps/web` / `apps/mobile` request | no for optional endpoints, yes for required ones |
| `SUPABASE_URL` | env var, **not a secret** (e.g. `https://<ref>.supabase.co`) | `render.yaml` `value:` / local `.env` | yes (issuer and JWKS location derive from it) |
| `SUPABASE_JWT_SECRET` | env var, **secret** (`sync: false`) | Render env vars / local `.env` | no (only enables legacy HS256 tokens, rule 3) |
| `AUTH_MODE` | env var, `enforce` (default) or `shadow` (temporary, rules 24-31) | Render env var, staging service only | no |
| Supabase JWKS document | JSON over HTTPS | `SUPABASE_URL + "/auth/v1/.well-known/jwks.json"` | yes, unless `SUPABASE_JWT_SECRET` covers every token in use |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Verified user id (the token's `sub`) | string | the router dependency's return value (`get_current_user`, `get_current_user_optional`) |
| `"anonymous"` | string | `get_current_user_optional` when the token is missing or invalid |
| HTTP `401` | response | `get_current_user` when the token is missing or invalid |
| Reason-code log lines and counters (never tokens, claims or secrets) | log | stdout (Render logs) |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| Supabase JWKS endpoint (public, no key) | `GET` with a short timeout, cached (rules 9-12) | use the last good cache; with no cache every ES256 token is rejected (fail closed) and `jwks_unavailable` is counted |
| Supabase Auth (token issuance) | none from `apps/api`; unchanged | n/a |

## Constants (starting values; named code constants, not env vars; Open Decisions 1-3)
| Constant | Value | Used for |
|---|---|---|
| `JWKS_CACHE_TTL_SECONDS` | 600 | a cached key set is reused for this long before a background-style refresh on next use |
| `JWKS_UNKNOWN_KID_REFRESH_MIN_SECONDS` | 60 | at most one forced refresh per this interval when a token's `kid` is not in the cache |
| `JWKS_FETCH_TIMEOUT_SECONDS` | 3 | connect+read timeout of the JWKS fetch |
| `JWT_LEEWAY_SECONDS` | 10 | clock-skew allowance on `exp` (and `nbf` if present) |
| `EXPECTED_AUDIENCE` | `"authenticated"` | `aud` check |

## Business Rules

### A. What is accepted
1. **Algorithm allowlist, taken from the token header.** `ES256`: verified against the project's JWKS, public key selected by the header `kid`. `HS256`: only when `SUPABASE_JWT_SECRET` is configured (legacy tokens), verified with that secret. **Anything else is rejected**, including `none`, any other `HS*`/`RS*`/`PS*`/`ES*` value, a missing `alg`, and a header that cannot be parsed. The allowlist is a fixed list in code, never derived from the token.
2. **No algorithm confusion.** The key type must match the algorithm: ES256 accepts only an EC key on curve P-256 from the JWKS (keys of any other `kty`/`crv`, or without `use` = `sig` when `use` is present, are ignored); HS256 accepts only the configured secret, never a JWKS key. An ES256 token with no `kid`, or a `kid` that stays unknown after the permitted refresh (rule 11), is rejected.
3. **Legacy HS256 is optional and secret-gated.** With `SUPABASE_JWT_SECRET` unset, an HS256 token is rejected (`alg_not_allowed`), not passed on to any other path. Whether and when legacy support is removed is Open Decision 4.
4. **Required claims, for both algorithms:** a valid signature; `exp` present and not expired (with `JWT_LEEWAY_SECONDS`); `sub` present and a non-empty string; `aud` equal to `"authenticated"` (exactly; `aud` verification is on); `iss` equal to `SUPABASE_URL` (trailing slash stripped) + `"/auth/v1"`. A token missing any of these, or with a different value, is rejected (`claim_invalid`, `expired`). `nbf`, if present, is honoured. Tokens that carry no user `sub` (for example project API-key tokens) are therefore rejected.
5. **No code path may read claims without verifying the signature.** There is no fallback, no "decode without verification" branch, no `verify_signature=False`, and no `options={"verify_aud": False}`/disabled-expiry decode anywhere in `apps/api` (rule 33 tests this statically). The only unverified read allowed is the token **header** (for `alg` and `kid`), and only inside `auth.py`.

### B. The two dependencies
6. **`get_current_user` (required).** A missing, malformed or invalid token gives HTTP `401` with a generic body (`{"detail": "Not authenticated"}`) and `WWW-Authenticate: Bearer`; the body never says which check failed (the reason code goes to the log only). A valid token returns the `sub` string, exactly as today (so every router's `user_id` handling is unchanged).
7. **`get_current_user_optional`.** A missing token is anonymous. An **invalid** token (any rule-1/2/4 failure, JWKS unavailable included) is **also treated as anonymous, never as the claimed user**, and a short reason code is logged and counted. It returns `"anonymous"` as today.
8. Consumers are unchanged: `portfolio`, `alerts`, `analyzer` (impulse), `health` use the required dependency; `chatbot` `/ask` and `sentiment` `/portfolio` use the optional one. The Ask AI Chatbot will later require login through a separate capability; because that will use `get_current_user`, it depends on this capability being built first. `POST /analyzer/custom-impulse` stays unauthenticated by design (`spec/api.md`); this capability does not change that.

### C. Key set (JWKS) handling
9. The JWKS is fetched from `SUPABASE_URL + "/auth/v1/.well-known/jwks.json"` over HTTPS with `JWKS_FETCH_TIMEOUT_SECONDS`, no credentials sent. Only `https` URLs are accepted for `SUPABASE_URL` (a non-https value fails the startup check, except `http://localhost`/`127.0.0.1` for local development).
10. The key set is cached in process for `JWKS_CACHE_TTL_SECONDS`. A refresh that fails keeps serving the **last good cache** (logged `jwks_refresh_failed`, counted); a stale cache is never discarded because a refresh failed.
11. When a token's `kid` is not in the cache, the key set is refreshed **at most once per `JWKS_UNKNOWN_KID_REFRESH_MIN_SECONDS`**, process-wide (concurrent requests share one refresh). If the `kid` is still unknown after that, or the refresh is rate-limited, the token is rejected (`kid_unknown`). This is what lets key rotation work without a deploy, while a stream of tokens with random `kid` values cannot cause more than one outbound fetch per interval.
12. **Fail closed.** With no cache at all (first fetch failed, or empty/invalid document), every ES256 token is rejected (`jwks_unavailable`); the process stays up, retries on later requests (subject to the rate limit in rule 11), and HS256 tokens still verify if a secret is configured. A malformed JWKS document never replaces a good cache.
13. **Startup check.** The API refuses to start (clear error, no secret in the message, same pattern as the existing `DATABASE_URL` check) when `SUPABASE_URL` is unset or invalid, because without it neither the issuer nor the JWKS location is known; with the secret also unset, ES256/JWKS is then the only verification path and that is valid. At startup the service makes one best-effort JWKS prefetch: a failure there logs a WARNING and does **not** stop the service (a cold start must survive a brief Supabase outage); rule 12 then applies until a fetch succeeds.
14. Fetching the JWKS is a small cached HTTP read of a public document, not a score computation; it does not touch platform rule 5.

### D. Logging and secrets
15. **Never log** tokens, any part of a token, claims (`sub`, `email`, etc.), the secret, or the JWKS contents. Log only reason codes and counts.
16. **Reason codes (closed set):** `missing_token` (not logged for anonymous-friendly endpoints), `malformed_token`, `alg_not_allowed`, `kid_missing`, `kid_unknown`, `jwks_unavailable`, `jwks_refresh_failed`, `signature_invalid`, `expired`, `claim_invalid`, `config_error`. Every rejection logs exactly one code; the log line has no request path parameters and no user data.
17. Counters are in-process, per reason code, and a single summary line (`AUTH_SUMMARY accepted=N rejected=N reasons=...`) is logged at most once per minute while any counter changed. Counters reset on restart; they are for observation, not storage.
18. The secret is only ever read from the environment (`harness/rules/secret-hygiene.md`). Tests use values generated at test time, never a real secret. **No secret is ever pasted into chat or committed**; where the build needs a value set, the instruction goes to the owner to add it in Render env vars / `.env` (`SUPABASE_JWT_SECRET` already exists; `SUPABASE_URL` is public and may be written in `render.yaml`).

### E. Dependencies and config
19. Add `cryptography` to `apps/api/requirements.txt` (pinned to a current stable release chosen at build; it ships wheels for Python 3.12). Keep `pyjwt` (2.8.0 supports ES256 and key parsing from JWK once `cryptography` is present; a PyJWT upgrade is not required by this spec).
20. `render.yaml`: add `SUPABASE_URL` as a plain `value:` (not `sync: false`) on both API services (`finwerse-api`, `finwerse-api-staging`); add `AUTH_MODE: shadow` on `finwerse-api-staging` only during the staged rollout (rules 24-31); `SUPABASE_JWT_SECRET` stays `sync: false`. Whether staging and production use the same Supabase project (hence the same `SUPABASE_URL`) is not known to this spec: Open Decision 6. Batch cron services do not verify tokens and need no new variable.
21. Local development and the test suite need `SUPABASE_URL` in `apps/api/.env`/`.env.example` (value only, no secret); the README commands for `apps/api` are updated if the variable list changes (`harness/rules/ai-agents.md` rule 1).
22. No change to Supabase project settings in v1 (non-goal): the project keeps signing with ES256; no key rotation is requested by this capability.
23. The HTTP surface stays as in `spec/api.md`; only the Authentication section's description changes.

### F. Rollout (the lock-out risk)
24. **`AUTH_MODE`.** `enforce` (the default, also when the variable is unset) is the strict behaviour of rules 1-14. `shadow` is a **temporary** mode: the request is served exactly as today (existing verify-then-fallback behaviour), and in addition the strict check runs on the same token and the **outcome pair** is counted and logged (`AUTH_SHADOW legacy=<accepted|rejected> strict=<accepted|rejected> reason=<code>`; no token, no claims). Shadow exists only to prove, with real logins, that strict verification accepts what the apps actually send. The legacy code lives in one clearly marked function that is deleted with shadow (rule 30). An unknown `AUTH_MODE` value fails the startup check.
25. `AUTH_MODE=shadow` is set on **staging only** (`render.yaml`, staging service). The production service has no `AUTH_MODE` value, so it is `enforce`. Production code reaches `main` only through the usual staging-to-main pull request reviewed by Sai Krishna (`harness/rules/git.md`); nobody pushes it directly.
26. **Staging verification procedure** (done by the owner/tester with the staging mobile build "Finwerse (Staging)" and, if used, the staging web app; the staging API runs `AUTH_MODE=shadow`):
    1. Log out and log in fresh with a real test account; open Portfolio, Alerts, Health, Impulse Analyzer and Ask AI once each. Expectation in logs: for each authenticated request `legacy=accepted strict=accepted`.
    2. Leave the app logged in past the token lifetime and use it again (forces a refreshed token); same expectation.
    3. Repeat with a second account and, if available, the web app.
    4. Send one deliberately tampered token (a real token with one character of its signature changed) to an authenticated endpoint on staging. Expectation in logs: `strict=rejected reason=signature_invalid`.
    5. Read the `AUTH_SUMMARY`/`AUTH_SHADOW` counts.
27. **Success criterion for switching staging to enforce:** across at least 20 authenticated requests from at least 2 distinct real logins (including at least one token refresh), the count of `legacy=accepted strict=rejected` is **zero**, every legitimate request shows `strict=accepted`, and the tampered token shows `strict=rejected`. Any `strict=rejected` for a legitimate login is a stop: record the reason code, fix, repeat; do not proceed.
28. **Enforce on staging:** change `AUTH_MODE` to `enforce` (or remove it), redeploy staging, repeat steps 1 and 4 of rule 26 (a logged-in app user is accepted; the tampered token gets `401`; with the optional endpoints the tampered token is served as anonymous). Only then open the staging-to-main pull request.
29. **Production:** after Sai's review and merge, `SUPABASE_URL` must already exist on the production service (set in `render.yaml` as part of this PR; the owner confirms in the Render dashboard before merging) and the owner repeats rule 26 step 1 on the production app immediately after deploy. Production starts in `enforce` with no shadow phase because the staging proof stands in for it (Open Decision 6 covers the case that staging and production use different Supabase projects).
30. **Removal of shadow:** after production has run in `enforce` for 7 days with no unexplained `strict` rejections of legitimate users, a follow-up change deletes `AUTH_MODE`, the legacy function and the shadow logging, and removes `AUTH_MODE` from `render.yaml`. From then on the static test (rule 33) asserts there is no unverified-read path at all.
31. **Rollback.** (a) First line, any time: redeploy the previous successful deploy in Render (code rollback; no config change needed; works before and after shadow removal). (b) Before shadow removal only, as an emergency, set `AUTH_MODE=shadow` on the affected service (config change, restart) to restore the previous behaviour while the cause is investigated; this is logged at WARNING on every startup and must be reverted within the same working day; its use is reported to Sai. After shadow removal only (a) exists. A rollback never involves editing Supabase settings.

### G. Tests
32. Tests live in `apps/api` and need no database (pure unit tests of `auth.py` plus dependency tests through FastAPI's `TestClient` on a tiny test app); they generate a local ES256 key pair at test time and stub the JWKS fetch. They never use real secrets or real tokens. The build must confirm and document the actual test command (`harness/rules/ai-agents.md` lists no confirmed runner for `apps/api`).
33. **Static check:** a test scans `apps/api/**/*.py` (excluding tests) and fails on `verify_signature` set to false, on `get_unverified_claims`, on any `jwt.decode` call without an explicit `algorithms=` argument, on `options` that disable `exp`/`aud`/`iss`/`sub` verification, and on any use of `get_unverified_header` outside `auth.py`. Until rule 30 runs, the single marked legacy function is the only allowed exception, listed by name in the test; the test fails if any other exception appears.

## Success Criteria
All verification tests use a locally generated ES256 key pair, a stubbed JWKS and values generated at test time.
- [ ] **Valid ES256 token** (correct `kid`, `aud=authenticated`, correct `iss`, future `exp`, non-empty `sub`) is accepted and returns its `sub`.
- [ ] **Expired** token (beyond the 10 s leeway) is rejected `expired`; one 5 s past `exp` is still accepted.
- [ ] **Wrong issuer**, **wrong audience** (including a missing `aud`) and **missing or empty `sub`** are each rejected `claim_invalid`; a missing `exp` is rejected.
- [ ] **Tampered signature**, and a token whose payload was changed after signing, are rejected `signature_invalid`.
- [ ] **`alg: none`** (with and without a signature part) is rejected `alg_not_allowed`; so are `RS256`, `HS384`, and a header with no `alg`.
- [ ] **HS256 token when only the JWKS is configured** (no `SUPABASE_JWT_SECRET`) is rejected `alg_not_allowed`.
- [ ] **HS256 with the wrong secret** is rejected `signature_invalid`; **HS256 with the right secret when configured** is accepted, with the same claim checks (wrong `aud`/`iss`/missing `sub` rejected).
- [ ] **Algorithm confusion:** an HS256 token signed using the public key bytes of the JWKS key as the secret is rejected; an ES256 token whose `kid` names a non-EC or non-P-256 key is rejected.
- [ ] **Unknown `kid`** triggers exactly one JWKS refresh; a second unknown-`kid` token within `JWKS_UNKNOWN_KID_REFRESH_MIN_SECONDS` triggers no further fetch; a `kid` that appears after the refresh (rotation) is then accepted; a `kid` still unknown is rejected `kid_unknown`.
- [ ] **JWKS unreachable:** with a good cache, valid tokens are still accepted and the failure is counted; with no cache, every ES256 token is rejected `jwks_unavailable` and the process still serves anonymous requests; a malformed JWKS never replaces a good cache; the fetch uses the configured timeout.
- [ ] **Required vs optional:** `get_current_user` returns `401` (generic body, `WWW-Authenticate: Bearer`) for missing, malformed and every rejected token above; `get_current_user_optional` returns `"anonymous"` for a missing token and for each invalid token (never the claimed `sub`) and logs one reason code for each invalid one.
- [ ] **Startup check:** with `SUPABASE_URL` unset, non-https (non-local) or `AUTH_MODE` unknown, the app refuses to start with a message that contains no secret; with only `SUPABASE_URL` set (no secret) it starts; a failed startup JWKS prefetch only logs a WARNING.
- [ ] **No fallback path exists:** the static check of rule 33 passes (after shadow removal with no exceptions); a test that makes the strict check fail for a token carrying a valid-looking `sub` proves the `sub` is not returned.
- [ ] **Secrets never in logs:** with log capture on, for every rejected and accepted case above no captured record contains the token, its payload or signature segments, the `sub`, the secret, or the JWKS body; records contain only reason codes and counts.
- [ ] **Shadow mode (until removed):** with `AUTH_MODE=shadow` a request is served as today and one `AUTH_SHADOW` pair line per request is logged with no token or claims; with the variable unset the mode is `enforce`.
- [ ] **Staging proof (rule 27):** the staging verification procedure is carried out with real app logins and its counts are recorded in the pull request description (counts only, no tokens).
- [ ] **Production smoke:** after the production deploy a logged-in app user can open Portfolio and Ask AI, and a tampered token is rejected (`401` on a required endpoint).
- [ ] No router file, `spec/api.md` endpoint shape, `spec/data.md` table or client app changed.

## Open Decisions
Status: **Proposal** = recommendation recorded, awaiting the owner. "Sai" = Sai Krishna (Small Tech), reviewer of the staging-to-main PR. "Owner" = the user who runs finwerse day to day.

| # | Decision | Owner | Recommendation |
|---|---|---|---|
| 1 | JWKS cache TTL and unknown-`kid` refresh interval | Owner | 600 s TTL, 60 s minimum between forced refreshes (rules 10-11): rotation is picked up within a minute of the first token signed with a new key, with at most one outbound fetch per minute |
| 2 | Clock leeway | Owner | 10 s; large enough for normal skew, too small to matter as a replay window |
| 3 | Fetch timeout | Owner | 3 s; JWKS is a tiny document and sits in the request path only on a cache miss |
| 4 | Remove HS256 legacy support after a deadline | Owner + Sai | Keep while `SUPABASE_JWT_SECRET` is set; once staging and production logs show zero HS256 acceptances for 30 days, delete the secret from Render and then the HS256 branch in a follow-up; without the secret, HS256 is already rejected (rule 3) |
| 5 | Also check the token's session with Supabase (revocation/sign-out) | Owner | **No in v1.** A per-request call to Supabase adds latency and an outage dependency; non-goal below. Revisit if sign-out-everywhere becomes a requirement |
| 6 | Are staging and production the same Supabase project (same `SUPABASE_URL`)? Do they share users? | Owner | **Checked 2026-12-19: the organisation has exactly one Finwerse Supabase project (`zamjqukgoolsqxllnfvs`; the other project, Dumpo, is a different app), so both API services use the same project and signing key; the owner still confirms the `SUPABASE_URL` value on the production service in the Render dashboard before merging.** Original guidance: confirm before the production merge. If they differ, `SUPABASE_URL` differs per service, and production gets its own `AUTH_MODE=shadow` phase (with a documented procedure like rules 26-27) before enforce, since the staging proof would not cover production's key |
| 7 | Whether `sub` must additionally be a well-formed UUID | Owner | Yes, add it as a `claim_invalid` check once the build confirms the `user_id` columns are UUID-typed (`spec/data.md`); otherwise non-empty string only. Assumed: Supabase `sub` is always a UUID |
| 8 | Length of the post-production `enforce` observation before deleting shadow | Owner | 7 days (rule 30) |
| 9 | Whether `AUTH_MODE=shadow` may ever be used on production as an emergency rollback (rule 31 b) | Owner + Sai | Allow, same-day revert, report to Sai; otherwise only code rollback (a) |

## Non-Goals
- Any change to Supabase project settings, key type, token lifetime, or key rotation.
- Session revocation or sign-out enforcement on `apps/api` (v1 verifies the token as issued; Open Decision 5).
- Adding authentication to endpoints that are public today (including `/analyzer/custom-impulse`), or CORS changes.
- Changes to `apps/web`, `apps/mobile` or `packages/shared`, rate limiting of login attempts, MFA, or role/permission claims.
- Rotating or removing the `SUPABASE_JWT_SECRET` value itself (Open Decision 4 covers the later removal).
- Making the Ask AI Chatbot require login (separate capability that depends on this one).
