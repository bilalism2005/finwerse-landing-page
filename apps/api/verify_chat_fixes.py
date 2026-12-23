"""Developer probe for the Ask AI fixes of 2026-12-20 (owner's phone test; decisions D1, D2, D3, D4, D5 in spec/agent.md and
spec/capabilities/ask-ai-chatbot.md rules 10-26): ranked questions with no stock named and ask-at-most-once (D1), trade review of
ALL closed trades (D2), the resolution note and "my <stock> trace" routing (D3), the narrower "under review" scope (D4, C25) and
the sale price from the day's close (D5).

Run: `venv/Scripts/python.exe verify_chat_fixes.py` from apps/api. Exit code 1 on any failure; prints ALL CHECKS PASSED.
Fully offline: NO database (queries are built by SQLAlchemy and compiled against the PostgreSQL dialect on a recording session
that never connects), NO network, fake models and a fake repository. It cannot prove real Postgres behaviour (the SQL is
compiled, not run); the live read-only smoke tests do that. Mutation checks at the end disable one key line at a time and
confirm the matching scenario then fails.
"""
import asyncio
import json
import os
import re
import sys
import types
import warnings
from datetime import date, datetime, timedelta, timezone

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

from sqlalchemy.dialects import postgresql  # noqa: E402
from sqlalchemy.orm import Query, Session  # noqa: E402

failures = []
LOOP = asyncio.new_event_loop()
asyncio.set_event_loop(LOOP)
PG = postgresql.dialect()
UTC = timezone.utc


def run(coro):
    return LOOP.run_until_complete(coro)


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


from agent import actions as actions_mod, calc, config, router as router_mod, tools as tools_mod  # noqa: E402
from agent.actions import ActionPlanner, Ask, Ready, Reply  # noqa: E402
from agent.facts import trade_facts_for  # noqa: E402
from agent.plan import build_steps, is_loss  # noqa: E402
from agent.repo import SqlRepository, review_counts  # noqa: E402
from agent.resolver import EntityResolver, index_from_rows  # noqa: E402
from agent.schema import ToolResult  # noqa: E402
from agent.text_rules import find_banned_any_form, find_banned_wording  # noqa: E402
from agent.tools import ToolEnv, tool_trade_facts  # noqa: E402
from agent_testing.fakes import (FakeClock, FakeRepository, PRIORITIES, SYMBOL_ROWS, ScriptedModel, WORLD, StockData, collect, fake_close,  # noqa: E402
                                 grounded_writer, ist_midnight_utc, keyword_router_json, make_agent, text_of)

TODAY = date(2026, 12, 19)        # the fake clock's day: a Saturday


def router_json(intents, mentions=(), my=False, that=False, ideas=False):
    """A fake router model that answers exactly this reading, whatever the message says (the real model's mistakes, replayed)."""
    out = json.dumps({"intents": list(intents), "stock_mentions": list(mentions), "uses_my_stock": my, "uses_that_stock": that,
                      "horizon_words": [], "topic": "", "answers_pending": False, "wants_stock_ideas": ideas, "asks_forecast": False,
                      "criteria_request": "none", "criteria_text": ""})
    return ScriptedModel("fake-router", lambda req: out)


def last(deps):
    return deps.persister.records[-1]


def choices_count(evs):
    return sum(1 for e in evs if e.event == "choices")


_n = [0]


def turn(agent, user, msg, thread, resume=None):
    _n[0] += 1
    kw = dict(user_id=user, thread_id=thread, client_message_id=f"cm-{_n[0]}")
    if resume is not None:
        kw["resume"] = resume
    else:
        kw["message"] = msg
    return run(collect(agent, **kw))


# ======================================================================================== D1: ranked questions, ask once
print("--- D1: keyword router and the merge rule (spec/agent.md node 3)")
for q in ("What's the best stock for 6 months", "Which stock should I buy which is best for 6 months", "Which are the best stocks for 6 months",
          "which stock should I buy", "top 10 stocks for the long term", "best for 6 months"):
    check(f"keyword router: {q!r} has the ranked_list signal", "ranked_list" in router_mod.keyword_route(q).intents)
for q in ("Should I buy TCS?", "tell me about reliance", "what is the price of TCS"):
    check(f"keyword router: {q!r} is not a ranked question", "ranked_list" not in router_mod.keyword_route(q).intents)
mrg = router_mod.merge_ranked_signal
check("merge: no stock named -> ranked_list wins over decision_question and stock_overview, other intents stay",
      mrg(["decision_question"], ["ranked_list"], False, False) == ["ranked_list"] and mrg(["stock_overview"], ["ranked_list"], False, False) == ["ranked_list"]
      and mrg(["decision_question", "news"], ["ranked_list"], False, False) == ["ranked_list", "news"] and mrg([], ["ranked_list"], False, False) == ["ranked_list"])
check("merge: a stock named, 'my stock' or 'that stock' leaves the model's intents alone; no keyword signal changes nothing",
      mrg(["decision_question"], ["ranked_list"], True, False) == ["decision_question"] and mrg(["decision_question"], ["ranked_list"], False, True) == ["decision_question"]
      and mrg(["decision_question"], ["decision_question"], False, False) == ["decision_question"])
check("horizon: '6 months' is Long (180 days)", router_mod.parse_horizon("best stock for 6 months").buckets == ["long"])

print("--- D1: the exact screenshot questions through the graph (the real model said decision_question, no stocks)")
MODEL_SAID = {"What's the best stock for 6 months": ["decision_question"], "Which stock should I buy which is best for 6 months": ["decision_question"],
              "Which are the best stocks for 6 months": ["stock_overview"]}
for q, said in MODEL_SAID.items():
    agent, deps, clock = make_agent(stock_writer=True, router_models=[router_json(said, ideas=True)])      # D10: the router model judges that the user wants picks
    evs = turn(agent, "u_none", q, "t-rank")
    rec = last(deps)
    ranked = [f for f in rec["facts"] if f["tool"] == "ranked"]
    check(f"{q!r}: zero pauses, intent ranked_list, only the Long scores, the fixed 'cannot pick a single best stock' opening, no banned wording",
          choices_count(evs) == 0 and rec["intents"] == ["ranked_list"] and ranked and {f["field"] for f in ranked} == {"overall_score_long"}
          and "cannot pick a single best stock" in text_of(evs) and not find_banned_wording(text_of(evs), [], q) and evs[-1].event == "done")
    check(f"{q!r}: horizon Long, no writer call (a template), the highest scores for the Long period come first",
          rec["horizon"]["buckets"] == ["long"] and not any(m.get("role") == "writer" for m in rec["models"]) and [f["value"] for f in ranked] == sorted([f["value"] for f in ranked], reverse=True))

agent, deps, clock = make_agent(stock_writer=True, router_models=[router_json(["decision_question"], ideas=True)])
evs = turn(agent, "u_none", "Which stock should I buy", "t-rank2")
rec = last(deps)
check("no period stated: the ranked answer shows all three periods", choices_count(evs) == 0 and {f["field"] for f in rec["facts"] if f["tool"] == "ranked"} == {"overall_score_short", "overall_score_medium", "overall_score_long"})

print("--- D1: a retyped question in one thread, and ask-at-most-once")
agent, deps, clock = make_agent(stock_writer=True, router_models=[router_json(["decision_question"])])
evs1 = turn(agent, "u_none", "should I buy now?", "t-ask")
ch = [e for e in evs1 if e.event == "choices"]
check("a decision question with no stock and no ranking words pauses once: 'Which stock do you mean?'", len(ch) == 1 and ch[0].data["prompt"] == "Which stock do you mean?")
evs2 = turn(agent, "u_none", None, "t-ask", resume={"pending_id": ch[0].data["pending_id"], "text": "should I buy now? tell me which one is best for 6 months"})
check("the reply repeats the question: not asked again (one pause in total), the ranked answer for the Long period is given",
      choices_count(evs1) + choices_count(evs2) == 1 and last(deps)["intents"] == ["ranked_list"] and {f["field"] for f in last(deps)["facts"] if f["tool"] == "ranked"} == {"overall_score_long"}
      and evs2[-1].event == "done")
