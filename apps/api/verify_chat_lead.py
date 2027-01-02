"""Checks for the stock-answer shape of 2026-12-24 (agent/lead.py, spec/agent.md 15.1a): a short answer with the scores card's numbers,
the cards (scores card first), then short points on what they mean. The writer model words it through slots; code fills the numbers.

    cd apps/api && python verify_chat_lead.py

Uses the fake repository and scripted models only: no network, no database, no real model.
"""
import asyncio
import re
import sys
import warnings

warnings.filterwarnings("ignore")

from agent import lead as L, prompts  # noqa: E402
from agent_testing.fakes import ScriptedModel, collect, make_agent  # noqa: E402

failures = []


def check(name, cond):
    print(("[PASS] " if cond else "[FAIL] ") + name)
    if not cond:
        failures.append(name)


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro) if False else asyncio.run(coro)


def turn(agent, msg, cid, user="u_none"):
    return run(collect(agent, user_id=user, message=msg, client_message_id=cid, blocks_v=1))


def part(evs, p):
    return "".join(e.data["text"] for e in evs if e.event == "token" and e.data.get("part") == p)


def blocks_of(evs):
    b = [e for e in evs if e.event == "blocks"]
    return b[0].data["blocks"] if b else []


def writer(text):
    seen = []

    def fn(req):
        seen.append(req)
        return text
    return ScriptedModel("fake-lead", fn), seen


# ---- parsing and checks (pure)
p = L.parse_writer("ANSWER: In times like now, X went up [move_up_medium] or more.\nPOINTS:\n- one\n- two")
check("parse: answer and two points", p == ("In times like now, X went up [move_up_medium] or more.", ["one", "two"]))
check("parse: no ANSWER line = None", L.parse_writer("hello") is None)
slots = {"move_up_medium": L.Slot("+4.8%", "went UP"), "accuracy_up_medium": L.Slot("64%", "accuracy")}
check("check: known slots, plain words = fine", L.check("It went up [move_up_medium] within 1.5 months.", ["Right [accuracy_up_medium] of the time."], slots, [], "") == [])
check("check: an unknown slot is refused", "unknown_slot:move_up_long" in L.check("It went up [move_up_long].", ["x"], slots, [], ""))
check("check: a digit of its own is refused", "prose" in L.check("It went up 5% within 1.5 months.", ["x"], slots, [], ""))
check("check: a number word is refused", "prose" in L.check("It rose sixty times.", ["x"], slots, [], ""))
check("check: advice wording is refused", "wording" in L.check("You should buy it now.", ["x"], slots, [], ""))
check("check: no points is refused", "no_points" in L.check("It went up [move_up_medium].", [], slots, [], ""))
check("check: 'similar 1.5\u2011month periods' (a special hyphen) and 'the Nifty 50' are plain words", L.check("It went up [move_up_medium] within 1.5 months.", ["It beat the Nifty 50 [nifty_medium] out of 100 in similar 1.5\u2011month periods."], {**slots, "nifty_medium": L.Slot("49", "x")}, [], "") == [])
check("check: the answer must name the resolved company (not an old name)", "stock_name" in L.check("In times like now, Zomato went up [move_up_medium].", ["x"], slots, [], "", "Eternal Limited")
      and L.check("In times like now, Eternal went up [move_up_medium] within 1.5 months.", ["x"], slots, [], "", "Eternal Limited") == [])
check("check: 'matched the market' misstates a count and is refused", "count_verb" in L.check("It went up [move_up_medium].", ["It matched the market [move_up_medium] out of 100."], slots, [], ""))
check("check: an answer with a number must say over how long", "no_period" in L.check("It went up [move_up_medium].", ["x"], slots, [], "", "", "medium")
      and "no_period" not in L.check("It went up [move_up_medium] within 1.5 months.", ["x"], slots, [], "", "", "medium"))
