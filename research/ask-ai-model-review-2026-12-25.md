# Ask AI: where the model is the reason for weak answers (2026-12-25)

Evidence: the 40 logged chat turns in `chat_runs` (20-25 Dec, the owner's own testing), the multi-turn router test
(`agent_testing/run_conversation_eval.py`, 69 turns x 2 runs) and the code of each step. Small sample: read as direction,
not as final numbers.

## Which model each step uses today

| Step | What it does | Model | Fallback |
|---|---|---|---|
| Understanding (router) | reads the message: stock, task, periods, side, wants, company hints | gpt-oss-120b (Groq) | gpt-oss-20b, then Claude Haiku 4.5 |
| Lead writer | the short answer and "What this means" points for a stock | gpt-oss-120b | Claude Sonnet 5.5, then code-built text |
| Older writer path | other written answers | gpt-oss-20b / 120b | Claude Sonnet 5.5 |
| Thread summary | shortens long chats for later turns | gpt-oss-20b | none |
| Everything else | price, ranked lists, deeper analysis, fixed lines, cards, checks | no model (code) | - |

## Findings

1. **The lead writer is the weakest step.** Of 13 stock answers it wrote since 24 Dec, about 6 ended with the code-built
   text instead of the model's words: 3 failed the checks twice ("sentence too long" both times: "I meant the stock",
   "PW stock", "Profit scores?"), 1 named the stock wrongly, 1 missed the period, 1 got a model error and the
   fallback did not answer. Only about 5 of 13 passed on the first try. The code-built text is what the owner saw as
   repetitive ("It went down 4.6% or more within 2 weeks. It went down 7.5% ..."). This is the step where a stronger
   model is most likely to help: following "under 20 words a sentence" and "use the stock's name" is instruction-
   following, which larger models do more reliably.
2. **The Claude fallback for the writer never answered.** The one model error ("RIL") shows the whole chain failing
   (`writer: none, all_failed`). The code skips a Claude model when no Anthropic key is set, so the staging service most
   likely has no key. Owner to confirm; the environment variables were not read.
3. **The router is no longer the main problem.** gpt-oss-20b -> gpt-oss-120b moved the multi-turn test from 86 to 108
   of 112 (24 Dec); with today's design changes it is 129 of 138. The remaining misses are mostly not the model: a
   missing short name in the test data ("VI"), a period judgement the owner still has to confirm ("and Infosys?"), and
   one run in 69 that differs from the other. A stronger router could help the last few judgement calls and steadiness
   (66 of 69 turns the same on every run), but the gain is small and each call would cost more and may be slower.
4. **Speed:** the router takes 0.4-2.4 s (spikes about 1.8 s), a written answer 0.3-1.1 s per try; a whole turn 3-7 s.
   A failed first try adds about 0.5 s.
5. **Not model problems** (better models would not fix these): the deeper analysis and ranked lists are built by code
   only (no model writes them), the Finwerse-score parts and the cards are code, and name lookup gaps (mergers,
   brands) need data (spec/agent.md "Change 2026-12-25").
6. **Not measured yet:** the thread summary (gpt-oss-20b). No turn so far was long enough to show its effect.

## Recommendation

1. **Test the lead writer against stronger models on the same facts** (gpt-oss-120b, Claude Haiku 5.5, Claude Sonnet 5.5),
   on about 40 real stock turns from the owner's chats: first-try pass rate, the reasons it fails, words per answer,
   time, and the owner's own rating of a few answers side by side. Cost of the test: a few US cents for Haiku, well
   under a dollar for Sonnet.
2. **Make sure the writer's Claude fallback actually has a key** on staging (and production when it ships), so a Groq
   error never leaves only the code-built text.
3. **Router: keep gpt-oss-120b.** Optionally run the same multi-turn test once with Claude Haiku 5.5 to see whether
   it closes the last judgement calls at an acceptable speed.
4. Give the deeper analysis a written lead too (today it is code only), once the writer choice is settled.