evs3 = turn(agent, "u_none", "should I buy now?", "t-ask")
check("a new question in the same thread starts afresh: asked once again (the 'asked' flag does not leak into the next question)", choices_count(evs3) == 1)

agent, deps, clock = make_agent(stock_writer=True, router_models=[router_json(["decision_question"])])
evs1 = turn(agent, "u_none", "is it a good time?", "t-ask2")
ch = [e for e in evs1 if e.event == "choices"][0]
evs2 = turn(agent, "u_none", None, "t-ask2", resume={"pending_id": ch.data["pending_id"], "text": "hmm not sure"})
check("a reply with no resolvable stock: not asked again, the decision question gets the ranked answer", choices_count(evs2) == 0 and last(deps)["intents"] == ["ranked_list"] and "cannot pick a single best stock" in text_of(evs2))

agent, deps, clock = make_agent(stock_writer=True, router_models=[router_json(["stock_overview"], my=False, that=True)])
evs1 = turn(agent, "u_none", "how is it doing", "t-ask3")
ch = [e for e in evs1 if e.event == "choices"][0]
evs2 = turn(agent, "u_none", None, "t-ask3", resume={"pending_id": ch.data["pending_id"], "text": "no idea"})
check("an overview question with no stock and a reply with no stock: not asked again; the plain 'tell me a stock' text (outcome asked)",
      choices_count(evs2) == 0 and "What would you like to know?" in text_of(evs2) and last(deps)["outcome"] == "asked" and evs2[-1].event == "done")
agent, deps, clock = make_agent(stock_writer=True, router_models=[router_json(["stock_overview"], that=True)])
evs1 = turn(agent, "u_none", "how is it doing", "t-ask4")
ch = [e for e in evs1 if e.event == "choices"][0]
evs2 = turn(agent, "u_none", None, "t-ask4", resume={"pending_id": ch.data["pending_id"], "text": "tell me about how it is doing today please"})
check("a long retyped overview with no stock is not asked again either", choices_count(evs2) == 0 and evs2[-1].event == "done")
agent, deps, clock = make_agent(stock_writer=True, router_models=[router_json(["stock_overview"], that=True)])
evs1 = turn(agent, "u_none", "how is it doing", "t-ask5")
ch = [e for e in evs1 if e.event == "choices"][0]
evs2 = turn(agent, "u_none", None, "t-ask5", resume={"pending_id": ch.data["pending_id"], "text": "TCS"})
check("a reply that names a stock is still answered normally (the pause worked)", choices_count(evs2) == 0 and last(deps)["stock_symbols"] == ["TCS"] and last(deps)["intents"] == ["stock_overview"])

agent, deps, clock = make_agent(stock_writer=True, router_models=[router_json(["decision_question"], mentions=["tata motors"])])
evs = turn(agent, "u_none", "should I buy tata motors", "t-ask6")
check("a choice list for an ambiguous name is still shown (a stock WAS named): D1 changes only the no-stock case", choices_count(evs) == 1)

# ======================================================================================== D2: trade review of all closed trades
print("--- D2: calc helpers")
check("days held and the holding bucket by days held (C10): 6 days none, 7 and 29 Short, 30 and 120 Medium, 121 and 365 Long",
      [calc.holding_bucket(n) for n in (6, 7, 29, 30, 120, 121, 365)] == [None, "short", "short", "medium", "medium", "long", "long"]
      and calc.days_held(date(2026, 6, 1), date(2026, 9, 1)) == 92 and calc.days_held("2026-06-01", "2026-06-02") == 1 and calc.score_bucket(3) == "short")
check("gain or loss from the user's own prices: rupees and percent", calc.gain_loss(820.0, 900.0, 10) == -800.0 and calc.percent_change(820.0, 900.0) == -8.89 and calc.gain_loss(None, 1, 1) is None)
check("position in the range: 0 at the low, 100 at the high, held inside 0-100, none for a range with no width",
      calc.position_in_range(10, 10, 20) == 0 and calc.position_in_range(20, 10, 20) == 100 and calc.position_in_range(15, 10, 20) == 50
      and calc.position_in_range(25, 10, 20) == 100 and calc.position_in_range(5, 10, 20) == 0 and calc.position_in_range(5, 10, 10) is None and calc.position_in_range(None, 1, 2) is None)
from services import price_adjustment as pa  # noqa: E402
g = [pa.AppliedGroup(date(2026, 8, 1), 0.5)]
check("adjustment factor of a price on a date: only a seam AFTER the date applies (price_adjustment.cumulative_factors, for one date)",
      calc.cumulative_factor(date(2026, 7, 31), g) == 0.5 and calc.cumulative_factor(date(2026, 8, 1), g) == 1.0 and calc.cumulative_factor("2026-09-01", g) == 1.0 and calc.cumulative_factor(date(2026, 1, 1), []) == 1.0)

TRADES = {
    "u_mix": [
        {"id": "w1", "symbol": "ETERNAL", "quantity": 100, "avg_price": 280.0, "purchase_date": date(2026, 8, 3), "period": "medium", "status": "sold", "sold_quantity": 100, "sold_date": date(2026, 12, 18), "sold_price": 290.0},
        {"id": "l1", "symbol": "SBIN", "quantity": 10, "avg_price": 900.0, "purchase_date": date(2026, 6, 1), "period": "medium", "status": "sold", "sold_quantity": 10, "sold_date": date(2026, 9, 1), "sold_price": 820.0},
        {"id": "h1", "symbol": "TCS", "quantity": 5, "avg_price": 3300.0, "purchase_date": date(2026, 6, 1), "period": "long", "status": "held"},
    ],
    "u_one": [{"id": "o1", "symbol": "INFY", "quantity": 5, "avg_price": 1500.0, "purchase_date": date(2026, 8, 1), "period": "medium", "status": "sold", "sold_quantity": 5, "sold_date": date(2026, 11, 20), "sold_price": 1650.0}],
    "u_many": [{"id": f"m{i}", "symbol": s, "quantity": 1, "avg_price": 100.0 + i, "purchase_date": date(2026, 1, 5 + i), "period": "short", "status": "sold", "sold_quantity": 1,
                "sold_date": date(2026, 2, 2 + i), "sold_price": 110.0 + i} for i, s in enumerate(["INFY", "TCS", "SBIN", "MRF", "HDFCBANK", "ETERNAL", "RELIANCE"])],
    "u_rev": [{"id": "r1", "symbol": "SPLITCO", "quantity": 30, "avg_price": 480.0, "purchase_date": date(2026, 5, 1), "period": "medium", "status": "sold", "sold_quantity": 30, "sold_date": date(2026, 9, 1), "sold_price": 520.0}],
    "u_short": [{"id": "s1", "symbol": "TCS", "quantity": 2, "avg_price": 3400.0, "purchase_date": date(2026, 12, 14), "period": "short", "status": "sold", "sold_quantity": 2, "sold_date": date(2026, 12, 17), "sold_price": 3500.0}],
    "u_held_only": [{"id": "e1", "symbol": "ETERNAL", "quantity": 100, "avg_price": 250.0, "purchase_date": date(2026, 2, 1), "period": "medium", "status": "held"}],
    "u_none": [],
}


def facts_of(rec, tool="trade_facts", tag=None):
    return {f["field"]: f for f in rec["facts"] if f["tool"] == tool and (tag is None or f["id"].endswith("." + tag))}


def expected_range(symbol, start, end, groups=()):
    closes, d = [], start
    while d <= end:
        if d.weekday() < 5:
            closes.append((d, fake_close(WORLD[symbol], d) * calc.cumulative_factor(d, groups)))
        d += timedelta(days=1)
    hi, lo = max(closes, key=lambda c: c[1]), min(closes, key=lambda c: c[1])
    return hi, lo


