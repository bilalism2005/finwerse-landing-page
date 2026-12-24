# Ask AI: architecture review (2026-12-24)

Why this review: the owner keeps finding the same kind of fault. The chat answers a narrower question than the one asked,
carries something over that it should not, or ignores a clarification. The latest case: "Tasty bites" after a 1.5-month
question was answered for 1.5 months only, and "All 3 periods" got the same answer again. The owner's instruction: do not
hard-code; give the model the vision and let it understand.

This review covers how a turn flows today, why these faults keep coming back, what was fixed today, and what to change next.

## 1. How a turn works today

1. **Router model** (`agent/router.py`, gpt-oss-20b at low reasoning effort) reads the message, the last 10 messages and a one-line
   "stock in focus". It returns one JSON object with 16 fields (intents, stock names, horizon words, periods, wants, side flags,
   trade flags, criteria, ...).
2. **Code reinterprets** the router's answer (`agent/graph.py intent_router`, about 200 lines). It uses word rules:
   - `follow_up_form`, `stock_data_cue`, `beat_cue`, `card_cue`, `card_side`, `wants_from_words`, `forecast_cue`, `MY_TRADE_RE`
   - the keyword decision rule merge
   - carry-over rules

   These rules override or fill in what the model said. `agent/router.py` alone has 41 compiled patterns, and the agent code has
   45 dated "owner 2026-12-xx" patches.
3. **Entity resolution, slots, tools** (code): good, deterministic, well tested.
4. **What to show** (`agent/answer.py WORKFLOWS`, code). A fixed catalogue picks the cards for each workflow and depth, in a
   fixed order, narrowed by `wants`. The AI planner in `spec/agent.md` node 7 was never built (`ai_planner = None`).
5. **Words**:
   - For stock answers, the writer model (gpt-oss-120b) writes the words with named slots and never writes a number. Code checks
     the text and fills in the numbers (`agent/lead.py`).
   - Other answers use the older summary writer plus the number verifier.
   - When the writer's text is refused, a code-built text is shown.
6. **Memory**: per thread, the last 3 stocks, one period, one side, the wants and the last workflow (`spec/agent.md` 11.1), plus
   the message window and a rolling summary.

## 2. What is good and must stay

- **Numbers are safe by construction.** The writer never sees or writes a value; code copies every number from a stored fact.
  This is the right design for a product that must never make up a figure.
- **Safety rules live in code**: no buy/sell wording, the three periods, under 7 days, out of scope, can't-advise and
  can't-forecast lines. A model slip cannot break them.
- **Graceful fallbacks**: every model or tool failure becomes a labelled gap or a code-built answer, never a crash.
- **Broad test suites**: 14 suites, about 1,000 checks.

## 3. Why the same faults keep coming back

1. **Two brains for understanding.** The model reads the conversation, then code word rules re-decide parts of it. Each report
   from the owner added one more rule, and the rules now collide.

   Today's fault was such a collision. `follow_up_form` treats any message of two or three words as a follow-up, so "Tasty bites"
   (a new stock) inherited the earlier 1.5-month period. "All 3 periods" is a phrase no rule knew, so the old period was carried
   again. The model was never asked which periods the user meant.
2. **The router model is small and asked a lot.** One call on a 20B model at low effort has to fill 16 fields, including
   judgements about the conversation. Measured today on the same five follow-up cases, run twice:
   - "and Infosys?" kept the period half the time.
   - "Tasty bites" sometimes came back with no stock and no intent, and code word rules rescued it.

   On gpt-oss-120b the conversation judgements were clearly steadier ("why is it weak?" kept 6 months on every run).
3. **Memory is thin.** Memory keeps one period, one side and one stock. Anything richer (the user asked for all three periods;
   they are comparing; they moved from one question to another) is not stored, so code has to guess it from words.
4. **What to show is a fixed catalogue.** The owner wants "the data shown in a prioritised way for this question". The catalogue
   picks the same cards for every question of a workflow, with `wants` as the only lever. An unusual question gets the
   standard set.
5. **The writer is blind to relations.** Because it never sees values, it cannot know which period stands out, and it makes
   that up ("the 1.5-month rise stands out", "rank 740 is a good position"). Code must hand it relations as words.
6. **Fallback was the usual answer, not the exception.** In today's live runs, most first writer texts were refused, mainly
   for sentence length and a missing "within 1.5 months". The code-built text was shown instead. That fixed template is what
   makes the chat feel hard-coded to the owner, even though the writer path is switched on.
7. **Tests check code paths, not understanding.**
   - The test suites use a fake router that answers with the keyword rules.
   - They prove the code does what the rules say, not that the model understands a conversation.
   - The router eval set (`agent_testing/run_router_eval.py`) is single-message and is not run on each prompt or model change.