check("fill: slots become the facts' own text; a move always reads 'or more'", L.fill("Up [move_up_medium], right [accuracy_up_medium].", slots) == "Up +4.8% or more, right 64%.")
_lv = {"move_up_medium": L.Slot("\u20b91,286.40", "rose TO", 4.2, True), "move_dn_medium": L.Slot("\u20b91,188.85", "fell TO", 3.7, True),
       "accuracy_up_medium": L.Slot("58", "x"), "accuracy_dn_medium": L.Slot("57", "x")}
check("fill (rule 72): a rise level reads 'or more', a fall level 'or lower'",
      L.fill("It rose to [move_up_medium] and fell to [move_dn_medium] within 1.5 months.", _lv)
      == "It rose to \u20b91,286.40 or more and fell to \u20b91,188.85 or lower within 1.5 months.")
check("check (rule 72): naming only one side when both are on the card is refused ('one_side'); both sides pass",
      "one_side" in L.check("It rose to [move_up_medium] within 1.5 months.", ["Right [accuracy_up_medium] out of 100 times."], _lv, [], "")
      and "one_side" not in L.check("It rose to [move_up_medium] and fell to [move_dn_medium] within 1.5 months.",
                                    ["The rise was right [accuracy_up_medium] out of 100 times, the fall [accuracy_dn_medium]."], _lv, [], ""))
check("fill: a point gets a capital letter and a full stop", L.fill("it beat most stocks [accuracy_up_medium] of the time", slots) == "It beat most stocks 64% of the time.")
check("the prompt asks for slots, never numbers, and names the period words", "[move_up_medium]" in prompts.LEAD_SYSTEM and "Never write a digit" in prompts.LEAD_SYSTEM
      and all(d in prompts.LEAD_SYSTEM for d in L.DURATION_PHRASES))

# ---- through the real graph, writer on
good = ("ANSWER: In times like now, Reliance rose to [move_up_medium] or more and fell to [move_dn_medium] at some point within 1.5 months. Both can happen. "
        "The rise reading was right [accuracy_up_medium] out of 100 times, the fall reading [accuracy_dn_medium].\n"
        "POINTS:\n- Both lines are from past times like now, not a promise.\n- It beat most stocks [most_medium] times out of 100.")
m, seen = writer(good)
agent, deps, _ = make_agent(writer_chain=[m], lead_writer=True)
evs = turn(agent, "Should I buy Reliance", "l1")
s = part(evs, "summary")
check("writer on: the decision line first, then the writer's answer with the numbers filled in by code",
      s.startswith("Ask AI can't advise what to do with a stock.") and "within 1.5 months" in s and "[" not in s and re.search("rose to \u20b9\\d", s) and re.search("fell to \u20b9[\\d,.]+ or lower", s) and "+" not in s)
mp = part(evs, "meaning")
check("writer on: the points come after the cards as a list, numbers filled", mp.startswith("- ") and "times out of 100" in mp and "[" not in mp)
check("writer on: the scores card is the first block", [b["type"] for b in blocks_of(evs)][:2] == ["fact_list", "score_strip"] and blocks_of(evs)[0]["title"] == "Scores card")
check("writer on: one writer call, shown slots and meanings but no values", m.calls == 1 and "[move_up_medium]" in seen[0].messages[-1]["content"]
      and "[move_dn_medium]" in seen[0].messages[-1]["content"] and "+7.7%" not in seen[0].messages[-1]["content"] and "\u20b9" not in seen[0].messages[-1]["content"])
check("no 'buy' in the answer even though the user wrote it", "buy" not in (s + mp).lower())