print("--- D2: one closed trade is given in full (a profit, then a loss with the Impulse Analyzer's result as an extra fact)")
agent, deps, clock = make_agent(stock_writer=True, repo=FakeRepository(holdings=TRADES))
evs = turn(agent, "u_mix", "was my trade in zomato good?", "t-tr1")
rec = last(deps)
tf = facts_of(rec)
hi, lo = expected_range("ETERNAL", date(2026, 8, 3), date(2026, 12, 18))
cap = calc.position_in_range(290.0, lo[1], hi[1])
pos = calc.position_in_range(280.0, lo[1], hi[1])
check("a PROFITABLE trade is reviewed (no 'profit is not analysed'): dates, days held and bucket, rupees and percent from the user's own prices, scores on both dates",
      rec["intents"] == ["trade_review"] and choices_count(evs) == 0 and tf["purchase_date"]["value"] == "2026-08-03" and tf["sale_date"]["value"] == "2026-12-18" and tf["days_held"]["value"] == 137
      and tf["holding_bucket"]["value"] == "Long" and tf["gain_loss_rs"]["value"] == 1000.0 and tf["gain_loss_pct"]["value"] == 3.57
      and tf["technical_score_on_purchase"]["as_of"] == "2026-08-03" and tf["technical_score_on_sale"]["as_of"] == "2026-12-18" and "Long" in tf["technical_score_on_sale"]["label"])
check("... the sale's capture of the range of daily closes and the purchase's position in it are percents computed in code; the high and low CLOSE DATES are given, never the prices",
      tf["sale_capture_pct"]["value"] == cap and tf["purchase_position_pct"]["value"] == pos and tf["high_close_date"]["value"] == hi[0].isoformat() and tf["low_close_date"]["value"] == lo[0].isoformat()
      and not any(abs(float(f["value"]) - v) < 1e-6 for f in rec["facts"] if isinstance(f["value"], (int, float)) and f["tool"] == "trade_facts" for v in (hi[1], lo[1])))
check("... no Impulse Analyzer fact for a profit; the one-trade answer is full (no tag); the cards/facts avoid banned word forms",
      not any(f["tool"] == "impulse" for f in rec["facts"]) and all(not f["id"].split(".")[-1] in ("A", "B") for f in rec["facts"] if f["tool"] == "trade_facts")
      and not any(find_banned_any_form(f["label"]) for f in rec["facts"]) and "gain of 1,000.00 rupees (3.6 percent)" in text_of(evs))
check("v3: the trade review is built in code (no writer, so nothing to judge or advise with); it says whose trade it is and has no 'profit is not analysed' sentence",
      not any(m.get("role") == "writer" for m in rec["models"]) and "Closed trade review for Eternal Limited" in text_of(evs) and "not analysed" not in text_of(evs))
check("... the alias is resolved to the company: the user wrote 'zomato', the answer names ETERNAL (Eternal Limited)", "Eternal Limited" in text_of(evs) and rec["stock_symbols"] == ["ETERNAL"])

evs = turn(agent, "u_mix", "was my trade in SBIN a good one?", "t-tr2")
rec = last(deps)
tf, imp = facts_of(rec), facts_of(rec, "impulse")
check("a LOSING trade: the same facts plus the Impulse Analyzer's result as extra facts only (no duplicated trade facts from it)",
      tf["gain_loss_rs"]["value"] == -800.0 and tf["gain_loss_pct"]["value"] == -8.89 and tf["holding_bucket"]["value"] == "Medium" and "verdict" in imp and "avoidable_cost" in imp
      and not ({"purchase_date", "sale_date", "profit", "purchase_score", "sale_score", "quantity"} & set(imp)))
check("... the REST Impulse Analyzer behaviour is untouched: routers/analyzer.py and the impulse_trade repository method keep their losing-trades-only logic",
      "profit_not_analyzed" in open(os.path.join(HERE, "agent", "repo.py"), encoding="utf-8").read() and "Only analyze losing trades" in open(os.path.join(HERE, "routers", "analyzer.py"), encoding="utf-8").read())

print("--- D2: several closed trades, none named: the 5 most recent, compact; a named stock narrows")
agent, deps, clock = make_agent(stock_writer=True, repo=FakeRepository(holdings=TRADES))
evs = turn(agent, "u_many", "Analyze my past trades", "t-tr3")
rec = last(deps)
sale_ids = [f["id"] for f in rec["facts"] if f["tool"] == "trade_facts" and f["field"] == "sale_date"]
check("7 closed trades: only the 5 most recent, newest sale first, each tagged A-E; no choice list", choices_count(evs) == 0 and len(sale_ids) == 5 == config.TRADE_REVIEW_MAX_TRADES
      and [i.split(".")[-1] for i in sale_ids] == list("ABCDE") and [i.split(".")[1] for i in sale_ids] == ["RELIANCE", "ETERNAL", "HDFCBANK", "MRF", "SBIN"])
check("v3: the review is five trade cards, one per trade, with a chip to analyse another trade (no writer)", not any(m.get("role") == "writer" for m in rec["models"]) and "Analyse another trade" in text_of(evs))
check("... all are profits, so no Impulse Analyzer run; the compact review reads one card per trade", not any(f["tool"] == "impulse" for f in rec["facts"]) and text_of(evs).count("You bought on ") == 5)
evs = turn(agent, "u_many", "review my sbi trade", "t-tr3b")
check("a named stock narrows the review to that stock's trade (one trade: full, untagged)", [f["symbol"] for f in last(deps)["facts"] if f["tool"] == "trade_facts" and f["field"] == "sale_date"] == ["SBIN"])
evs = turn(agent, "u_mix", "review my trades", "t-tr4")
rec = last(deps)
check("one profit and one loss with none named: both reviewed, the Impulse Analyzer result only for the loss",
      {f["symbol"] for f in rec["facts"] if f["tool"] == "trade_facts" and f["field"] == "sale_date"} == {"ETERNAL", "SBIN"} and {f["symbol"] for f in rec["facts"] if f["tool"] == "impulse"} == {"SBIN"})
check("no forced 'which trade?' pause anywhere in the module (the TRADE_QUESTION choice list is no longer built)", "TRADE_QUESTION" not in open(os.path.join(HERE, "agent", "graph.py"), encoding="utf-8").read().split("def ask_user")[0].split("# ============================================================ 5 slot_check")[1])
evs = turn(agent, "u_none", "review my trades", "t-tr5")
_ch = next((e for e in evs if e.event == "choices"), None)     # D9 (rule 21f): nothing is analysed; the chat says so and offers to add the trade
check("no closed trades: said plainly with the one 'Add a trade' / 'Never mind' question, no analysis (D9)", _ch is not None and "no closed trades saved yet" in _ch.data["prompt"] and [o["label"] for o in _ch.data["options"]] == ["Add a trade", "Never mind"] and not text_of(evs))
check("plan: one trade_facts step per trade (compact and tagged when several); an impulse step only for a loss, marked extra_only",
      build_steps(["trade_review"], [], [], 0, trades=TRADES["u_mix"][:2]) == [
          {"tool": "trade_facts", "symbol": "ETERNAL", "trade_id": "w1", "compact": True, "tag": "A"},
          {"tool": "trade_facts", "symbol": "SBIN", "trade_id": "l1", "compact": True, "tag": "B"},
          {"tool": "impulse", "symbol": "SBIN", "trade_id": "l1", "compact": True, "tag": "B", "extra_only": True}] and is_loss(TRADES["u_mix"][1]) and not is_loss(TRADES["u_mix"][0]))

print("--- D2: under review, short trades, split adjustment, other users")
agent, deps, clock = make_agent(stock_writer=True, repo=FakeRepository(holdings=TRADES))
evs = turn(agent, "u_rev", "review my trades", "t-tr6")
rec = last(deps)
tf = facts_of(rec)
check("a stock under review: price-history facts (scores on the dates, the range) are withheld, one under_review fact says so; dates, quantity and the gain from the user's own prices still show",
      "technical_score_on_purchase" not in tf and "sale_capture_pct" not in tf and tf["price_history"]["status"] == "under_review" and tf["gain_loss_pct"]["value"] == 8.33 and tf["gain_loss_rs"]["value"] == 1200.0
      and tf["purchase_date"]["value"] == "2026-05-01" and tf["days_held"]["value"] == 123 and any(g["code"] == "trade_history_under_review" for g in rec["gaps"]))
