# Capability: Ask AI Query Log, Analytics, Improvement Loop and Privacy

## Status
**Spec'd 2026-12-19; Stage 2a built on `staging` 2026-12-20 (`CHAT_V2_ENABLED` is on for the staging service only; `CHAT_QUERY_LOG_ENABLED` defaults off), with the delete-my-data change for `chat_actions` added in Stage 3a: the five tables' write paths, chat endpoints, notice gate, consent record, feedback and delete-all exist; the analytics views, retention and cleanup jobs wired into the daily job, and the notice and consent screen do not yet. Query logging stays off until the notice and consent screen ship. Needs the owner and Sai Krishna, and possibly legal advice, before anything that stores user questions goes live.** Every Ask AI question is stored for analytics and improvement (owner decision, 2026-12-19). Because a question tied to a user id is personal data, this capability also fixes the privacy design. **This file states a design and proposals, not legal conclusions.** What India's Digital Personal Data Protection Act 2023 and its Rules (notified 13 November 2025) require of Finwerse, in what words, and for how long, is for the owner, Sai and a qualified adviser to decide; the sources the research used were summaries and are not legal advice.

Related: the agent writes the log in its last node (`spec/agent.md` node 15 `persist`); tables are in `spec/data.md`; the chatbot's behaviour is `ask-ai-chatbot.md`; the explainer-card gap list uses this log (`explainer-cards.md`).

Wording note: public repository; no secret, no personal data example, no exploit detail. The pseudonymisation key is named, never valued.

## Open Decisions

