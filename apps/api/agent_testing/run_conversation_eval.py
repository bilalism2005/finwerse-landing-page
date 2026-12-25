"""Multi-turn understanding test for the Ask AI router (research/ask-ai-architecture-review-2026-12-24.md, item 3).

Runs every turn of conversation_eval_set.json through the REAL router with the same inputs the graph gives it (earlier messages,
the stock / period / side in focus written the way graph.intent_router writes it, an open question) and checks what it understood:
  task    - the kind of job (stock, ranked, portfolio, action, trade_review, education, market, out_of_scope, chat)
  stocks  - the stock(s) the answer is about: the names the model read, or the stock in focus when it said "that stock"
  periods - the periods the answer covers (empty = none stated, the answer covers all three)
  wants   - for a turn with wants_any: at least one of them is asked for
Not a pass/fail gate yet: it reports accuracy so a change to the router (prompt, model, plan) can be measured before the owner sees
it. Each turn is run EVAL_RUNS times (default 2) to show how steady the model is.

Run from apps/api:  venv/Scripts/python.exe agent_testing/run_conversation_eval.py
Settings by environment (the stub runner passes no arguments): EVAL_RUNS, EVAL_ONLY (comma-separated conversation ids),
EVAL_OUT (result file), ASK_AI_ROUTER_MODEL (model to measure). Exit 2 = not run (no key or rate limited). No secrets are printed.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from typing import Any, Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import run_router_eval as E  # noqa: E402
from agent import router as router_mod  # noqa: E402

STOCK_INTENTS = {"stock_overview", "decision_question", "compare", "price", "news", "pattern", "past_performance"}


def load() -> Dict[str, Any]:
    with open(os.path.join(HERE, "conversation_eval_set.json"), encoding="utf-8") as fh:
        return json.load(fh)


def focus_line(resolver, focus: Dict[str, Any]) -> str:
    """The same text graph.intent_router builds from the thread's entity memory."""
    syms = focus.get("stocks") or []
    if not syms:
        return ""
    line = f"{resolver.display(syms[0])} ({syms[0]})"
    extra = [f"also discussed {', '.join(syms[1:3])}" if len(syms) > 1 else "",
             f"period in use {focus['period'].capitalize()}" if focus.get("period") in ("short", "medium", "long") else "",
             f"side asked {focus['side']}" if focus.get("side") in ("rise", "fall") else ""]
    return line + "".join(f"; {x}" for x in extra if x)


def task_of(rr) -> str:
    it = set(rr.intents)
    if "action" in it or rr.trade_statement != "none":     # a done trade goes to the record-or-review question (D8)
        return "action"
    if "trade_review" in it or rr.refers_to_own_trade and not rr.stock_mentions:
        return "trade_review"
    if "portfolio_review" in it:
        return "portfolio"
    if "out_of_scope" in it:
        return "out_of_scope"
    if (rr.wants_stock_ideas or "ranked_list" in it) and not rr.stock_mentions and not rr.uses_that_stock:
        return "ranked"
    if it & STOCK_INTENTS or rr.stock_mentions or rr.uses_that_stock:
        return "stock"
    if it & {"market", "sector"}:
        return "market"
    if "education" in it:
        return "education"
    return "chat"


def apply_hints(resolver, rr) -> List[str]:
    """The graph's check of the model's company_hints: an exact match on the user's words wins; otherwise the hinted company, when it is
    exactly one of ours, replaces the phrase (in the app it is a "Do you mean ...?"); a not-listed hint removes the phrase."""
    out = []
    hints = {h["said"].lower(): h["listed_as"] for h in getattr(rr, "company_hints", [])}
    phrases = list(rr.stock_mentions) + [s for s in hints if s not in [p.lower() for p in rr.stock_mentions]]
    for p in phrases:
        m = resolver.resolve_phrase(p)
        if m.kind == "clear" and m.chosen and m.chosen.exact:
            out.append(p)
            continue
        listed = hints.get(p.lower())
        if m.kind == "choices" and listed and listed != router_mod.NOT_LISTED:
            hit = resolver.resolve_phrase(listed)
            if hit.chosen and any(c.symbol == hit.chosen.symbol for c in m.candidates):
                out.append(p)                        # the user picks from the list
                continue
        if listed == router_mod.NOT_LISTED:
            continue
        if listed:
            mm = resolver.resolve_phrase(listed)
            if mm.kind == "clear" and mm.chosen and mm.chosen.exact:
                out.append(listed)
                continue
        out.append(p)
    return out


def stocks_of(resolver, rr, focus: Dict[str, Any]) -> List[str]:
    named = E.symbols_of(resolver, apply_hints(resolver, rr))
    if named:
        return named
    if (rr.uses_that_stock or rr.uses_my_stock) and focus.get("stocks"):
        return [focus["stocks"][0]]
    return []