agent, deps, clock = make_agent(stock_writer=True, repo=FakeRepository(holdings=TRADES))
evs = turn(agent, "u_short", "review my trades", "t-tr7")
tf = facts_of(last(deps))
check("a trade held under 7 days: no product bucket (said plainly), the Short score is read, no invented bucket",
      tf["days_held"]["value"] == 3 and "Under 7 days" in tf["holding_bucket"]["value"] and "(Short)" in tf["technical_score_on_sale"]["label"])


class SplitRepo(FakeRepository):
    """A stock with an applied split (seam 2026-10-01, factor 0.5) INSIDE the ETERNAL trade's window."""
    def applied_groups(self, symbol):
        return [pa.AppliedGroup(date(2026, 10, 1), 0.5)] if symbol == "ETERNAL" else []


agent, deps, clock = make_agent(stock_writer=True, repo=SplitRepo(holdings=TRADES))
turn(agent, "u_mix", "was my trade in zomato good?", "t-tr8")
tf = facts_of(last(deps))
groups = [pa.AppliedGroup(date(2026, 10, 1), 0.5)]
hi, lo = expected_range("ETERNAL", date(2026, 8, 3), date(2026, 12, 18), groups)
sale_adj, buy_adj = 290.0 * calc.cumulative_factor(date(2026, 12, 18), groups), 280.0 * calc.cumulative_factor(date(2026, 8, 3), groups)
check("a split inside the window: closes are split-adjusted AND the user's own prices are brought to the same share basis, so the percents compare like with like",
      tf["sale_capture_pct"]["value"] == calc.position_in_range(sale_adj, lo[1], hi[1]) and tf["purchase_position_pct"]["value"] == calc.position_in_range(buy_adj, lo[1], hi[1]))


class SplitAfterRepo(FakeRepository):
    def applied_groups(self, symbol):
        return [pa.AppliedGroup(date(2026, 12, 20), 0.1)] if symbol == "ETERNAL" else []


agent, deps, clock = make_agent(stock_writer=True, repo=SplitAfterRepo(holdings=TRADES))
turn(agent, "u_mix", "was my trade in zomato good?", "t-tr9")
check("a split AFTER the sale leaves the percents unchanged (every close and both prices rescale together)", facts_of(last(deps))["sale_capture_pct"]["value"] == cap)
env = ToolEnv(FakeRepository(holdings=TRADES), FakeClock())
res_other = run(tool_trade_facts(env, symbol="SBIN", trade_id="l1", user_id="u_none"))
res_held = run(tool_trade_facts(env, symbol="TCS", trade_id="h1", user_id="u_mix"))
res_mine = run(tool_trade_facts(env, symbol="SBIN", trade_id="l1", user_id="u_mix"))
check("another user's trade id and a still-held holding find nothing; the tool returns the {data, status, as_of, source, cost} shape",
      res_other.reason == "trade_not_found" and res_held.reason == "trade_not_found" and res_mine.status == "fresh" and set(res_mine.to_dict()) >= {"data", "status", "as_of", "source", "cost"})
repo_nohist = FakeRepository(holdings=TRADES)
repo_nohist.history_start = date(2026, 12, 31)
agent, deps, clock = make_agent(stock_writer=True, repo=repo_nohist)
turn(agent, "u_mix", "was my trade in zomato good?", "t-tr10")
rec = last(deps)
check("no stored score history: the score facts are missing (labelled), a gap says so, the rest of the review stands",
      facts_of(rec)["technical_score_on_sale"]["status"] == "missing" and any(g["code"] == "trade_scores_not_stored" for g in rec["gaps"]) and facts_of(rec)["gain_loss_pct"]["value"] == 3.57)
agent, deps, clock = make_agent(stock_writer=True, repo=FakeRepository(holdings=TRADES, fail={"candle_range": "boom"}))
evs = turn(agent, "u_mix", "was my trade in zomato good?", "t-tr11")
check("a failing candle read is a labelled gap, not an exception; the answer is still given", any(g["code"] == "trade_price_range_unreadable" for g in last(deps)["gaps"]) and evs[-1].event == "done" and "sale_capture_pct" in facts_of(last(deps)))

# ======================================================================================== D3: resolution note, typo routing
print("--- D3: 'my <stock> trace / trade', the resolution note")
for q in ("analyze my zomato trace", "Analyze my zomato trade", "how was my zomato trades", "review my Zomato trace please"):
    agent, deps, clock = make_agent(stock_writer=True, repo=FakeRepository(holdings=TRADES), router_models=[router_json(["stock_overview"], mentions=["zomato"])])
    evs = turn(agent, "u_mix", q, "t-d3")
    rec = last(deps)
    check(f"model said stock_overview for {q!r}: corrected to trade_review, the ETERNAL trade is reviewed, the code-built answer names Eternal Limited (v3: no writer, so no resolution note to pass)",
          rec["intents"] == ["trade_review"] and rec["stock_symbols"] == ["ETERNAL"] and "trade_facts" in {t["tool"] for t in rec["tools_used"]}
          and "Eternal Limited" in text_of(evs))
agent, deps, clock = make_agent(stock_writer=True, repo=FakeRepository(holdings=TRADES))
evs = turn(agent, "u_mix", "analyze my zomato trace", "t-d3b")
check("the keyword router alone routes 'my zomato trace' to trade_review", last(deps)["intents"] == ["trade_review"] and last(deps)["stock_symbols"] == ["ETERNAL"])
agent, deps, clock = make_agent(stock_writer=True, repo=FakeRepository(holdings=TRADES), router_models=[router_json(["stock_overview"], mentions=["zomato"])])
evs = turn(agent, "u_none", "analyze my zomato trace", "t-d3c")
check("a stock the user neither holds nor has sold is NOT turned into a trade review (it stays a normal overview, with the note)", last(deps)["intents"] == ["stock_overview"]
      and 'The user wrote "zomato"' in " ".join(deps.models.complex_writer.models[0].requests[-1].meta["notes"]))
agent, deps, clock = make_agent(stock_writer=True, repo=FakeRepository(holdings=TRADES), router_models=[router_json(["stock_overview"], mentions=["eternal"])])
evs = turn(agent, "u_mix", "tell me about eternal", "t-d3d")
check("no resolution note when the user wrote the company's own name (not an alias)", not any("The user wrote" in n for n in deps.models.complex_writer.models[0].requests[-1].meta["notes"]))
agent, deps, clock = make_agent(stock_writer=True, repo=FakeRepository(holdings=TRADES), router_models=[router_json(["stock_overview"], mentions=["zomato"])])
evs = turn(agent, "u_held_only", "analyze my zomato trace", "t-d3e")
_ch = next((e for e in evs if e.event == "choices"), None)     # D9: a held stock with no sale recorded is offered "Record the sale", never analysed
check("the stock is held but no trade of it is closed: no review of an open holding; says it is held and offers 'Record the sale' / 'Never mind' (D9)", _ch is not None and "still hold Eternal" in _ch.data["prompt"] and [o["label"] for o in _ch.data["options"]] == ["Record the sale", "Never mind"] and not text_of(evs))
agent, deps, clock = make_agent(stock_writer=True, repo=FakeRepository(holdings=TRADES), router_models=[router_json(["stock_overview"], mentions=["zomato"])])
evs = turn(agent, "u_none", "tell me about zomato", "t-d3f")
check("an alias in an ordinary overview also gets the note", 'The user wrote "zomato"; this is ETERNAL (Eternal Limited). All facts below are about it.' in deps.models.complex_writer.models[0].requests[-1].meta["notes"])

