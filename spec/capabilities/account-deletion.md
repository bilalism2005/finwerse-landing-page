# Capability: Account Deletion

> Spec'd 2026-12-27 (outside product audit, item 11; owner approved). **Status: endpoint and in-app delete built on staging 2026-12-27 (not on main). It works only once the owner sets `SUPABASE_SERVICE_ROLE_KEY` in the Render dashboard (until then it returns `503`, rule 12). The public web page (rule 10, O-A1) is not built.** Surfaces: `apps/api` (one endpoint), `apps/mobile` (More screen), plus a public web page for the app stores. Closes `ask-ai-query-log.md` Q12 for the in-app path (the legal items Q1, Q6 and Q13 stay open).

## What It Does
Lets a signed-in user delete their Finwerse account from inside the app: all their own data and their login are removed, in one request, after a two-step confirmation.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| Authorization header | verified Supabase login token | the app's session | yes |
| `confirm` | string, must be exactly `"DELETE"` | request body, set by the app after the user's second confirmation | yes |

## Outputs
| Output | Type | Destination |
|---|---|---|
| `204` with no body | HTTP response | the app, which then signs out locally and wipes saved copies |
| Deleted rows (list in Business Rules) | database deletes and redactions | Supabase Postgres |
| Deleted login | Supabase admin API delete | Supabase `auth.users` |
| One log line `ACCOUNT_DELETED` with row counts per table only | log | Render logs |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| Server settings | read `SUPABASE_SERVICE_ROLE_KEY` and `SUPABASE_URL` before anything else | either missing: nothing is deleted, `503` "Account deletion is not available right now. Nothing was changed. Please try again later." (rule 12) |
| LangGraph checkpoint store | delete the user's thread checkpoints, just before the database transaction (rule 3) | `500` "We could not delete your account. Nothing was changed. Please try again."; no database change, no admin call |
| Supabase Postgres | delete and redact the user's rows in one transaction | roll back, `500` "We could not delete your account. Nothing was changed. Please try again." |
| Supabase Auth admin API | `DELETE {SUPABASE_URL}/auth/v1/admin/users/{user_id}` with `SUPABASE_SERVICE_ROLE_KEY` | data stays deleted; `502` "Your data is deleted, but we could not close your login. Please try again." A retry repeats the call (rule 6); a `404` from the admin API counts as already done |

## Business Rules
1. **Who.** Only the signed-in user, for their own account: the user id is the verified token's `sub` (`get_current_user`, `login-verification.md`); no request field carries a user id (a body with `user_id` is `422`). Missing or invalid token: `401`. Body without `confirm: "DELETE"`: `422`.
2. **Works with the chat switch off.** `DELETE /account` is not part of the `/chat` family and is served whatever `CHAT_V2_ENABLED` says. If a chat table does not exist in that environment (its DDL not applied), that step is skipped, not failed.
3. **What is removed.** First the user's LangGraph checkpoints are deleted, just before the database transaction and not inside it, because they live in a separate store (the same order as delete-all). If the database transaction then fails, the checkpoints are already gone (only the saved in-progress state of chats; the messages stay) even though the message says nothing was changed. Then, **in one database transaction:**
   - The chat data exactly as delete-all (`DELETE /chat/threads`, `spec/api.md`; reuse the same service function, not a copy): threads, messages, summaries and entity memory deleted; `chat_runs` redacted (`query_text`, `answer_text`, `entities`, `interrupt`, `gaps` NULL; `user_id`, `thread_id` NULL; `content_deleted_at` set); `chat_actions` keep their audit row with `params`, `summary` and `result` nulled.
   - Beyond delete-all: the user's `chat_feedback` rows deleted; the `user_profiles` row deleted (delete-all keeps it as the consent record; an account that no longer exists needs none).
   - `portfolio_holdings`, `alerts` and `user_devices` rows of the user deleted (so no push alert is sent again).
   - `ingest_queue`, `stock_news` and every market-data table hold no user data and are untouched.
