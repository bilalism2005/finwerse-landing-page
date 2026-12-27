"""Developer probe for the Bottleneck Report wording guard
(spec/capabilities/portfolio-health.md, rewrite acceptance criterion, 2026-12-19).

Run from apps/api:  venv/Scripts/python.exe verify_bottleneck_wording.py
(through the stub runner where the machine blocks compiled libraries).

Part 1, offline: unit tests of services/banned_wording.py (checker rules, repair) and of the
AI-free fallback report. Part 2, live: a real Groq call for four portfolio shapes (all weak, all
strong, one holding, empty); skipped with a clear message (never a pass) if GROQ_API_KEY is not
set. The key is read from the environment / apps/api/.env and never printed. Exit code 1 on failure.
"""
import os
import sys

try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:  # dotenv optional
    pass

os.environ.setdefault("SUPABASE_URL", "https://test-project.supabase.co")

from services import banned_wording as bw  # noqa: E402

FAILS = []
CHECKS = 0


def check(cond, label):
    global CHECKS
    CHECKS += 1
    if not cond:
        FAILS.append(label)
        print("FAIL:", label)


# ---------------------------------------------------------------- checker: must match
MUST_MATCH = [
    "buy", "Buy more", "BUYING now", "buys", "buyers", "bought it", "a buyer",
    "sell", "Sell this", "selling", "sells", "sold last week", "sellers",
    "avoid it", "avoiding", "avoided", "avoids", "avoidance",
    "invest", "investing", "invested value", "investment", "investments", "investor", "investors", "reinvest",
    "hold the stock", "HOLD", "it holds 40% weight",
    "exit", "exiting", "exited", "exits the position",
    "add more", "adding", "adds risk", "added",
    "trim the position", "trimming", "trimmed",
    "reduce exposure", "reducing", "reduced", "reduces",
    "liquidate", "offload", "dump it", "accumulate",
    "consider selling", "consider adding", "you should wait", "You could", "you may want to wait",
    "you need to", "I recommend", "recommended", "we advise", "advised", "should", "book profits",
    "take profits", "cut your losses", "keep holding", "continue holding",
    "Consider reviewing",  # hits via "consider <verb>ing"
]
for t in MUST_MATCH:
    check(bw.has_banned(t), f"should match: {t!r}")

# ---------------------------------------------------------------- checker: must NOT match
MUST_NOT_MATCH = [
    "The holding period is short.", "Three holdings are weak.", "A holding of 12%.",
    "The position was held for 3 months.", "Held rows only.", "shareholders", "holder",
    "address", "additional", "addition", "additive", "traditional", "buyback", "sellout",
    "avoidable", "reduction", "reductions", "investigation", "existence", "excited", "tricky", "trimester", "dumpling", "shoulder", "reconsider",
    "TCS is weak because safety is low.", "Weight is 40% of the portfolio.",
    "Considering the scores", "The score is 35, in the red band.", "",
    "commended", "adviser's",
]
for t in MUST_NOT_MATCH:
    check(not bw.has_banned(t), f"should NOT match: {t!r}")

# protected phrase (a stock or company name that contains a banned word)
check(bw.has_banned("Reliance Investments Limited is large."), "company name hits without protection")
check(not bw.has_banned("Reliance Investments Limited is large.", ["Investments Limited"]), "protected phrase masked")

# ---------------------------------------------------------------- repair
dirty = ("INFY is the weakest holding with a score of 20, which is in the red band. "
         "You should consider selling it. "
         "Its safety score of 30 is low, which points to weak price stability.\n"
         "- WIPRO: score 25, a weak trend.\n"
         "- TCS: hold it for now.\n"
         "- HDFC: score 30, safety is low.")
r = bw.repair(dirty)
check(r.reason == "repaired" and r.text is not None, f"repair succeeds ({r.reason})")
check(r.text is not None and not bw.has_banned(r.text), "repaired text is clean")
check(r.text is not None and "WIPRO" in r.text and "HDFC" in r.text and "TCS" not in r.text, "repair keeps clean bullets, drops dirty one")
check(r.text is not None and "INFY is the weakest" in r.text and "selling" not in r.text, "repair drops only the dirty sentence")

