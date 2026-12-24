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
p = L.parse_writer("ANSWER: In times like now, X went up [move_medium] or more.\nPOINTS:\n- one\n- two")
check("parse: answer and two points", p == ("In times like now, X went up [move_medium] or more.", ["one", "two"]))
check("parse: no ANSWER line = None", L.parse_writer("hello") is None)
slots = {"move_medium": L.Slot("+4.8%", "went UP"), "accuracy_medium": L.Slot("64%", "accuracy")}
check("check: known slots, plain words = fine", L.check("It went up [move_medium] within 1.5 months.", ["Right [accuracy_medium] of the time."], slots, [], "") == [])
check("check: an unknown slot is refused", "unknown_slot:move_long" in L.check("It went up [move_long].", ["x"], slots, [], ""))
check("check: a digit of its own is refused", "prose" in L.check("It went up 5% within 1.5 months.", ["x"], slots, [], ""))
check("check: a number word is refused", "prose" in L.check("It rose sixty times.", ["x"], slots, [], ""))
check("check: advice wording is refused", "wording" in L.check("You should buy it now.", ["x"], slots, [], ""))
check("check: no points is refused", "no_points" in L.check("It went up [move_medium].", [], slots, [], ""))
check("check: 'similar 1.5\u2011month periods' (a special hyphen) and 'the Nifty 50' are plain words", L.check("It went up [move_medium].", ["It beat the Nifty 50 [nifty_medium] out of 100 in similar 1.5\u2011month periods."], {**slots, "nifty_medium": L.Slot("49", "x")}, [], "") == [])
check("check: the answer must name the resolved company (not an old name)", "stock_name" in L.check("In times like now, Zomato went up [move_medium].", ["x"], slots, [], "", "Eternal Limited")
      and L.check("In times like now, Eternal went up [move_medium].", ["x"], slots, [], "", "Eternal Limited") == [])
check("check: 'matched the market' misstates a count and is refused", "count_verb" in L.check("It went up [move_medium].", ["It matched the market [move_medium] out of 100."], slots, [], ""))
check("check: an answer with a number must say over how long", "no_period" in L.check("It went up [move_medium].", ["x"], slots, [], "", "", "medium")
      and "no_period" not in L.check("It went up [move_medium] within 1.5 months.", ["x"], slots, [], "", "", "medium"))
check("fill: slots become the facts' own text; a move always reads 'or more'", L.fill("Up [move_medium], right [accuracy_medium].", slots) == "Up +4.8% or more, right 64%.")
check("fill: a point gets a capital letter and a full stop", L.fill("it beat most stocks [accuracy_medium] of the time", slots) == "It beat most stocks 64% of the time.")
check("the prompt asks for slots, never numbers, and names the period words", "[move_medium]" in prompts.LEAD_SYSTEM and "Never write a digit" in prompts.LEAD_SYSTEM
      and all(d in prompts.LEAD_SYSTEM for d in L.DURATION_PHRASES))

# ---- through the real graph, writer on
good = ("ANSWER: In times like now, Reliance went up [move_medium] or more within 1.5 months. This reading was right [accuracy_medium] of the time before.\n"
        "POINTS:\n- [move_medium] is how far it rose at some point, not a promise.\n- It beat most stocks [most_medium] times out of 100.")
m, seen = writer(good)
agent, deps, _ = make_agent(writer_chain=[m], lead_writer=True)
evs = turn(agent, "Should I buy Reliance", "l1")
s = part(evs, "summary")
check("writer on: the decision line first, then the writer's answer with the numbers filled in by code",
      s.startswith("Ask AI can't advise what to do with a stock.") and "within 1.5 months" in s and "[" not in s and re.search(r"went up \d", s) and "+" not in s)
mp = part(evs, "meaning")
check("writer on: the points come after the cards as a list, numbers filled", mp.startswith("- ") and "times out of 100" in mp and "[" not in mp)
check("writer on: the scores card is the first block", [b["type"] for b in blocks_of(evs)][:2] == ["fact_list", "score_strip"] and blocks_of(evs)[0]["title"] == "Scores card")
check("writer on: one writer call, shown slots and meanings but no values", m.calls == 1 and "[move_medium]" in seen[0].messages[-1]["content"]
      and "+7.7%" not in seen[0].messages[-1]["content"])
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
          s2.startswith("In times like now, Reliance Industries Limited went") and "12%" not in s2 and "sell" not in s2.lower() and part(e2, "meaning").startswith("- "))

# ---- writer off: code-built
a3, _, _ = make_agent()
e3 = turn(a3, "Tell me about Reliance", "l3")
check("writer off: the code-built answer leads with the 1.5-month move and its accuracy",
      part(e3, "summary").startswith("In times like now, Reliance Industries Limited went up") and "1.5 months" in part(e3, "summary") and "% of the time before" in part(e3, "summary"))
check("writer off: two to four points, no 'others' or 'average stock' anywhere", 2 <= part(e3, "meaning").count("\n- ") + 1 <= 4 and "others" not in part(e3, "meaning")
      and "average stock" not in part(e3, "meaning"))
e4 = turn(make_agent()[0], "is reliance good for 6 months", "l4")
check("a stated period leads: 6 months", "6 months" in part(e4, "summary") and "1.5 months" not in part(e4, "summary"))
e5 = turn(make_agent()[0], "Tell me about New Co", "l5")
check("a stock with no scores card keeps the older summary (no 'times like now' claim)", "times like now" not in part(e5, "summary"))

print(f"\n{len(failures)} failed" if failures else "\nALL CHECKS PASSED")
sys.exit(1 if failures else 0)