# ======================================================================================== D4: under review scope
print("--- D4 / C25: the narrower 'under review' definition (rule 13)")
T = date.today()
ago = lambda n: T - timedelta(days=n)
rc = lambda rows: review_counts(rows, T)
check("RELIANCE / TCS: only old quarantined 'other' (unsupported_type) rows -> not under review", rc([("quarantined", "other", ago(900), None), ("quarantined", "other", ago(3), None), ("quarantined", "other", ago(2000), None)]) == {"quarantined": 0, "pending_rescore": 0})
check("applied with rescored_at NULL -> under review (pending re-score); applied and re-scored -> not", rc([("applied", "split", ago(5), None)]) == {"quarantined": 0, "pending_rescore": 1} and rc([("applied", "split", ago(5), datetime.now(UTC))]) == {"quarantined": 0, "pending_rescore": 0})
check("quarantined split 119 days ago -> under review; 121 days ago -> not; exactly 120 days -> under review (inside the window)",
      rc([("quarantined", "split", ago(119), None)])["quarantined"] == 1 and rc([("quarantined", "split", ago(121), None)])["quarantined"] == 0 and rc([("quarantined", "split", ago(120), None)])["quarantined"] == 1)
check("quarantined bonus 10 days ago -> under review; any age of 'other' or 'unexplained' -> not", rc([("quarantined", "bonus", ago(10), None)])["quarantined"] == 1
      and rc([("quarantined", "other", ago(1), None), ("quarantined", "unexplained", ago(1), None)])["quarantined"] == 0)
check("no_seam and ignored rows never count", rc([("no_seam", "split", ago(1), None), ("ignored", "bonus", ago(1), None)]) == {"quarantined": 0, "pending_rescore": 0})
check("a string or datetime ex-date works; a missing ex-date does not count", rc([("quarantined", "split", ago(5).isoformat(), None)])["quarantined"] == 1 and rc([("quarantined", "split", None, None)])["quarantined"] == 0)
check("the 120 days and the two types are named configuration constants", config.UNDER_REVIEW_QUARANTINE_DAYS == 120 and config.UNDER_REVIEW_QUARANTINE_TYPES == ("split", "bonus"))


class FakeExec:
    def __init__(self, value=None):
        self.value = value

    def first(self):
        return self.value

    def scalar(self):
        return self.value

    def all(self):
        return self.value or []


class RQuery(Query):
    def _sql(self):
        return str(self.statement.compile(dialect=PG, compile_kwargs={"literal_binds": True}))

    def _ask(self, kind):
        sql = self._sql()
        self.session.log.append((kind, sql))
        return self.session.responder(kind, sql)

    def all(self):
        return self._ask("all") or []

    def first(self):
        return self._ask("first")

    def scalar(self):
        return self._ask("scalar")


class RSession(Session):
    def __init__(self, responder=lambda kind, sql: None):
        super().__init__(query_cls=RQuery)
        self.responder, self.log, self.closed = responder, [], False

    def close(self):
        self.closed = True


sess = RSession(lambda kind, sql: [("quarantined", "other", ago(300), None), ("quarantined", "other", ago(2), None)] if "FROM corporate_actions" in sql else None)
flags = SqlRepository(session_factory=lambda: sess).review_flags("RELIANCE")
sql = sess.log[0][1]
check("SqlRepository.review_flags: RELIANCE with only quarantined 'other' rows is not flagged; one read-only SELECT on corporate_actions for that symbol",
      flags == {"quarantined": 0, "pending_rescore": 0} and "corporate_actions.stock_symbol = 'RELIANCE'" in sql and "corporate_actions.status IN ('applied', 'quarantined')" in sql and len(sess.log) == 1 and sess.closed)
sess = RSession(lambda kind, sql: [("quarantined", "bonus", ago(40), None), ("applied", "split", ago(9), None)])
check("SqlRepository.review_flags: a recent quarantined bonus and an applied split awaiting a re-score are both counted", SqlRepository(session_factory=lambda: sess).review_flags("X") == {"quarantined": 1, "pending_rescore": 1})
import inspect  # noqa: E402
check("the tools' under-review check and the action card's both read the same flags", "quarantined" in inspect.getsource(tools_mod._review_status) and "review_flags" in inspect.getsource(tools_mod._review_status))
repo_old = FakeRepository()
env = ToolEnv(repo_old, FakeClock())
price = run(tools_mod.tool_price(env, "RELIANCE"))
check("RELIANCE's price is read from the stored candles, not withheld (the fake world's review flags are all zero, as the live ones now are)", price.status != "under_review" and price.data.get("close"))

# ======================================================================================== D5: sale price from the day's close
print("--- D5: closing-price phrases fill the sale price (rule 21d)")
resolver = EntityResolver(index_from_rows(list(SYMBOL_ROWS), PRIORITIES))
HELD = [{"id": "h-et", "symbol": "ETERNAL", "quantity": 100, "avg_price": 250.0, "purchase_date": date(2026, 2, 1), "period": "medium", "status": "held"}]
fake = FakeRepository()
CALLS = []


def lookup(symbol, day):
    CALLS.append((symbol, day))
    return fake.close_on_or_before(symbol, day)


def planner(held=HELD, review=None, close=lookup):
    return ActionPlanner(resolver, held, [], TODAY, review, close)


def field(card, label):
    return next((f["value"] for f in card.fields if f["label"] == label), None)


p = planner()
res, draft = p.start("Sell my zomato trades at day close of 18 dec 2026")
check("'Sell my zomato trades at day close of 18 dec 2026': a record-a-sale action; only the quantity is missing (the price is not asked)", draft["type"] == "record_sale" and isinstance(res, Ask) and res.slot == "sold_quantity" and draft.get("use_close") is True)
res, draft = p.answer(draft, "100", None)
exp = fake_close(WORLD["ETERNAL"], date(2026, 12, 18))
check("... after the quantity the price comes from the raw close of 18 Dec 2026 (looked up for ETERNAL on that date), and the card is ready",
      isinstance(res, Ready) and CALLS[-1] == ("ETERNAL", date(2026, 12, 18)) and res.params["sold_price"] == exp and res.params["sold_date"] == "2026-12-18")
check("... the card tags the price 'Closing price on 18 Dec 2026' and says the price is the market close, not split-adjusted; the user still must confirm",
      f"(Closing price on 18 Dec 2026)" in field(res, "Price you got per share") and "closing price on 18 Dec 2026" in res.summary and "Nothing changes until you confirm" in res.summary and "not changed for splits" in res.summary
      and field(res, "Price source").startswith("The price is the closing price on 18 Dec 2026") and "Closing price on" in field(res, "Price you got per share"))
check("... no banned wording in the card (the strict any-form check)", not find_banned_any_form(res.summary) and not any(find_banned_any_form(f["value"]) for f in res.fields))
for phrase in ("at the day close", "at the closing price", "at whatever it closed at", "at the end of day price", "at day end price", "closed at the close", "at eod price"):
    CALLS.clear()
    res, draft = planner().start(f"I sold 100 zomato {phrase} on 18 dec 2026")
    check(f"phrase {phrase!r} is recognised and fills the price", isinstance(res, Ready) and res.params["sold_price"] == exp and len(CALLS) == 1)
CALLS.clear()
res, draft = planner().start("I sold 100 zomato at 300 on 18 dec 2026")
check("a typed price works as before: no lookup, no 'Closing price' tag", isinstance(res, Ready) and res.params["sold_price"] == 300.0 and not CALLS and "Closing price" not in res.summary and field(res, "Price source") is None)
res, draft = planner().start("I sold 100 zomato at closing price 300 on 18 dec 2026")
check("a typed price wins over a close phrase: the number is used, nothing looked up", isinstance(res, Ready) and res.params["sold_price"] == 300.0 and not CALLS)