4. **Busy chat.** If a chat turn is running for the user, the request returns `409` "Ask AI is still answering. Wait for it to finish, then try again." and nothing changes (same rule as delete-all).
5. **Order.** The database transaction commits first; only then is the login deleted. Reason: if the login went first and the database step then failed, the user could no longer sign in to retry.
6. **Idempotent.** A repeat call by the same token (for example after a `502`) finds no rows, deletes nothing, and repeats the admin delete; the result is `204` once the login is gone. After the login is deleted the old token may still verify until it expires; any call with it to `DELETE /account` still returns `204` and changes nothing.
7. **Logs nothing personal.** The only log line is `ACCOUNT_DELETED` with counts per table and the outcome; no user id, email, token, symbol or text. Errors are logged by reason code only.
8. **The secret.** `SUPABASE_SERVICE_ROLE_KEY` lives only in the API services' Render environment and `.env`; it is never sent to the app, never in source, never logged. It is declared in `render.yaml` with `sync: false` and listed in `harness/rules/secret-hygiene.md`. **Owner action:** set its value in the Render dashboard (production and staging API services).
9. **In the app (More screen, `spec/ui.md` -> "Screen: More"):** a "Delete my account" row in the Negative colour, separate from Sign Out. Step 1: a screen saying in plain words what goes ("Your portfolio, alerts, chats and login are deleted. This cannot be undone."). Step 2: the user types DELETE into a box; the "Delete my account" button stays disabled until the box holds exactly DELETE. On `204` the app runs the existing sign-out path (wipes every saved copy) and shows the login screen with the line "Your account is deleted." On an error it shows the server's plain message and a "Try again" button.
10. **Public web link (needed by Google Play).** A public page at `/delete-account` on the Finwerse website, no login: the in-app steps (More -> Delete my account), and for someone who can no longer open the app, an email request to the support address (a `mailto:` link with the subject "Delete my Finwerse account"), with what is deleted and that it is done within 30 days. `apps/web` is a static prototype today (`spec/roadmap.md`), so the page is a single static page; **owner action:** choose the support email address, decide where the website is hosted (if it is not live yet, any public static page will do), and put the URL into the Play Console's data deletion field. Email requests are handled by hand by the owner with the same rules (an admin runbook is a later item).
11. **No buy/sell wording; plain 5th-class English** in every message above.
12. **Not set up = nothing changes.** If `SUPABASE_SERVICE_ROLE_KEY` or `SUPABASE_URL` is missing, the request is refused before anything is deleted: `503` with code `not_configured` and the message "Account deletion is not available right now. Nothing was changed. Please try again later." The log line gives the reason code only and names no setting value.
13. **Error body shape.** Errors raised by this endpoint (`503`, `409`, `500`, `502`) return `{"code": "...", "message": "..."}` (codes `not_configured`, `thread_busy`, `internal`, `login_not_deleted`); `401` and `422` keep FastAPI's own `{"detail": ...}` shape. Full table: `spec/api.md` -> `DELETE /account`.

## Success Criteria
- [ ] Without a token: `401`; with a body other than `{"confirm": "DELETE"}`: `422`; with a body containing `user_id`: `422`.
- [ ] After `204`, the user has 0 rows in `portfolio_holdings`, `alerts`, `user_devices`, `chat_threads`, `chat_messages`, `chat_feedback`, `user_profiles`; their `chat_runs` rows have `user_id` NULL and `content_deleted_at` set; their `chat_actions` rows have `params`, `summary`, `result` NULL; another user's rows are unchanged (test with two fake users on a recording PostgreSQL-dialect session, then one live staging run on a throw-away test account, never a real user's).
- [ ] A database failure mid-way leaves every row as it was and makes no admin API call; an admin API failure after commit returns `502` and a repeat call returns `204` after one more admin call; an admin `404` counts as success.
- [ ] With `CHAT_V2_ENABLED` off, the endpoint still deletes the portfolio, alerts and devices; a missing chat table is skipped.
- [ ] A running chat turn gives `409` and no change.
- [ ] With `SUPABASE_SERVICE_ROLE_KEY` or `SUPABASE_URL` unset: `503` `{"code": "not_configured", ...}` with the message in rule 12, no checkpoint, row or admin call touched.
- [ ] Checkpoints are removed before the database transaction opens; a checkpoint failure returns `500` with no database change and no admin call.
- [ ] The log output of a full run contains `ACCOUNT_DELETED` with counts and no user id, email or token (log capture test).
- [ ] The service role key is read only from the environment and appears in no response or log (grep and log capture).
- [ ] In the app, the delete button is disabled until DELETE is typed exactly; success signs out, wipes saved copies and shows "Your account is deleted."; a failure shows the plain message with "Try again" (manual smoke on a device with a throw-away account).
- [ ] The public `/delete-account` page loads without login and names the in-app steps and the email route.

## Open items
- **O-A1 (owner):** the support email address and the website location for the public page; the Play Console entry. The public page is not built until these are chosen.
- **O-A4 (owner):** set `SUPABASE_SERVICE_ROLE_KEY` in the Render dashboard; until then `DELETE /account` returns `503` and the in-app delete shows that message.
- **O-A2 (owner, Sai Krishna, possibly legal; `ask-ai-query-log.md` Q1, Q6, Q13):** whether the redacted `chat_runs` counts and the `chat_actions` audit rows (which keep the deleted user's id because the column is required) may stay after an account is deleted, or must be deleted too. This spec keeps the delete-all behaviour.
- **O-A3:** whether a deleted user's email may sign up again at once (Supabase allows it after the admin delete; no block is planned).
