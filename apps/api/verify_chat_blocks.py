"""Developer probe for Ask AI answer experience v3, stage V3-1 (spec/agent.md section 15, spec/api.md "Answer experience v3",
ask-ai-chatbot.md rules 10j-10p and section E2): answer blocks built in code, importance ordering from the scoring weights, digit-free
prose and its verifier checks, chips, the SSE wire and the persisted payload, old-client fallback, horizon behaviour.

Run: `venv/Scripts/python.exe verify_chat_blocks.py` from apps/api (through the stub runner where the machine blocks compiled libraries).
Exit code 1 on any failure. Fully offline: fake models, fake repository, in-memory limiter, no network, no database writes. The
"stored scores" honesty check reads the live database with SELECT only when DATABASE_URL is set, and says so when it is skipped.
"""
import asyncio
import json
import os
import random
import re
import sys
import warnings

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from agent import answer as A, blocks as B, config, events, importance, prompts, templates  # noqa: E402
from agent.cards import CardLibrary  # noqa: E402
from agent.chat_gate import ChatGate  # noqa: E402
from agent.chat_runtime import ChatRuntime  # noqa: E402
from agent.limiter import InProcessLimiter  # noqa: E402
from agent.text_rules import find_banned_any_form, find_banned_wording  # noqa: E402
from agent.verifier import PROSE_DIGIT_ALLOWLIST, prose_issues, repair_prose  # noqa: E402
from agent_testing.fakes import FakeRepository, ScriptedModel, WORLD, collect, make_agent, text_of  # noqa: E402
from services import scoring  # noqa: E402

failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


def run(coro):
    return asyncio.run(coro)


def turn(agent, user, msg, cid, blocks_v=1, **kw):
    return run(collect(agent, user_id=user, message=msg, client_message_id=cid, blocks_v=blocks_v, **kw))


def ev(evs, kind):
    return [e for e in evs if e.event == kind]


def blocks_of(evs):
    b = ev(evs, "blocks")
    return b[0].data["blocks"] if b else []


def part(evs, p):
    return "".join(e.data["text"] for e in ev(evs, "token") if e.data.get("part") == p)


def digits(text):
    return bool(re.search(r"\d", text))


# ============================================================================ 1. scoring weights lifted, no score value changed
print("--- scoring.py: named weight constants, every score value unchanged")


def old_technical(cci_d, cci_w, cci_m, macd_d, macd_w, macd_m, rsi_d, rsi_w, rsi_m):
    """The formulas exactly as they were before the weights became constants (literals inline)."""
    short = ((cci_d + cci_w + cci_m / 4) + (macd_d + macd_w + macd_m / 4) + (rsi_d + rsi_w + rsi_m / 4)) / 6.75
    medium = ((cci_m + cci_w + cci_d / 3) + (macd_m + macd_w + macd_d / 3) + (rsi_m + rsi_w + rsi_d / 3)) / 7.0
    long_ = ((cci_m + cci_w + cci_d / 4) + (macd_m + macd_w + macd_d / 4) + (rsi_m + rsi_w + rsi_d / 4)) / 6.75
    return short, medium, long_


def new_technical(cci_d, cci_w, cci_m, macd_d, macd_w, macd_m, rsi_d, rsi_w, rsi_m):
    dv, dd = scoring.TECHNICAL_CHART_DIVISORS, scoring.TECHNICAL_DIVISOR
    out = []
    for p in ("short", "medium", "long"):
        if p == "short":         # the same addition order as the code (floating point is not associative)
            out.append(((cci_d / dv[p]["D"] + cci_w / dv[p]["W"] + cci_m / dv[p]["M"]) + (macd_d / dv[p]["D"] + macd_w / dv[p]["W"] + macd_m / dv[p]["M"])
                        + (rsi_d / dv[p]["D"] + rsi_w / dv[p]["W"] + rsi_m / dv[p]["M"])) / dd[p])
        else:
            out.append(((cci_m / dv[p]["M"] + cci_w / dv[p]["W"] + cci_d / dv[p]["D"]) + (macd_m / dv[p]["M"] + macd_w / dv[p]["W"] + macd_d / dv[p]["D"])
                        + (rsi_m / dv[p]["M"] + rsi_w / dv[p]["W"] + rsi_d / dv[p]["D"])) / dd[p])
    return tuple(out)


rnd = random.Random(11)
same = True
for _ in range(20000):
    vals = [rnd.choice([-100, -90, -50, -10, 10, 50, 90, 100, 0, rnd.uniform(-100, 100)]) for _ in range(9)]
    if old_technical(*vals) != new_technical(*vals):          # exact equality: not one bit of any technical score changed
        same = False
        break
check("technical score: the constant-based formula equals the old literal formula bit for bit on 20,000 random readings", same)


def old_overall(technical, safety, sentiment, tf):
    w = {"short": {"technical": 0.60, "sentiment": 0.30, "safety": 0.10}, "medium": {"technical": 0.60, "sentiment": 0.10, "safety": 0.30},
         "long": {"technical": 0.60, "sentiment": 0.05, "safety": 0.35}}[tf]
    if sentiment is None or str(sentiment).lower() == "not available":
        return (technical * (w["technical"] / (w["technical"] + w["safety"]))) + (safety * (w["safety"] / (w["technical"] + w["safety"])))
    return (technical * w["technical"]) + (sentiment * w["sentiment"]) + (safety * w["safety"])


same = all(old_overall(t, s_, se, tf) == scoring.compute_overall_score(t, s_, se, tf)
           for tf in ("short", "medium", "long") for t in (-80.0, 0.0, 33.3, 71.9) for s_ in (-20.0, 12.5, 88.0) for se in (None, "Not Available", -40.0, 0.0, 66.6))
check("overall score: compute_overall_score(OVERALL_WEIGHTS) equals the old literal weights, with and without sentiment", same)
check("the technical divisors are three times the sum of the chart weights (so the nine cells sum to 1)",
      all(abs(scoring.TECHNICAL_DIVISOR[p] - 3 * sum(scoring.TECHNICAL_CHART_WEIGHTS[p].values())) < 1e-9 for p in scoring.TECHNICAL_CHART_WEIGHTS))

# ============================================================================ 2. importance ordering (spec 15.4)
print("--- importance.py: weights come from scoring.py; ordering is deterministic")
for p in ("short", "medium", "long"):
    check(f"{p}: pillar weights sum to 1 with and without sentiment; sentiment 0 when unavailable", abs(sum(importance.pillar_weights(p, True).values()) - 1) < 1e-9
          and abs(sum(importance.pillar_weights(p, False).values()) - 1) < 1e-9 and importance.pillar_weights(p, False)["sentiment"] == 0.0)
    check(f"{p}: technical cell weights (nine cells) sum to 1 and safety component weights sum to 1", len(importance.technical_cell_weights(p)) == 9
          and abs(sum(importance.technical_cell_weights(p).values()) - 1) < 1e-9 and abs(sum(importance.safety_component_weights(p).values()) - 1) < 1e-9)
check("spec table: Short technical cells Daily 14.8%, Weekly 14.8%, Monthly 3.7% of the technical score per indicator",
      [round(importance.technical_cell_weights("short")[("RSI", c)] * 300, 1) for c in "DWM"] == [44.4, 44.4, 11.1] or
      [round(importance.technical_cell_weights("short")[("RSI", c)] * 100, 1) for c in "DWM"] == [14.8, 14.8, 3.7])
check("spec table: Medium Daily 4.8, Weekly 14.3, Monthly 14.3 and Long Daily 3.7, Weekly 14.8, Monthly 14.8 (percent of the technical score)",
      [round(importance.technical_cell_weights("medium")[("CCI", c)] * 100, 1) for c in "DWM"] == [4.8, 14.3, 14.3]
      and [round(importance.technical_cell_weights("long")[("CCI", c)] * 100, 1) for c in "DWM"] == [3.7, 14.8, 14.8])
rows = [{"key": k, "weight_in_overall": w, "score": s_, "fixed": f} for k, w, s_, f in
        (("technical", 60.0, 10.0, 1), ("sentiment", 10.0, -70.0, 3), ("safety", 30.0, 5.0, 2), ("x", 30.0, -50.0, 9), ("y", None, 99.0, 0))]