def judge(resolver, turn: Dict[str, Any], rr) -> Dict[str, bool]:
    exp = turn["expect"]
    focus = turn.get("focus") or {}
    tasks = exp["task"] if isinstance(exp["task"], list) else [exp["task"]]
    got_stocks = sorted(stocks_of(resolver, rr, focus))
    stock_opts = exp.get("stocks_ok") or [exp.get("stocks", [])]
    want_stocks = [sorted(E.symbols_of(resolver, s)) for s in stock_opts]
    # A stock follow-up that names nothing ("Fall scores") is about the stock in focus; the graph's own focus rule applies there
    # too, so an empty answer counts when the expected stock IS the one in focus and the model kept the task on a stock.
    focus_ok = (not got_stocks and focus.get("stocks") and [focus["stocks"][0]] in want_stocks and task_of(rr) == "stock")
    period_opts = exp.get("periods_ok") or [exp.get("periods", [])]
    res = {"task": task_of(rr) in tasks,
           "stocks": got_stocks in want_stocks or bool(focus_ok),
           "periods": sorted(rr.periods) in [sorted(p) for p in period_opts]}
    if exp.get("wants_any"):
        res["wants"] = bool(set(rr.wants) & set(exp["wants_any"]))
    if exp.get("not_listed"):
        res["hints"] = (any(h["listed_as"] == router_mod.NOT_LISTED for h in getattr(rr, "company_hints", []))
                        or task_of(rr) == "out_of_scope")          # declined as outside what Finwerse covers is also right
    if exp.get("intents_not"):
        res["topic"] = not (set(rr.intents) & set(exp["intents_not"]))   # a bare new stock name does not keep the earlier topic
    if "side_ok" in exp and task_of(rr) == "stock":
        res["side"] = rr.side in exp["side_ok"]      # the scores-card side THIS message asks about ("" = the stock page's own choice)
    return res


async def main() -> int:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(HERE), ".env"))
    if not os.getenv("GROQ_API_KEY"):
        print("not run: GROQ_API_KEY is not set (only this boolean is checked)")
        return 2
    from agent import config
    from agent.llm import default_models
    models = default_models().router
    runs = int(os.environ.get("EVAL_RUNS", "2"))
    only = {x for x in os.environ.get("EVAL_ONLY", "").split(",") if x}
    out = os.environ.get("EVAL_OUT") or os.path.join(tempfile.gettempdir(), "conversation_eval_results.json")
    resolver = E.build_resolver()
    data = load()
    rows, times = [], []
    for conv in data["conversations"]:
        if only and conv["id"] not in only:
            continue
        window: List[Dict[str, str]] = []
        for i, turn in enumerate(conv["turns"]):
            focus = turn.get("focus") or {}
            checks = []
            for _ in range(runs):
                t0 = time.perf_counter()
                prev = next((m["text"] for m in reversed(window) if m["role"] == "user"), "")
                rr = await router_mod.route(models, turn["user"], window, pending_prompt=turn.get("pending"),
                                            focus=focus_line(resolver, focus),
                                            stock_lookup=resolver.describe_lookup(resolver.lookup_words(turn["user"])),
                                            earlier_lookup=resolver.describe_lookup(resolver.lookup_words(prev)) if prev else "")
                times.append(time.perf_counter() - t0)
                if rr.source != "model":
                    if rr.unavailable_reason == "rate_limited":
                        print(f"not run: rate limited at {conv['id']} turn {i + 1}")
                        return 2
                checks.append({"source": rr.source, "model": rr.model, "ok": judge(resolver, turn, rr), "task": task_of(rr),
                               "stocks": sorted(stocks_of(resolver, rr, focus)), "periods": rr.periods, "wants": rr.wants, "side": rr.side,
                               "mentions": rr.stock_mentions, "intents": rr.intents})
            rows.append({"id": f"{conv['id']}.{i + 1}", "user": turn["user"], "review": bool(turn.get("review")),
                         "expect": turn["expect"], "runs": checks})
            window += [{"role": "user", "text": turn["user"]}]
            if turn.get("assistant"):
                window += [{"role": "assistant", "text": turn["assistant"]}]
    fields = ("task", "stocks", "periods", "wants", "side", "topic", "hints")
    acc = {}
    for f in fields:
        vals = [c["ok"][f] for r in rows for c in r["runs"] if f in c["ok"]]
        acc[f] = f"{sum(vals)}/{len(vals)}"
    whole = [all(c["ok"].values()) for r in rows for c in r["runs"]]
    steady = sum(1 for r in rows if len({json.dumps(c["ok"], sort_keys=True) for c in r["runs"]}) == 1)
    firm = [all(c["ok"].values()) for r in rows if not r["review"] for c in r["runs"]]
    report = {"router_model": config.ROUTER_MODEL, "turns": len(rows), "runs_per_turn": runs,
              "turns_fully_right": f"{sum(whole)}/{len(whole)}", "turns_fully_right_excluding_review": f"{sum(firm)}/{len(firm)}",
              "same_result_every_run": f"{steady}/{len(rows)}", "by_field": acc,
              "seconds_per_call_median": round(sorted(times)[len(times) // 2], 2) if times else None,
              "non_model_calls": sum(1 for r in rows for c in r["runs"] if c["source"] != "model"),
              "wrong": [{"id": r["id"], "user": r["user"], "review": r["review"],
                         "miss": sorted({k for c in r["runs"] for k, v in c["ok"].items() if not v}),
                         "got": [{k: c[k] for k in ("task", "stocks", "periods", "wants")} for c in r["runs"]]}
                        for r in rows if not all(all(c["ok"].values()) for c in r["runs"])]}
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({**report, "rows": rows}, fh, indent=1, ensure_ascii=False)
    print(json.dumps(report, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