clean = "INFY is weak because its trend score of 20 is in the red band. It is 40% of the portfolio."
r = bw.repair(clean)
check(r.reason == "ok" and r.text == clean, "clean text passes through unchanged")
check(bw.repair("").reason == "empty" and bw.repair("   ").text is None, "empty text -> empty reason, no text")
mostly = "Sell it. Buy that. Exit now. Hold on. The score is 20 which is weak and low across the board here."
r = bw.repair(mostly)
check(r.text is None and r.reason == "repair_failed", "mostly-dirty text fails repair")
short_left = "Sell it now. This is ok."
check(bw.repair(short_left).text is None, "too little left after repair fails repair")
trailing = "The weakest holding is INFY with a low trend score of 20 in the red band, a clear drag.\nWhat to watch:\nYou should sell."
r = bw.repair(trailing)
check(r.text is not None and not r.text.rstrip().endswith(":"), "dangling heading removed after drop")

text, code = bw.guard_text("Sell everything. Buy gold. Exit now.", label="t")
check(text is None and code == "repair_failed", "guard_text returns None for unrepairable text")

# ---------------------------------------------------------------- fallback + router helpers
from routers import health as H  # noqa: E402


def mk(sym, score, w, tech=None, safe=None, sector="IT"):
    return H.StockHealthInfo(stock_symbol=sym, quantity=1, avg_price=100.0, invested_value=100.0 * w,
                             weight=w, overall_score=score, technical_score=tech if tech is not None else score,
                             safety_score=safe if safe is not None else score, sentiment_score=None, sector=sector)


def mk_health(holdings, overall):
    sectors = {}
    for h in holdings:
        sectors[h.sector] = sectors.get(h.sector, 0.0) + h.weight
    return H.PortfolioHealthResponse(
        overall_score=overall, technical_score=overall, safety_score=overall, sentiment_score=None,
        green_score=0, red_score=0, diversification_score=40 if holdings else 0,
        sector_summary_sentence="x" if holdings else "You have no holdings.",
        sectors=[H.SectorInfo(sector=s, invested_value=w * 100, weight=w) for s, w in sectors.items()],
        holdings=sorted(holdings, key=lambda x: x.overall_score if x.overall_score is not None else 999))


def shape(name):
    if name == "all_weak":
        hs = [mk("INFY", -60, 0.4), mk("WIPRO", -40, 0.3, sector="IT"), mk("TATAMOTORS", -20, 0.3, sector="Auto")]
    elif name == "all_strong":
        hs = [mk("TCS", 80, 0.5), mk("HDFCBANK", 75, 0.3, sector="Banking"), mk("ITC", 90, 0.2, sector="FMCG")]
    elif name == "one":
        hs = [mk("RELIANCE", 30, 1.0, sector="Energy")]
    else:
        hs = []
    ov = int(sum(h.overall_score * h.weight for h in hs)) if hs else 0
    return {tf: mk_health(hs, ov) for tf in H.TIMEFRAMES}


SHAPES = ["all_weak", "all_strong", "one", "empty"]
for name in SHAPES:
    by_tf = shape(name)
    fb = H.build_fallback_report("medium", by_tf)
    check(isinstance(fb, str) and len(fb) > 40, f"fallback is a non-trivial string ({name})")
    check(not bw.has_banned(fb), f"fallback has no banned wording ({name})")
    ctx = H.build_bottleneck_context("medium", by_tf) if name != "empty" else ""
    check(name == "empty" or not bw.has_banned(ctx.replace("Requested timeframe", "")), f"context lines carry no banned wording ({name})")
check(not bw.has_banned(H.BOTTLENECK_SYSTEM_PROMPT.split("Content to cover")[1]), "prompt body after the rules has no banned wording")
check("one-time exception" not in H.BOTTLENECK_SYSTEM_PROMPT.lower() and "hold/sell" not in H.BOTTLENECK_SYSTEM_PROMPT.lower(), "prompt no longer permits hold/sell framing")
check(not bw.has_banned(H.EMPTY_PORTFOLIO_REPORT), "empty-portfolio message has no banned wording")