| # | Decision | Status | Owner | Recommendation / resolution |
|---|---|---|---|---|
| Q1 | Retention periods | Proposal | Owner + Sai (+ legal) | `chat_messages`, `chat_threads`, and the text columns of `chat_runs`: 12 months from creation, or until the user deletes the chat, whichever is first. After 12 months a `chat_runs` row keeps only non-text counts (intent, tools, latency, cost, outcome, pseudonymous id) with `user_id` and `thread_id` set NULL, so aggregate analytics survive without content. `chat_feedback`: same as the run it belongs to. `chat_actions` (audit of changes to holdings and alerts): 24 months, then `params`, `summary` and `result` are cleared (the audit row itself stays). **Delete-my-data also nulls `params`, `summary` and `result` of the user's `chat_actions` rows at once and keeps the audit row (as built in Stage 3a; the privacy-friendly default, pending owner and legal confirmation).** Paused-graph checkpoints: 7 days after the thread goes idle (owner-confirmed design). `user_profiles`: until the user changes or deletes it. `ingest_queue`: until processed, processed rows pruned after 30 days. Whether any record must be retained longer for legal reasons (the research notes the Act also requires some logs to be kept) is a legal question |
| Q2 | Notice and consent wording | Proposal | Owner + Sai (+ legal) | Draft wording is under "Privacy design" below; it is a draft for review, not final text |
| Q3 | Separate consent for improvement use | **Closed: yes, separate and optional** (approach confirmed by the owner, 2026-12-19) | - | Off by default; never required to use Ask AI; can be withdrawn at any time; applies to training or fine-tuning data and to using the text in the improvement review, per the notice wording (Q2) |
| Q4 | What text is scrubbed, and where | Proposal | Owner | Rule-based scrubbing of phone numbers, PAN, bank/demat/account numbers, email addresses and Aadhaar-style numbers, before the text is written to `chat_runs` (query and answer), the feedback reason and every export. `chat_messages` (the user's own thread, visible to them and deletable by them) keeps the text as typed. Scrubbing cannot catch every identifier (for example a name); that residual risk is accepted and stated in the notice. The model providers still receive the unscrubbed message, which the notice must say |
| Q5 | Pseudonymous id | Proposal | Owner | `user_pseudo_id` = keyed hash of `user_id` with a secret key held only as an environment variable (as built: `CHAT_PSEUDO_SECRET`, which also reads `ANALYTICS_PSEUDONYM_KEY`; `sync: false`; no default, and logging fails closed when it is missing); analytics views and exports show only this id. The owner adds the key in `.env` and the Render env vars (never in chat or source). Key rotation re-labels future rows only (stated limitation) |
| Q6 | Scope of delete-my-chat | **Scope closed (owner confirmed, 2026-12-20; built in Stage 2a); legal status of the remaining row still open** | Owner + Sai (+ legal) | Per-thread delete and delete-all (`DELETE /chat/threads/{id}`, `DELETE /chat/threads`, alias `DELETE /chat/data`). Removes the chats, `chat_messages`, feedback content, summary, entity memory and checkpoints, and **redacts** the matching `chat_runs` rows: `query_text`, `answer_text`, `entities`, `interrupt` and `gaps` nulled, `user_id` and `thread_id` set NULL, `content_deleted_at` set. A pseudonymous counts-only row remains. The user's `chat_actions` rows keep the audit row but have `params`, `summary` and `result` nulled (Stage 3a, see Q1). **The notice and consent record in `user_profiles` is kept** (proof of consent). Failed-first-turn run rows (`thread_id` set, no thread row) are covered by delete-all, and `DELETE /chat/threads/{id}` returns `204` for such an orphan id. Open: whether the pseudonymous counts-only row is still personal data is a legal question |
| Q7 | Access control | Proposal | Owner + Sai | Row-level security on with no policies and no grants to `anon`/`authenticated`; only the API (service/database role) reads or writes; analytics are read through the views by the owner and Sai only via SQL on the service role; no export leaves the database except the consent-filtered training export (rule 14), which is logged. No raw table is queried by any client app |
| Q8 | Whether accepting the notice is a condition of using Ask AI | Proposal | Owner + Sai (+ legal) | Yes: the notice must be acknowledged to use Ask AI (it explains the minimum processing needed to answer), while the improvement consent stays separate and optional. Whether acknowledgement is enough for the base processing, or a consent is needed for that too, is a legal question |
| Q9 | Model providers' retention terms (Groq, Anthropic) | Open, owner to check | Owner | Read each provider's current retention and training terms for the API plan used; the notice names both providers and says questions and the facts needed to answer them are sent to them; choose zero-retention settings where offered. Not decided here |
| Q10 | Any age gate or special handling for minors | Open, legal question | Owner + legal | Not decided here; flagged because the Act has special provisions that the owner's adviser should advise on |
| Q11 | Formal roles and procedures the Act may require (grievance contact, breach reporting, response times to access or erasure requests, a data-protection impact process) | Open, legal question | Owner + Sai + legal | Not decided here; the build provides the technical means (export, delete) and the log, nothing more |
| Q12 | Deleting the whole account | **Decided 2026-12-27 for the in-app path (owner approved audit item 11): `DELETE /account`, spec'd, not built, `account-deletion.md`.** The trigger for accounts deleted outside the app (an email request) is handled by hand for now | Owner | Intended: when a Supabase account is deleted, a clean-up deletes that user's threads, messages, profile (including the kept notice and consent record, which delete-all leaves in place), actions and nulls identifiers in runs. The trigger (a webhook or a manual script) is an open item |
| Q13 | Length of retention of `chat_actions` and of consent records | Proposal | Owner + legal | See Q1 for actions: the audit row is kept; its `params`, `summary` and `result` are cleared on delete-my-data (built, a privacy-friendly default awaiting owner/legal confirmation) and after 24 months. Consent and notice acceptance (`user_profiles` columns with version and timestamp) are kept as long as the account exists; a separate append-only consent-history table is **not** in v1 (add it if the adviser says proof of past consent versions is needed) |

## What It Does
Stores one log row for every Ask AI question (what was asked, what the agent did, what it cost and how long it took), the conversation itself, feedback and actions, turns that into analytics views and a weekly improvement list, and protects the personal data in all of it with a notice, a separate consent for improvement use, scrubbing, pseudonymous ids, retention, deletion and strict access.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| a finished (or refused, failed, paused) turn | graph state and trace | the agent's `persist` node | yes |
| thumbs up/down and optional reason | `{message_id, rating, reason_code, reason_text}` | the app | no |
| notice acceptance and improvement consent | `{notice_version, improvement_consent}` | the app's consent screen | yes for the notice |
| delete request | thread id or "all" | the app | no |
| `CHAT_PSEUDO_SECRET` (also reads `ANALYTICS_PSEUDONYM_KEY`) | env var, **secret** | Render env vars / `.env` | yes (logging fails closed without it) |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Thread, message, run, feedback, action rows | rows | `chat_threads`, `chat_messages`, `chat_runs`, `chat_feedback`, `chat_actions` (`spec/data.md`) |
| Analytics views | SQL views | read by owner/Sai via SQL (service role) |
| Weekly improvement review list | view rows | owner review; accepted items become fixed-set test cases |
| Consent-filtered, de-identified training export | file | only on an explicit owner action, logged (rule 14) |
| Daily maintenance log lines (`CARDS_TO_WRITE`, retention counts) | log | Render logs |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| Supabase Postgres | inserts/updates of the five tables | logged at ERROR; never blocks or changes the answer already sent; the failure is counted so missing log rows are visible |
| none else | scrubbing and pseudonymisation are in-process | scrubber error: the text column is written as NULL for that row (never unscrubbed), and the error is logged |

## The five tables (full DDL in `spec/data.md`)
| Table | Holds |
|---|---|
| `chat_threads` | thread id, user id, title, created, last active, rolling summary and the pointer to the last message it covers, entity memory (JSON: last stocks, trade and holding discussed), message count |
| `chat_messages` | message id, thread, user id, role (user or assistant), kind (text, choices, confirm), text, structured payload for choice lists and cards, run id, client message id, created |
| `chat_runs` | one row per question: user id and pseudonymous id, thread, turn index, scrubbed query text, detected intents, resolved stock symbols and entities, missing slots, tools used with sources, fallbacks used, gaps, missing cards, verifier result and issue codes, regeneration count, whether the safe template was used, cache hit, models with tokens, external calls, cost, latency per node and total, error codes, scrubbed answer text, pause information and its resolution, outcome, improvement-consent snapshot, prompt/graph/cards versions |
| `chat_feedback` | thumbs up or down and an optional reason (code and scrubbed text) per assistant message |
| `chat_actions` | proposed and confirmed actions with idempotency keys and confirmation-token hashes: the audit of every change the agent proposed or made |

(Related tables not part of the log: `user_profiles` and `ingest_queue` are in `spec/data.md` -> Ask AI rebuild; LangGraph's checkpoint tables are created by the checkpointer and retained 7 days after a thread goes idle.)

## What Is Logged, and What Is Not
Logged per question: everything in the `chat_runs` row above. Not logged: any secret, token, API key or authorization header; raw provider responses beyond what is in the row; the full text of external articles, tweets or filings (only identifiers and counts); cache keys with personal content; unscrubbed query or answer text in `chat_runs` (Q4).

## Analytics Views (service-role only; `spec/data.md` has the definitions)
| View | Answers |
|---|---|
| `v_chat_top_stocks` | most searched stocks and topics per day (counts, distinct pseudonymous users) |
| `v_chat_unanswered` | questions the agent could not answer or only partly answered (outcome partial/declined/error, or gaps), with the gap codes |
| `v_chat_fallback_rate` | which fallbacks fire most, per day |
| `v_chat_abandoned_pauses` | where users abandon a flow: pauses by intent and how they ended (answered, expired, dropped, cancelled) |
| `v_chat_cost_daily` | cost per answer and per day, p50 and p95 latency per intent |
| `v_chat_verifier_rejects` | verifier rejection reasons per day |
| `v_chat_thumbs_down` | questions with thumbs-down feedback and their reason |
| `v_chat_cards_to_write` | the daily list of values shown without an explainer card (`explainer-cards.md`) |
| `v_chat_training_candidates` | rows eligible for training use: `improvement_consent = true`, content not deleted, scrubbed text only, pseudonymous id only |

## The Improvement Loop
1. **Weekly review list.** Once a week the owner reviews failed questions (`v_chat_unanswered`), thumbs-down questions (`v_chat_thumbs_down`) and the verifier-reject patterns, using the scrubbed text.
2. **Failed or thumbs-down questions become test cases.** Each accepted item is added to the fixed question set (`ask-ai-chatbot.md` Success Criteria) with a written good answer and checks, so the same failure cannot return unnoticed. The set grows from about 50 toward 200.
3. **Training or fine-tuning data** is built only from `v_chat_training_candidates` (consenting users, scrubbed text, pseudonymous ids), only by an explicit owner action, never automatically; each export records its date, row count and purpose. Nothing is sent to a model provider for training use from this log by this capability; whether that is ever done is a separate decision.
4. A change to a prompt, the graph or a card is accepted only if the fixed set and the red-team set do not regress.

## Privacy Design (design; wording and legal sufficiency are for the owner, Sai and a qualified adviser)
**What the design does:**
1. **Notice.** A plain-language notice is shown before first use and re-shown when its version changes. Draft content (proposal, Q2): what is collected (your questions, the answers, your portfolio facts used to answer, feedback, actions you confirm); why (to answer you; to keep a record of changes the agent made at your request; with your separate consent, to improve Ask AI); who receives it (the AI providers Groq and Anthropic receive your question and the facts needed to answer it); how long it is kept (Q1); that you can delete a chat or all chats; that no one can use your questions to give you buy or sell advice because Finwerse does not give it; that it is not financial advice.
2. **Separate consent for improvement use** (Q3): an unchecked toggle on the consent screen, worded separately from the notice acknowledgement, stored with its version and time in `user_profiles`, withdrawable in the app at any time; withdrawal stops future use and excludes the user's rows from `v_chat_training_candidates` (the `chat_runs.improvement_consent` snapshot is updated for that user's retained rows).
3. **Collect only what is needed.** The log holds what rule 3 below lists, nothing else; unrelated device or contact data is never added.
4. **Scrubbing** (Q4) before storage in the log and before any export.
5. **Pseudonymous ids** (Q5) in analytics and exports.
6. **Retention and deletion** (Q1, Q6, Q12): a daily maintenance stage deletes or nulls data past its period; the user can delete a thread or all threads.
7. **Access control** (Q7): row-level security on all tables, no grants to the app roles, service-role access only, views for analytics, training export only through the consent filter.
8. **Honouring requests:** the build provides a technical way to export and to delete one user's chat data (a script run on request); the procedure, response times and who answers are Q11.

**What this file deliberately does not do:** state that the design satisfies the Act, set final notice text, or decide which records the law requires Finwerse to keep.

## Business Rules
1. **Every turn is logged**, including refused, failed, paused, declined and cached ones: exactly one `chat_runs` row per user message (a resumed turn updates its row's `pause_resolution` and outcome; it does not create a second one).
2. **The log never blocks or alters the answer.** It is written after the answer is sent (`persist`); a failure is logged and counted.
3. **Collected fields are exactly those in the `chat_runs` and `chat_messages` columns**; no token, header, secret, cookie, IP address or device identifier is stored. (Per-IP rate limiting uses a short-lived counter key in Key Value, not a log column.)
4. **Scrubbing** removes phone numbers, PAN, account numbers, email addresses and Aadhaar-style numbers from `query_text`, `answer_text`, `reason_text` and every export, replacing each with a typed placeholder; a scrubber failure stores NULL, never raw text (Q4).
5. **Analytics never show `user_id`**; they use `user_pseudo_id`. The views are created with the caller's privileges and are not granted to `anon` or `authenticated`.
6. **Row-level security is enabled with no policies and no grants** to `anon` or `authenticated` on all five tables, `user_profiles` and `ingest_queue`; the apps never read these tables directly.
7. **Notice before use:** the stream endpoint refuses (`403 notice_required`) until `user_profiles.notice_version_accepted` equals the current notice version.
8. **Improvement consent** defaults to false, is stored with version and time, can be withdrawn, and is snapshotted onto each run at creation (`improvement_consent`); withdrawing updates the user's retained rows.
9. **Delete-my-chat** (per thread or all) removes `chat_messages`, `chat_threads` row, entity memory, summary and checkpoint rows for the thread(s) and the feedback content, redacts the matching `chat_runs` rows (text, entities, interrupt and gaps nulled; `user_id` and `thread_id` set NULL; `content_deleted_at` set) and, for the user's `chat_actions` rows, nulls `params`, `summary` and `result` but keeps the audit row (status, action type, timestamps, `confirmed_via`; Q1/Q13: built default, pending owner and legal confirmation); the notice and consent record in `user_profiles` is left untouched (kept as proof of consent). Delete-all also covers failed-first-turn run rows (`thread_id` set, no thread row). It takes effect immediately and returns success only after the deletion committed; it is refused with `409 thread_busy` while a turn is running.
9a. **Feedback when the log is off:** with `CHAT_QUERY_LOG_ENABLED` off, the rating and reason code are stored and `reason_text` is dropped. A typed reply to a pending question is stored only as part of the run, not as its own message.
10. **Retention stage:** a daily maintenance stage applies Q1 (deletes messages and threads older than 12 months, nulls run text and identifiers, clears old action `params`, `summary` and `result`, deletes checkpoints idle 7+ days, prunes processed queue rows), logs counts, and is safe to re-run.
11. **Feedback** is one rating per user per assistant message (changeable), and the reason text is scrubbed.
12. **The weekly list** and the fixed question set are the only places raw question text is reviewed by people; access to them follows Q7.
13. **Cost accounting:** `cost_usd` per run is the sum of model token costs (from a price table in configuration, versioned) plus a per-call estimate for the paid live provider calls; it is an estimate and is labelled as such in the views.
14. **Training export:** produced only from `v_chat_training_candidates`, only by an explicit owner action, logged with date, row count and purpose, scrubbed, pseudonymous, and never containing a row whose user withdrew consent.
15. **No analytics path uses text from users who did not consent for improvement purposes beyond aggregate counts and the review list in rule 12**; that review-list use is covered by the notice (Q2) and is a legal question to confirm.

## Standing Platform Rules
1. No buy / sell / avoid / invest wording in anything this capability generates (notice, consent screen text, messages) (rule 1).
2. Score and timeframe conventions are untouched; the log stores values as shown (rules 2 and 3).
3. Rule 4 (hide raw numbers) and rule 5 (no live computation) are scrapped by the owner (2026-12-19) and replaced by the request-time work policy (`spec/architecture.md`); this capability computes nothing live for users: analytics are SQL views over stored rows (rule 5 replacement scope, `ask-ai-chatbot.md` C7).

## Success Criteria
- [ ] Every Ask AI request (answered, refused, failed, paused, declined, cache hit) produces exactly one `chat_runs` row; a resumed turn updates its row rather than adding one.
- [ ] A forced failure of the log insert does not change or delay the answer already streamed, and is logged and counted.
- [ ] No `chat_runs`, `chat_messages` or `chat_feedback` row contains a token, header, secret, IP address or device id (scan of a day's test traffic).
- [ ] Phone, PAN, account, email and Aadhaar-style test strings sent in a question appear as placeholders in `chat_runs.query_text`, `answer_text` and `chat_feedback.reason_text`, and as typed in `chat_messages`; a scrubber that raises stores NULL, not the raw text.
- [ ] No analytics view returns `user_id`; the views return the pseudonymous id; a request with the app's anon or authenticated database role cannot read any of the tables or views (access denied).
- [ ] RLS is enabled on all seven new tables, with no policies and no grants for `anon`/`authenticated` (catalog check).
- [ ] The stream endpoint returns `403 notice_required` before the notice is accepted and works after; a new notice version re-requires acceptance.
- [ ] Improvement consent defaults to false, can be set and withdrawn; after withdrawal the user's rows no longer appear in `v_chat_training_candidates`.
- [ ] Delete-my-chat for one thread and delete-all remove messages, summary, entity memory and checkpoint rows, redact the run rows (text, entities, interrupt, gaps nulled; `user_id`, `thread_id` NULL; `content_deleted_at` set), null `params`, `summary` and `result` on the user's `chat_actions` rows while keeping the audit rows, keep the notice and consent record, cover failed-first-turn run rows, return success only after commit (`204`; also `204` for an orphan id), refuse with `409` while a turn runs, and a following thread list is empty; another user's data is untouched.
- [ ] The retention stage, run on aged test data, applies Q1 (12-month deletion, text and identifier nulling, 7-day checkpoint removal, queue pruning), logs counts, and a second run changes nothing.
- [ ] Each analytics view returns correct results on a seeded test set (top stocks, unanswered, fallback rate, abandoned pauses, cost and latency percentiles, verifier rejects, thumbs-down, cards to write, training candidates).
- [ ] The training candidates view returns only rows with improvement consent true, content not deleted, scrubbed text and pseudonymous ids.
- [ ] A thumbs-down on an answer creates or updates exactly one feedback row per user per message and shows up in `v_chat_thumbs_down`.
- [ ] The notice names the AI providers and the retention period, and the consent screen's improvement toggle is separate and off by default (UI check, `spec/ui.md`).
- [ ] An owner-approved question taken from the weekly list can be added to the fixed set with a good-answer description and checks, and the set run includes it.
- [ ] Cost per answer and p50/p95 latency per intent are reported from the log for the fixed set.

## Non-Goals
- A legal conclusion about the Digital Personal Data Protection Act or its Rules, final notice or consent text, or a decision on records the law requires to be kept (Q1, Q2, Q10, Q11).
- Sending logged data to any model provider for training (a separate decision).
- A consent-history table, a data-subject self-service portal beyond delete, and an automatic data-export download (Q11, Q13).
- LangSmith or any third-party tracing (own log first).
- Analytics dashboards beyond SQL views (E7 surfaces the daily card list through a view and a log line).
- Changing how `portfolio_holdings` or `alerts` store personal data.