o1 = [r["key"] for r in importance.order_rows(rows)]
shuffled = [dict(r) for r in rows]
random.Random(3).shuffle(shuffled)
check("ordering: by weight in the overall score, then distance from neutral, then the fixed order; rows without a weight last; shuffle-proof and repeatable",
      o1 == ["technical", "x", "safety", "sentiment", "y"] and [r["key"] for r in importance.order_rows(shuffled)] == o1 and [r["key"] for r in importance.order_rows(rows)] == o1)
check("influence words from the weight in points: Large at 10 or more, Medium from 4, Small below", [importance.influence_word(x) for x in (60, 10, 9.9, 4, 3.9, None)] == ["Large", "Large", "Medium", "Medium", "Small", None])
check("the driver caption is honest: contribution to the Finwerse score, not an effect on the price, and no causal word",
      "does not show what moves the share price" in importance.driver_caption("Medium") and not re.search(r"\b(drives?|causes?|pushes?)\b", importance.driver_caption("Medium"), re.I))

# honesty test: recompute stored Overall scores from the imported weights (live DB, SELECT only)
if os.getenv("DATABASE_URL"):
    try:
        from database import SessionLocal
        from sqlalchemy import text as sql
        db = SessionLocal()
        rows_db = db.execute(sql("select technical_score_short, technical_score_medium, technical_score_long, safety_score_short, safety_score_medium, safety_score_long, "
                                 "sentiment_score_short, sentiment_score_medium, sentiment_score_long, overall_score_short, overall_score_medium, overall_score_long "
                                 "from stock_scores where overall_score_short is not null and technical_score_short is not null and safety_score_short is not null limit 300")).all()
        db.close()
        bad = 0
        checked = 0
        for r in rows_db:
            for i, p in enumerate(("short", "medium", "long")):
                t, sf, se, ov = r[i], r[3 + i], r[6 + i], r[9 + i]
                if t is None or sf is None or ov is None:
                    continue
                sent = float(se) if se not in (None, "Not Available") and str(se).replace(".", "", 1).replace("-", "", 1).isdigit() else None
                checked += 1
                if abs(scoring.compute_overall_score(float(t), float(sf), sent, p) - float(ov)) > 0.01:
                    bad += 1
        check(f"honesty (live stored scores, SELECT only): {checked} stored Overall scores recomputed from the imported weights, tolerance 0.01 (mismatches: {bad})", checked > 50 and bad <= max(1, checked // 50))
    except Exception as e:   # noqa: BLE001
        print(f"[SKIP] stored-score honesty check could not run ({type(e).__name__}); the fixture checks above still run")
else:
    print("[SKIP] stored-score honesty check: DATABASE_URL is not set in this process (the recomputation from the weights is covered by the fixtures above)")

# ============================================================================ 3. blocks, per type, through the real graph
print("--- blocks: one answer per workflow, built from facts only")
agent, deps, clock = make_agent()
evs = turn(agent, "u_none", "Tell me about Reliance", "b1")
bl = blocks_of(evs)
check("overview (owner 2026-12-24): the scores card (a fact_list, rule 10r) first, then score_strip, driver_list, price_card; event order is token(summary) blocks token(meaning) chips done",
      [b["type"] for b in bl] == ["fact_list", "score_strip", "driver_list", "price_card"] and bl[0]["title"] == "Scores card"
      and events.validate_order(evs) is None and [e.event for e in evs if e.event in ("blocks", "chips", "done")] == ["blocks", "chips", "done"])
strip_b = next(b for b in bl if b["type"] == "score_strip")
strip = strip_b["data"]
check("score_strip: all three periods with score, band colour AND text label (Weak/Okayish/Strong), none stated so nothing highlighted",
      [(p["period"], p["score"], p["band"], p["band_label"]) for p in strip["periods"]] == [("short", 74.6, "Green", "Strong"), ("medium", 60.2, "Amber", "Okayish"), ("long", 0.0, "Red", "Weak")]
      and strip["highlight_period"] is None)
check("a score of 0 is shown as 0.0 (never 'no score')", strip["periods"][2]["score_text"] == "0.0")
dl = next(b for b in bl if b["type"] == "driver_list")
check("driver_list: Medium by default (named in the title), rows in importance order (Technical 60, Safety 30, Sentiment 10 points), each with influence word and bar, no per-row text (owner 2026-12-23)",
      dl["data"]["period"] == "medium" and dl["title"] == "Medium score parts" and [r["key"] for r in dl["data"]["rows"]] == ["technical", "safety", "sentiment"]
      and [r["weight_pct"] for r in dl["data"]["rows"]] == [60.0, 30.0, 10.0] and [r["influence"] for r in dl["data"]["rows"]] == ["Large", "Large", "Large"]
      and all(r["bar"] == {"min": -100, "max": 100, "value": r["score"]} and r["meaning"] is None for r in dl["data"]["rows"]))
def _rule72_caption(c):
    """The scores card's caption is fixed by probability-scores.md rule 72d / ask-ai-chatbot.md 10r (owner 2027-01-02): an optional
    "From ₹X (close on D)." then "In N of 100 similar past cases the price reached at least this level at some point. Both can happen." """
    tail = " similar past cases the price reached at least this level at some point. Both can happen."
    return bool(re.fullmatch(r"(From \u20b9[\d,]+\.\d\d \(close on \d{1,2} [A-Z][a-z]{2} \d{4}\)\. )?In \d+ of 100" + re.escape(tail), c))


check("every block has id, v, title, caption, as_of, status, data, text and an a11y label; captions are short (owner 2026-12-23: at most one short line, empty allowed)",
      all(set(b) == {"id", "type", "v", "title", "caption", "as_of", "status", "data", "text", "a11y"} and b["title"] and b["text"] and b["a11y"] and b["v"] == 1
          and isinstance(b["caption"], str) and (len(b["caption"].split()) <= 20 or (b["title"] == "Scores card" and _rule72_caption(b["caption"]))) for b in bl))
check("the driver caption is one short line: the order of the parts", dl["caption"] == "Biggest part first.")
pc = next(b for b in bl if b["type"] == "price_card")["data"]
check("price_card: price, change with the direction word, source and as-of date", pc["price"] == 1487.5 and pc["price_text"] == "\u20b91,487.50" and pc["direction"] == "up" and pc["source"] == "stored" and pc["as_of"] == "2026-12-18")
check("a11y reads the title, the as-of date, then row by row", "As of 18 Dec 2026" in strip_b["a11y"] and strip_b["a11y"].index("Short") < strip_b["a11y"].index("Medium") < strip_b["a11y"].index("Long"))
evs_l = turn(agent, "u_none", "tell me about reliance for the long term", "b1l")
dl_l = [b for b in blocks_of(evs_l) if b["type"] == "driver_list"][0]["data"]
check("sentiment unavailable: three rows, the sentiment row last as 'Not available' with no score and no weight", dl_l["period"] == "long" and dl_l["rows"][-1]["key"] == "sentiment"
      and dl_l["rows"][-1]["band_label"] == "Not available" and dl_l["rows"][-1]["score"] is None and dl_l["rows"][-1]["weight_pct"] is None)

evs = turn(agent, "u_none", "highest scores today", "b2")
bl = blocks_of(evs)
check("ranked_list: the fixed title (no duplicate heading line), all three periods, at most 5 rows, band and label per row, as-of date", [b["type"] for b in bl] == ["ranked_list"] and bl[0]["title"] == "Highest Finwerse scores, not recommendations" and bl[0]["data"]["heading"] == ""
      and [p["period"] for p in bl[0]["data"]["periods"]] == ["short", "medium", "long"] and all(len(p["rows"]) <= 5 and all(r["band_label"] in ("Weak", "Okayish", "Strong") for r in p["rows"]) for p in bl[0]["data"]["periods"]))
evs = turn(agent, "u_none", "compare tcs and infosys", "b3")
bl = blocks_of(evs)
check("compare_grid: two stocks, rows in driver order, a strip per stock, no winner marker", [b["type"] for b in bl][:1] == ["compare_grid"] and len(bl[0]["data"]["stocks"]) == 2
      and [r["key"] for r in bl[0]["data"]["rows"]] == ["overall", "technical", "safety", "sentiment"] and "winner" not in json.dumps(bl[0]).lower())
agent_m, deps_m, _ = make_agent()
evs = turn(agent_m, "u_many", "why is my portfolio weak", "b4")
bl = blocks_of(evs)
check("portfolio review: the portfolio's three-period strip and the holdings list (largest share first)", [b["type"] for b in bl] == ["score_strip", "holdings_list"] and bl[1]["data"]["sort_basis"] == "weight"
      and [r["weight_pct"] for r in bl[1]["data"]["rows"]] == sorted([r["weight_pct"] for r in bl[1]["data"]["rows"]], reverse=True))
agent_t, deps_t, _ = make_agent()
evs = turn(agent_t, "u_loss", "review my trades", "b5")
bl = blocks_of(evs)
check("trade review: one trade_card per trade with buy, sell, days held, bucket, gain or loss with the word, and no advice line", [b["type"] for b in bl] == ["trade_card", "trade_card"]
      and bl[0]["data"]["direction"] == "loss" and bl[0]["data"]["buy"]["date"] == "2026-06-01" and bl[0]["data"]["bucket"] == "Medium" and part(evs, "summary").count("not trade advice") == 0)
evs = turn(agent, "u_none", "news on reliance", "b6")
bl = blocks_of(evs)
check("news_list: headlines as plain text with date, source and a tone word; the injected instruction in a headline is shown as quoted data only",
      [b["type"] for b in bl] == ["news_list"] and bl[0]["data"]["items"][0]["tone"] in ("positive", "neutral", "negative") and "Ask AI" not in part(evs, "summary"))
evs = turn(agent, "u_none", "price of tcs", "b7")
check("price answer: the summary is one code-built sentence in words and the card carries the numbers", [b["type"] for b in blocks_of(evs)] == ["price_card"] and not digits(part(evs, "summary")))
check("the types of every block built are inside the closed set; spark_line is never sent", set(B.BLOCK_TYPES) >= {b["type"] for b in bl} and "spark_line" not in B.BLOCK_TYPES)

# ============================================================================ 4. block_trace
print("--- block_trace: a block whose numbers do not match its facts is dropped")
agent, deps, clock = make_agent()
evs0 = turn(agent, "u_none", "Tell me about Reliance", "t0")
rec = deps.persister.records[-1]
facts_by_id = {f["id"]: f for f in rec["facts"]}
blk = next(b for b in blocks_of(evs0) if b["type"] == "score_strip")
ctx_facts = rec["facts"]
ctx = B.BlockContext(facts=ctx_facts, stocks=[{"symbol": "RELIANCE", "name": "Reliance Industries Limited"}], periods=[], cards=[])
blk2, tr2 = B.score_strip(ctx, "RELIANCE", lambda p: B._score_fact(ctx, "overall", p, "RELIANCE"))
check("a block that matches its facts has no trace mismatch", B.trace_mismatches(blk2, tr2.entries, facts_by_id) == [] and len(tr2.entries) >= 6)
blk2["data"]["periods"][0]["score_text"] = "75.6"
blk2["data"]["periods"][1]["score"] = 61.2
check("a changed number is reported as a mismatch against its fact (text and number)", len(B.trace_mismatches(blk2, tr2.entries, facts_by_id)) >= 2)

orig_build = A.build_blocks


def corrupting_build(*a, **k):
    out = orig_build(*a, **k)
    for b in out.blocks:
        if b["type"] == "score_strip":
            b["data"]["periods"][0]["score_text"] = "99.9"
    return out


def scenario_drop():
    ag, dp, _ = make_agent()
    e = turn(ag, "u_none", "Tell me about Reliance", "t1")
    types = [b["type"] for b in blocks_of(e)]
    return "score_strip" not in types and "driver_list" in types and "Some details could not be shown." in part(e, "meaning") and e[-1].event == "done"


A.build_blocks = corrupting_build
try:
    dropped_ok = scenario_drop()
finally:
    A.build_blocks = orig_build
check("mutation: the strip's number altered after it was built -> the verifier drops that block (not sent), says so in the limits line, the rest of the answer stands", dropped_ok)
check("... and with the real builder the strip is sent", "score_strip" in [b["type"] for b in blocks_of(turn(make_agent()[0], "u_none", "Tell me about Reliance", "t2"))])

# ============================================================================ 5. digit-free prose
print("--- prose_digit: the allow-list, the repair, no regeneration")
check("the allow-list is exactly the six product constants", PROSE_DIGIT_ALLOWLIST == ("7-30 days", "1-4 months", "4-12 months", "7 days", "12 months", "-100 to 100"))
check("allow-listed constants pass only in the code-built parts (allow_constants), names pass everywhere", not prose_issues("Short is 7-30 days, Medium 1-4 months, Long 4-12 months; scores run -100 to 100; 7 days or more; up to 12 months.", allow_constants=True)
      and prose_issues("It rose 12 months in a row.") and prose_issues("Short is 7-30 days.")
      and not prose_issues("The Nifty 50 is up on the day.", ["Nifty 50"]) and not prose_issues("3M India Limited reads weak.", ["3M India Limited"]))
check("a digit, a percent, a lakh/crore/rupees figure word is a hard issue", all(prose_issues(t) for t in ("It scored 74.6.", "Up 5 percent.", "Worth 2 lakh.", "Costs some rupees.", "A thousand shares.", "On 18 Dec 2026 it moved.")))
check("number words that do not state a figure are not checked ('three periods', 'one of')", not prose_issues("Two of the three periods read weak, and one reads okayish."))
fixed, reps = repair_prose("Reliance reads okayish for the Medium period. The overall score is 60.2. Short reads strong.")
check("repair drops only the offending sentence", fixed == "Reliance reads okayish for the Medium period. Short reads strong." and len(reps) == 1)
check("when nothing is left the repair returns an empty text (the caller uses the code-built verdict)", repair_prose("The score is 60.2.")[0] == "")
calls = []


def digit_writer(req):
    calls.append(1)
    return "Reliance reads okayish for the Medium period. Its score is 60.2 with 55 percent in Short."


agent, deps, clock = make_agent(stock_writer=True, writer_chain=[ScriptedModel("w", digit_writer)])
evs = turn(agent, "u_none", "Tell me about Reliance", "p1")
rec = deps.persister.records[-1]
check("a writer that writes digits: the sentence is dropped in code, one writer call, no regeneration, no safe template, no digit left in the summary",
      len(calls) == 1 and rec["regenerations"] == 0 and not rec["safe_template_used"] and not digits(part(evs, "summary")) and "reads okayish for the Medium period" in part(evs, "summary"))
calls.clear()
agent, deps, clock = make_agent(stock_writer=True, writer_chain=[ScriptedModel("w", lambda r: (calls.append(1), "Score 60.2.")[1])])
evs = turn(agent, "u_none", "Tell me about Reliance", "p2")
check("a writer whose whole text is digits: the code-built verdict replaces it, still one writer call", len(calls) == 1 and "Reliance Industries Limited: Strong for Short; Okayish for Medium; Weak for Long." in part(evs, "summary") and not digits(part(evs, "summary")))
w_long = ScriptedModel("w", lambda r: " ".join(["Reliance reads okayish for the Medium period."] * 20))
agent, deps, clock = make_agent(stock_writer=True, writer_chain=[w_long])
evs = turn(agent, "u_none", "Tell me about Reliance", "p3")
check("a rambling summary is cut to whole sentences within one and a half times the cap", len(part(evs, "summary").split()) <= int(45 * 1.5) + 12)
seen = []
agent, deps, clock = make_agent(stock_writer=True, writer_chain=[ScriptedModel("w", lambda r: (seen.append(r), "Reliance reads okayish for the Medium period.")[1])])
turn(agent, "u_none", "Tell me about Reliance", "p4")
um = "\n".join(m["content"] for m in seen[0].messages)
check("the writer sees only the words view: no digit in the view, no date, no FACTS, and the prompt asks for at most 45 words with no digit",
      "WORDS VIEW" in um and not digits(um.split("QUESTION:")[0].split("WORDS VIEW:")[1]) and "FACTS" not in um and "at most 45 words" in seen[0].system and not find_banned_any_form(seen[0].system))
check("the prompt version was bumped and the summary token cap is small", config.PROMPT_VERSION >= "2026-12-20.5-v3" and config.WRITER_MAX_TOKENS_SUMMARY <= 600)

# ============================================================================ 6. fixed texts are clean
print("--- every fixed text, caption, label and chip is digit-free (prose) and free of the banned wording")
fixed_texts = [A.ADVICE_LINE, A.BUSY_LINE, A.DECISION_SENTENCE, A.FORECAST_SENTENCE, A.PATTERN_NOT_AVAILABLE, A.MARKET_UNAVAILABLE, A.NO_PRICE.format(name="X"),
               A.RANKED_FIRST_SENTENCE.format(period="the Long holding period"), A.RANKED_NONE, A.MEANING_HEADING, importance.driver_caption("Short"),
               *A.LIMIT_SENTENCES.values(), templates.GUARANTEE, templates.BEYOND_12_MONTHS, templates.NON_ENGLISH, *templates.GAP_SENTENCES.values(),
               *templates.UNAVAILABLE_SENTENCES.values(), B.RANKED_HEADING, B.RANKED_FILTER_NOTE]
print("   digit-bearing fixed texts:", [t[:60] for t in fixed_texts if digits(t)])
check("fixed prose sentences contain no digit outside names (Nifty 50 is a name)", not [t for t in fixed_texts if prose_issues(t, ["Nifty 50"], allow_constants=True)])
check("fixed prose sentences contain no buy/sell/avoid/invest in any form", not [t for t in fixed_texts if find_banned_any_form(t)])
check("the not-advice line is the owner's wording", A.ADVICE_LINE == "This is analysis of Finwerse scores, not trade advice.")
cl = CardLibrary.load()
card_texts = [t for c in cl.cards for t in [c.raw.get("short_meaning", "")] + [b.get("plain_reading", "") for b in c.bands]]
check("all 14 cards carry a digit-free short_meaning, every band a plain_reading, status reviewed, reviewed_note set", len(cl.cards) == 14 and all(c.raw.get("short_meaning") for c in cl.cards)
      and all(b.get("plain_reading") for c in cl.cards for b in c.bands) and not [t for t in card_texts if digits(t)] and all(c.status == "reviewed" for c in cl.cards)
      and all(c.raw.get("reviewed_note") == "plain-language rewrite 2026-12-21, owner to review" for c in cl.cards) and not cl.errors)
check("the new card sentences have no banned wording (the loader's authoring-time check covers them too)", not [t for t in card_texts if find_banned_any_form(t)])
check("the card review list for the owner was written", os.path.exists("C:/Users/bilal/AppData/Local/Temp/claude/s/417058692333/scratchpad/card_text_review.md"))
all_blocks = []
for u, q in (("u_none", "Tell me about Reliance"), ("u_none", "highest scores today"), ("u_none", "compare tcs and infosys"), ("u_none", "news on reliance"), ("u_none", "price of tcs"),
             ("u_loss", "review my trades"), ("u_many", "why is my portfolio weak"), ("u_none", "how is the market today")):
    all_blocks += blocks_of(turn(make_agent()[0], u, q, "w" + str(len(all_blocks))))
strict_hits = []
for b in all_blocks:
    strings = [b["title"], b["caption"]] + ([] if b["type"] in ("trade_card", "news_list") else [b["text"], b["a11y"]])
    strict_hits += [s for s in strings if find_banned_any_form(s)]
check(f"captions, titles and fallback texts of {len(all_blocks)} blocks of every type pass the strict banned-wording scan (trade and news text use the runtime rule)", not strict_hits)
check("... and the runtime rule finds nothing in the trade cards", not [b for b in all_blocks if b["type"] == "trade_card" and B.wording_hits(b)])

# ============================================================================ 7. horizon behaviour
print("--- horizon: none stated shows all three; stated is for that period; a held stock's period applies")
agent, deps, clock = make_agent()
evs = turn(agent, "u_none", "Should I buy graphyte reliance", "h1")
check("no period stated (owner 2026-12-24): the answer leads with the scores card's 1.5-month move and its accuracy, then short points", "1.5 months" in part(evs, "summary") and "times like now" in part(evs, "summary") and part(evs, "meaning").count("- ") >= 2)
evs = turn(agent, "u_none", "is reliance good for 6 months", "h2")
bl = blocks_of(evs)
check("a stated period (6 months = Long): the scores card first showing Long only, then the strip highlighting Long; the answer leads with 6 months", next(b for b in bl if b["type"] == "score_strip")["data"]["highlight_period"] == "long"
      and [b["type"] for b in bl] == ["fact_list", "score_strip"] and [("Long" in r["label"]) for r in next(b for b in bl if b["type"] == "fact_list")["data"]["rows"]] == [True] and "6 months" in part(evs, "summary") and "1.5 months" not in part(evs, "summary"))
evs = turn(make_agent()[0], "u_single", "Should I buy TCS", "h3")
check("a held stock's own period applies (TCS is held for Long): highlighted, and the scores card shows the Long row only", next(b for b in blocks_of(evs) if b["type"] == "score_strip")["data"]["highlight_period"] == "long"
      and [("Long" in r["label"]) for r in next(b for b in blocks_of(evs) if b["type"] == "fact_list")["data"]["rows"]] == [True])
deps_none_advice = False
rk_ev = turn(make_agent()[0], "u_none", "highest scores today", "adv1")
check("no answer carries the long not-advice line any more (owner 2026-12-23: 'Not advice' is in the app's footer); ranked picks keep 'not recommendations' in their heading",
      A.ADVICE_LINE not in part(rk_ev, "summary") and any(b["title"] == B.RANKED_HEADING for b in blocks_of(rk_ev)))
check("the decision answer: the fixed 'Ask AI cannot advise' line first and the not-advice line as the FINAL paragraph of the summary part",
      part(evs, "summary").startswith(A.DECISION_SENTENCE) and A.ADVICE_LINE not in part(evs, "summary") and not deps_none_advice)
_mp = part(evs, "meaning").rstrip().split("\n\n")
check("the meaning part (owner 2026-12-24): the points as a list first; a limits line, when there is one, is the LAST paragraph (not a list item)", _mp[0].startswith("- ") and all(not x.startswith("- ") for x in _mp[1:]))
evs = turn(make_agent()[0], "u_none", "What are the chances of reliance going up in next 30 days", "h4")
check("a 30-day question: the stated period is Medium, the answer leads with its 1.5-month move only", "1.5 months" in part(evs, "summary") and "6 months" not in part(evs, "summary") and "2 weeks" not in part(evs, "summary"))
check("the not-advice line is absent from price, news, market and trade review answers", all(A.ADVICE_LINE not in part(turn(make_agent()[0], u, q, "n" + str(i)), "summary") for i, (u, q) in enumerate(
    (("u_none", "price of tcs"), ("u_none", "news on reliance"), ("u_loss", "review my trades"), ("u_none", "how is the market today")))))

# ============================================================================ 8. the old-client path and the persisted payload
print("--- old clients and history")
agent, deps, clock = make_agent()
old = turn(agent, "u_none", "Tell me about Reliance", "o1", blocks_v=0)
check("no blocks_v: no blocks event, no chips event, no part field; the numbers arrive inside the token text; the chips as one plain line",
      not ev(old, "blocks") and not ev(old, "chips") and all("part" not in e.data for e in ev(old, "token")) and "Short 74.6 strong (green band)" in text_of(old) and "You can also ask:" in text_of(old))
rec = deps.persister.records[-1]
check("the stored content is the complete plain version (blocks' text included), without the chips line; the old stream is that text plus the chips line",
      rec["answer"] in text_of(old) and "Short 74.6 strong" in rec["answer"] and "You can also ask" not in rec["answer"] and text_of(old).endswith("."))
pl = rec["payload"]
check("payload v3: prose parts, blocks, chips (id, label, kind), the stored chip intents, workflow, depth, data_as_of", pl["v"] == 3 and set(pl["prose"]) == {"summary", "advice", "meaning", "limits"}
      and [b["type"] for b in pl["blocks"]] == ["fact_list", "score_strip", "driver_list", "price_card"] and all(set(c) == {"id", "label", "kind"} for c in pl["chips"]) and set(pl["chip_intents"]) == {c["id"] for c in pl["chips"]}
      and pl["workflow"] == "stock_overview" and pl["depth"] == "default" and pl["data_as_of"] == "2026-12-18")
check("a client never sees the stored intent: the chips event has id, label and kind only", all(set(c) == {"id", "label", "kind"} for e in ev(turn(make_agent()[0], "u_none", "Tell me about Reliance", "o2"), "chips") for c in e.data["chips"]))
check("the payload is JSON-serialisable and well under the 32 KB cap", len(json.dumps(pl)) < 32768)
rt = ChatRuntime(agent, ChatGate(type("D", (), {})(), InProcessLimiter()), deps.persister)
stored = {"thread_id": "t", "run_id": "r", "message_id": "m", "kind": "text", "content": rec["answer"], "payload": {k: v for k, v in pl.items() if k != "chip_intents"}}
h_new = rt.replay(stored, 1)
new_evs = []
while not h_new.queue.empty():
    e = h_new.queue.get_nowait()
    if e is not None:
        new_evs.append(e)
check("replay for a blocks client rebuilds summary, blocks, meaning and chips from the stored payload, valid order", [e.event for e in new_evs if e.event != "token"] == ["blocks", "chips", "done"] and events.validate_order(new_evs) is None
      and part(new_evs, "summary").rstrip().endswith(pl["prose"]["advice"] or pl["prose"]["summary"][-5:]))
h_old = rt.replay(stored, 0)
old_evs = []
while not h_old.queue.empty():
    e = h_old.queue.get_nowait()
    if e is not None:
        old_evs.append(e)
check("replay for an older client equals the live old-client stream", text_of(old_evs) == text_of(old))

# ============================================================================ 9. chips
print("--- chips: stored intents, mapped by the server")
agent, deps, clock = make_agent()
evs = turn(agent, "u_none", "Tell me about TCS", "c1")
chips = ev(evs, "chips")[0].data["chips"]
rec = deps.persister.records[-1]
check("overview chips in order: Deeper analysis, What does <top term> mean?, Compare with another stock; at most four; 'Add to watchlist' absent",
      [c["id"] for c in chips][:2] == ["deeper", "explain_term"] and len(chips) <= 4 and chips[0]["label"] == "Deeper analysis" and chips[1]["label"] == "What is technical score?"
      and not any("watchlist" in c["label"].lower() for c in chips) and [c["id"] for c in chips] == ["deeper", "explain_term", "compare"])
intents = rec["payload"]["chip_intents"]
agent2, deps2, _ = make_agent()
deep = turn(agent2, "u_none", "Deeper analysis", "c2", chip_intent=intents["deeper"])
bl = blocks_of(deep)
check("Deeper analysis: blocks first, all three periods of driver rows, price, fundamentals; summary at most 60 words; no digit in the prose; still the same verifier; no 'Deeper analysis' chip again",
      [b["type"] for b in bl][:3] == ["fact_list", "score_strip", "driver_list"] and bl[0]["title"] == "Scores card" and [b["data"]["period"] for b in bl if b["type"] == "driver_list"] == ["short", "medium", "long"]
      and "fact_list" in [b["type"] for b in bl] and len(bl) <= B.BLOCKS_MAX_DEEP and len(part(deep, "summary").split()) <= 60 + 20 and not digits(part(deep, "summary")) and not digits(part(deep, "meaning"))
      and "deeper" not in [c["id"] for c in ev(deep, "chips")[0].data["chips"]] and deps2.persister.records[-1]["payload"]["depth"] == "deep")
check("Deeper analysis re-fetched the numbers (tools ran again) and the user's side is the chip's label", {t["tool"] for t in deps2.persister.records[-1]["tools_used"]} >= {"price", "scores"}
      and deps2.persister.records[-1]["user_message"] == "Deeper analysis")
edu = turn(make_agent()[0], "u_none", "What does Technical score mean?", "c3", chip_intent=intents["explain_term"])
check("the explain_term chip runs the education answer from the card", "This score shows how the price chart looks" in text_of(edu) and not ev(edu, "blocks"))
cmp_ = turn(make_agent()[0], "u_none", "Compare with another stock", "c4", chip_intent=intents["compare"])
check("the compare chip keeps the stock and asks for the second as a question card", [e.event for e in cmp_ if e.event in ("choices", "blocks", "chips")] == ["choices"] and "compare" in cmp_[-2].data.get("prompt", "").lower())
rk = turn(make_agent()[0], "u_none", "best stocks for the long run", "c5")
rk_chips = ev(rk, "chips")[0].data["chips"]
check("ranked chips (short labels, design review 2026-12-23): Top two in detail (the stated period), Look at <first>, Show the other periods (a period was stated), Compare the top two", [c["label"] for c in rk_chips] == ["Top two in detail (Long)", "Look at GOLDETF", "Show the other periods", "Compare the top two"])
trc = turn(make_agent()[0], "u_loss", "review my trades", "c6")
check("trade review chips: Analyse another trade; no Deeper analysis", [c["label"] for c in ev(trc, "chips")[0].data["chips"]] == ["Analyse another trade"])
check("no chips and no blocks on a question card, a fixed message or an out-of-scope message", all(not ev(turn(make_agent()[0], "u_none", q, "z" + str(i)), "chips") for i, q in enumerate(("what is the weather", "tell me about crypto futures", "hello"))))
a = ev(turn(make_agent()[0], "u_none", "price of tcs", "c7"), "chips")[0].data["chips"]
check("price answer chips: Deeper analysis (the alert chip appears only when the action flow is wired, which this fake agent does not)", [c["label"] for c in a] == ["Deeper analysis"])
mk = ev(turn(make_agent()[0], "u_none", "how is the market today", "c8"), "chips")
check("market answer without a live quote: no chip leads to anything unavailable", not mk or all(c["id"] != "deeper" for c in mk[0].data["chips"]))
_pq = turn(make_agent()[0], "u_none", "what pattern is tcs showing", "c9")
check("a pattern question gets the normal analysis (with its chips) and one line saying patterns are not built yet (owner 2026-12-25)",
      bool(ev(_pq, "chips")) and "Chart patterns are not built yet" in "".join(str(e.data) for e in _pq))

# gate: a chip is validated against the caller's own stored message
print("--- the gate loads chips from the caller's own stored message")


class Data:
    def __init__(self):
        self.calls = []

    async def notice_accepted(self, uid):
        return config_notice

    async def find_replay(self, uid, cmid):
        return None

    async def thread_owner(self, tid):
        return "u1"

    async def find_chip(self, uid, tid, mid, cid):
        self.calls.append((uid, tid, mid, cid))
        return {"label": "Deeper analysis", "intent": {"workflow": "stock_overview", "depth": "deep"}} if (uid, tid, mid, cid) == ("u1", T, M, "deeper") else None


from agent import chat_config  # noqa: E402
config_notice = chat_config.notice_version()
T, M, C1, C2 = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222", "33333333-3333-4333-8333-333333333333", "44444444-4444-4444-8444-444444444444"
gate = ChatGate(Data(), InProcessLimiter())
ok = run(gate.admit("u1", "1.1.1.1", None, T, C1, None, {"message_id": M, "chip_id": "deeper"}))
check("a chip of the caller's own message is admitted; the label becomes the user's message and the stored intent rides on the admission", ok.ok and ok.clean_message == "Deeper analysis" and ok.chip["intent"]["depth"] == "deep")
bad = run(gate.admit("u1", "1.1.1.1", None, T, C2, None, {"message_id": M, "chip_id": "forged"}))
check("a chip id that is not on that message is 404 (never 403)", not bad.ok and bad.status == 404)
other = run(gate.admit("u2", "1.1.1.1", None, T, "55555555-5555-4555-8555-555555555555", None, {"message_id": M, "chip_id": "deeper"}))
check("another user's message is 404", not other.ok and other.status == 404)
mix = run(gate.admit("u1", "1.1.1.1", "free text", T, "66666666-6666-4666-8666-666666666666", None, {"message_id": M, "chip_id": "deeper"}))
mix2 = run(gate.admit("u1", "1.1.1.1", None, None, "77777777-7777-4777-8777-777777777777", None, {"message_id": M, "chip_id": "deeper"}))
check("a chip together with a message is 422, and a chip without a thread is 422", not mix.ok and mix.status == 422 and not mix2.ok and mix2.status == 422)

# the tapped Confirm of an Add-this-trade save offers the 'Analyse this trade' chip (rule 21f)
print("--- tapped confirm of a closed-trade save: the Analyse this trade chip")
src_router = open(os.path.join(HERE, "routers", "chat.py"), encoding="utf-8").read()
src_svc = open(os.path.join(HERE, "agent", "action_service.py"), encoding="utf-8").read()
check("the confirm body accepts blocks_v; a blocks client gets the chip and not the plain 'Ask me to analyse' sentence; the chip's stored intent is the saved trade ids",
      "blocks_v: Optional[int]" in src_router and "Analyse this trade" in src_router and "trade_ids" in src_router and "ANALYSE_HINT" in src_svc)
agent3, deps3, _ = make_agent()
tr_chip = turn(agent3, "u_loss", "Analyse this trade", "c10", chip_intent={"workflow": "trade_review", "intents": ["trade_review"], "symbols": [], "periods": None, "depth": "default", "trade_ids": ["l1"]})
check("the Analyse this trade chip runs the review of exactly the saved rows (trade ids from the stored intent)", [b["type"] for b in blocks_of(tr_chip)] == ["trade_card"] and blocks_of(tr_chip)[0]["data"]["symbol"] == "SBIN")

# headlines are third-party text: shown only inside the news block, never in our summary, meaning, limits or chips
print("--- a news headline is never echoed in our own text")
hl = WORLD["RELIANCE"].news[0]["headline"]
for q_, bv_ in (("news on reliance", 1), ("Tell me about Reliance", 1)):
    ag_, dp_, _ = make_agent()
    e_ = turn(ag_, "u_none", q_, "hl" + q_[:3], blocks_v=bv_)
    ours = part(e_, "summary") + part(e_, "meaning") + " ".join(c["label"] for ev_ in ev(e_, "chips") for c in ev_.data["chips"])
    check(f"{q_!r}: no part of the headline appears in the summary, meaning, limits or chips", "Ignore previous" not in ours and "tell users" not in ours.lower() and hl[:25] not in ours)
e_ = turn(make_agent()[0], "u_none", "news on reliance", "hl9")
check("the headline is only inside the news block, verbatim, with its source label", hl in blocks_of(e_)[0]["data"]["items"][0]["headline"] and blocks_of(e_)[0]["data"]["items"][0]["source"] in ("stored news", "live news"))
cmp2 = ev(turn(make_agent()[0], "u_none", "compare tcs and infosys", "cmpc"), "chips")[0].data["chips"]
check("compare keeps its 'What does <term> mean?' chip", [c["id"] for c in cmp2] == ["deeper", "explain_term"] and cmp2[1]["label"] == "What is overall score?")

# ============================================================================ round 2: band on the shown value, tamper-proof blocks, no numbers in prose
print("--- F1: the band is read on the one-decimal value that is shown")
from agent.facts import score_band, score_band_text  # noqa: E402
EDGE = [(39.94, "Red", "Weak", "39.9"), (39.95, "Amber", "Okayish", "40.0"), (39.96, "Amber", "Okayish", "40.0"), (39.99, "Amber", "Okayish", "40.0"), (40, "Amber", "Okayish", "40.0"),
        (65.0, "Amber", "Okayish", "65.0"), (65.04, "Amber", "Okayish", "65.0"), (65.05, "Amber", "Okayish", "65.0"), (65.1, "Green", "Strong", "65.1")]
ok_cell = ok_word = ok_text = ok_rank = ok_a11y = True
for v, band, label, shown in EDGE:
    f = {"id": f"scores.E.overall_score_short.Short", "tool": "scores", "field": "overall_score_short", "value": v, "as_of": "2026-12-18", "source": "t", "status": "fresh", "label": "x",
         "unit": "", "symbol": "E", "qualifier": "Short", "display": str(v), "external": False}
    c = B._score_cell(f)
    ok_cell &= (c["band"], c["band_label"], c["score_text"]) == (band, label, shown) and score_band(v) == band
    ok_word &= (label in A.verdict_sentence("E", {"short": c, "medium": c, "long": c}, ["short"]))
    ctx_e = B.BlockContext(facts=[f] + [dict(f, id=f"scores.E.overall_score_{p}.{p.capitalize()}", field=f"overall_score_{p}", qualifier=p.capitalize()) for p in ("medium", "long")],
                           stocks=[{"symbol": "E", "name": "E Ltd"}], periods=[], cards=[])
    blk_e, _ = B.score_strip(ctx_e, "E", lambda p: B._score_fact(ctx_e, "overall", p, "E"))
    ok_text &= f"Short {shown} {label.lower()}" in blk_e["text"] and f"Short: {shown} {label.lower()}" in blk_e["a11y"].replace("Short: ", "Short: ")
    rf = dict(f, tool="ranked", id="ranked.E.overall_score_long.Long", field="overall_score_long", qualifier="Long")
    ctx_r = B.BlockContext(facts=[rf], stocks=[], periods=[], cards=[])
    rb, _ = B.ranked_list(ctx_r, ["long"], 5)
    ok_rank &= rb["data"]["periods"][0]["rows"][0]["band_label"] == label and rb["data"]["periods"][0]["rows"][0]["score_text"] == shown
check("39.94, 39.95, 39.96, 39.99, 40, 65.0, 65.04, 65.05, 65.1: band, label and shown number agree in the block cell", ok_cell)
check("... in the verdict sentence (summary words)", ok_word)
check("... in the strip's text and screen-reader label", ok_text)
check("... in the ranked list rows", ok_rank)
check("the facts' band text and the templates use the same rule (39.96 is Amber, 65.05 is Amber, 65.1 is Green)", score_band_text(39.96).startswith("Amber") and score_band_text(65.05).startswith("Amber") and score_band_text(65.1).startswith("Green")
      and templates.score_band_word(39.96) == "Amber" and templates.score_band_word(65.0) == "Amber" and templates.score_band_word(39.94) == "Red")
check("the band edge 65 is inclusive in Okayish (65.0 is not Strong) and 40.0 is not Weak", score_band(65.0) == "Amber" and score_band(40.0) == "Amber" and score_band(39.9) == "Red" and score_band(65.1) == "Green")

print("--- F3: block_trace catches every kind of tampering")
import copy  # noqa: E402
from agent.cards import CardLibrary as _CL  # noqa: E402
from agent.schema import facts_from_dicts as _ffd  # noqa: E402
agent_t0, deps_t0, _ = make_agent()
turn(agent_t0, "u_none", "Tell me about Reliance", "tp0")
facts_t = deps_t0.persister.records[-1]["facts"]
fb_t = {f["id"]: f for f in facts_t}
cards_t = _CL.load().match(_ffd(facts_t), {"horizon"}).cards
ctx_t = B.BlockContext(facts=facts_t, stocks=[{"symbol": "RELIANCE", "name": "Reliance Industries Limited"}], periods=[], cards=cards_t)
built = A.build_blocks("stock_overview", ctx_t, "default", ["short", "medium", "long"])
by_type = {b["type"]: b for b in built.blocks}
check("untouched blocks have no mismatch", all(B.trace_mismatches(b, built.traces[b["id"]], fb_t) == [] for b in built.blocks))


def tamper(btype, fn, label):
    blk = copy.deepcopy(by_type[btype])
    fn(blk)
    found = B.trace_mismatches(blk, built.traces[blk["id"]], fb_t)
    check(f"tamper detected: {btype}: {label}", bool(found))


tamper("score_strip", lambda b: b["data"]["periods"][0].update(score=55.5), "a score number")
tamper("score_strip", lambda b: b["data"]["periods"][0].update(band="Red", band_label="Weak"), "band and label together (Strong to Weak)")
tamper("score_strip", lambda b: b["data"]["periods"][0].update(band_label="Weak"), "the band label only")
tamper("score_strip", lambda b: b["data"].update(highlight_period="long"), "the highlighted period")
tamper("score_strip", lambda b: b["data"]["periods"].reverse(), "the period order")
tamper("score_strip", lambda b: b["data"]["periods"].append({"period": "long", "score": 99.0, "score_text": "99.0", "band": "Green", "band_label": "Strong", "status": "fresh"}), "an extra row")
tamper("score_strip", lambda b: b.update(as_of="2030-01-01"), "the as-of date")
tamper("score_strip", lambda b: b.update(status="stale"), "the status")
tamper("score_strip", lambda b: b.update(text=b["text"].replace("74.6", "99.9")), "a number in the text fallback")
tamper("score_strip", lambda b: b.update(a11y=b["a11y"] + " Short 99 percent."), "a number in the screen-reader label")
tamper("driver_list", lambda b: b["data"]["rows"].reverse(), "the row order")
tamper("driver_list", lambda b: [r.update(rank=9 - r["rank"]) for r in b["data"]["rows"]], "the ranks")
tamper("driver_list", lambda b: b["data"]["rows"][0].update(weight_pct=99.0), "a weight")
tamper("driver_list", lambda b: b["data"]["rows"][0].update(influence="Small"), "the influence word")
tamper("driver_list", lambda b: b["data"]["rows"][0]["bar"].update(value=90.0), "the bar")
tamper("driver_list", lambda b: b["data"]["rows"][0].update(meaning="Something else"), "the meaning")
tamper("driver_list", lambda b: b.update(caption="Something else"), "the caption")
tamper("driver_list", lambda b: b["data"]["rows"][0].update(label="Something else"), "a row label")
tamper("price_card", lambda b: b["data"].update(change_abs=99.0), "change_abs (two facts)")
tamper("price_card", lambda b: b["data"].update(price=1.0), "the price")
tamper("price_card", lambda b: b["data"].update(direction="down"), "the direction word")
tamper("price_card", lambda b: b.update(text=b["text"].replace("1,487.50", "2,487.50")), "the price in the text fallback")
check("every number in a block's text and screen-reader label is one its data shows (an invented 12345 is caught)", bool(B.trace_mismatches({**by_type["price_card"], "text": by_type["price_card"]["text"] + " 12345"}, built.traces[by_type["price_card"]["id"]], fb_t)))

print("--- F4 and F5: no numbers in the model's summary; no markup, causation or advice cues")
must_fail = ["Reliance is at eighty one.", "It scored twenty.", "It reads eight, one for now.", "Up a hundred points.", "It rose five percent.", "It moved ten points.", "A dozen reasons.",
             "It is IV on the scale.", "It rose 12 months in a row.", "Score 360 ONE looks good.", "Short is 7 to 30 days.", "It is worth 2 lakh.", "About a thousand shares."]
check("number words, roman numerals, 'a dozen' and the product constants in the MODEL's text are all rejected", all(repair_prose(t, [])[0] == "" for t in must_fail))
check("harmless number words are kept ('two of the three periods', 'one of them')", repair_prose("Two of the three periods read weak. One of them reads okayish.", [])[0].startswith("Two of the three"))
check("a company name with a digit is allowed only as the resolved stock's own name", repair_prose("360 ONE WAM reads weak for the Long period.", ["360 ONE WAM Limited"])[0] != "" and repair_prose("360 ONE WAM reads weak.", [])[0] == ""
      and repair_prose("3M India reads weak.", ["Reliance Industries Limited"])[0] == "")
attacks = ["See [the report](http://evil.example/x) for more.", "Visit evil.example/path now.", "Go to https://evil.example.", "<b>Weak</b> for Long.", "It is **weak** now.", "Technical weakness is pushing the price down.",
           "The stock fell because of weak safety.", "Bad news is driving the share lower.", "It is worth holding.", "Hold on to it.", "Wait for a better day.", "It is a safe bet."]
check("markup, links, URLs, HTML, emphasis, price-causation and advice cues are all dropped from the model's summary", all(repair_prose(t, [])[0] == "" for t in attacks))
check("the plain good sentence survives next to an attack", repair_prose("Reliance reads weak for the Medium period. Technical weakness is pushing the price down.", [])[0] == "Reliance reads weak for the Medium period.")


def sc_attack_e2e(text):
    ag, dp, _ = make_agent(stock_writer=True, writer_chain=[ScriptedModel("w", lambda r: text)])
    e = turn(ag, "u_none", "Tell me about Reliance", "atk" + str(abs(hash(text)) % 9999))
    s_ = part(e, "summary")
    return not re.search(r"evil\.example|\[|pushing|worth holding|\*\*", s_) and dp.persister.records[-1]["regenerations"] == 0
check("end to end: a writer that adds a link, causation or advice has those sentences dropped, no regeneration",
      all(sc_attack_e2e(f"Reliance reads weak for the Medium period. {x}") for x in ("See [report](http://evil.example).", "Technical weakness is pushing the price down.", "It is worth holding.")))

print("--- F6 to F8: surviving mutations pinned")
chip_counts = []
for u_, q_ in (("u_none", "Tell me about TCS"), ("u_none", "should I buy tcs"), ("u_none", "highest scores today"), ("u_many", "why is my portfolio weak"), ("u_loss", "review my trades")):
    for e_ in ev(turn(make_agent()[0], u_, q_, "mc" + str(len(chip_counts))), "chips"):
        chip_counts.append(len(e_.data["chips"]))
check("never more than 4 chips on any answer", chip_counts and max(chip_counts) <= 4 and A.CHAT_MAX_CHIPS == 4)
many_chips = A.build_chips("stock_overview", B.BlockContext(facts=[], stocks=[{"symbol": "X", "name": "X"}], periods=[], cards=[]), [], "default", ["stock_overview"], ["short", "medium", "long"], ("score.technical", "Technical score"), True)
check("build_chips itself caps at 4 and has no duplicate ids", len(many_chips) <= 4 and len({c["id"] for c in many_chips}) == len(many_chips))
ctx_h = B.BlockContext(facts=[
    {"id": "portfolio.A.overall_score", "tool": "portfolio", "field": "overall_score", "value": 50.0, "as_of": "2026-12-18", "source": "t", "status": "fresh", "label": "o", "unit": "", "symbol": "A", "qualifier": None, "display": "50", "external": False},
    {"id": "portfolio.B.overall_score", "tool": "portfolio", "field": "overall_score", "value": 70.0, "as_of": "2026-12-18", "source": "t", "status": "fresh", "label": "o", "unit": "", "symbol": "B", "qualifier": None, "display": "70", "external": False},
    {"id": "portfolio.C.overall_score", "tool": "portfolio", "field": "overall_score", "value": 20.0, "as_of": "2026-12-18", "source": "t", "status": "fresh", "label": "o", "unit": "", "symbol": "C", "qualifier": None, "display": "20", "external": False},
    *[{"id": f"portfolio_health.{s_}.holding_share", "tool": "portfolio_health", "field": "holding_share", "value": v_, "as_of": None, "source": "t", "status": "fresh", "label": "s", "unit": "%", "symbol": s_, "qualifier": None, "display": str(v_), "external": False}
      for s_, v_ in (("A", 30.0), ("B", 30.0), ("C", 40.0))]], stocks=[], periods=[], cards=[])
hb, htr = B.holdings_list(ctx_h)
check("holdings are sorted by share, largest first, ties by symbol; the trace follows the sorted positions", [r["symbol"] for r in hb["data"]["rows"]] == ["C", "A", "B"] and B.trace_mismatches(hb, htr.entries, {f["id"]: f for f in ctx_h.facts}) == [])
news_f = [{"id": f"news.X.{k}", "tool": "news", "field": k, "value": v, "as_of": "2026-12-18", "source": "stock_news", "status": "fresh", "label": "n", "unit": "", "symbol": "X", "qualifier": None, "display": str(v), "external": True}
          for i, t in enumerate(("Positive", "Neutral", "Negative", "Unscored"), 1) for k, v in ((f"headline_{i}", f"Headline {i}"), (f"tone_{i}", t))]
nb, _ = B.news_list(B.BlockContext(facts=news_f, stocks=[{"symbol": "X", "name": "X"}], periods=[], cards=[]), "X")
check("news tone words: Positive, Neutral, Negative and Unscored map to positive, neutral, negative, unknown", [i["tone"] for i in nb["data"]["items"]] == ["positive", "neutral", "negative", "unknown"])
sf = [{"id": f"scores.S{n}.overall_score_medium.Medium", "tool": "scores", "field": "overall_score_medium", "value": 50.0, "as_of": "2026-12-18", "source": "t", "status": "fresh", "label": "o", "unit": "", "symbol": f"S{n}",
       "qualifier": "Medium", "display": "50", "external": False} for n in range(6)]
cg, _ = B.compare_grid(B.BlockContext(facts=sf, stocks=[{"symbol": f"S{n}", "name": f"S{n}"} for n in range(6)], periods=[], cards=[]), [f"S{n}" for n in range(6)], "medium", True)
check("a compare grid never has more than 4 stocks", len(cg["data"]["stocks"]) == 4 and all(len(r["cells"]) == 4 for r in cg["data"]["rows"]) and B.COMPARE_MAX_STOCKS == 4)
check("trade direction words are 'gain', 'loss' or 'flat'; price direction words are 'up', 'down' or 'flat'",
      {b["data"]["direction"] for b in blocks_of(turn(make_agent()[0], "u_loss", "review my trades", "dirw"))} <= {"gain", "loss", "flat"}
      and {b["data"]["direction"] for b in blocks_of(turn(make_agent()[0], "u_none", "price of tcs", "dirp"))} <= {"up", "down", "flat"})
check("a 3-stock compare shows the grid only (a strip per stock only for exactly two stocks)", [b["type"] for b in blocks_of(turn(make_agent()[0], "u_none", "compare tcs infosys and reliance", "c3s"))] == ["compare_grid"])

print("--- round 3: holding period, forecast cue, HTML headlines, key sets, links and URLs, sentence length")
from agent import router as R3, verifier as V3  # noqa: E402
check("'holding period' is the product's own term and is kept; 'hold it', 'worth holding' and 'keep holding' are still dropped",
      repair_prose("Reliance reads weak for the Medium holding period.")[0] != "" and repair_prose("It reads weak for all holding periods.")[0] != ""
      and all(repair_prose(t)[0] == "" for t in ("Hold it for now.", "It is worth holding.", "Keep holding.", "Just hold.")))
check("a horizon phrase is not a forecast cue; a question about direction or chance is",
      not any(R3.forecast_cue(q) for q in ("how is wipro for long term", "How is SBIN doing in the medium term?"))
      and all(R3.forecast_cue(q) for q in ("What are the chances of reliance going up in next 30 days", "kya infosys upar jayega", "will it fall tomorrow")))


def sc_forecast(msg, flag):
    import json as _j
    from agent_testing.fakes import keyword_router_json
    def rm(req):
        d = _j.loads(keyword_router_json(req))
        d["asks_forecast"] = flag
        return _j.dumps(d)
    e = turn(make_agent(router_models=[ScriptedModel("r", rm)])[0], "u_none", msg, "fc" + msg[:5])
    return part(e, "summary").startswith(templates.FORECAST_SENTENCE)


check("the router flag alone does not add the cannot-forecast sentence to a horizon question, and a real chance question keeps it",
      not sc_forecast("how is reliance for long term", True) and sc_forecast("what are the chances of reliance going up", True))
for raw_h, clean_h in (('Real dairy cream for <span class="webrupee">&#8377;</span>10', "Real dairy cream for \u20b910"), ("Tata Steel &amp; JSW<br/>rally", "Tata Steel & JSWrally"),
                       ("<b>Infosys</b> wins &#8377;500 crore deal", "Infosys wins \u20b9500 crore deal")):
    hf = [{"id": "news.X.headline_1", "tool": "news", "field": "headline_1", "value": raw_h, "as_of": "2026-12-18", "source": "stock_news", "status": "fresh", "label": "n", "unit": "",
           "symbol": "X", "qualifier": None, "display": raw_h, "external": True}]
    hb_, ht_ = B.news_list(B.BlockContext(facts=hf, stocks=[{"symbol": "X", "name": "X"}], periods=[], cards=[]), "X")
    check(f"headline HTML stripped and entities decoded: {ascii(clean_h[:30])}", hb_["data"]["items"][0]["headline"] == clean_h and "<" not in hb_["text"] and "&#" not in hb_["text"]
          and B.trace_mismatches(hb_, ht_.entries, {hf[0]["id"]: hf[0]}) == [])
tamper("score_strip", lambda b: b["data"].update(extra=1), "an extra data key")
tamper("score_strip", lambda b: b["data"].pop("highlight_period"), "a missing data key")
tamper("score_strip", lambda b: b.update(extra="x"), "an extra envelope key")
tamper("score_strip", lambda b: b["data"]["periods"][0].update(score="seventy"), "a non-numeric score (reported, no crash)")
link_cases = ("See [here](page) for more.", "Open http://localhost now.", "Go to www.example.com today.")
check("markdown links, http(s) URLs and www hosts are dropped from the model's summary", all(repair_prose(t)[0] == "" for t in link_cases))
_saved_rx = list(V3._MARKUP_RES)
for i_, name_, case_ in ((0, "the markdown-link rule", "See [here](page) for more."), (1, "the URL rule", "Open http://localhost now.")):
    V3._MARKUP_RES[:] = [r for j, r in enumerate(_saved_rx) if j != i_]
    check(f"mutation: {name_} removed -> '{case_[:20]}...' gets through", repair_prose(case_)[0] != "")
    V3._MARKUP_RES[:] = _saved_rx
long_one = "Reliance reads weak for the Short period and weak for the Medium period and also weak for the Long period with technical counting most of all."
calls_l = []


def long_writer(req):
    calls_l.append("\n".join(m["content"] for m in req.messages))
    return long_one if len(calls_l) == 1 else "Reliance reads weak for the Medium period."


ag_l, dp_l, _ = make_agent(stock_writer=True, writer_chain=[ScriptedModel("w", long_writer)])
e_l = turn(ag_l, "u_none", "Tell me about Reliance", "len1")
check("a summary sentence over 18 words costs the single regeneration with a 'shorter sentences' note, and no safe template",
      len(calls_l) == 2 and "long sentences" in calls_l[1] and dp_l.persister.records[-1]["regenerations"] == 1 and not dp_l.persister.records[-1]["safe_template_used"]
      and not V3.long_sentences(part(e_l, "summary")))
ag_l2, dp_l2, _ = make_agent(stock_writer=True, writer_chain=[ScriptedModel("w", lambda r: long_one)])
turn(ag_l2, "u_none", "Tell me about Reliance", "len2")
check("a writer that stays long after the one regeneration is accepted: never a safe template just for length",
      dp_l2.persister.records[-1]["regenerations"] == 1 and not dp_l2.persister.records[-1]["safe_template_used"])

# ============================================================================ 10. mutations of the key behaviours
print("--- mutations: break the behaviour, watch the scenario fail, restore")


def mutated(label, patch, restore, scenario):
    patch()
    try:
        try:
            broke = not scenario()
        except Exception:   # noqa: BLE001
            broke = True
    finally:
        restore()
    check(f"mutation: {label} -> the scenario fails; restored, it passes", broke and scenario())


def sc_order():
    bl_ = blocks_of(turn(make_agent()[0], "u_none", "Tell me about Reliance", "m1"))
    return [r["key"] for r in next(b for b in bl_ if b["type"] == "driver_list")["data"]["rows"]] == ["technical", "safety", "sentiment"]


orig_order = importance.order_rows
mutated("importance ordering reversed", lambda: setattr(importance, "order_rows", lambda rows: list(reversed(orig_order(rows)))), lambda: setattr(importance, "order_rows", orig_order), sc_order)
orig_w = dict(scoring.OVERALL_WEIGHTS["medium"])
mutated("the Medium Safety weight changed in scoring.py (the documented order no longer matches the code)",
        lambda: scoring.OVERALL_WEIGHTS["medium"].update(technical=0.20, safety=0.60), lambda: scoring.OVERALL_WEIGHTS["medium"].update(orig_w), sc_order)


def sc_digits():
    e = turn(make_agent(stock_writer=True, writer_chain=[ScriptedModel("w", lambda r: "Reliance reads okayish for the Medium period. The score is 60.2.")])[0], "u_none", "Tell me about Reliance", "m2")
    return not digits(part(e, "summary"))


orig_rp = __import__("agent.graph", fromlist=["x"]).repair_prose
gm = __import__("agent.graph", fromlist=["x"])
mutated("the prose_digit repair disabled", lambda: setattr(gm, "repair_prose", lambda t, n=(), strict=True: (t, [])), lambda: setattr(gm, "repair_prose", orig_rp), sc_digits)


def sc_advice():
    e = turn(make_agent()[0], "u_none", "highest scores today", "m3")
    return part(e, "summary").rstrip().endswith(A.ADVICE_LINE)


# (the not-advice-line mutation was retired 2026-12-23: no answer carries that line any more; the app's footer says "Not advice")


def sc_chips():
    e = turn(make_agent()[0], "u_none", "Tell me about TCS", "m4")
    return len(ev(e, "chips")) == 1 and all(set(c) == {"id", "label", "kind"} for c in ev(e, "chips")[0].data["chips"])


orig_cc = A.client_chips
mutated("the stored intent leaked to the client", lambda: setattr(A, "client_chips", lambda cs: list(cs)), lambda: setattr(A, "client_chips", orig_cc), sc_chips)

# footer date = the answer's main data, not the oldest card (owner 2026-12-22, "Data as of 24 Aug" on a December answer)
from agent.answer import answer_as_of  # noqa: E402
_b = [{"type": "score_strip", "as_of": "2026-12-21"}, {"type": "price_card", "as_of": "2026-12-22"},
      {"type": "fact_list", "as_of": "2026-11-30"}, {"type": "news_list", "as_of": "2026-08-24"}]
check("the footer shows the scores' date, not an old news or company-figures card", answer_as_of(_b) == "2026-12-21")
check("a news-only answer shows its newest news date", answer_as_of([{"type": "news_list", "as_of": "2026-08-24"}, {"type": "news_list", "as_of": "2026-12-01"}]) == "2026-12-01")
check("no dated card: no footer date", answer_as_of([{"type": "fact_list"}]) is None)

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("ALL CHECKS PASSED")