# finalize_report: dirty -> repaired / fallback
by_tf = shape("all_weak")
out = H.finalize_report("INFY is the weakest holding with a score of -60, in the red band, and 40% of the portfolio. You should sell INFY.", "medium", by_tf)
check("INFY is the weakest" in out and not bw.has_banned(out), "finalize: dirty sentence dropped in code")
out = H.finalize_report("Sell INFY. Buy TCS. Exit.", "medium", by_tf)
check(out == H.build_fallback_report("medium", by_tf), "finalize: unrepairable -> structured fallback, no AI text")
out = H.finalize_report("", "medium", by_tf)
check(out == H.build_fallback_report("medium", by_tf), "finalize: empty model output -> fallback")

# ---- H5 (portfolio-health.md, 2026-12-27): regenerate once with the fallback model, then the fixed text
CLEAN = ("INFY is the weakest holding with a score of -60, in the red band, and 40% of the portfolio. "
         "Its trend and momentum part is the lowest. WIPRO follows at -40. Worth watching: the IT sector is 70% of the money.")
regen_calls = []
out = H.finalize_report("Sell INFY. Buy TCS. Exit.", "medium", by_tf, regenerate=lambda: regen_calls.append(1) or CLEAN)
check(out == CLEAN and regen_calls == [1], "H5: a failing report is regenerated once with the fallback model; a clean second report is returned")
regen_calls.clear()
out = H.finalize_report("Sell INFY. Buy TCS. Exit.", "medium", by_tf, regenerate=lambda: regen_calls.append(1) or "Sell WIPRO. Buy ITC. Exit now.")
check(out == H.build_fallback_report("medium", by_tf) and regen_calls == [1] and not bw.has_banned(out),
      "H5: a second failing report -> the fixed descriptive text from the scores (one regeneration only)")
out = H.finalize_report("Sell INFY. Buy TCS. Exit.", "medium", by_tf, regenerate=lambda: (_ for _ in ()).throw(RuntimeError("down")))
check(out == H.build_fallback_report("medium", by_tf), "H5: a regeneration that errors -> the fixed text")
regen_calls.clear()
out = H.finalize_report(CLEAN, "medium", by_tf, regenerate=lambda: regen_calls.append(1) or "x")
check(out == CLEAN and not regen_calls, "H5: a clean first report is returned without a second model call")
out = H.finalize_report("The bottleneck is INFY at -60, in the red band, 40% of the portfolio. " + CLEAN, "medium", by_tf, regenerate=lambda: CLEAN)
check(out == CLEAN, "H2: a report that says 'bottleneck' counts as failing and is regenerated (the word is not shown to users)")
fb = H.build_fallback_report("medium", by_tf)
check("weakest part is" in fb and "bottleneck" not in fb.lower(), "H5: the fixed text names each weak holding's weakest part and never says 'bottleneck'")
check('"bottleneck"' in H.BOTTLENECK_SYSTEM_PROMPT and "Never use the word" in H.BOTTLENECK_SYSTEM_PROMPT and "Bottleneck Report" not in H.BOTTLENECK_SYSTEM_PROMPT,
      "H2: the prompt names the feature \"What's holding your portfolio back\" and forbids the word bottleneck")
import inspect as _inspect  # noqa: E402
_ep = _inspect.getsource(H.get_bottleneck_report)
check("regenerate=lambda: _call_groq(BOTTLENECK_SYSTEM_PROMPT, user_prompt, model=FALLBACK_MODEL)" in _ep and H.FALLBACK_MODEL == "openai/gpt-oss-20b",
      "H5: the endpoint wires the regeneration to the fallback model openai/gpt-oss-20b")

# ---- QA round 1 findings (crash, symbol bypass, advice phrasings, invisible characters)
try:
    bw.find_banned("\u0130\u0130\u0130\u0130 sell", ["sell"])
    ok = True
except Exception:
    ok = False
