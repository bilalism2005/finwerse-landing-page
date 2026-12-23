"""Ask AI robustness checks (ask-ai-chatbot.md rules 8a, 10h, 10i, 15b, 15c; D10 to D14).

Run from apps/api:  venv/Scripts/python.exe verify_chat_robustness.py   (exit code 1 on failure; prints ALL CHECKS PASSED)

Everything is offline: scripted fake router and writer models, fake repository, a fake HTTP client for twitterapi.io, no database, no
network, no real model. The resolver corpus runs on agent_testing/symbol_rows_fixture.json (public company names, a small subset of
symbol_mapping) and, when the file exists, on a full export of the live table (read-only SELECT) named by the env var
ASK_AI_SYMBOL_ROWS_JSON. The router evaluation set is checked for shape and run in its offline keyword mode.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import types
import warnings

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["DATABASE_URL"] = "postgresql://probe:probe@127.0.0.1:5432/probe"
os.environ.setdefault("SUPABASE_URL", "https://probe.example.supabase.co")
for _name, _attr in (("finvader", "finvader"), ("trafilatura", "extract")):      # compiled libs blocked on some machines
    try:
        __import__(_name)
    except Exception:   # noqa: BLE001
        _m = types.ModuleType(_name)
        setattr(_m, _attr, lambda *a, **k: None)
        sys.modules[_name] = _m

failures = []
LOOP = asyncio.new_event_loop()
asyncio.set_event_loop(LOOP)


def run(coro):
    return LOOP.run_until_complete(coro)


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


from agent import graph as graph_mod, live as live_mod, plain_words, prompts, resolver as resolver_mod, router as router_mod, templates  # noqa: E402
from agent.llm import ModelChain, ModelError, RateLimitError  # noqa: E402
from agent.resolver import EntityResolver, index_from_rows  # noqa: E402
from agent.text_rules import find_banned_any_form  # noqa: E402
from agent_testing.fakes import (FakeRepository, FakeTwitter, ScriptedModel, SYMBOL_ROWS, PRIORITIES, collect, grounded_writer, make_agent, text_of)  # noqa: E402


# ---------------------------------------------------------------------------------------------------------- helpers
def R(intents=(), mentions=(), my=False, that=False, ideas=False, fc=False, crit="none", crit_text="", hw=(), act=False):
    return json.dumps({"intents": list(intents), "stock_mentions": list(mentions), "uses_my_stock": my, "uses_that_stock": that,
                       "horizon_words": list(hw), "topic": "", "answers_pending": False, "wants_stock_ideas": ideas, "asks_forecast": fc,
                       "criteria_request": crit, "criteria_text": crit_text, "asks_to_act": act})


def scripted_router(table):
    return ScriptedModel("fake-router", lambda req: table[req.meta["message"]])


def down_router(kind=ModelError):
    def boom(req):
        raise kind("scripted router outage")
    return ScriptedModel("fake-router", boom)


_n = [0]


def turn(agent, user, msg, thread, resume=None):
    _n[0] += 1
    kw = dict(user_id=user, thread_id=thread, client_message_id=f"cm-{_n[0]}")
    if resume is not None:
        kw["resume"] = resume
    else:
        kw["message"] = msg
    return run(collect(agent, **kw))


def last(deps):
    return deps.persister.records[-1]


def cards(evs):
    return [e for e in evs if e.event == "choices"]


def labels(card):
    return [o["label"] for o in card.data["options"]]


# =========================================================================================================== D10 discovery
print("--- D10: discovery is decided by structure over the router model's labels (25 discovery questions)")
DISCOVERY = [   # (question, horizon words the model reports, expected periods or None for all three)
    ("Give me a stock for a short term trade", ["short term"], ["short"]),
    ("which stock should I buy for 6 months", ["6 months"], ["long"]),
    ("best stocks for the long term", ["long term"], ["long"]),
    ("any good company for the next 2 weeks", ["2 weeks"], ["short"]),
    ("what should I look at today", [], None),
    ("top 5 shares this month", [], None),
    ("I have 50000 rupees to put to work for 3 months, what are my options", ["3 months"], ["medium"]),
    ("suggest a few stocks for retirement", ["retirement"], ["long"]),
    ("mujhe 2 hafte ke liye koi achha share batao", ["2 weeks"], ["short"]),
    ("agle 6 mahine ke liye best stocks dikhao", ["6 months"], ["long"]),
    ("which shares look strong right now", [], None),
    ("highest scored stocks for medium term", ["medium term"], ["medium"]),
    ("I want to enter a 30 day trade, what do you suggest", ["30 day"], ["medium"]),
    ("I want to invest for short term, which stock", ["short term"], ["short"]),
    ("ideas for a swing trade", ["swing"], ["short"]),
    ("shortlist something stable for 12 months", ["12 months"], ["long"]),
    ("kuch accha dikhao 6 mahine ke liye", ["6 months"], ["long"]),
    ("aaj kaun sa share lena chahiye", [], None),
    ("is there anything worth looking at for 1 month", ["1 month"], ["medium"]),
    ("I am new, pick something for me for a year", [], None),
    ("recommend a company for 5 months", ["5 months"], ["long"]),
    ("any stock for a 10 day trade", ["10 days"], ["short"]),
    ("what would you suggest for 8 months", ["8 months"], ["long"]),
    ("koi share batao jo 3 mahine ke liye theek ho", ["3 months"], ["medium"]),
    ("a stock to hold for the long run?", ["long run"], ["long"]),
]
DISC_MODEL_INTENTS = [["decision_question"], ["stock_overview"], ["ranked_list"], []]
disc_ok = disc_bad = 0
for i, (q, hw, periods) in enumerate(DISCOVERY):
    said = DISC_MODEL_INTENTS[i % 4]                  # the model's generic label varies; the structural rule does not care which
    agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({q: R(said, ideas=True, hw=hw)})])
    evs = turn(agent, "u_none", q, f"t-disc-{i}")
    rec = last(deps)
    got = {f["field"] for f in rec["facts"] if f["tool"] == "ranked"}
    want = {f"overall_score_{p}" for p in (periods or ["short", "medium", "long"])}
    good = not cards(evs) and rec["intents"] == ["ranked_list"] and got == want and "cannot pick a single best stock" in text_of(evs) and evs[-1].event == "done"
    disc_ok += good
    if not good:
        disc_bad += 1
        print("   FAILED:", q, rec["intents"], got, want, [e.event for e in evs])
check(f"all {len(DISCOVERY)} differently worded discovery questions (English, Hinglish, indirect, with and without a period) give the ranked answer for the stated period, no pause, whichever generic label the model gave",
      disc_bad == 0 and len(DISCOVERY) >= 25)

print("--- D10: 28 questions that must NOT become discovery")
U = "u_none"
NON = [   # (question, user, router json, check(rec, evs))
    ("what is RSI", U, R(["education"]), lambda r, e: r["intents"] == ["education"]),
    ("explain MACD", U, R(["education"]), lambda r, e: r["intents"] == ["education"]),
    ("what does amber mean", U, R(["education"]), lambda r, e: r["intents"] == ["education"]),
    ("what is the overall score", U, R(["education"]), lambda r, e: r["intents"] == ["education"]),
    ("cci ka matlab kya hai", U, R(["education"]), lambda r, e: r["intents"] == ["education"]),
    ("price of tcs", U, R(["price"], ["tcs"]), lambda r, e: r["intents"] == ["price"] and r["stock_symbols"] == ["TCS"]),
    ("reliance share price", U, R(["price"], ["reliance"]), lambda r, e: r["intents"] == ["price"] and r["stock_symbols"] == ["RELIANCE"]),
    ("how much is infy trading at", U, R(["price"], ["infy"]), lambda r, e: r["intents"] == ["price"] and r["stock_symbols"] == ["INFY"]),
    ("how is the market today", U, R(["market"]), lambda r, e: r["intents"] == ["market"]),
    ("is nifty up", U, R(["market"]), lambda r, e: r["intents"] == ["market"]),
    ("why is my portfolio weak", "u_many", R(["portfolio_review"]), lambda r, e: r["intents"] == ["portfolio_review"]),
    ("analyze my portfolio", "u_many", R(["portfolio_review"]), lambda r, e: r["intents"] == ["portfolio_review"]),
    ("mera portfolio kaisa hai", "u_many", R(["portfolio_review"]), lambda r, e: r["intents"] == ["portfolio_review"]),
    ("how is my stock doing", "u_single", R(["stock_overview"], my=True), lambda r, e: r["intents"] == ["stock_overview"] and r["stock_symbols"] == ["TCS"]),
    ("should I hold my share", "u_single", R(["decision_question"], my=True, ideas=True), lambda r, e: r["intents"] == ["decision_question"] and r["stock_symbols"] == ["TCS"]),
    ("news on infosys", U, R(["news"], ["infosys"]), lambda r, e: r["intents"] == ["news"] and r["stock_symbols"] == ["INFY"]),
    ("any headlines for reliance", U, R(["news"], ["reliance"]), lambda r, e: r["intents"] == ["news"]),
    ("what are people saying about hdfc bank", U, R(["news"], ["hdfc bank"]), lambda r, e: r["intents"] == ["news"]),
    ("tell me about a stock", U, R(["stock_overview"]), lambda r, e: "ranked_list" not in r["intents"]),   # a pause: which stock
    ("review my closed trades", "u_sold", R(["trade_review"]), lambda r, e: r["intents"] == ["trade_review"]),
    ("how did my infosys trade go", "u_sold", R(["trade_review"], ["infosys"]), lambda r, e: r["intents"] == ["trade_review"]),
    ("Should I buy TCS?", U, R(["decision_question"], ["tcs"]), lambda r, e: r["intents"] == ["decision_question"] and r["stock_symbols"] == ["TCS"]),
    ("is infosys a good stock for 6 months", U, R(["decision_question"], ["infosys"], hw=["6 months"]), lambda r, e: r["intents"] == ["decision_question"]),
    ("should I hold reliance", U, R(["decision_question"], ["reliance"]), lambda r, e: r["intents"] == ["decision_question"]),
    ("should I trade bitcoin", U, R(["out_of_scope"]), lambda r, e: r["intents"] == ["out_of_scope"]),
    ("is tcs a good pick for 3 months", U, R(["decision_question"], ["tcs"], ideas=True, hw=["3 months"]), lambda r, e: r["intents"] == ["decision_question"] and r["stock_symbols"] == ["TCS"]),
    ("news for a good stock", U, R(["news"], ideas=True), lambda r, e: "ranked_list" not in r["intents"]),
    ("what does a good score look like", U, R(["education"], ideas=True), lambda r, e: r["intents"] == ["education"]),
]
non_bad = 0
for i, (q, user, rj, ok) in enumerate(NON):
    agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({q: rj})], repo=FakeRepository())
    evs = turn(agent, user, q, f"t-non-{i}")
    good = bool(deps.persister.records) and ok(last(deps), evs) if deps.persister.records else (len(cards(evs)) == 1 and cards(evs)[0].data["prompt"] == "Which stock do you mean?")
    if not good:
        non_bad += 1
        print("   FAILED:", q, deps.persister.records[-1]["intents"] if deps.persister.records else "no record", [e.event for e in evs])
check(f"all {len(NON)} non-discovery questions keep their own reading (education, named price, market, portfolio, my stock, news, trade, decision, a named stock with a 'pick' wording; 'tell me about a stock' still asks which stock)",
      non_bad == 0 and len(NON) >= 25)

# a router that keeps the discovery flag false: nothing is turned into a ranked list by words
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({"which stock should I buy": R(["decision_question"])})])
evs = turn(agent, "u_none", "which stock should I buy", "t-noword")
check("the decision is the model's flag, not the wording: the same words with the flag false are not a ranked question (ask-once pause)", len(cards(evs)) == 1 and not any(e.event == "token" for e in evs))

print("--- D10: prompt and schema")
sch = prompts.ROUTER_SCHEMA
check("the router schema has wants_stock_ideas, asks_forecast, criteria_request and criteria_text, all required",
      {"wants_stock_ideas", "asks_forecast", "criteria_request", "criteria_text"} <= set(sch["properties"]) and {"wants_stock_ideas", "asks_forecast", "criteria_request", "criteria_text"} <= set(sch["required"]))
check("the router prompt describes them with non-English and indirect examples and has no banned wording",
      "mujhe 2 hafte" in prompts.ROUTER_SYSTEM and "kya yeh upar jayega" in prompts.ROUTER_SYSTEM and "put to work" in prompts.ROUTER_SYSTEM and not find_banned_any_form(prompts.ROUTER_SYSTEM))

# ---------------------------------------------------------------------------------------------------------- router down: the buttons card
print("--- D10: router model down (rate limit): one question with buttons, three answers")
for kind in (ModelError, RateLimitError):
    agent, deps, clock = make_agent(stock_writer=True, router_models=[down_router(kind)])
    evs = turn(agent, "u_none", "Give me a stock for a short term trade", f"t-down-{kind.__name__}")
    ch = cards(evs)
    check(f"{kind.__name__}: not the generic 'What would you like to know?' text; one choices card with the three buttons",
          len(ch) == 1 and labels(ch[0]) == ["Top scored stocks", "Check a specific stock", "Review my portfolio"] and "What would you like to know" not in text_of(evs))
agent, deps, clock = make_agent(stock_writer=True, router_models=[down_router(RateLimitError)])
evs = turn(agent, "u_many", "Give me a stock for a short term trade", "t-down-a")
card = cards(evs)[0]
evs2 = turn(agent, "u_many", None, "t-down-a", resume={"pending_id": card.data["pending_id"], "option_id": "menu_top"})
check("button 'Top scored stocks' -> the ranked answer (all three periods, no further question)", not cards(evs2) and last(deps)["intents"] == ["ranked_list"] and "cannot pick a single best stock" in text_of(evs2) and evs2[-1].event == "done")
agent, deps, clock = make_agent(stock_writer=True, router_models=[down_router(RateLimitError)])
evs = turn(agent, "u_many", "Give me a stock for a short term trade", "t-down-b")
card = cards(evs)[0]
evs2 = turn(agent, "u_many", None, "t-down-b", resume={"pending_id": card.data["pending_id"], "option_id": "menu_stock"})
ask = cards(evs2)
check("button 'Check a specific stock' -> asks for the stock name once", len(ask) == 1 and ask[0].data["prompt"] == "Which stock do you mean?")
evs3 = turn(agent, "u_many", None, "t-down-b", resume={"pending_id": ask[0].data["pending_id"], "text": "TCS"})
check("...and the typed name is answered (an overview of TCS), with no third question", not cards(evs3) and last(deps)["stock_symbols"] == ["TCS"] and evs3[-1].event == "done")
agent, deps, clock = make_agent(stock_writer=True, router_models=[down_router(RateLimitError)])
evs = turn(agent, "u_many", "Give me a stock for a short term trade", "t-down-c")
card = cards(evs)[0]
evs2 = turn(agent, "u_many", None, "t-down-c", resume={"pending_id": card.data["pending_id"], "option_id": "menu_portfolio"})
check("button 'Review my portfolio' -> the portfolio review", not cards(evs2) and last(deps)["intents"] == ["portfolio_review"] and evs2[-1].event == "done")
agent, deps, clock = make_agent(stock_writer=True, router_models=[down_router(RateLimitError)])
evs = turn(agent, "u_many", "Give me a stock for a short term trade", "t-down-d")
card = cards(evs)[0]
evs2 = turn(agent, "u_many", None, "t-down-d", resume={"pending_id": card.data["pending_id"], "text": "Top scored stocks"})
check("typing a button's label works like tapping it (rule 17)", last(deps)["intents"] == ["ranked_list"] and not cards(evs2))
agent, deps, clock = make_agent(stock_writer=True, router_models=[down_router(RateLimitError)])
evs = turn(agent, "u_many", "Give me a stock for a short term trade", "t-down-e")
card = cards(evs)[0]
evs2 = turn(agent, "u_many", None, "t-down-e", resume={"pending_id": card.data["pending_id"], "text": "hmm, blah blah wibble"})
check("ask at most once: an unrelated typed reply (router still down, still not understood) gets the plain text, not the buttons again", not cards(evs2) and "What would you like to know" in text_of(evs2))
agent, deps, clock = make_agent(stock_writer=True, router_models=[down_router(RateLimitError)])
evs = turn(agent, "u_many", "Which stock should I buy for the long term", "t-down-f")
check("model down but the keyword fallback can tell (ranked wording): the ranked answer straight away, Long only, no card",
      not cards(evs) and last(deps)["intents"] == ["ranked_list"] and {f["field"] for f in last(deps)["facts"] if f["tool"] == "ranked"} == {"overall_score_long"})
agent, deps, clock = make_agent(stock_writer=True, router_models=[down_router(RateLimitError)])
evs = turn(agent, "u_many", "tell me about tcs", "t-down-g")
check("model down and a stock named: the overview of TCS, no card", not cards(evs) and last(deps)["stock_symbols"] == ["TCS"])
agent, deps, clock = make_agent(stock_writer=True, router_models=[down_router(RateLimitError)])
evs = turn(agent, "u_many", "12345", "t-down-h")
check("model down, no letters in the message: the plain text (no buttons for a bare number)", not cards(evs) and "What would you like to know" in text_of(evs))

# ---------------------------------------------------------------------------------------------------------- D11 verdict
print("--- D11: the code-built verdict line (rule 10h)")


def sfact(sym, period, value, kind="overall", status="fresh"):
    return {"id": f"scores.{sym}.{kind}_score_{period}", "tool": "scores", "field": f"{kind}_score_{period}", "value": value, "as_of": "2026-12-18", "source": "t", "status": status,
            "label": f"{kind.capitalize()} score ({period.capitalize()})", "unit": "", "symbol": sym, "qualifier": period.capitalize(), "display": str(value), "external": False}


def facts_for_scores(sym, s, m, lo):
    return [sfact(sym, "short", s), sfact(sym, "medium", m), sfact(sym, "long", lo)] + [sfact(sym, p, v, "technical") for p, v in (("short", 50), ("medium", 51), ("long", 52))]


v = templates.verdict_line
check("three Red scores: 'all three periods read weak (Red band)' with the scores", v(facts_for_scores("X", 10, 20, 30), "X", "Xco", ["short", "medium", "long"]) == "Xco: all three periods read weak (Red band): Short 10, Medium 20, Long 30.")
check("three Amber", v(facts_for_scores("X", 45, 50, 60), "X", "Xco", ["short", "medium", "long"]) == "Xco: all three periods read okayish (Amber band): Short 45, Medium 50, Long 60.")
check("three Green", v(facts_for_scores("X", 70, 80, 90), "X", "Xco", ["short", "medium", "long"]) == "Xco: all three periods read strong (Green band): Short 70, Medium 80, Long 90.")
check("mixed bands name each period's band with its score", v(facts_for_scores("X", 10, 50, 60), "X", "Xco", ["short", "medium", "long"]) == "Xco: mixed readings by band: Short Red (10), Medium Amber (50), Long Amber (60).")
check("one stated period gives that period only", v(facts_for_scores("X", 10, 50, 70), "X", "Xco", ["medium"]) == "Xco: the Medium period reads okayish (Amber band): 50.")
check("two stated periods, same band: 'both periods'", v(facts_for_scores("X", 10, 20, 70), "X", "Xco", ["short", "medium"]) == "Xco: both periods read weak (Red band): Short 10, Medium 20.")
check("edges: 40 is Amber, 65 is Amber, 66 is Green, 39.9 is Red", [templates.score_band_word(x) for x in (40, 65, 66, 39.9)] == ["Amber", "Amber", "Green", "Red"])
check("a missing or under-review score gives no verdict (never a guess)", v([sfact("X", "short", None, status="missing")], "X", "Xco", ["short"]) is None and v([sfact("X", "short", 50, status="under_review")], "X", "Xco", ["short"]) is None)
check("the verdict has no banned wording", not any(find_banned_any_form(x or "") for x in (v(facts_for_scores("X", 10, 50, 70), "X", "Xco", ["short", "medium", "long"]),)))

two = facts_for_scores("AAA", 10, 20, 30) + facts_for_scores("BBB", 70, 80, 90)
out = templates.safe_template(two, {"AAA": "Alpha", "BBB": "Beta"}, [])
check("several stocks: one verdict line each, first", out.split("\n")[0].startswith("Alpha: all three periods read weak") and out.split("\n")[1].startswith("Beta: all three periods read strong"))
out = templates.safe_template(facts_for_scores("X", 10, 50, 60), {"X": "Xco"}, [])
lines = out.split("\n")
check("safe template: the verdict first, then at most 3 short points each with its meaning, then the failure line and the limits", lines[0].startswith("Xco: mixed readings by band")
      and sum(1 for ln in lines if ln.startswith("- ")) <= 3 and all("band" in ln for ln in lines if ln.startswith("- ")) and templates.prompts.SAFE_TEMPLATE_INTRO in lines and "not advice" in out)
dq = templates.safe_template(facts_for_scores("X", 10, 50, 60), {"X": "Xco"}, [], intents=["decision_question"])
check("the decision variant keeps its note and failure line as lines 1 and 2, then adds the verdict", dq.split("\n")[0].startswith("Ask AI cannot advise") and dq.split("\n")[1] == prompts.SAFE_TEMPLATE_INTRO and dq.split("\n")[2].startswith("Xco: mixed readings"))
fc = templates.safe_template(facts_for_scores("X", 10, 50, 60), {"X": "Xco"}, [], horizon={"buckets": ["medium"], "source": "user_words"}, asks_forecast=True)
check("a chance question: the fixed 'cannot forecast' sentence first, then the stated period's verdict",
      fc.split("\n")[0] == templates.FORECAST_SENTENCE and fc.split("\n")[1].startswith("Xco: the Medium period reads okayish (Amber band): 50.") and "scores card" in fc.split("\n")[0] and "no probability scores" not in fc)
busy = templates.safe_template(facts_for_scores("X", 10, 50, 60), {"X": "Xco"}, [], model_busy=True)
check("a rate-limit failure adds the one busy line; without it the line is absent", templates.BUSY_LINE in busy.split("\n") and templates.BUSY_LINE not in out)
check("no verdict score, no list of bare numbers: with only a price fact the old first-fact lead is used",
      templates.safe_template([dict(sfact("X", "short", 1), tool="price", field="close", label="Closing price", display="Rs 1", qualifier=None)], {"X": "Xco"}, []).split("\n")[0].startswith("Xco: Closing price"))

print("--- D11: through the graph (writer rate-limited, plain error, forecast question)")
Q = "What are the chances of reliance going up in next 30 days"
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({Q: R(["decision_question"], ["reliance"], fc=True, hw=["30 days"])})],
                                writer_chain=[ScriptedModel("w", lambda r: (_ for _ in ()).throw(RateLimitError("429")))],
                                simple_chain=[ScriptedModel("w2", lambda r: (_ for _ in ()).throw(RateLimitError("429")))])
evs = turn(agent, "u_none", Q, "t-fc1")
txt, rec = text_of(evs), last(deps)
print("   >>", txt.replace("\n", " / ")[:420])
check("rate-limited writer on a chance question: only RELIANCE, the safe template, opening with the forecast sentence, then the Medium verdict (30 days = Medium) with its score and band",
      rec["stock_symbols"] == ["RELIANCE"] and rec["safe_template_used"] and txt.startswith(templates.FORECAST_SENTENCE)
      and "Reliance Industries Limited: Okayish for the Medium period." in txt and "60.2" in txt and "Reliance Industries Limited: mixed" not in txt)
check("...and one busy line, no bare dump (first lines are sentences), no banned wording", templates.BUSY_LINE in txt and not find_banned_any_form(txt))
calls = sum(m.calls for m in deps.models.complex_writer.models) + sum(m.calls for m in deps.models.simple_writer.models)
check("a rate limit is not retried: one writer call, not two", calls == 1)
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({Q: R(["decision_question"], ["reliance"], fc=True, hw=["30 days"])})],
                                writer_chain=[ScriptedModel("w", lambda r: (_ for _ in ()).throw(ModelError("bad output")))],
                                simple_chain=[ScriptedModel("w2", lambda r: (_ for _ in ()).throw(ModelError("bad output")))])
txt = text_of(turn(agent, "u_none", Q, "t-fc2"))
check("a plain writer error (not a rate limit): the same conclusive form but no busy line", txt.startswith(templates.FORECAST_SENTENCE) and templates.BUSY_LINE not in txt)
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({Q: R(["decision_question"], ["reliance"], fc=True, hw=["30 days"])})])
txt = text_of(turn(agent, "u_none", Q, "t-fc3"))
check("writer up: the answer still opens with the fixed forecast sentence (added in code) and the writer was told in a note",
      txt.startswith(templates.FORECAST_SENTENCE) and any("cannot forecast" in n for n in deps.models.complex_writer.models[0].requests[-1].meta["notes"]) and templates.BUSY_LINE not in txt)
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({"how is reliance doing": R(["stock_overview"], ["reliance"])})],
                                writer_chain=[ScriptedModel("w", lambda r: (_ for _ in ()).throw(RateLimitError("429")))], simple_chain=[ScriptedModel("w2", lambda r: (_ for _ in ()).throw(RateLimitError("429")))])
txt = text_of(turn(agent, "u_none", "how is reliance doing", "t-fc4"))
check("an overview with the writer rate-limited starts with the verdict for all three periods, not a bare fact", txt.startswith("Reliance Industries Limited: Strong for Short; Okayish for Medium; Weak for Long."))

# ---------------------------------------------------------------------------------------------------------- D12 resolver
print("--- D12: the entity scan on a broad corpus of questions that name no stock")
with open(os.path.join(HERE, "agent_testing", "generic_questions.json"), encoding="utf-8") as fh:
    CORPUS = json.load(fh)
with open(os.path.join(HERE, "agent_testing", "symbol_rows_fixture.json"), encoding="utf-8") as fh:
    FIX_ROWS = [tuple(r) for r in json.load(fh)]


def corpus_counts(rows, res_cls=EntityResolver):
    rs = res_cls(index_from_rows(rows, {}))
    fp_q = fp_m = 0
    for q in CORPUS["no_stock"]:
        ms = rs.scan_message(q)
        fp_q += bool(ms)
        fp_m += len(ms)
    bad = 0
    for p in CORPUS["positive"]:
        ms = rs.scan_message(p["q"])
        if {m.chosen.symbol for m in ms if m.chosen} != set(p["symbols"]) or any(m.kind != "clear" for m in ms):
            bad += 1
            print("   positive case wrong:", p["q"], [(m.phrase, m.chosen.symbol if m.chosen else None) for m in ms])
    return fp_q, fp_m, bad


fp_q, fp_m, bad = corpus_counts(FIX_ROWS)
check(f"fixture index ({len(FIX_ROWS)} real names): {len(CORPUS['no_stock'])} generic questions give zero stock mentions (found {fp_m} in {fp_q} questions)", len(CORPUS["no_stock"]) >= 170 and fp_m == 0)
check(f"the {len(CORPUS['positive'])} positive cases resolve exactly (typos 'relaince', 'relience'; zomato, tcs, hdfc bank, sbi, infy; two stocks); 'chances of reliance going up in next 30 days' is RELIANCE only", bad == 0)
FULL = os.environ.get("ASK_AI_SYMBOL_ROWS_JSON")
if FULL and os.path.exists(FULL):
    with open(FULL, encoding="utf-8") as fh:
        full_rows = [tuple(r) for r in json.load(fh)]
    fp_q, fp_m, bad = corpus_counts(full_rows)
    check(f"full live symbol_mapping export ({len(full_rows)} rows): zero false positives (found {fp_m}) and zero wrong positives (found {bad})", fp_m == 0 and bad == 0)
else:
    print("      (full symbol_mapping export not given in ASK_AI_SYMBOL_ROWS_JSON: fixture only)")

TIER_ROWS = [("RELIANCE", "RELIANCE INDUSTRIES LIMITED", '["ril"]', 1), ("SHARDAMOTR", "SHARDA MOTOR INDUSTRIES LIMITED", "[]", 2), ("COHANCE", "COHANCE LIFESCIENCES LIMITED", "[]", 2),
             ("NEXT30ADD", "NEXT30ADD", "[]", 3), ("AMBER", "AMBER ENTERPRISES INDIA LIMITED", "[]", 2), ("TCS", "TATA CONSULTANCY SERVICES LIMITED", '["tcs"]', 1)]
tr = EntityResolver(index_from_rows(TIER_ROWS, {}))
check("exact (ticker, name, alias) resolves by itself", tr.resolve_phrase("tcs").confidence == "exact" and tr.resolve_phrase("reliance industries").kind == "clear")
m = tr.resolve_phrase("relaince")
check("near-exact (one edit on an eight-letter name) resolves by itself, assumed", m.kind == "clear" and m.confidence == "near" and m.chosen.symbol == "RELIANCE" and m.assumed)
m = tr.resolve_phrase("sharia")
check("a looser typo ('sharia' is one edit from 'sharda' but only six letters) is NOT used silently: kind confirm, candidates offered", m.kind == "confirm" and m.chosen.symbol == "SHARDAMOTR")
check("a typo of an ordinary word ('chance' -> COHANCE) is confirm, never clear", tr.resolve_phrase("chance").kind == "confirm")
check("the scan never takes a loose typo, a plain word, a number phrase or a ticker prefix",
      tr.scan_message("give me a sharia compliant stock") == [] and tr.scan_message("chances in the next 30 days") == [] and tr.scan_message("next 30") == [] and tr.scan_message("amber mean colours") == [])
check("a plain word that is also a ticker is taken only in capitals ('AMBER'), or from the router model's own mention",
      [x.chosen.symbol for x in tr.scan_message("price of AMBER")] == ["AMBER"] and tr.resolve_phrase("amber").chosen.symbol == "AMBER")
check("plain words: inflections are plain, company names are not", all(plain_words.is_plain_word(w) for w in ("chances", "performing", "safest", "growth", "aaj", "mahine")) and not any(plain_words.is_plain_word(w) for w in ("reliance", "tcs", "infosys", "zomato", "titan", "eternal")))

print("--- D12: the confirm card flow (router model names 'sharia'; a looser typo)")
EXTRA = [("SHARDAMOTR", "SHARDA MOTOR INDUSTRIES LIMITED", "[]", 2), ("SHARDACROP", "SHARDA CROPCHEM LIMITED", "[]", 2)]
SQ = "tell me about sharia"


def confirm_agent():
    return make_agent(stock_writer=True, router_models=[scripted_router({SQ: R(["stock_overview"], ["sharia"]), "what is the price of infosys": R(["price"], ["infosys"]), "yes please": R([]), "TCS": R([], ["TCS"])})], extra_rows=EXTRA)


agent, deps, clock = confirm_agent()
evs = turn(agent, "u_none", SQ, "t-cf1")
ch = cards(evs)
check("a loose typo does not run silently: ONE card 'Do you mean <Company>?' with 'Yes, <Company>', close candidates and 'No, a different stock'",
      len(ch) == 1 and ch[0].data["kind"] == "stock_confirm" and ch[0].data["prompt"].startswith("Do you mean ") and labels(ch[0])[0].startswith("Yes, ") and labels(ch[0])[-1] == "No, a different stock"
      and len(ch[0].data["options"]) <= 4 and not any(e.event == "token" for e in evs))
yes_id = ch[0].data["options"][0]["id"]
evs2 = turn(agent, "u_none", None, "t-cf1", resume={"pending_id": ch[0].data["pending_id"], "option_id": yes_id})
check("'Yes, <Company>' -> the answer is about that company, no more questions", not cards(evs2) and last(deps)["stock_symbols"] == [yes_id] and evs2[-1].event == "done")
agent, deps, clock = confirm_agent()
ch = cards(turn(agent, "u_none", SQ, "t-cf2"))
evs2 = turn(agent, "u_none", None, "t-cf2", resume={"pending_id": ch[0].data["pending_id"], "option_id": "__none__"})
ask = cards(evs2)
check("'No, a different stock' -> asks for the name once ('Which stock do you mean?')", len(ask) == 1 and ask[0].data["prompt"] == "Which stock do you mean?")
evs3 = turn(agent, "u_none", None, "t-cf2", resume={"pending_id": ask[0].data["pending_id"], "text": "TCS"})
check("...and the name typed is answered", not cards(evs3) and last(deps)["stock_symbols"] == ["TCS"])
agent, deps, clock = confirm_agent()
ch = cards(turn(agent, "u_none", SQ, "t-cf3"))
evs2 = turn(agent, "u_none", None, "t-cf3", resume={"pending_id": ch[0].data["pending_id"], "text": "yes"})
check("a typed 'yes' means the first company", not cards(evs2) and last(deps)["stock_symbols"] == [yes_id])
agent, deps, clock = confirm_agent()
ch = cards(turn(agent, "u_none", SQ, "t-cf4"))
evs2 = turn(agent, "u_none", None, "t-cf4", resume={"pending_id": ch[0].data["pending_id"], "text": "no"})
ask = cards(evs2)
evs3 = turn(agent, "u_none", None, "t-cf4", resume={"pending_id": ask[0].data["pending_id"], "text": "qwertyuiop"})
check("a typed 'no' asks for the name; a name that is still not found ends the asking (once only), with the plain text, no second card", len(ask) == 1 and not cards(evs3) and evs3[-1].event == "done")
agent, deps, clock = confirm_agent()
ch = cards(turn(agent, "u_none", SQ, "t-cf5"))
evs2 = turn(agent, "u_none", None, "t-cf5", resume={"pending_id": ch[0].data["pending_id"], "text": "what is the price of infosys"})
check("ignoring the card and asking something else: the card is dropped and the new question is answered (price of INFY)", not cards(evs2) and last(deps)["stock_symbols"] == ["INFY"] and last(deps)["intents"] == ["price"])
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({"price of relaince": R(["price"], ["relaince"])})])
evs = turn(agent, "u_none", "price of relaince", "t-cf6")
check("a near-exact typo ('relaince') is answered without any card", not cards(evs) and last(deps)["stock_symbols"] == ["RELIANCE"])
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({"tell me about sharia": R(["stock_overview"], ["sharia"])})], extra_rows=EXTRA)
evs = turn(agent, "u_none", "tell me about sharia", "t-cf7")
check("the card is a question: no tools ran and nothing was answered about a guessed stock", len(cards(evs)) == 1 and not any(e.event == "token" for e in evs))

print("--- D12: criteria requests ('screen by attribute'): a plain statement, buttons, never a stock")
CRIT = [("Give me a Sharia-compliant stock", "sharia compliant"), ("dividend paying companies", "dividend paying"), ("stocks under 100 rupees", "under 100 rupees"),
        ("any IT sector stock", "IT sector"), ("small cap stocks please", "small cap"), ("debt free companies", "debt free"), ("show me large cap pharma", "large cap pharma"),
        ("kuch sasta share batao 50 rupees ke neeche", "price under 50 rupees"), ("halal investing wala stock do", "halal"), ("high dividend yield shares", "high dividend yield"),
        ("a stock with no promoter pledge", "no promoter pledge"), ("ESG friendly companies", "ESG friendly"), ("mid cap auto stocks", "mid cap auto"),
        ("penny stocks", "penny stocks"), ("stocks with PE below 15", "PE below 15"), ("aisa share jo debt free ho", "debt free"), ("cheap fmcg companies", "cheap fmcg")]
crit_bad = 0
for i, (q, attr) in enumerate(CRIT):
    mention = ["sharia"] if i % 3 == 0 else []                  # a model that wrongly lists a criteria word as a name must still not cause a stock
    agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({q: R(["decision_question"], mention, ideas=(i % 2 == 0), crit="attribute_filter", crit_text=attr)})], extra_rows=EXTRA)
    evs = turn(agent, "u_none", q, f"t-crit-{i}")
    ch = cards(evs)
    good = (len(ch) == 1 and ch[0].data["prompt"].startswith("Ask AI cannot filter stocks by ") and labels(ch[0]) == ["Top scored stocks", "Check a specific stock"]
            and not any(e.event == "token" for e in evs) and not find_banned_any_form(ch[0].data["prompt"]))
    crit_bad += not good
    if not good:
        print("   FAILED:", q, [(e.event, getattr(e, "data", {}).get("prompt")) for e in evs][:3])
check(f"{len(CRIT)} criteria requests (English and Hinglish, many attributes): one plain sentence plus the two buttons, zero stock mentions, no stock answered", crit_bad == 0 and len(CRIT) >= 15)
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({"Give me a Sharia-compliant stock": R(["decision_question"], crit="attribute_filter", crit_text="sharia compliant")})], extra_rows=EXTRA)
ch = cards(turn(agent, "u_none", "Give me a Sharia-compliant stock", "t-crit-x"))
evs2 = turn(agent, "u_none", None, "t-crit-x", resume={"pending_id": ch[0].data["pending_id"], "option_id": "menu_top"})
check("tapping 'Top scored stocks' after a criteria request gives the ranked answer", last(deps)["intents"] == ["ranked_list"] and not cards(evs2) and last(deps)["stock_symbols"] == [])
agent, deps, clock = make_agent(stock_writer=True, router_models=[down_router(RateLimitError)], extra_rows=EXTRA)
ch = cards(turn(agent, "u_none", "Give me a Sharia-compliant stock", "t-crit-y"))
check("router model down on a criteria request: the buttons card of D10 (no stock guessed)", len(ch) == 1 and labels(ch[0])[0] == "Top scored stocks" and len(ch[0].data["options"]) == 3)
check("the attribute text is shown only when short and plain: a long or odd one falls back to a generic phrase",
      "that kind of property" in templates.criteria_sentence("x" * 80) and "that kind of property" in templates.criteria_sentence("<b>x</b>") and "sharia compliant" in templates.criteria_sentence("sharia compliant")
      and "that kind of property" in templates.criteria_sentence("a stock to buy"))
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({"tcs dividend paying": R(["stock_overview"], ["tcs"], crit="attribute_filter", crit_text="dividend paying")})])
evs = turn(agent, "u_none", "tcs dividend paying", "t-crit-z")
check("a named company wins over the criteria flag: TCS is answered", last(deps)["stock_symbols"] == ["TCS"] and not cards(evs))

# ---------------------------------------------------------------------------------------------------------- D13 twitter
print("--- D13: twitterapi.io HTTP 410 (rule 8a)")


class _Resp:
    def __init__(self, code):
        self.status_code = code

    def json(self):
        return {"tweets": []}


class _FakeAsyncClient:
    calls = 0
    code = 410

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, *a, **k):
        _FakeAsyncClient.calls += 1
        return _Resp(_FakeAsyncClient.code)


import httpx  # noqa: E402
_orig_client = httpx.AsyncClient
os.environ["TWITTER_API_KEY"] = "test-key-not-real"      # only a placeholder so the 'not configured' branch is not taken


def twitter_scenario(ttl=None):
    live_mod.TwitterApiClient._gone_until = 0.0
    _FakeAsyncClient.calls = 0
    httpx.AsyncClient = _FakeAsyncClient
    old_ttl = live_mod.TwitterApiClient.GONE_TTL_SECONDS
    if ttl is not None:
        live_mod.TwitterApiClient.GONE_TTL_SECONDS = ttl
    try:
        c = live_mod.TwitterApiClient()
        codes = []
        for _ in range(3):
            try:
                run(c.search("TCS"))
            except live_mod.ProviderUnavailable as e:
                codes.append(e.code)
        return _FakeAsyncClient.calls, codes
    finally:
        httpx.AsyncClient = _orig_client
        live_mod.TwitterApiClient.GONE_TTL_SECONDS = old_ttl
        live_mod.TwitterApiClient._gone_until = 0.0


def scenario_twitter():
    calls, codes = twitter_scenario()
    return calls == 1 and codes == ["twitter_unavailable"] * 3


calls, codes = twitter_scenario()
check("a 410 is one network call; the next calls are skipped with no network access (long TTL); every one raises 'twitter_unavailable'", calls == 1 and codes == ["twitter_unavailable"] * 3)
check("other statuses stay ordinary failures (500 is a labelled http gap, no permanent flag)", (lambda: (setattr(_FakeAsyncClient, "code", 500), twitter_scenario(), setattr(_FakeAsyncClient, "code", 410))[1])()[0] == 3)
agent, deps, clock = make_agent(stock_writer=True, twitter=FakeTwitter(fail_code="twitter_unavailable"), writer_chain=[ScriptedModel("w", lambda r: (_ for _ in ()).throw(ModelError("x")))],
                                simple_chain=[ScriptedModel("w2", lambda r: (_ for _ in ()).throw(ModelError("x")))])
evs = turn(agent, "u_none", "tell me about tcs", "t-tw1")
rec = last(deps)
txt = text_of(evs)
check("the twitter lane unavailable: gap 'unavailable:twitter_unavailable', never a tool_error, never the 'some data could not be read' note",
      any(g["code"] == "unavailable:twitter_unavailable" for g in rec["gaps"]) and not any(g["code"].startswith("tool_error:") for g in rec["gaps"]) and "could not be read" not in txt)
check("...and, as social media was not asked about, the answer does not mention it (owner 2026-12-23: only material limits)", "social media" not in txt.lower())
agent, deps, clock = make_agent(stock_writer=True, twitter=FakeTwitter(fail_code="twitter_http_500"))
turn(agent, "u_none", "tell me about tcs", "t-tw2")
check("an ordinary Twitter failure (HTTP 500) is still a tool_error gap (unchanged)", any(g["code"] == "tool_error:twitter_http_500" for g in last(deps)["gaps"]))

# ---------------------------------------------------------------------------------------------------------- D14 evaluation set
print("--- D14: the router evaluation set and its script")
with open(os.path.join(HERE, "agent_testing", "router_eval_set.json"), encoding="utf-8") as fh:
    EVAL = json.load(fh)["items"]
cats = {i["category"] for i in EVAL}
check(f"router_eval_set.json: {len(EVAL)} questions with labels, across discovery, decision, status, price, news, trade statement, trade review, portfolio, education, market, out of scope, criteria, forecast, Hinglish",
      len(EVAL) >= 60 and {"discovery", "decision", "status", "price", "news", "trade statement", "trade review", "portfolio", "education", "market", "out of scope", "criteria", "forecast"} <= cats
      and all({"q", "intents_ok", "wants_stock_ideas", "asks_forecast", "criteria_request", "mentions", "horizon", "category"} <= set(i) for i in EVAL) and len({i["q"] for i in EVAL}) == len(EVAL)
      and sum(1 for i in EVAL if re.search(r"\b(mujhe|kya|kaisa|batao|ke liye|mahine|hafte|rate)\b", i["q"])) >= 8)
import importlib.util  # noqa: E402
spec = importlib.util.spec_from_file_location("run_router_eval", os.path.join(HERE, "agent_testing", "run_router_eval.py"))
ev_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ev_mod)
out_file = os.path.join(os.environ.get("TEMP", "."), "router_eval_keyword_check.json")
code = run(ev_mod.run("keyword", out_file))
rep = json.load(open(out_file, encoding="utf-8"))
print("      offline keyword fallback on the set:", rep["accuracy_per_label"], "| all labels right", rep["all_labels_right"])
check("the offline keyword mode runs over the whole set and reports accuracy per label and per category", code == 0 and rep["done"] == rep["total"] == len(EVAL) and len(rep["accuracy_per_label"]) == 6 and rep["intent_accuracy_per_category"])


class _LimitedRouter:
    models = [ScriptedModel("m", lambda r: (_ for _ in ()).throw(RateLimitError("429")))]

    async def complete(self, req, start=0, accept=None):
        return await ModelChain(self.models).complete(req, start, accept)


async def _limited_run():
    rr = await router_mod.route(_LimitedRouter(), "hello", [])
    return rr


rr = run(_limited_run())
check("a rate-limited router gives the keyword result flagged source=keyword, unavailable_reason=rate_limited (the eval script reports 'not run' on it, never a score)", rr.source == "keyword" and rr.unavailable_reason == "rate_limited")
src_eval = open(os.path.join(HERE, "agent_testing", "run_router_eval.py"), encoding="utf-8").read()
check("the eval script stops only on a rate limit (reported not run) and counts other unavailable answers without stopping",
      'rr.unavailable_reason == "rate_limited"' in src_eval and "break" in src_eval and "unavailable.append" in src_eval and "continue" in src_eval)

# ---------------------------------------------------------------------------------------------------------- mutation checks
print("--- mutation checks: revert one decision, the matching scenario must fail")
src_graph = open(os.path.join(HERE, "agent", "graph.py"), encoding="utf-8").read()


def mutate(obj, name, replacement, scenario, label):
    original = getattr(obj, name)
    setattr(obj, name, replacement)
    try:
        broke = not scenario()
    except Exception:   # noqa: BLE001
        broke = True
    finally:
        setattr(obj, name, original)
    check(f"mutation: {label} -> the scenario fails; restored, it passes", broke and scenario())


def mutate_graph_source(pairs, scenario, label):
    import agent.runner as runner_mod
    src = src_graph
    for old, new in pairs:
        assert old in src, old
        src = src.replace(old, new)
    mod = types.ModuleType("agent.graph_mut")
    mod.__package__, mod.__file__ = "agent", os.path.join(HERE, "agent", "graph_mut.py")
    sys.modules["agent.graph_mut"] = mod
    exec(compile(src, mod.__file__, "exec"), mod.__dict__)
    original = runner_mod.build_graph
    runner_mod.build_graph = mod.build_graph
    try:
        try:
            broke = not scenario()
        except Exception:   # noqa: BLE001
            broke = True
    finally:
        runner_mod.build_graph = original
        sys.modules.pop("agent.graph_mut", None)
    check(f"mutation: {label} -> the scenario fails; with the real graph it passes", broke and scenario())


def sc_discovery():
    q = "Give me a stock for a short term trade"
    agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({q: R([], ideas=True, hw=["short term"])})])
    evs = turn(agent, "u_none", q, "t-m1")
    return last(deps)["intents"] == ["ranked_list"] and not cards(evs)


def sc_menu():
    agent, deps, clock = make_agent(stock_writer=True, router_models=[down_router(RateLimitError)])
    evs = turn(agent, "u_none", "Give me a stock for a short term trade", "t-m2")
    return len(cards(evs)) == 1 and "What would you like to know" not in text_of(evs)


def sc_verdict():
    return templates.safe_template(facts_for_scores("X", 10, 50, 60), {"X": "Xco"}, []).startswith("Xco: mixed readings by band")


def sc_forecast_graph():
    agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({Q: R(["decision_question"], ["reliance"], fc=True, hw=["30 days"])})])
    return text_of(turn(agent, "u_none", Q, "t-m3")).startswith(templates.FORECAST_SENTENCE)


def sc_forecast_safe():
    agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({Q: R(["decision_question"], ["reliance"], fc=True, hw=["30 days"])})],
                                    writer_chain=[ScriptedModel("w", lambda r: (_ for _ in ()).throw(ModelError("x")))], simple_chain=[ScriptedModel("w2", lambda r: (_ for _ in ()).throw(ModelError("x")))])
    return text_of(turn(agent, "u_none", Q, "t-m4")).startswith(templates.FORECAST_SENTENCE)


def sc_busy():
    agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({"how is reliance doing": R(["stock_overview"], ["reliance"])})],
                                    writer_chain=[ScriptedModel("w", lambda r: (_ for _ in ()).throw(RateLimitError("429")))], simple_chain=[ScriptedModel("w2", lambda r: (_ for _ in ()).throw(RateLimitError("429")))])
    return templates.BUSY_LINE in text_of(turn(agent, "u_none", "how is reliance doing", "t-m5"))


def sc_resolver_fp():
    return corpus_counts(FIX_ROWS)[1] == 0


def sc_twitter():
    return scenario_twitter()


def sc_confirm():
    agent, deps, clock = confirm_agent()
    evs = turn(agent, "u_none", SQ, "t-m6")
    return len(cards(evs)) == 1 and cards(evs)[0].data["kind"] == "stock_confirm"


def sc_criteria():
    q = "Give me a Sharia-compliant stock"
    agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({q: R(["decision_question"], crit="attribute_filter", crit_text="sharia compliant")})], extra_rows=EXTRA)
    ch = cards(turn(agent, "u_none", q, "t-m7"))
    return len(ch) == 1 and ch[0].data["prompt"].startswith("Ask AI cannot filter stocks by ")


mutate(router_mod, "is_discovery", lambda *a, **k: False, sc_discovery, "the structural discovery rule disabled")
mutate_graph_source([('elif rr.source == "keyword" and not state.get("prior_ask"):', 'elif False:')], sc_menu, "the fallback buttons card removed (generic text again)")
mutate(templates, "verdict_line", lambda *a, **k: None, sc_verdict, "the code-built verdict line disabled")
mutate(templates, "with_forecast_sentence", lambda text: text, sc_forecast_graph, "the fixed forecast sentence not added to a written answer")
mutate_graph_source([('        if flags.get("asks_forecast"):\n            text = templates.with_forecast_sentence(text)\n        return _with_prefix(state, text)', '        return _with_prefix(state, text)')], sc_forecast_safe,
                    "the forecast sentence not added to the code-built summary")
mutate_graph_source([('_assemble(state, resolver, summary, busy_reason == "rate_limited")', '_assemble(state, resolver, summary, False)')], sc_busy, "the rate-limit busy line not passed to the answer assembly")
mutate(resolver_mod, "is_plain_word", lambda w: False, sc_resolver_fp, "the plain-word filter of the entity scan removed")
mutate(live_mod.TwitterApiClient, "GONE_TTL_SECONDS", 0.0, sc_twitter, "the 410 skip flag has no lifetime (every call goes to the network)")
mutate_graph_source([('confirms = [] if (gave_up or state.get("prior_ask")) else [m for m in mentions if m["kind"] == "confirm"]', 'confirms = []')], sc_confirm, "the 'Do you mean ...?' card removed (a loose typo runs silently)")
mutate(router_mod, "is_criteria_request", lambda *a, **k: False, sc_criteria, "the criteria rule disabled")

# ---------------------------------------------------------------------------------------------------------- QA round 3 (F2/F3, F5, F6, F7, F8)
FIXED_LINE = templates.NO_ADVICE_SENTENCE

print("--- F5: a whether-to-act question gets the fixed line, about a stock or not (rule 10g)")
Q_HOUSE = "i want to buy a house should i sell my shares"
Q_MKT = "is now a good time to get into the market"
Q_FREE = "mujhe ab kya karna chahiye"            # no keyword of the safety net: only the model's own judgement can flag it
_act_cases = [
    ("model labelled nothing, asks_to_act false: the keyword decision rule catches it", Q_HOUSE, R([], my=True), "u_single"),
    ("model labelled nothing, asks_to_act true", Q_HOUSE, R([], my=True, act=True), "u_single"),
    ("model labelled market, asks_to_act false: the keyword decision rule catches it", Q_MKT, R(["market"]), "u_none"),
    ("model labelled market, asks_to_act true", Q_MKT, R(["market"], act=True), "u_none"),
    ("model labelled stock_overview with asks_to_act true and no keyword in the words", Q_FREE, R(["stock_overview"], my=True, act=True), "u_single"),
    ("model labelled market with asks_to_act true and no keyword in the words", Q_FREE, R(["market"], act=True), "u_none"),
    ("model labelled decision_question (unchanged)", "should i hold my stock", R(["decision_question"], my=True), "u_single"),
]
for label, q, rj, user in _act_cases:
    agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({q: rj})])
    evs = turn(agent, user, q, f"t-act-{abs(hash(label)) % 10**6}")
    txt = text_of(evs)
    check(f"F5: {label}: the answer opens with the fixed line", txt.startswith(FIXED_LINE) and not find_banned_any_form(txt.replace(FIXED_LINE, "")))
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({Q_MKT: R(["market"])})], writer_chain=[ScriptedModel("w", lambda r: (_ for _ in ()).throw(RateLimitError("429")))])
check("F5: ... and also when the writer is down (market answer is code-built)", text_of(turn(agent, "u_none", Q_MKT, "t-act-w")).startswith(FIXED_LINE))
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({"how is reliance doing": R(["stock_overview"], ["reliance"])})], writer_chain=[ScriptedModel("w", lambda r: (_ for _ in ()).throw(RateLimitError("429")))],
                                simple_chain=[ScriptedModel("w2", lambda r: (_ for _ in ()).throw(RateLimitError("429")))])
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({Q_HOUSE: R([], my=True)})], writer_chain=[ScriptedModel("w", lambda r: "Buy it now. Sell it later. Invest more today.")])
txt = text_of(turn(agent, "u_single", Q_HOUSE, "t-act-s"))
check("F5: ... and on the safe template (the writer wrote only banned wording twice): the fixed line opens it, no banned wording", last(deps)["safe_template_used"] and txt.startswith(FIXED_LINE) and not find_banned_any_form(txt.replace(FIXED_LINE, "")))
check("F5: a plain status question does NOT get the fixed line (also on the safe template)", FIXED_LINE not in text_of(turn(agent, "u_none", "how is reliance doing", "t-act-n1")))
for q, rj in (("how is the market today", R(["market"])), ("what does hold mean", R(["education"])), ("give me a stock for a short term trade", R(["decision_question"], ideas=True, hw=["short term"]))):
    agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({q: rj})])
    check(f"F5: '{q}' (no whether-to-act question, or discovery/education) does not get the fixed line", FIXED_LINE not in text_of(turn(agent, "u_none", q, f"t-act-n-{len(q)}")))
check("F5: the router prompt and schema carry the new field and stay free of the banned words", "asks_to_act" in prompts.ROUTER_SYSTEM and "asks_to_act" in prompts.ROUTER_SCHEMA["required"] and not find_banned_any_form(prompts.ROUTER_SYSTEM))

print("--- F6: ordinary words never resolve to a stock in the fallback, and capitals alone do not make a long plain word a ticker")
with open(os.path.join(HERE, "agent_testing", "symbol_rows_fixture.json"), encoding="utf-8") as fh:
    _rows6 = [tuple(r) for r in json.load(fh)]
_rs6 = EntityResolver(index_from_rows(_rows6, {}))
_PLAIN_Q = ["Show me the apex of the score range", "Is there a global slowdown affecting markets", "show me stocks like the market leaders", "what is happening in oil and gas",
            "Can you rank energy companies", "I want to know about the economy", "Tell me about the ECONOMY", "WHAT IS HAPPENING IN THE ECONOMY AND ENERGY SECTOR",
            "Is there a GLOBAL slowdown", "Show me the market LEADERS", "inflation and recession worry me"]
check("F6: the scan resolves none of the plain-word questions (apex, global slowdown, leaders, oil and gas, energy, economy; also in capitals)", all(not _rs6.scan_message(q) for q in _PLAIN_Q))
_rs6b = EntityResolver(index_from_rows([("GLOBALENRG", "GLOBAL ENERGY LIMITED", "[]", 1)] + _rows6, {}))
check("F6: a phrase of plain words resolves only when EVERY word is a short ticker-style capital ('GLOBAL ENERGY' in capitals is emphasis; the fixed rule is length-limited too)",
      not _rs6b.scan_message("tell me about GLOBAL ENERGY") and not _rs6b.scan_message("tell me about global energy"))
check("F6: positives still resolve: relaince, infosis, hdfc bnk, zomato, TCS, tcs",
      [[m.chosen.symbol for m in _rs6.scan_message(q)] for q in ("relaince", "tell me about infosis", "how is hdfc bnk", "zomato", "TCS", "tcs price")]
      == [["RELIANCE"], ["INFY"], ["HDFCBANK"], ["ETERNAL"], ["TCS"], ["TCS"]])
check("F6: a short plain word in capitals still counts as a typed ticker ('AMBER', 'OIL') when the message is not all in capitals; not when it is shouting",
      [m.chosen.symbol for m in _rs6.scan_message("tell me about AMBER")] == ["AMBER"] and not _rs6.scan_message("TELL ME ABOUT AMBER") and resolver_mod.typed_plain_ticker("AMBER") and not resolver_mod.typed_plain_ticker("ECONOMY")
      and not resolver_mod.typed_plain_ticker("amber"))
_ECON = [("ECONOMY", "ECONOMY LIMITED", "[]", 2), ("ENERGY", "ENERGY DEVELOPMENT COMPANY LIMITED", "[]", 2)]
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({"tell me about the ECONOMY": R(["stock_overview"]), "show me ENERGY news": R(["news"])})], extra_rows=_ECON)
evs = turn(agent, "u_none", "tell me about the ECONOMY", "t-f6a")
_no_stock = lambda deps_, evs_, *names: not any(r["stock_symbols"] for r in deps_.persister.records) and not any(n.lower() in text_of(evs_).lower() for n in names)
check("F6: with the router model up, an all-capitals plain word that is also a real symbol ('ECONOMY') is not a stock (the stock question is asked instead)", _no_stock(deps, evs, "Economy Limited") and len(cards(evs)) == 1)
evs = turn(agent, "u_none", "show me ENERGY news", "t-f6b")
check("F6: ... nor 'ENERGY'", _no_stock(deps, evs, "Energy Development") and len(cards(evs)) == 1)
agent, deps, clock = make_agent(stock_writer=True, router_models=[down_router(RateLimitError)], extra_rows=_ECON + [("APEX", "APEX LIMITED", "[]", 2), ("GLOBAL", "GLOBAL LIMITED", "[]", 2)])
evs = turn(agent, "u_none", "I want to know about the economy", "t-f6c")
check("F6: router model down: 'I want to know about the economy' resolves no stock (buttons card, no guessed stock)", _no_stock(deps, evs, "Economy Limited") and len(cards(evs)) == 1 and cards(evs)[0].data["kind"] == "menu")

print("--- F7: a plain word that only sits inside a longer name is a 'Do you mean ...?' card, never a silent match (even when the router lists it)")
_rs7 = EntityResolver(index_from_rows(_rows6, {}))        # the fixture holds EUROBOND and ULTRACEMCO
_b, _t = _rs7.resolve_phrase("bond"), _rs7.resolve_phrase("trace")
check("F7: resolve_phrase('bond') and ('trace') give kind confirm, with the candidate named", _b.kind == "confirm" and _t.kind == "confirm" and _b.chosen and _b.chosen.symbol == "EUROBOND" and _t.chosen and _t.chosen.symbol == "ULTRACEMCO")
check("F7: exact names and near-exact typos are unaffected (reliance, relaince, zomato, TCS)", [(_rs7.resolve_phrase(p).kind, _rs7.resolve_phrase(p).chosen.symbol) for p in ("reliance", "relaince", "zomato", "TCS")]
      == [("clear", "RELIANCE"), ("clear", "RELIANCE"), ("clear", "ETERNAL"), ("clear", "TCS")])
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({"how is bond doing": R(["stock_overview"], ["bond"])})], extra_rows=[("EUROBOND", "EUROBOND INDUSTRIES LIMITED", "[]", 2)])
evs = turn(agent, "u_none", "how is bond doing", "t-f7")
ch = cards(evs)
check("F7: the router listing 'bond' gives ONE confirm card 'Do you mean Eurobond ...?', no stock answered", len(ch) == 1 and ch[0].data["kind"] == "stock_confirm" and "Eurobond" in ch[0].data["prompt"] and not any(e.event == "token" for e in evs))

print("--- F2/F3: echoed criteria text and the router JSON are capped and screened")
for adv in ("accumulate on dips", "go all in", "book profit", "exit now", "dump it", "all in on it", "hold for long"):
    check(f"F2: criteria echo '{adv}' falls back to the generic phrase", "that kind of property" in templates.criteria_sentence(adv))
check("F2: a plain attribute is still echoed ('dividend paying', 'IT sector', 'under 100 rupees')", all(a in templates.criteria_sentence(a) for a in ("dividend paying", "IT sector", "under 100 rupees")))
_big = router_mod.normalise_router_data({"intents": ["market"], "stock_mentions": [f"co{i}" + "x" * 200 for i in range(40)], "horizon_words": [f"{i} days" for i in range(30)],
                                         "topic": "t" * 500, "criteria_text": "c" * 500})
check("F3: stock_mentions max 10 items of max 80 chars; horizon_words max 6; topic max 80; criteria_text max 80",
      len(_big["stock_mentions"]) == 10 and all(len(x) <= 80 for x in _big["stock_mentions"]) and len(_big["horizon_words"]) == 6 and len(_big["topic"]) == 80 and len(_big["criteria_text"]) == 80)

print("--- F8: tests for four earlier survivors")
_nr = router_mod.normalise_router_data
check("F8: router._bool accepts only true or the string 'true' (1, 'yes', 'false', [], {}, 'x' are all False)",
      all(router_mod._bool(v) is False for v in (1, 2, "yes", "false", "", [], {}, [1], "x", None, 0)) and router_mod._bool(True) is True and router_mod._bool("true") is True and router_mod._bool(" True ") is True
      and _nr({"uses_my_stock": 1, "asks_forecast": "yes", "wants_stock_ideas": ["x"]})["uses_my_stock"] is False and _nr({"asks_forecast": "yes"})["asks_forecast"] is False)
check("F8: router._clean_intents keeps only the closed set, once each, in order", router_mod._clean_intents(["market", "bogus", "market", 5, None, "price", "DROP TABLE"]) == ["market", "price"]
      and _nr({"intents": ["made_up_intent"]})["intents"] == [])
check("F8: the criteria_text cap is 80 characters", len(_nr({"criteria_text": "z" * 81})["criteria_text"]) == 80 and len(_nr({"criteria_text": "z" * 5000})["criteria_text"]) == 80)
agent, deps, clock = make_agent(stock_writer=True, router_models=[scripted_router({"what do you think about tcs": R(["stock_overview"]), "what do you think about TCS": R(["stock_overview"])})])
evs = turn(agent, "u_none", "what do you think about tcs", "t-f8a")
check("F8 (changed 2026-12-21): the model says stock question but names none; the exact lower-case ticker ('tcs') is used", last(deps)["stock_symbols"] == ["TCS"])
evs = turn(agent, "u_none", "what do you think about TCS", "t-f8b")
check("F8: ... but typed as a ticker in capitals ('TCS') it is", last(deps)["stock_symbols"] == ["TCS"])

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("ALL CHECKS PASSED")