for label, bad in (("its own digit", "ANSWER: Reliance went up 12% before.\nPOINTS:\n- x"),
                   ("an unknown slot", "ANSWER: It went up [move_year].\nPOINTS:\n- x"),
                   ("advice wording", "ANSWER: You should sell Reliance now.\nPOINTS:\n- x"),
                   ("no shape", "Reliance is fine.")):
    m2, _ = writer(bad)
    a2, _, _ = make_agent(writer_chain=[m2], lead_writer=True)
    e2 = turn(a2, "Tell me about Reliance", "l2")
    s2 = part(e2, "summary")
    check(f"writer text with {label}: replaced by the code-built answer (same shape, numbers from facts)",
          s2.startswith("In times like now, Reliance Industries Limited rose to") and "12%" not in s2 and "sell" not in s2.lower() and part(e2, "meaning").startswith("- "))

# ---- writer off: code-built
a3, _, _ = make_agent()
e3 = turn(a3, "Tell me about Reliance", "l3")
check("writer off, no period named: the code-built answer gives the general picture over 2 weeks, 1.5 months and 6 months",
      part(e3, "summary").startswith("In times like now, Reliance Industries Limited rose to") and "fell to" in part(e3, "summary") and all(d in part(e3, "summary") for d in ("2 weeks", "1.5 months", "6 months")))
check("writer off, no period named: the points give each period's accuracy",
      all(f"For {d}, the rise reading was right" in part(e3, "meaning") and "the fall reading was right" in part(e3, "meaning") for d in ("2 weeks", "1.5 months", "6 months")))
e3b = turn(make_agent()[0], "is reliance good for 1.5 months", "l3b")
check("writer off, one period named: the answer leads with that move and its accuracy",
      "1.5 months" in part(e3b, "summary") and "The rise reading was right 58 of 100 times, the fall reading 53." in part(e3b, "summary") and "6 months" not in part(e3b, "summary"))
check("writer off: two to four points, no 'others' or 'average stock' anywhere", 2 <= part(e3, "meaning").count("\n- ") + 1 <= 4 and "others" not in part(e3, "meaning")
      and "average stock" not in part(e3, "meaning"))
e4 = turn(make_agent()[0], "is reliance good for 6 months", "l4")
check("a stated period leads: 6 months", "6 months" in part(e4, "summary") and "1.5 months" not in part(e4, "summary"))
e5 = turn(make_agent()[0], "Tell me about New Co", "l5")
check("a stock with no scores card keeps the older summary (no 'times like now' claim)", "times like now" not in part(e5, "summary"))

# ---- owner 2026-12-24: the period of an earlier question is not assumed for a new stock; "all 3 periods" gets all three
import json as _json  # noqa: E402


def _router(periods_for):
    def fn(req):
        msg = req.meta["message"]
        kw = req.meta["keyword"]
        named = {"is tcs good for 1.5 months": ["tcs"], "Reliance": ["Reliance"]}.get(msg, [])
        return _json.dumps({"intents": ["stock_overview"], "stock_mentions": named, "uses_my_stock": False, "uses_that_stock": not named,
                            "horizon_words": [], "periods": periods_for[msg], "topic": "", "answers_pending": False, "wants_stock_ideas": False,
                            "asks_forecast": False, "criteria_request": "none", "criteria_text": "", "wants": []})
    return fn


_pf = {"is tcs good for 1.5 months": ["medium"], "Reliance": [], "All 3 periods": ["short", "medium", "long"]}
aP, dpP, _ = make_agent(router_models=[ScriptedModel("fake-router", _router(_pf))])


def _turn_t(msg, cid):
    evs = run(collect(aP, user_id="u_none", message=msg, thread_id="pp", client_message_id=cid, blocks_v=1))
    rec = dpP.records[-1] if hasattr(dpP, "records") else None
    return evs, rec


ep1, _ = _turn_t("is tcs good for 1.5 months", "pp1")
ep2, _ = _turn_t("Reliance", "pp2")
check("a new stock after a 1.5-month question (model: no period): the general picture over all three periods, not 1.5 months only",
      all(d in part(ep2, "summary") for d in ("2 weeks", "1.5 months", "6 months")) and "Reliance" in part(ep2, "summary"))
ep3, _ = _turn_t("All 3 periods", "pp3")
check("'All 3 periods' (model: all three): the answer covers all three periods",
      all(d in part(ep3, "summary") for d in ("2 weeks", "1.5 months", "6 months")))

