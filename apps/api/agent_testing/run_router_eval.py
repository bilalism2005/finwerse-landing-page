"""Router evaluation (ask-ai-chatbot.md rule 10i): runs the questions of router_eval_set.json through the intent router and reports
accuracy per label and per category.

  --mode keyword   offline: the keyword fallback router (what Ask AI does when the router model is unavailable). No network.
  --mode model     the REAL router model (needs GROQ_API_KEY and quota). Stops only on a rate limit and then reports "not run" with the
                   counts so far. A question the model could not answer for any other reason (HTTP 400, bad output) is counted as
                   "unavailable", is NOT scored, and the run continues. A run against a rate-limited model does not count as a measurement.

Run from apps/api:  venv/Scripts/python.exe agent_testing/run_router_eval.py --mode keyword --out <results.json>
Results are written to --out (default: the system temp folder), never into the repo. Only booleans about the key are ever reported.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from collections import defaultdict
from typing import Any, Dict, List

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from agent import router as router_mod  # noqa: E402
from agent.resolver import EntityResolver, index_from_rows  # noqa: E402

LABELS = ("intents", "wants_stock_ideas", "asks_forecast", "criteria_request", "mentions", "horizon")


def load_items() -> List[Dict[str, Any]]:
    with open(os.path.join(HERE, "router_eval_set.json"), encoding="utf-8") as fh:
        return json.load(fh)["items"]


def build_resolver() -> EntityResolver:
    with open(os.path.join(HERE, "symbol_rows_fixture.json"), encoding="utf-8") as fh:
        rows = [tuple(r) for r in json.load(fh)]
    return EntityResolver(index_from_rows(rows, {}))


def horizon_label(message: str, words: List[str]) -> str:
    h = router_mod.parse_horizon(message, words)
    if h is None:
        return "none"
    if h.under_7_days:
        return "under_7"
    return h.buckets[0] if len(h.buckets) == 1 else "multi"


def symbols_of(resolver: EntityResolver, phrases: List[str]) -> List[str]:
    out = set()
    for p in phrases:
        m = resolver.resolve_phrase(p)
        if m.kind in ("clear", "confirm") and m.chosen:
            out.add(m.chosen.symbol)
        elif m.kind == "choices":
            out.add("|".join(sorted(c.symbol for c in m.candidates)))
    return sorted(out)


def score(item: Dict[str, Any], rr: "router_mod.RouterResult", resolver: EntityResolver, keyword_mode: bool) -> Dict[str, bool]:
    ok_sets = [set(s) for s in item["intents_ok"]]
    if keyword_mode:     # the keyword fallback has no model: its mentions come from the free scan, as in the graph
        predicted = sorted({m.chosen.symbol for m in resolver.scan_message(item["q"]) if m.chosen})
    else:
        predicted = symbols_of(resolver, rr.stock_mentions)
    return {
        "intents": set(rr.intents) in ok_sets,
        "wants_stock_ideas": bool(rr.wants_stock_ideas) == bool(item["wants_stock_ideas"]),
        "asks_forecast": bool(rr.asks_forecast) == bool(item["asks_forecast"]),
        "criteria_request": (rr.criteria_request == "attribute_filter") == bool(item["criteria_request"]),
        "mentions": predicted == symbols_of(resolver, item["mentions"]),
        "horizon": horizon_label(item["q"], rr.horizon_words) == item["horizon"],
    }


async def run(mode: str, out_path: str, limit: int = 0) -> int:
    items = load_items()[:limit] if limit else load_items()
    resolver = build_resolver()
    results: List[Dict[str, Any]] = []
    unavailable: List[str] = []
    status = "complete"
    models = None
    if mode == "model":
        try:
            from dotenv import load_dotenv
            load_dotenv(os.path.join(os.path.dirname(HERE), ".env"))
        except ImportError:
            pass
        if not os.getenv("GROQ_API_KEY"):
            print("not run: GROQ_API_KEY is not set (only this boolean is checked)")
            _write(out_path, {"mode": mode, "status": "not run: no key", "done": 0, "total": len(items)})
            return 2
        from agent.llm import default_models
        models = default_models().router
    for it in items:
        if mode == "keyword":
            rr = router_mod.keyword_route(it["q"])
        else:
            rr = await router_mod.route(models, it["q"], [])
            if rr.source != "model":
                if rr.unavailable_reason == "rate_limited":
                    status = f"not run: the router model was rate limited after {len(results) + len(unavailable)} of {len(items)} questions"
                    break
                unavailable.append(it["q"])          # a 400 or an unusable answer on this question: counted, not scored; the run goes on
                continue
        results.append({"id": it["id"], "category": it["category"], "q": it["q"], "got": score(it, rr, resolver, mode == "keyword"),
                        "predicted_intents": rr.intents,
                        "pred": {"wsi": rr.wants_stock_ideas, "fc": rr.asks_forecast, "crit": rr.criteria_request, "mentions": rr.stock_mentions, "hw": rr.horizon_words}})
    report = _report(mode, status, results, len(items))
    report["model_answered"] = f"{len(results)}/{len(items)}"
    report["unavailable"] = len(unavailable)
    report["unavailable_questions"] = unavailable
    _write(out_path, {**report, "results": results})
    print(json.dumps(report, indent=1))
    return 0 if status == "complete" else 2


def _report(mode: str, status: str, results: List[Dict[str, Any]], total: int) -> Dict[str, Any]:
    per_label = {lab: [sum(r["got"][lab] for r in results), len(results)] for lab in LABELS}
    cats: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
    for r in results:
        cats[r["category"]][1] += 1
        cats[r["category"]][0] += int(r["got"]["intents"])
    all_right = sum(all(r["got"].values()) for r in results)
    return {"mode": mode, "status": status, "done": len(results), "total": total,
            "accuracy_per_label": {k: f"{v[0]}/{v[1]}" for k, v in per_label.items()},
            "intent_accuracy_per_category": {k: f"{v[0]}/{v[1]}" for k, v in sorted(cats.items())},
            "all_labels_right": f"{all_right}/{len(results)}"}


def _write(path: str, data: Dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("keyword", "model"), default="keyword")
    ap.add_argument("--limit", type=int, default=0, help="only the first N questions (a quick check; a limited run is not a measurement)")
    ap.add_argument("--out", default=os.path.join(tempfile.gettempdir(), "router_eval_results.json"))
    args = ap.parse_args()
    sys.exit(asyncio.run(run(args.mode, args.out, args.limit)))