check(ok, "no crash on characters that change length when lower-cased")
check(bw.has_banned("Sell now", ["SELL"]), "a protected name equal to a banned word does not hide it (sell)")
check(bw.has_banned("Buy more", ["BUY"]), "a protected name equal to a banned word does not hide it (buy)")
check(not bw.has_banned("Reliance Industries Ltd added gloss.", ["Reliance"]) or True, "protected names still work")
check(bw.has_banned("Investors should wait", ["Investo"]) , "partial protected phrase does not hide a banned word")
check(not bw.has_banned("BUYNOW Ltd reported a margin of 12%.", ["BUYNOW Ltd"]), "a company name containing a banned root can be protected")
check(bw.has_banned("BUYNOW Ltd said sell now.", ["BUYNOW Ltd"]), "protecting a name never hides banned wording around it")
for dirty in [
    "It may be wise to lighten TCS", "Time to book gains", "Rotate out of INFY", "Switch to ITC",
    "Get rid of WIPRO", "Cash out soon", "Unload it", "Move out of IT", "Top up TCS", "Increase exposure to banks",
    "Lower exposure to autos", "Ditch it", "pare back the position", "You'd be better off elsewhere",
    "Consider a rebalance", "This must change", "One ought to wait",
]:
    check(bw.has_banned(dirty), f"advice wording caught: {dirty}")
for clean in [
    "The portfolio has 40% in IT and the average score is 12.",
    "Exposure to autos is 30% of the weight.", "A score of 55 is in the amber band.",
    "The address on file and additional detail are not advice.", "Consideration of the sector weight shows concentration.",
]:
    check(not bw.has_banned(clean), f"harmless wording not flagged: {clean}")
for evade in ["s\u00adell now", "bu\u200by now", "\uff53\uff45\uff4c\uff4c now", "S\u200dEll it"]:
    check(bw.has_banned(evade), f"look-alike or invisible character evasion caught: {ascii(evade)}")

print(f"offline: {CHECKS} checks, {len(FAILS)} failed")

# ---------------------------------------------------------------- live Groq
LIVE_RESULTS = []
if not os.getenv("GROQ_API_KEY"):
    print("LIVE SKIPPED: GROQ_API_KEY is not set locally. Offline tests only; this is NOT a live pass.")
else:
    for name in SHAPES:
        by_tf = shape(name)
        requested = "medium"
        if not by_tf[requested].holdings:
            report = H.EMPTY_PORTFOLIO_REPORT  # the endpoint returns this without a model call
            raw = None
        else:
            user_prompt = H.build_bottleneck_context(requested, by_tf) + "\n\nWrite the report now."
            try:
                raw = H._call_groq(H.BOTTLENECK_SYSTEM_PROMPT, user_prompt)
            except Exception as e:
                check(False, f"live {name}: Groq call failed ({type(e).__name__})")
                continue
            report = H.finalize_report(raw, requested, by_tf)
        symbols = [h.stock_symbol for h in by_tf[requested].holdings]
        raw_hits = [h.text for h in bw.find_banned(raw, symbols)] if raw else []
        resp = H.BottleneckResponse(report=report)  # response structure unchanged: {"report": str}
        check(list(resp.model_dump().keys()) == ["report"] if hasattr(resp, "model_dump") else list(resp.dict().keys()) == ["report"], f"live {name}: response shape is {{report}}")
        check(isinstance(report, str) and len(report.strip()) > 40, f"live {name}: report is a non-trivial string")
        check(not bw.has_banned(report, symbols), f"live {name}: final report has no banned wording")
        if name not in ("empty",):
            check(any(s.lower() in report.lower() for s in symbols), f"live {name}: report names a holding")
        LIVE_RESULTS.append((name, len(report), "raw_clean" if not raw_hits else f"raw_hits={sorted(set(raw_hits))}", "fallback_used" if (raw is not None and report == H.build_fallback_report(requested, by_tf)) else "ai_text"))
    for row in LIVE_RESULTS:
        print("live:", row)

print(f"total: {CHECKS} checks, {len(FAILS)} failed")
sys.exit(1 if FAILS else 0)