check("check: a period jammed straight after a number ('52 1.5 months out of 100') is refused",
      "period_misplaced" in L.check("It went up [move_up_medium] or more within 1.5 months.", ["It beat most stocks [most_medium] 1.5 months out of 100."],
                                    {**slots, "most_medium": L.Slot("52", "x")}, [], ""))

_sl3 = {"most_short": L.Slot("51", "x"), "most_long": L.Slot("57", "x"), "move_up_long": L.Slot("16%", "UP")}
check("check: an answer over several periods needs the period in each point with a number",
      "point_no_period" in L.check("It went up [move_up_long] or more within 6 months.", ["It beat most stocks [most_short] times out of 100.", "It beat most stocks [most_long] times out of 100."], _sl3, [], "")
      and "point_no_period" not in L.check("It went up [move_up_long] or more within 6 months.", ["Within 2 weeks, it beat most stocks [most_short] times out of 100.", "Within 6 months, it beat most stocks [most_long] times out of 100."], _sl3, [], ""))

# ---- owner 2026-12-24: a refused text gets ONE more try with the reasons, before the code-built text
_texts = ["ANSWER: In times like now, Reliance rose to [move_up_medium] or more and fell to [move_dn_medium].\nPOINTS:\n- It beat most stocks [most_medium] times out of 100."
          " The rise reading was right [accuracy_up_medium] out of 100 times, the fall [accuracy_dn_medium].",
          "ANSWER: In times like now, Reliance rose to [move_up_medium] or more and fell to [move_dn_medium] within 1.5 months.\nPOINTS:\n- It beat most stocks [most_medium] times out of 100."
          "\n- The rise reading was right [accuracy_up_medium] out of 100 times, the fall [accuracy_dn_medium]."]
_seenR = []


def _retry_fn(req):
    _seenR.append(req)
    return _texts[min(len(_seenR), 2) - 1]


aR, _, _ = make_agent(writer_chain=[ScriptedModel("fake-lead", _retry_fn)], lead_writer=True)
eR = turn(aR, "is reliance good for 1.5 months", "lr1")
check("a refused text (no period) gets one more try with the reason in plain words, and the fixed text is shown",
      len(_seenR) == 2 and "say over how long" in _seenR[1].messages[-1]["content"] and "rose to" in part(eR, "summary") and "or lower" in part(eR, "summary")
      and part(eR, "meaning").startswith("- It beat most stocks"))

# ---- a stock name the router model copied from an EARLIER message is not a stock named now
_pc = {"is tcs good for 1.5 months": (["tcs"], ["medium"]), "All 3 periods": (["tcs"], ["short", "medium", "long"])}


def _copy_router(req):
    msg = req.meta["message"]
    named, periods = _pc[msg]
    return _json.dumps({"intents": ["stock_overview"], "stock_mentions": named, "uses_my_stock": False, "uses_that_stock": False,
                        "horizon_words": [], "periods": periods, "topic": "", "answers_pending": False, "wants_stock_ideas": False,
                        "asks_forecast": False, "criteria_request": "none", "criteria_text": "", "wants": []})


aC, _, _ = make_agent(router_models=[ScriptedModel("fake-router", _copy_router)])
run(collect(aC, user_id="u_none", message="is tcs good for 1.5 months", thread_id="cp", client_message_id="cp1", blocks_v=1))
eC = run(collect(aC, user_id="u_none", message="All 3 periods", thread_id="cp", client_message_id="cp2", blocks_v=1))
check("'All 3 periods' with the earlier stock copied by the model: still that stock (from focus), no 'Assuming you mean' line",
      "Tata Consultancy" in part(eC, "summary") and "Assuming you mean" not in part(eC, "summary"))

print(f"\n{len(failures)} failed" if failures else "\nALL CHECKS PASSED")
sys.exit(1 if failures else 0)