print("--- D5: a later answer to the price question (the exact reply from the owner's test)")
CALLS.clear()
p = planner()
res, draft = p.start("I sold 100 zomato on 18 dec 2026")
check("no price given: the price is asked as before", isinstance(res, Ask) and res.slot == "sold_price")
res, draft = p.answer(draft, "It was at whatever price the day closed with", None)
check("'It was at whatever price the day closed with' fills the price from the close (no 'give a price above zero' error)", isinstance(res, Ready) and res.params["sold_price"] == exp and CALLS == [("ETERNAL", date(2026, 12, 18))])
res, draft = planner().start("I sold 100 zomato on 18 dec 2026")
res, draft = planner().answer(draft, "the day end price", None)
check("'the day end price' works too", isinstance(res, Ready) and res.params["sold_price"] == exp)
res, draft = planner().start("I sold 100 zomato on 18 dec 2026")
res, draft = planner().answer(draft, "1,650", None)
check("a plain number answer is still the price", isinstance(res, Ready) and res.params["sold_price"] == 1650.0)
res, draft = planner().start("I sold 100 zomato on 18 dec 2026")
res, draft = planner().answer(draft, "the price was 310 on 17 dec 2026", None)
check("a number next to a date in the reply: the price, not the day of the month", isinstance(res, Ready) and res.params["sold_price"] == 310.0)
res, draft = planner().start("I sold 100 zomato")
check("sale date missing: asked first (the lookup needs it)", isinstance(res, Ask) and res.slot == "sold_price")
res, draft = planner().answer(draft, "the closing price", None)
check("a close phrase without a date: the date is asked, then the price is looked up", isinstance(res, Ask) and res.slot == "sold_date")
res, draft = planner().answer(draft, "18 dec 2026", None)
check("... and the answer gives the card with the close", isinstance(res, Ready) and res.params["sold_price"] == exp)
res, draft = planner().start("I sold 100 zomato")
res, draft = planner().answer(draft, "18 December the day end price", None)
check("a date without a year in the reply is asked again, never guessed", isinstance(res, Ask) and res.slot == "sold_date" and "year" in res.prompt)

print("--- D5: a non-trading day, no candle, under review, wrong inputs")
CALLS.clear()
res, draft = planner().start("sell 100 zomato at the closing price on 19 dec 2026")      # Saturday
ready = res if isinstance(res, Ready) else None
res2 = ready or planner().answer(draft, "100", None)[0]
check("Saturday 19 Dec: the Friday 18 Dec close is used, the card says which day and why", isinstance(res2, Ready) and res2.params["sold_price"] == exp and res2.params["sold_date"] == "2026-12-19"
      and "Closing price on 18 Dec 2026" in field(res2, "Price you got per share") and "no closing price saved for 19 Dec 2026" in res2.summary and "last trading day before it, 18 Dec 2026" in res2.summary)
nothing = lambda s, d: None
res, draft = planner(close=nothing).start("I sold 100 zomato at the day close on 18 dec 2026")
check("no close found: said plainly, no price filled, a number is asked for", isinstance(res, Ask) and res.slot == "sold_price" and "could not find a closing price for Eternal Limited on or before 18 Dec 2026" in res.prompt and "sold_price" not in draft["p"])
res, draft = planner(close=None).start("I sold 100 zomato at the day close on 18 dec 2026")
check("no lookup available: the same plain statement and a question for the number", isinstance(res, Ask) and res.slot == "sold_price" and "could not find a closing price" in res.prompt)


def boom(s, d):
    raise RuntimeError("db down")


res, draft = planner(close=boom).start("I sold 100 zomato at the day close on 18 dec 2026")
check("a failing lookup is the same as no price found (never an exception, never a guessed price)", isinstance(res, Ask) and res.slot == "sold_price")
res, draft = planner(close=nothing).answer(draft, "1,700", None)
check("... and the number then typed is used as before", isinstance(res, Ready) and res.params["sold_price"] == 1700.0)
res, draft = planner(close=lambda s, d: {"close": 0.0, "date": "2026-12-18"}).start("I sold 100 zomato at the day close on 18 dec 2026")
check("a close of zero is never accepted (rule 21c still applies): the number is asked", isinstance(res, Ask) and res.slot == "sold_price")
res, draft = planner(review=lambda s: True).start("I sold 100 zomato at the day close on 18 dec 2026")
check("an under-review stock still gets the lookup (it only fills the user's own record) and the card carries the under-review note", isinstance(res, Ready) and res.params["sold_price"] == exp and "under review" in res.summary)
res, draft = planner().start("I sold 100 zomato at the day close on 18 dec 2027")
check("a future sale date is refused before any lookup", not isinstance(res, Ready) and "future" in (res.prompt if isinstance(res, Ask) else res.text) and CALLS[-1][1] != date(2027, 12, 18))
check("the planner stays pure: it imports no database and no model module", not re.search(r"^\s*(?:from|import)\s+(?:database|models|sqlalchemy|services|routers)\b", open(os.path.join(HERE, "agent", "actions.py"), encoding="utf-8").read(), re.M))

print("--- D5: through the graph: the confirmation card (nothing written)")


class FakeActions:
    """Records proposals only; a real ActionService would write chat_actions, and nothing else is ever written by this path."""
    def __init__(self):
        self.proposals = []

    def propose(self, user_id, thread_id, run_id, action_type, params, summary, pending_id, token_hash, expires):
        self.proposals.append({"user": user_id, "type": action_type, "params": params, "summary": summary})
        return f"act-{len(self.proposals)}"

    def cancel_open(self, *a, **k):
        return None


fa = FakeActions()
repo = FakeRepository(holdings={"u_sale": HELD})
agent, deps, clock = make_agent(stock_writer=True, repo=repo, actions=fa)
evs = turn(agent, "u_sale", "Sell my zomato trades at day close of 18 dec 2026", "t-sale")
ch = [e for e in evs if e.event == "choices"]
check("the sale draft asks only for the quantity first (kind option, free text allowed)", len(ch) == 1 and "How many shares" in ch[0].data["prompt"] and not fa.proposals)
evs = turn(agent, "u_sale", None, "t-sale", resume={"pending_id": ch[0].data["pending_id"], "option_id": "100"})
conf = [e for e in evs if e.event == "confirm"]
check("then a confirm card: the closing price tagged with its date, the user still to confirm; the proposal holds the raw close; nothing else was written",
      len(conf) == 1 and any(f["label"] == "Price you got per share" and f["value"] == f"Rs {exp:,.2f}".rstrip("0").rstrip(".") + " (Closing price on 18 Dec 2026)" for f in conf[0].data["fields"])
      and len(fa.proposals) == 1 and fa.proposals[0]["params"]["sold_price"] == exp and fa.proposals[0]["type"] == "record_sale" and "Nothing changes until you confirm" in conf[0].data["summary"])

# ======================================================================================== SqlRepository: the new reads (read only)
print("--- SqlRepository: the new read-only reads, compiled against PostgreSQL")
import routers.analyzer as an  # noqa: E402
sess = RSession(lambda kind, sql: (ist_midnight_utc(date(2026, 12, 18)), 1500.5) if kind == "first" else None)
out = SqlRepository(session_factory=lambda: sess).close_on_or_before("ETERNAL", date(2026, 12, 19))
sql = sess.log[0][1]
check("close_on_or_before: the raw close of the latest daily candle on or before the date, as an IST date; ordered newest first, one row, a bounded look-back",
      out == {"close": 1500.5, "date": "2026-12-18"} and "stock_candles.stock_symbol = 'ETERNAL'" in sql and "stock_candles.timeframe = 'D'" in sql and "ORDER BY stock_candles.date DESC" in sql and "LIMIT 1" in sql
      and "stock_candles.date < '2026-12-19 18:30:00+00:00'" in sql and "stock_candles.date >= '" in sql and sess.closed)
check("close_on_or_before: none when no candle exists in the look-back", SqlRepository(session_factory=lambda: RSession()).close_on_or_before("X", date(2026, 12, 19)) is None)
sess = RSession(lambda kind, sql: [(ist_midnight_utc(date(2026, 12, 17)), 1.0, 3.0, 0.5, 2.0, 10.0)])
rows = SqlRepository(session_factory=lambda: sess).candle_range("TCS", date(2026, 12, 17), date(2026, 12, 18))
sql = sess.log[0][1]
check("candle_range: daily candles inside [start, end] by IST midnight, oldest first, as stored (the caller adjusts)", len(rows) == 1 and "ORDER BY stock_candles.date ASC" in sql and "stock_candles.date >= '2026-12-16 18:30:00+00:00'" in sql
      and "stock_candles.date < '2026-12-18 18:30:00+00:00'" in sql)
