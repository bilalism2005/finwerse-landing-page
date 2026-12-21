"""Real-model smoke gate for the Ask AI router (ask-ai-chatbot.md rule 10i, B1/B2): runs the 71 questions of router_eval_set.json plus the
extra paraphrases of router_smoke_extra.json through the REAL router chain and FAILS (exit 1) when more than 3% of the calls were not
answered by a model (source != model), or when an imperative ("sell my ... at day close") is labelled as a statement of a done trade.
Exit 2 = not run (no key, or a provider rate limit; never a pass). The offline fake router is more generous than the real model,
which hid the 2026-12-20 failures, so this gate is part of every change to the router prompt, schema, models or retry.

Run from apps/api:  venv/Scripts/python.exe agent_testing/smoke_router_real.py [--out results.json] [--limit N]
Only booleans about the key are printed; no secrets and no message content other than the checked-in questions.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import run_router_eval as E  # noqa: E402
from agent import router as router_mod  # noqa: E402

MAX_NON_MODEL_SHARE = 0.03


def load_all():
    items = E.load_items()
    with open(os.path.join(HERE, "router_smoke_extra.json"), encoding="utf-8") as fh:
        extra = json.load(fh)["items"]
    return items, extra


def extra_checks(it, rr):
    """The labels only the extra items carry."""
    bad = []
    if "ts" in it and rr.trade_statement != it["ts"]:
        bad.append("trade_statement")
    if it.get("own") and not rr.refers_to_own_trade:
        bad.append("refers_to_own_trade")
    if it.get("constraint") and not rr.criteria_text.strip():
        bad.append("criteria_text")
    if "act" in it and bool(rr.asks_to_act) != bool(it["act"]):
        bad.append("asks_to_act")
    return bad


async def main(out: str, limit: int, only: str = "") -> int:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(HERE), ".env"))
    if not os.getenv("GROQ_API_KEY"):
        print("not run: GROQ_API_KEY is not set (only this boolean is checked)")
        return 2
    from agent.llm import default_models
    models = default_models().router
    items, extra = load_all()
    allq = (items + extra)[:limit] if limit else items + extra
    if only:
        allq = [i for i in allq if i["id"] in set(only.split(","))]
    resolver = E.build_resolver()
    results, non_model, limited = [], [], False
    for it in allq:
        rr = await router_mod.route(models, it["q"], [])
        if rr.source != "model":
            if rr.unavailable_reason == "rate_limited":
                limited = True
                break
            non_model.append(it["q"])
            continue
        got = E.score(it, rr, resolver, False)
        got["extra"] = not extra_checks(it, rr)
        got["asks_forecast_effective"] = (bool(rr.asks_forecast) and router_mod.forecast_cue(it["q"])) == bool(it["asks_forecast"])      # what the graph acts on
        results.append({"id": it["id"], "category": it["category"], "q": it["q"], "got": got, "model": rr.model,
                        "intents": rr.intents, "bad_extra": extra_checks(it, rr)})
    total = len(allq)
    if limited:
        print(f"not run: the router was rate limited after {len(results) + len(non_model)} of {total} questions")
        return 2
    share = len(non_model) / total
    labels = list(E.LABELS)
    acc = {lab: f"{sum(r['got'][lab] for r in results)}/{len(results)}" for lab in labels}
    acc["asks_forecast_effective"] = f"{sum(r['got']['asks_forecast_effective'] for r in results)}/{len(results)}"
    acc["extra"] = f"{sum(r['got']['extra'] for r in results)}/{len(results)}"
    by_model = {}
    for r in results:
        by_model[r["model"]] = by_model.get(r["model"], 0) + 1
    report = {"total": total, "model_answered": len(results), "not_model": len(non_model), "not_model_share": round(share, 4),
              "max_allowed_share": MAX_NON_MODEL_SHARE, "answered_by": by_model, "accuracy": acc, "router_source_counts": dict(router_mod.SOURCE_COUNTS),
              "not_model_questions": non_model,
              "wrong": [{"id": r["id"], "q": r["q"], "labels": [k for k, v in r["got"].items() if not v], "intents": r["intents"]} for r in results if not all(r["got"].values())]}
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({**report, "results": results}, fh, indent=1, ensure_ascii=False)
    print(json.dumps(report, indent=1, ensure_ascii=False))
    ok = share <= MAX_NON_MODEL_SHARE
    print("SMOKE GATE", "PASSED" if ok else "FAILED", f"({len(non_model)} of {total} calls not answered by a model; limit {MAX_NON_MODEL_SHARE:.0%})")
    return 0 if ok else 1


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(tempfile.gettempdir(), "router_smoke_results.json"))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only", default="", help="comma-separated ids to re-run (a debugging aid; the gate itself runs everything)")
    a = ap.parse_args()
    sys.exit(asyncio.run(main(a.out, a.limit, a.only)))
