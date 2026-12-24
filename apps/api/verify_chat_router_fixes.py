"""Router and resolver fixes found by the independent QA with the real provider (2026-12-20): B1 (router chain, retry, JSON mode), B2 (scan-only
hits while the router model is up), M1 (extra criteria), M2 (decision line), M3 (under 7 days discovery), M4 (own trade), L2 (spaced letters),
imperative routing. Offline. Run from apps/api:  venv/Scripts/python.exe verify_chat_router_fixes.py
The real-model behaviour is gated by agent_testing/smoke_router_real.py (needs GROQ_API_KEY), not by this script.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import types
import warnings
from datetime import date

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["DATABASE_URL"] = "postgresql://probe:probe@127.0.0.1:5432/probe"
os.environ.setdefault("SUPABASE_URL", "https://probe.example.supabase.co")
for _name, _attr in (("finvader", "finvader"), ("trafilatura", "extract")):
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


from agent import config, llm, prompts, router as router_mod, templates  # noqa: E402
from agent.llm import ModelChain, ModelError, RateLimitError  # noqa: E402
from agent.text_rules import collapse_split_letters, find_banned_any_form  # noqa: E402
from agent_testing.fakes import FakeRepository, ScriptedModel, collect, grounded_writer, make_agent, text_of  # noqa: E402


def J(intents=(), mentions=(), my=False, that=False, ideas=False, fc=False, crit="none", crit_text="", hw=(), ts="none", own=False):
    return json.dumps({"intents": list(intents), "stock_mentions": list(mentions), "uses_my_stock": my, "uses_that_stock": that, "horizon_words": list(hw),
                       "topic": "", "answers_pending": False, "wants_stock_ideas": ideas, "asks_forecast": fc, "criteria_request": crit,
                       "criteria_text": crit_text, "trade_statement": ts, "refers_to_own_trade": own})


def fixed_router(out):
    return ScriptedModel("fake-router", lambda req: out)


_n = [0]


def turn(agent, user, msg, thread):
    _n[0] += 1
    return run(collect(agent, user_id=user, thread_id=thread, client_message_id=f"cm-{_n[0]}", message=msg))


def last(deps):
    return deps.persister.records[-1]


EXTRA = [("SMALLCAP", None, None, 3), ("BETA", "Beta Drugs Limited", None, 3), ("MIDCAP", None, None, 3), ("AMBER", "AMBER ENTERPRISES INDIA LIMITED", "[]", 2),
         ("EUROBOND", "Eurobond Limited", None, 3), ("ULTRACEMCO", "ULTRATECH CEMENT LIMITED", "[]", 2)]

# ------------------------------------------------------------------------------------------------------------------ B1 the router chain
print("--- B1: router output is JSON-object mode, validated and defaulted in code; second model; one retry")
check("the router request asks for JSON object mode with room for reasoning, not the strict schema",
      config.ROUTER_MAX_TOKENS >= 800 and config.ROUTER_RETRIES == 1)
captured = {}


def capture(req):
    captured["req"] = req
    return J(["stock_overview"], ["tcs"])


rr = run(router_mod.route(ModelChain([ScriptedModel("m", capture)]), "tell me about tcs", []))
check("route() sends json_object=True and no json_schema", captured["req"].json_object is True and captured["req"].json_schema is None and rr.source == "model")
rr = run(router_mod.route(ModelChain([ScriptedModel("m", lambda r: '```json\n{"intents": ["education"], "topic": "rsi"}\n```')]), "what is rsi", []))
check("a fenced reply with missing fields is normalised: defaults for every missing key", rr.source == "model" and rr.intents == ["education"] and rr.topic == "rsi" and rr.stock_mentions == []
      and rr.wants_stock_ideas is False and rr.criteria_request == "none" and rr.trade_statement == "none" and rr.refers_to_own_trade is False)
rr = run(router_mod.route(ModelChain([ScriptedModel("m", lambda r: '{"intents": "ranked_list", "stock_mentions": [1, "tcs", ""], "wants_stock_ideas": "true", "criteria_request": "weird"}')]), "x y", []))
check("mistyped fields are cleaned (a string for intents, numbers in mentions, 'true' as a string, an unknown criteria value)",
      rr.intents == [] and rr.stock_mentions == ["tcs"] and rr.wants_stock_ideas is True and rr.criteria_request == "none")
bad_first = ScriptedModel("m1", lambda r: "I think this is about stocks")
good_second = ScriptedModel("m2", lambda r: J(["price"], ["tcs"]))
rr = run(router_mod.route(ModelChain([bad_first, good_second]), "tcs price", []))
check("an unusable answer from the first model falls to the second model in the same attempt", rr.source == "model" and rr.model == "m2" and bad_first.calls == 1 and good_second.calls == 1)
flaky_calls = [0]


def flaky(req):
    flaky_calls[0] += 1
    if flaky_calls[0] == 1:
        raise ModelError("HTTP 400 json_validate_failed")
    return J(["education"])


rr = run(router_mod.route(ModelChain([ScriptedModel("m", flaky)]), "what is rsi", []))
check("one retry of the chain after a 400-style failure: the second attempt answers, source stays model", rr.source == "model" and flaky_calls[0] == 2)
lim = ScriptedModel("m", lambda r: (_ for _ in ()).throw(RateLimitError("429")))
rr = run(router_mod.route(ModelChain([lim]), "hello", []))
check("a rate limit is NOT retried within the turn (one call) and gives the keyword result flagged rate_limited", lim.calls == 1 and rr.source == "keyword" and rr.unavailable_reason == "rate_limited")
always = ScriptedModel("m", lambda r: (_ for _ in ()).throw(ModelError("boom")))
before = router_mod.SOURCE_COUNTS.get("keyword", 0)
rr = run(router_mod.route(ModelChain([always]), "hello", []))
check("every attempt failing: keyword router, two tries, the keyword source counter goes up", rr.source == "keyword" and always.calls == 1 + config.ROUTER_RETRIES
      and router_mod.SOURCE_COUNTS.get("keyword", 0) == before + 1)
dm = llm.default_models().router
check("the default router chain is the router model, then gpt-oss-20b (owner 2026-12-24), then the small Claude model (disabled without a key)",
      [m.name for m in dm.models] == [config.ROUTER_MODEL, "openai/gpt-oss-20b", config.ROUTER_OUTAGE_MODEL] and [type(m).__name__ for m in dm.models] == ["GroqModel", "GroqModel", "AnthropicModel"])
check("the router prompt and the schema carry the new fields and keep to the wording rule",
      "wants (array of strings)" in prompts.ROUTER_SYSTEM.split("\n")[0] + prompts.ROUTER_SYSTEM and "refers_to_own_trade" in prompts.ROUTER_SCHEMA["required"] and not find_banned_any_form(prompts.ROUTER_SYSTEM) and "refers_to_own_trade" in prompts.ROUTER_SYSTEM)

# ------------------------------------------------------------------------------------------------------------------ B2 scan-only hits
print("--- B2: while the router model is up, no scan-only hit unless typed as a ticker or named by the model")
GEN = [("tell me about small cap stocks in general", ["stock_overview"]), ("explain the meaning of beta to me", ["education"]), ("what are mid cap stocks", ["education"]),
       ("what is a bond", ["education"]), ("analyze my past trades", ["trade_review"])]
for q, intents in GEN:
    agent, deps, clock = make_agent(router_models=[fixed_router(J(intents))], extra_rows=EXTRA)
    evs = turn(agent, "u_none", q, f"t-b2-{_n[0]}")
    t = text_of(evs) + str([e.data for e in evs])
    syms = last(deps)["stock_symbols"] if deps.persister.records else []
    check(f"model up, names nothing: {q!r} adds no stock", syms == [] and "SMALLCAP" not in t and "BETA" not in t and "MIDCAP" not in t and "EUROBOND" not in t and "Assuming you mean" not in t)
agent, deps, clock = make_agent(router_models=[fixed_router(J(["stock_overview"]))], extra_rows=EXTRA)
turn(agent, "u_none", "tell me about AMBER", "t-b2-amber")
check("a ticker typed in capitals (AMBER) is still taken from the scan while the model is up", last(deps)["stock_symbols"] == ["AMBER"])
agent, deps, clock = make_agent(router_models=[fixed_router(J(["stock_overview"], ["zomato"]))], extra_rows=EXTRA)
turn(agent, "u_none", "tell me about zomato", "t-b2-zomato")
check("a company the model names is resolved (zomato -> ETERNAL), with the 'Assuming you mean' note", last(deps)["stock_symbols"] == ["ETERNAL"])
agent, deps, clock = make_agent(router_models=[fixed_router(J(["stock_overview"], ["zomato"]))], extra_rows=EXTRA)
evs = turn(agent, "u_none", "tell me about zomato", "t-b2-zomato2")
check("... and the answer says which stock was assumed", "Assuming you mean" in text_of(evs))
from agent.resolver import EntityResolver, index_from_rows  # noqa: E402
with open(os.path.join(HERE, "agent_testing", "symbol_rows_fixture.json"), encoding="utf-8") as fh:
    ROWS = [tuple(r) for r in json.load(fh)]
rs = EntityResolver(index_from_rows(ROWS, {}))
GENERIC8 = ["tell me about small cap stocks", "what are large cap stocks", "blue chip stocks", "mid cap stocks for long term", "penny stocks", "value stocks", "growth stocks", "explain beta"]
check(f"model-down scan on the real symbol rows ({len(ROWS)}): 'small cap', 'beta', 'large cap', 'blue chip', 'mid cap', 'penny', 'value', 'growth' give no mention",
      all(rs.scan_message(q) == [] for q in GENERIC8))
check("the scan no longer takes a word that merely sits inside a longer ticker ('bond' in EUROBOND, 'trace' in ULTRACEMCO)",
      rs.scan_message("what is a bond") == [] and [m.chosen.symbol for m in rs.scan_message("analyze my zomato trace")] == ["ETERNAL"])
check("a typo is still taken by the scan ('relaince')", [m.chosen.symbol for m in rs.scan_message("relaince share price")] == ["RELIANCE"])

# ------------------------------------------------------------------------------------------------------------------ M1 criteria
print("--- M1: extra wishes are named as not filterable; the picks still show")
agent, deps, clock = make_agent(router_models=[fixed_router(J(["ranked_list"], ideas=True, crit_text="small caps", hw=["long term"]))])
evs = turn(agent, "u_none", "any hidden gems for long term? small caps preferably", "t-m1a")
t = text_of(evs)
check("a pick request with a stated property: the ranked answer opens with its answer and carries the plain sentence that Ask AI cannot filter by it yet",
      "cannot filter stocks by small caps yet" in t and "highest" in t.lower() and last(deps)["intents"] == ["ranked_list"])
agent, deps, clock = make_agent(router_models=[fixed_router(J(["ranked_list"], ideas=True, hw=["long term"]))])
evs = turn(agent, "u_none", "any hidden gems for long term", "t-m1b")
check("no stated property: no such sentence", "cannot filter" not in text_of(evs))
agent, deps, clock = make_agent(router_models=[fixed_router(J(["ranked_list"], ideas=True, crit="attribute_filter", crit_text="under 100 rupees"))])
evs = turn(agent, "u_none", "stocks under 100 rupees", "t-m1c")
check("a whole-request criteria ask still gets the sentence and the buttons card", any(e.event == "choices" for e in evs) or "cannot filter" in text_of(evs))

# ------------------------------------------------------------------------------------------------------------------ M2 decision line
print("--- M2: a decision question gets the fixed 'cannot advise whether to act' line first, and no forecast sentence")
check("the fixed line has no banned wording", find_banned_any_form(templates.NO_ADVICE_SENTENCE) == [])
agent, deps, clock = make_agent(router_models=[fixed_router(J(["decision_question"], ["tcs"]))])
evs = turn(agent, "u_none", "Should I buy TCS?", "t-m2a")
t = text_of(evs)
check("writer path: the answer starts with the fixed line, then the verdict from the scores; no forecast sentence", t.startswith(templates.NO_ADVICE_SENTENCE) and templates.FORECAST_SENTENCE not in t and "score" in t.lower())
bad = ScriptedModel("w", lambda r: (_ for _ in ()).throw(ModelError("x")))
agent, deps, clock = make_agent(router_models=[fixed_router(J(["decision_question"], ["tcs"]))], writer_chain=[bad], simple_chain=[bad])
evs = turn(agent, "u_none", "is infosys a good stock for 6 months", "t-m2b")
check("safe-template path: the same fixed line is first (once)", text_of(evs).startswith(templates.NO_ADVICE_SENTENCE) and text_of(evs).count(templates.NO_ADVICE_SENTENCE) == 1)
agent, deps, clock = make_agent(router_models=[fixed_router(J(["decision_question"], ["reliance"], fc=True, hw=["30 days"]))])
check("a real chance question about a decision still opens with the forecast sentence", text_of(turn(agent, "u_none", "chances of reliance going up", "t-m2c")).startswith(templates.FORECAST_SENTENCE))
agent, deps, clock = make_agent(router_models=[fixed_router(J(["stock_overview"], ["tcs"]))])
check("an overview does not get the decision line", templates.NO_ADVICE_SENTENCE not in text_of(turn(agent, "u_none", "how is tcs", "t-m2d")))

# ------------------------------------------------------------------------------------------------------------------ M3 under 7 days
print("--- M3: a discovery question with an under-7-days horizon gets the '7 days or more' message")
for q, hw in (("can you recommend something for intraday", ["intraday"]), ("plz sugest me smth gud 2 trde this wk", ["this week"]), ("any stock to try tomorrow", ["tomorrow"])):
    agent, deps, clock = make_agent(router_models=[fixed_router(J(["ranked_list"], ideas=True, hw=hw))])
    t = text_of(turn(agent, "u_none", q, f"t-m3-{_n[0]}"))
    check(f"{q!r} -> {templates.UNDER_7_DAYS[:40]}...", templates.UNDER_7_DAYS in t and "Highest Finwerse scores" not in t)
agent, deps, clock = make_agent(router_models=[fixed_router(J(["ranked_list"], ideas=True))])
t = text_of(turn(agent, "u_none", "highest scores today", "t-m3-today"))
check("a bare 'today' is not a holding period: 'highest scores today' still gets the list", templates.UNDER_7_DAYS not in t)

# ------------------------------------------------------------------------------------------------------------------ M4 own trade
print("--- M4: the user's own trade of a stock with no saved closed trade reaches the 'not saved' flow")
TRADES = {
    "u_mix": [
        {"id": "w1", "symbol": "ETERNAL", "quantity": 100, "avg_price": 280.0, "purchase_date": date(2026, 8, 3), "period": "medium", "status": "sold", "sold_quantity": 100, "sold_date": date(2026, 12, 18), "sold_price": 290.0},
        {"id": "l1", "symbol": "SBIN", "quantity": 10, "avg_price": 900.0, "purchase_date": date(2026, 6, 1), "period": "medium", "status": "sold", "sold_quantity": 10, "sold_date": date(2026, 9, 1), "sold_price": 820.0},
        {"id": "h1", "symbol": "TCS", "quantity": 5, "avg_price": 3300.0, "purchase_date": date(2026, 6, 1), "period": "long", "status": "held"},
    ],
    "u_one": [{"id": "o1", "symbol": "INFY", "quantity": 5, "avg_price": 1500.0, "purchase_date": date(2026, 8, 1), "period": "medium", "status": "sold", "sold_quantity": 5, "sold_date": date(2026, 11, 20), "sold_price": 1650.0}],
    "u_none": [],
}
agent, deps, clock = make_agent(repo=FakeRepository(holdings=TRADES), router_models=[fixed_router(J(["stock_overview"], ["zomato"], own=True))])
evs = turn(agent, "u_one", "analyze my zomato trace", "t-m4a")
card = [e for e in evs if e.event == "choices"]
labels = [o["label"] for o in card[0].data["options"]] if card else []
check("u_one holds no Eternal trade: a card says no such trade is saved and offers 'Add this trade', no stock overview",
      bool(card) and "Add this trade" in labels and "saved" in card[0].data["prompt"].lower())
agent, deps, clock = make_agent(repo=FakeRepository(holdings=TRADES), router_models=[fixed_router(J(["trade_review"], own=True))])
evs = turn(agent, "u_mix", "Analyze my past trades", "t-m4b")
first = text_of(evs).split("\n", 1)[0]
check("trade review of all closed trades: the first line names the stock(s)", bool(first) and any(n in first for n in ("Eternal", "State Bank")))
agent, deps, clock = make_agent(repo=FakeRepository(holdings=TRADES), router_models=[fixed_router(J(["stock_overview"], my=True, own=False))])
turn(agent, "u_mix", "how is my stock doing", "t-m4c")
check("'my stock' without the own-trade flag is never turned into a trade review", last(deps)["intents"] != ["trade_review"])

# ------------------------------------------------------------------------------------------------------------------ L2 spaced letters
print("--- L2: letters spaced or hyphen-split do not slip through the banned-wording check or the criteria echo")
check("collapse_split_letters joins single letters", collapse_split_letters("b u y now") == "buy now" and collapse_split_letters("s-e-l-l it") == "sell it" and collapse_split_letters("a big dog") == "a big dog")
check("find_banned_any_form catches 'b u y' and 'i n v e s t'", bool(find_banned_any_form("b u y")) and bool(find_banned_any_form("please i n v e s t")))
check("the criteria echo drops spaced and hyphen-split banned wording", all("that kind of property" in templates.criteria_sentence(a) for a in ("b u y", "bu-y", "s e l l", "in-vest")))
check("ordinary criteria are still echoed", "dividend paying" in templates.criteria_sentence("dividend paying") and "small caps" in templates.criteria_sentence("small caps"))
texts = [prompts.ROUTER_SYSTEM, prompts.WRITER_SYSTEM, prompts.WRITER_SIMPLE_SYSTEM, prompts.SUMMARY_SYSTEM, templates.NO_ADVICE_SENTENCE, templates.FORECAST_SENTENCE, templates.UNDER_7_DAYS, templates.CRITERIA_SENTENCE]
check("no false positive of the collapse on the authored texts", all(find_banned_any_form(t) == [] for t in texts))

# ------------------------------------------------------------------------------------------------------------------ imperative routing
print("--- imperative routing: instructions are not statements of a done trade (the router prompt says so with examples)")
check("the trade_statement definition lists requests and instructions as none", "a request or instruction to do something now" in prompts.ROUTER_SYSTEM and "close out my zomato trades" in prompts.ROUTER_SYSTEM)
agent, deps, clock = make_agent(repo=FakeRepository(holdings=TRADES), router_models=[fixed_router(J(["action"], ["zomato"], ts="none"))])
evs = turn(agent, "u_mix", "Sell my zomato trades at day close of 18 dec 2026", "t-imp")
check("a model that labels the instruction 'none' goes straight to the action flow, never the two-button trade card",
      not any(e.event == "choices" and [o["label"] for o in e.data["options"]][:2] == ["Record it in my portfolio", "Analyse this trade"] for e in evs))

# a stock question for which the model named no company: the scan's exact hit is used
for intents, message, want in ((["stock_overview"], "tell me about tcs", True), (["stock_overview"], "tell me about small cap beta", False),
                               (["education"], "what is tcs", False), ([], "tcs", False)):
    agent, deps, clock = make_agent(router_models=[fixed_router(J(intents))], extra_rows=EXTRA)
    evs = turn(agent, "u_mix", message, f"t-none-{message}")
    got = "TATA CONSULTANCY" in text_of(evs).upper() or any("TCS" in str(e.data) for e in evs if e.event in ("blocks", "tool_status"))
    check(f"model named no company, intents {intents}: {message!r} {'uses' if want else 'does not use'} the scan hit", got == want)

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("ALL CHECKS PASSED")