saved = (an.resolve_symbol, an.get_historical_score)
an.resolve_symbol = lambda db, s: s
an.get_historical_score = lambda db, sym, d, tf: 41.5 if (sym, d, tf) == ("TCS", date(2026, 12, 17), "medium") else None
sess = RSession(lambda kind, sql: ist_midnight_utc(date(2026, 12, 17)) if kind == "scalar" else None)
got = SqlRepository(session_factory=lambda: sess).score_on_date("TCS", date(2026, 12, 17), "medium")
none = SqlRepository(session_factory=lambda: RSession()).score_on_date("TCS", date(2026, 1, 1), "medium")
an.resolve_symbol, an.get_historical_score = saved
check("score_on_date: uses the Impulse Analyzer's own get_historical_score lookup, plus the IST date of the stored row; none when there is no history", got == {"value": 41.5, "date": "2026-12-17"} and none is None)
new_src = "".join(inspect.getsource(getattr(SqlRepository, n)) for n in ("review_flags", "close_on_or_before", "candle_range", "score_on_date"))
check("none of the new reads writes (no add, delete, commit, merge, insert, update)", not re.search(r"\.(add|delete|commit|merge)\(|insert\(|\.update\(", new_src))

# ======================================================================================== QA round: F1, F5, F7, M16
print("--- F1: a provider that is not configured is 'not available yet', never the generic read-failure note")
from agent.facts import build_facts  # noqa: E402
from agent import templates as templates_mod  # noqa: E402
tw_off = ToolResult("twitter", "TCS", {}, "error", None, "twitterapi.io", {}, "twitter_not_configured").to_dict()
_f, g_tw = build_facts([tw_off])
check("F1: twitter_not_configured becomes an unavailable gap, not tool_error", [g["code"] for g in g_tw] == ["unavailable:twitter_not_configured"])
_f, g_x = build_facts([ToolResult("news", "TCS", {}, "error", None, "s", {}, "indianapi_not_configured").to_dict(), ToolResult("filings", "TCS", {}, "error", None, "s", {}, "angel_not_configured").to_dict()])
check("F1: any other *_not_configured reason on an optional source is unavailable too", [g["code"] for g in g_x] == ["unavailable:indianapi_not_configured", "unavailable:angel_not_configured"])
_f, g_real = build_facts([ToolResult("fundamentals", "TCS", {}, "error", None, "s", {}, "timeout").to_dict(), ToolResult("twitter", "TCS", {}, "error", None, "s", {}, "twitter_http_500").to_dict(),
                          ToolResult("market", None, {}, "error", None, "s", {}, "live_quote_not_configured").to_dict()])
check("F1: a real failure (timeout, HTTP error) and a missing live quote for the market tool are still tool_error", [g["code"] for g in g_real] == ["tool_error:timeout", "tool_error:twitter_http_500", "tool_error:live_quote_not_configured"])
safe_off = templates_mod.safe_template(trade_scores := [{"id": "scores.TCS.overall_score_long", "tool": "scores", "field": "overall_score_long", "value": 61.0, "as_of": "2026-12-18", "source": "t",
                                                         "status": "fresh", "label": "Overall score (Long)", "unit": "", "symbol": "TCS", "qualifier": "Long", "display": "61", "external": False}],
                                       {"TCS": "TCS"}, g_tw)
safe_real = templates_mod.safe_template(trade_scores, {"TCS": "TCS"}, g_real[:1])
check("F1: the safe template shows the plain 'not available yet' line for twitter, and the generic note only for a real failure",
      "Some data could not be read just now" not in safe_off and "Finwerse cannot show social media talk yet." in safe_off and "Some data could not be read just now" in safe_real)
agent, deps, clock = make_agent(stock_writer=True, writer_chain=[ScriptedModel("w-fail", lambda req: (_ for _ in ()).throw(__import__("agent.llm", fromlist=["ModelError"]).ModelError("scripted")))])
evs = turn(agent, "u_none", "tell me about reliance", "t-f1")
rec = last(deps)
check("F1: a live turn (the default Twitter client is not configured) carries no tool_error gap and the answer has no could-not-be-read note",
      any(g["code"] == "unavailable:twitter_not_configured" for g in rec["gaps"]) and not any(g["code"].startswith("tool_error:") for g in rec["gaps"])
      and "Some data could not be read just now" not in text_of(evs) and evs[-1].event == "done")

print("--- F5: the ranked-list keyword only fires for 'stocks/shares' right after best/top")
for q in ("what is the best strategy for stocks", "top performing stocks in my portfolio", "best stocks in my portfolio", "top 5 stocks of mine", "what is the best way to learn about stocks",
          "which of my holdings is the best performing stock in my portfolio"):
    it = router_mod.keyword_route(q).intents
    check(f"F5: {q!r} is not a ranked question", "ranked_list" not in it)
check("F5: 'top performing stocks in my portfolio' still reaches the portfolio review", "portfolio_review" in router_mod.keyword_route("top performing stocks in my portfolio").intents)
for q in ("which is the best stock", "best stock for 6 months", "top 5 stocks", "best stocks to hold for the long term", "best 5 stocks", "top 10 stocks", "best performing stocks",
          "what are the best performing stocks right now", "top 10 stocks for the long term", "highest scores today"):
    check(f"F5: {q!r} is still a ranked question", "ranked_list" in router_mod.keyword_route(q).intents)

print("--- F7: freshness of daily data counts weekdays only (no holiday calendar)")
def _env(y, m, d):
    return ToolEnv(FakeRepository(), lambda: datetime(y, m, d, 12, 0, tzinfo=UTC))
FRI = "2026-12-18"
check("F7: Friday data read on Saturday, Sunday and Monday is 0, 0 and 1 weekdays old",
      [tools_mod.weekday_age(_env(2026, 12, dd), FRI) for dd in (19, 20, 21)] == [0, 0, 1])
check("F7: Friday data read on Sunday is fresh for price, scores and indicators (their threshold is 3 weekdays, owner decision 2026-12-20)",
      all(tools_mod.freshness_weekdays(_env(2026, 12, 20), FRI, t) == "fresh" for t in (config.STALE_PRICE_DAYS, config.STALE_SCORES_DAYS, config.STALE_INDICATORS_DAYS))
      and config.STALE_PRICE_DAYS == 3 and config.STALE_SCORES_DAYS == 3 and config.STALE_INDICATORS_DAYS == 3)
check("F7: Friday data is fresh on Saturday, Sunday, Monday, Tuesday and the next Wednesday (3 weekdays) and stale from the next Thursday (4)",
      all(tools_mod.freshness_weekdays(_env(2026, 12, dd), FRI, 3) == "fresh" for dd in (19, 20, 21, 22, 23))
      and tools_mod.weekday_age(_env(2026, 12, 23), FRI) == 3 and tools_mod.weekday_age(_env(2026, 12, 24), FRI) == 4
      and tools_mod.freshness_weekdays(_env(2026, 12, 24), FRI, 3) == "stale" and tools_mod.freshness_weekdays(_env(2026, 12, 25), FRI, 3) == "stale")
check("F7: midweek data ages by weekdays across a weekend (Wednesday data read the next Monday is 3 weekdays old, Tuesday 4)",
      tools_mod.weekday_age(_env(2026, 12, 28), "2026-12-23") == 3 and tools_mod.weekday_age(_env(2026, 12, 29), "2026-12-23") == 4
      and tools_mod.freshness_weekdays(_env(2026, 12, 28), "2026-12-23", 3) == "fresh" and tools_mod.freshness_weekdays(_env(2026, 12, 29), "2026-12-23", 3) == "stale")
check("F7: a weekday count over several weeks and a future or bad date",
      tools_mod.weekday_age(_env(2027, 1, 18), "2026-12-18") == 21 and tools_mod.weekday_age(_env(2026, 12, 20), "2026-12-30") == 0 and tools_mod.weekday_age(_env(2026, 12, 20), "nonsense") is None)