8. **Size.** `agent/graph.py` is about 2,000 lines, with two summary paths (the older `stock_writer` path is kept only for its
   tests and has 9 failing checks).

## 4. Fixed today (on `staging`)

- **The model decides the periods.**
  - The router returns `periods` and judges them from the whole conversation, with worked examples in its prompt.
  - The period in use is a hint, never a default.
  - With no period stated, the answer covers all three; "all 3 periods" gets all three.
  - Code keeps only what the typed words fix (a span typed now, under 7 days, over 12 months).
  - The old word-based carry now runs only when the router model is down.
- **General answers.** With no period, or several, the answer gives the general picture over the periods, not one period
  chosen silently.
- **Relations as words.**
  - Code marks the biggest move and the highest accuracy among the periods shown.
  - It says where the rank sits (top tenth, quarter or half; bottom half or quarter).
  - The writer can say what stands out without seeing a number.
- **One more try.** A refused writer text goes back once with the reasons in plain words (same checks). In the last live run, 2 of the
  3 refused texts were accepted on the second try.
- **Two new checks.**
  - A period jammed straight after a number ("52 1.5 months out of 100") is refused.
  - In an answer over several periods, each point with a number must say its period.
- **Smaller fixes.**
  - A ticker ("TCS") is accepted as the stock's name.
  - "at least X or more" is no longer written.
  - A stock name the model copied from an earlier message is dropped, so the stock in focus answers without an "Assuming you
    mean" line.
  - "Tasty bites" no longer shows "Assuming you mean Tasty Bite".
- **Tests.**
  - New regression tests cover the owner's case, the retry, and the copied name.
  - The test router now returns `periods` like a model would.
  - All 14 suites pass.

## 5. What to change next (proposals, in order)

1. **One understanding step, owned by the model.**
   - The router returns a small "turn plan" in place of loose flags:
     - which stocks (named now / in focus / my holdings / none)
     - which periods
     - what the user wants to see
     - which side
     - the kind of question (look up, decide, compare, learn, act)
     - whether it continues the last question
   - Code only checks it against fixed lists and the stock index, and applies the safety rules.
   - The word rules (`follow_up_form`, `stock_data_cue`, `beat_cue`, `card_cue`, `wants_from_words`, the carry rules) are then
     removed one at a time. Each removal is kept only if the router eval (item 3) does not get worse.
2. **A stronger router model.**
   - Move the router to gpt-oss-120b (already used as the writer) or a small Claude model, at low effort.
   - Today's runs show steadier conversation judgement.
   - Cost: about one extra second per turn on Groq, and a higher token price. Owner decision.
3. **A multi-turn router eval set.**
   - 40 to 60 real conversations from `chat_runs`, labelled by the owner (stocks, periods, side, kind of question).
   - Run on every prompt or model change, and before every deploy that touches the router.
   - This replaces "find a fault on the phone, add a rule".
4. **Let the model order the cards.**
   - The router (or a short planner call) picks the cards to show, and their order, from the fixed card menu.
   - Code builds the cards from facts as now.
   - This is the "show the data prioritised for this question" goal without hard-coding each workflow.
5. **Richer memory.** Store the turn plan of the last answer (stocks, periods, side, kind of question), not one period. A
   follow-up then changes only what the user changed.
6. **Watch the writer.** Log the refusal reasons, the retry success rate and the share of code-built answers for each day. If the
   code-built share stays above about 10%, relax or reword the check that causes it. Today the main ones are the 22-word
   sentence cap and the "say over how long" rule.
7. **Clean up.**
   - Remove the older summary-writer path (`deps.stock_writer`) and its 9 failing checks.
   - Split `agent/graph.py` into the router step, the answer step and the memory step.

Items 1 to 3 belong together and are about 3 to 4 days of work. Items 4 to 7 can follow one at a time.

## 6. Progress (24 Dec, after the owner said yes to items 2 and 3)

- **Item 2 done:** the router is `gpt-oss-120b`; `gpt-oss-20b` is its back-up.
- **Item 3 started:** `apps/api/agent_testing/conversation_eval_set.json` (14 conversations, 56 turns, from the owner's own test chats) and `run_conversation_eval.py` (runs each turn through the real router as the app does).
- **What it found on its first run:** the router prompt never asked for `wants`, so "show only what is needed" always ran on word rules. Fixed.
- **Results (2 runs per turn):**

  | Router | Turns fully right | Same answer every run | Periods right |
  |---|---|---|---|
  | gpt-oss-20b (before the fix) | 88 / 112 | 55 / 56 | 109 / 112 |
  | gpt-oss-120b (after the fix) | 108 / 112 | 56 / 56 | 112 / 112 |

- **Still wrong:** "Microsoft" is looked up as Kernex Microsystems (a name-lookup bug in code).
- **Next:** the owner confirms the turns marked `review`; then item 1 (the model-owned turn plan), with word rules removed one at a time while this test holds.