check("F7: calendar-day limits stay for fundamentals, news and filings (plain freshness())", tools_mod.freshness(_env(2026, 12, 20), FRI, 4) == "fresh" and tools_mod.freshness(_env(2026, 12, 23), FRI, 4) == "stale")
r_fri = run(tools_mod.tool_price(_env(2026, 12, 20), "RELIANCE"))
check("F7: through the price tool: stored Friday close read on a Sunday is 'fresh'", r_fri.status == "fresh" and r_fri.as_of == FRI)

print("--- M16: close_on_or_before finds the prior trading day's candle for a Saturday, a Sunday and a holiday-like gap")
def _window(day):
    s_ = RSession(lambda kind, sql: None)
    SqlRepository(session_factory=lambda: s_).close_on_or_before("ETERNAL", day)
    sql_ = s_.log[0][1]
    m = re.search(r"stock_candles\.date < '([^']+)'.*?stock_candles\.date >= '([^']+)'|stock_candles\.date >= '([^']+)'.*?stock_candles\.date < '([^']+)'", sql_)
    lo, hi = (m.group(2), m.group(1)) if m.group(1) else (m.group(3), m.group(4))
    return datetime.fromisoformat(lo), datetime.fromisoformat(hi)
for label, sale_day, candle_day in (("a Saturday", date(2026, 12, 19), date(2026, 12, 18)), ("a Sunday", date(2026, 12, 20), date(2026, 12, 18)),
                                    ("a Monday after a four-day holiday-like gap", date(2026, 12, 28), date(2026, 12, 24)),
                                    ("a Friday holiday (prior Thursday)", date(2026, 12, 25), date(2026, 12, 24))):
    lo, hi = _window(sale_day)
    c = ist_midnight_utc(candle_day)
    c = c if c.tzinfo else c.replace(tzinfo=UTC)
    check(f"M16: sale date is {label}: the prior trading day's candle ({candle_day}) lies inside the look-back window, and the sale day itself is included", lo <= c < hi
          and hi > (ist_midnight_utc(sale_day) if ist_midnight_utc(sale_day).tzinfo else ist_midnight_utc(sale_day).replace(tzinfo=UTC)))
lo0, hi0 = _window(date(2026, 12, 19))
check("M16: the look-back is at least 4 days (a long weekend plus a holiday)", config.CLOSE_LOOKBACK_DAYS >= 4 and (hi0 - lo0).days >= 4)

# ======================================================================================== mutation checks
print("--- mutation checks: disable one key line, the matching scenario must then fail")


def scenario_ranked():
    agent, deps, clock = make_agent(stock_writer=True, router_models=[router_json(["decision_question"], ideas=True)])
    evs = turn(agent, "u_none", "What's the best stock for 6 months", "t-mut1")
    return choices_count(evs) == 0 and last(deps)["intents"] == ["ranked_list"]


def scenario_ask_once():
    agent, deps, clock = make_agent(stock_writer=True, router_models=[router_json(["decision_question"])])
    evs1 = turn(agent, "u_none", "should I buy now?", "t-mut2")
    ch = [e for e in evs1 if e.event == "choices"][0]
    evs2 = turn(agent, "u_none", None, "t-mut2", resume={"pending_id": ch.data["pending_id"], "text": "should I buy now? tell me which one is best"})
    return choices_count(evs2) == 0


def scenario_close():
    res, draft = planner().start("I sold 100 zomato at the day close on 18 dec 2026")
    return isinstance(res, Ready)


def scenario_review():
    return sys.modules["agent.repo"].review_counts([("quarantined", "other", ago(3), None)], T) == {"quarantined": 0, "pending_rescore": 0}


def scenario_trade_route():
    agent, deps, clock = make_agent(stock_writer=True, repo=FakeRepository(holdings=TRADES), router_models=[router_json(["stock_overview"], mentions=["zomato"])])
    turn(agent, "u_mix", "analyze my zomato trace", "t-mut3")
    return last(deps)["intents"] == ["trade_review"]


def scenario_note():
    agent, deps, clock = make_agent(stock_writer=True, repo=FakeRepository(holdings=TRADES), router_models=[router_json(["stock_overview"], mentions=["zomato"])])
    turn(agent, "u_none", "tell me about zomato", "t-mut4")
    return any("The user wrote" in n for n in deps.models.complex_writer.models[0].requests[-1].meta["notes"])


def scenario_losers_only():
    agent, deps, clock = make_agent(stock_writer=True, repo=FakeRepository(holdings=TRADES))
    turn(agent, "u_mix", "was my trade in zomato good?", "t-mut5")
    return any(f["tool"] == "trade_facts" for f in last(deps)["facts"])


def mutate(obj, name, replacement, scenario, label):
    original = getattr(obj, name)
    setattr(obj, name, replacement)
    try:
        broke = not scenario()
    except Exception:   # noqa: BLE001  -- an exception is also a failing scenario
        broke = True
    finally:
        setattr(obj, name, original)
    check(f"mutation: {label} -> the scenario fails; restored, it passes again", broke and scenario())


import agent.graph as graph_mod  # noqa: E402
mutate(router_mod, "is_discovery", lambda *a, **k: False, scenario_ranked, "the structural discovery rule disabled (the model's decision_question is used as is)")
mutate(router_mod, "MY_TRADE_RE", re.compile(r"(?!x)x"), scenario_trade_route, "the 'my <stock> trace/trade' correction disabled")
mutate(actions_mod, "_CLOSE_RE", re.compile(r"(?!x)x"), scenario_close, "the closing-price phrase recogniser disabled")
mutate(actions_mod.ActionPlanner, "_fill_close_price", lambda self, draft: (draft.update(use_close=False), None)[1], scenario_close, "the closing-price fill disabled")
mutate(sys.modules["agent.repo"], "review_counts", lambda rows, today: {"quarantined": len([r for r in rows if r[0] == "quarantined"]), "pending_rescore": 0}, scenario_review, "the old 'any quarantined row' under-review definition restored")
mutate(sys.modules["agent.plan"], "trade_review_steps", lambda trades: [{"tool": "impulse", "symbol": t["symbol"], "trade_id": t["id"]} for t in trades[:1]], scenario_losers_only, "the old impulse-only trade review restored")
src_graph = open(os.path.join(HERE, "agent", "graph.py"), encoding="utf-8").read()


def scenario_gave_up():
    agent, deps, clock = make_agent(stock_writer=True, router_models=[router_json(["stock_overview"], mentions=["tata motors"])])
    evs1 = turn(agent, "u_none", "tell me about tata motors", "t-mut6")
    ch = [e for e in evs1 if e.event == "choices"][0]
    evs2 = turn(agent, "u_none", None, "t-mut6", resume={"pending_id": ch.data["pending_id"], "text": "zzzz"})
    return choices_count(evs2) == 0 and evs2[-1].event == "done"


def mutate_graph_source(pairs, scenario, label):
    """Run the scenario against a copy of graph.py with the given text replaced (the graph's logic lives in closures, so the
    mutation is made in the source and the mutated build_graph is swapped into the runner)."""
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


mutate_graph_source([('"prior_ask": bool(state.get("prior_ask")) if state.get("route_kind") == "restart" else False,', '"prior_ask": False,')], scenario_ask_once,
                    "the asked-already flag is not carried through the restart of a retyped question (the question is asked a second time)")
mutate_graph_source([('elif state.get("prior_ask") or gave_up:', 'elif False:')], scenario_ask_once, "the ask-once branch of resolve_entities removed")
mutate_graph_source([('"resolved_answer": {"symbols": [], "gave_up": True}', '"resolved_answer": {"symbols": [], "gave_up": False}')], scenario_gave_up,
                    "a reply with no resolvable stock no longer ends the asking")
mutate_graph_source([('(s_.get("assumed") or _is_alias(resolver, s_))', 'False')], scenario_note, "the alias resolution note removed from the writer's notes")
mutate_graph_source([('own_trade = rr.refers_to_own_trade or bool(router_mod.MY_TRADE_RE.search(message))', 'own_trade = False')], scenario_trade_route, "the post-model 'my <stock> trace/trade' correction removed from the graph")

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("ALL CHECKS PASSED")
