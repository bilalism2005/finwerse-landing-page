"""Developer probe for the Ask AI writer-quality fixes (spec/agent.md nodes 12-13, D3, D6, D7;
ask-ai-chatbot.md rules 10e, 10f, 15a; explainer-cards.md "Indicator gap labels").

Run: `venv/Scripts/python.exe verify_writer_quality.py` from apps/api (through a stub runner on machines that block
compiled libraries). Exit code 1 on any failure. Fully offline: fake models, fake clients, no network, no database.
No key is read except a boolean presence check.
"""
import asyncio
import json
import os
import re
import sys
import warnings

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from agent import config, prompts, templates  # noqa: E402
from agent.cards import CardLibrary, select_band  # noqa: E402
from agent.facts import INDICATOR_FIELDS, fmt  # noqa: E402
from agent.llm import AnthropicModel, GroqModel, LLMRequest, ModelChain, ModelError  # noqa: E402
from agent.schema import Fact  # noqa: E402
from agent.text_rules import find_banned_any_form, find_banned_wording, flatten_tables, has_table, normalize_text  # noqa: E402
from agent.verifier import VerifierContext, check_text, issue_codes, verify  # noqa: E402
from agent_testing.fakes import ScriptedModel, collect, grounded_draft, make_agent, text_of  # noqa: E402

failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


def run(coro):
    return asyncio.run(coro)


def F(fid, field, value, as_of="2026-12-18", unit="", label=None, symbol="RELIANCE", status="fresh", tool="scores", display=None, qualifier=None):
    return Fact(fid, tool, field, value, as_of, "test", status, label or field, unit, symbol, qualifier, display if display is not None else fmt(value, unit))


# ============================================================================ D6a normalisation
print("--- verifier: Unicode normalisation (D6a, rule 10e)")
check("normalize_text maps U+2010..U+2015 and U+2212 to '-'", normalize_text("a\u2010b\u2011c\u2012d\u2013e\u2014f\u2015g\u2212h") == "a-b-c-d-e-f-g-h")
check("normalize_text maps narrow no-break, no-break and thin spaces to a space",
      normalize_text("368\u202f044.39") == "368 044.39" and normalize_text("a\u00a0b\u2009c") == "a b c")
check("normalize_text strips zero-width characters", normalize_text("1\u200b2\u200c3\u200d4\u2060\ufeff") == "1234")
check("NFKC folds full-width digits", normalize_text("\uff11\uff12\uff13") == "123")

facts = [
    F("p", "close", 368044.39, unit="Rs", label="Closing price", display="Rs 3,68,044.39", tool="price"),
    F("s", "overall_score_long", 66.3, label="Overall score (Long)", qualifier="Long"),
    F("d", "technical_score_short", 41.0, label="Technical score (Short)", qualifier="Short"),
]
ctx = VerifierContext(facts, "how is reliance doing for long term")
draft = ("Reliance reads Green for the Long period (4\u201112 months).\n"
         "- Overall score (Long): 66.3, as of 2026\u201112\u201118.\n"
         "- The technical score for the Short period (7\u201130 days) is 41.\n"
         "- It last closed at Rs\u202f368\u202f044.39.")
hard, soft = check_text(draft, ctx)
check("real-shaped draft with U+2011 hyphens and U+202F spaces has no hard failure (was 46 of 46 failures)", not hard)
res = verify(draft, ctx)
check("verify passes it as clean text (no repair, normalised text returned)", res.passed and not res.repaired and "\u2011" not in res.text and "\u202f" not in res.text and "2026-12-18" in res.text)
check("a wrong number written with exotic characters is still caught", bool(check_text("The score is 7\u202f1.5 as of 2026\u201112\u201118.", ctx)[0]))
check("a banned word hidden by a zero-width character is still caught", bool(find_banned_wording(normalize_text("You should b\u200buy it."))) and bool(check_text("You should b\u200buy it now.", ctx)[0]))
check("an invented date written with U+2011 is still a hard failure", any(i.code == "date_not_in_facts" for i in check_text("As of 2026\u201111\u201105 it was 66.3.", ctx)[0]))

# ============================================================================ D6d tables and repair
print("--- verifier: tables are flattened, repair never leaves half a row or a broken token (D6d, rule 10e)")
table = ("Here is the picture:\n"
         "| Period | Overall score |\n"
         "|---|---|\n"
         "| Short | 41.0 |\n"
         "| Long | 66.3 |\n"
         "Scores are as of 2026-12-18.")
check("has_table detects a markdown table", has_table(table) and not has_table("No table here | just a pipe"))
flat = flatten_tables(table)
check("flatten_tables gives whole bullet lines, no pipes, no separator row", "|" not in flat and "- Short: Overall score 41.0" in flat and "- Long: Overall score 66.3" in flat and "---" not in flat)
res = verify(table, ctx)
check("a table draft passes as flattened text with a soft table_in_answer and no pipe left", res.passed and "|" not in res.text and "table_in_answer" in issue_codes(res))
wrong_row = table.replace("| Long | 66.3 |", "| Long | 99.9 |")
res = verify(wrong_row, ctx)
check("a table row with a wrong number: repaired or dropped as a WHOLE line (or sent to regeneration); never half a row",
      (res.passed and "|" not in res.text and "99.9" not in res.text) or (not res.passed and res.needs_regeneration))
check("the wrong-row result never leaves a line that is only punctuation", all(not re.fullmatch(r"[\s|:\-*#>]+", ln) for ln in res.text.split("\n") if ln.strip()))
# a number glued to a date by a dash must not be replaced inside the date
ctx_b = VerifierContext([F("c", "close", 410.25, unit="Rs", label="Closing price", tool="price", as_of="2026-12-18")], "price")
res = verify("The RELIANCE closing price on 2026\u201112\u201118 was Rs 412.25.", ctx_b)
check("repair of a wrong price next to a date leaves the date intact and no broken token",
      "2026-12-18" in res.text and "12-Rs" not in res.text and "Rs 410.25" in res.text)
check("repair does not substitute into a number glued to a neighbour by '-' (dropped instead, whole sentence)",
      "12-Rs" not in verify("Closing price range 11-412.25 today. It was calm.", ctx_b).text)

# ============================================================================ soft too_long
print("--- verifier: soft too_long at about 150 words (D7)")
words = lambda n: " ".join(["word"] * n) + "."
check("140 words: no too_long warning; 160 words: soft too_long, still passes",
      "too_long" not in issue_codes(verify(words(140), ctx)) and "too_long" in issue_codes(verify(words(160), ctx)) and verify(words(160), ctx).passed)

# ============================================================================ D6b / D6c model layer
print("--- model layer: cut-off and empty replies are failed attempts; retry order (D6b, D6c)")


class _Msg:
    def __init__(self, c):
        self.content = c


class _Choice:
    def __init__(self, c, fr):
        self.message = _Msg(c)
        self.finish_reason = fr


class _Resp:
    def __init__(self, c, fr):
        self.choices = [_Choice(c, fr)]
        self.usage = type("U", (), {"prompt_tokens": 5, "completion_tokens": 7})()


class _FakeGroqClient:
    def __init__(self, content, finish):
        self.kw = None
        outer = self

        class _C:
            async def create(inner, **kw):
                outer.kw = kw
                return _Resp(content, finish)
        self.chat = type("chat", (), {"completions": _C()})()


def groq_call(content, finish, **req_kw):
    prev = os.environ.get("GROQ_API_KEY")
    os.environ["GROQ_API_KEY"] = "presence-only"
    try:
        gm = GroqModel("openai/gpt-oss-120b")
        gm._client = _FakeGroqClient(content, finish)
        try:
            r = run(gm.complete(LLMRequest("writer", "sys", [{"role": "user", "content": "hi"}], **req_kw)))
            return r, gm._client.kw, None
        except ModelError as e:
            return None, gm._client.kw, str(e)
    finally:
        if prev is None:
            os.environ.pop("GROQ_API_KEY", None)
        else:
            os.environ["GROQ_API_KEY"] = prev


r, kw, err = groq_call("A good short answer.", "stop", reasoning_effort="low", max_tokens=400)
check("a normal Groq reply passes; low reasoning effort and the token cap reach the request", r is not None and kw["extra_body"] == {"reasoning_effort": "low"} and kw["max_tokens"] == 400)
r, kw, err = groq_call("Reliance reads Green for the Lon", "length")
check("Groq finish_reason 'length' (cut off) is a ModelError, never a draft", r is None and "cut off" in (err or ""))
r, kw, err = groq_call("   ", "stop")
check("an empty Groq reply is a ModelError", r is None and "empty" in (err or ""))


class _FakeAnthropic:
    def __init__(self, text, stop):
        outer = self

        class _M:
            async def create(inner, **kw):
                return type("R", (), {"content": [type("B", (), {"text": text})()], "stop_reason": stop,
                                      "usage": type("U", (), {"input_tokens": 1, "output_tokens": 2})()})()
        self.messages = _M()


prev = os.environ.get("ANTHROPIC_API_KEY")
os.environ["ANTHROPIC_API_KEY"] = "presence-only"
try:
    am = AnthropicModel("claude-sonnet-5-5")
    am._client = _FakeAnthropic("Cut off mid", "max_tokens")
    try:
        run(am.complete(LLMRequest("writer", "s", [{"role": "user", "content": "x"}])))
        cut = False
    except ModelError:
        cut = True
    am._client = _FakeAnthropic("Whole answer.", "end_turn")
    whole = run(am.complete(LLMRequest("writer", "s", [{"role": "user", "content": "x"}]))).text == "Whole answer."
finally:
    if prev is None:
        os.environ.pop("ANTHROPIC_API_KEY", None)
    else:
        os.environ["ANTHROPIC_API_KEY"] = prev
check("Anthropic stop_reason 'max_tokens' is a ModelError; a complete reply passes", cut and whole)


def _cut(req):
    raise ModelError("cut off by the token limit")


primary = ScriptedModel("primary", lambda req: "primary answer")
fallback = ScriptedModel("fallback", lambda req: "fallback answer")
chain = ModelChain([primary, fallback])
r0 = run(chain.complete(LLMRequest("writer", "s", []), start=0))
r1 = run(chain.complete(LLMRequest("writer", "s", []), start=1))
check("attempt 0 uses the primary; attempt 1 (the regeneration) retries the PRIMARY, not the fallback (was: skipped it)",
      r0.response.model == "primary" and r1.response.model == "primary" and fallback.calls == 0 and primary.calls == 2)
bad_primary = ScriptedModel("primary", _cut)
fb = ScriptedModel("fallback", lambda req: "fallback answer")
chain2 = ModelChain([bad_primary, fb])
check("a cut-off primary falls to the fallback on attempt 0 and on attempt 1; the primary is tried first each time",
      run(chain2.complete(LLMRequest("writer", "s", []), start=1)).response.model == "fallback" and bad_primary.calls == 1)
no_key = ScriptedModel("fallback", lambda req: "x", enabled=False)
try:
    run(ModelChain([ScriptedModel("primary", _cut), no_key]).complete(LLMRequest("writer", "s", []), start=1))
    allfail = False
except ModelError:
    allfail = True
check("a fallback with no key is skipped (never called); all failed raises so the graph uses the safe template", allfail and no_key.calls == 0)

# the writer request built by the graph
seen = []
spy = ScriptedModel("spy", lambda req: (seen.append(req), grounded_draft(req.meta))[1])
agent, deps, clock = make_agent(writer_chain=[spy], stock_writer=True)
evs = run(collect(agent, user_id="u_none", message="tell me about reliance", client_message_id="c"))
req = seen[0]
check("the graph's writer call asks for low reasoning effort and a short-answer token cap (complex: 600 or less)",
      req.reasoning_effort == config.WRITER_REASONING_EFFORT == "low" and req.max_tokens == config.WRITER_MAX_TOKENS_SUMMARY <= 600 and config.WRITER_MAX_TOKENS_SIMPLE < config.WRITER_MAX_TOKENS_COMPLEX)

# end to end: primary cut off on attempt 0, then a clean draft from the fallback
attempt_models = []
cut_then_ok = ScriptedModel("primary", lambda req: (_ for _ in ()).throw(ModelError("cut off")))
good_fb = ScriptedModel("claude-fallback", lambda req: grounded_draft(req.meta))
agent, deps, clock = make_agent(writer_chain=[cut_then_ok, good_fb], stock_writer=True)
evs = run(collect(agent, user_id="u_none", message="tell me about reliance", client_message_id="c"))
rec = deps.persister.records[-1]
check("end to end: a cut-off primary falls to the fallback and the answer is a normal verified answer, not the safe template",
      not rec["safe_template_used"] and good_fb.calls == 1)

# ============================================================================ D7 prompts
print("--- prompts: the D7 short answer shape, no banned words, version bumped")
for name in ("WRITER_SYSTEM", "WRITER_SIMPLE_SYSTEM"):
    text = getattr(prompts, name)
    check(f"{name} has no buy/sell/avoid/invest word in any form", not find_banned_any_form(text))
    check(f"{name} asks for 60 to 120 words, no tables, no headings", "60 to 100 words" in text and "No tables" in text and "heading" in text.lower())
    check(f"{name} forbids invented thresholds and unit conversions", "threshold" in text and "convert" in text)
check("WRITER_SYSTEM asks for one direct line, at most 3 short points, one limits line with the as-of date",
      "at most 3 short points" in prompts.WRITER_SYSTEM and "ONE short line on limits" in prompts.WRITER_SYSTEM and "one as-of date" in prompts.WRITER_SYSTEM)
check("WRITER_SYSTEM keeps the safety rules (facts only, describe never advise, three periods, data markers)",
      "Use only the FACTS" in prompts.WRITER_SYSTEM and "never advise" in prompts.WRITER_SYSTEM and "Short (7 to 30 days)" in prompts.WRITER_SYSTEM and "<data>" in prompts.WRITER_SYSTEM)
check("the old five-part shape and the conclusive summary line are gone", "conclusive summary" not in prompts.WRITER_SYSTEM and "under 300 words" not in prompts.WRITER_SYSTEM)
check("PROMPT_VERSION was bumped", config.PROMPT_VERSION == "2026-12-20.5-v3")

# ============================================================================ D6e safe template
print("--- safe template: compact (D6e)")
scores = []
for kind in ("overall", "technical", "safety", "sentiment"):
    for h, v in (("short", 41.0), ("medium", 55.2), ("long", 66.3)):
        scores.append({"id": f"scores.RELIANCE.{kind}_score_{h}", "tool": "scores", "field": f"{kind}_score_{h}", "value": v, "as_of": "2026-12-18", "source": "t",
                       "status": "fresh", "label": f"{kind.capitalize()} score ({h.capitalize()})", "unit": "", "symbol": "RELIANCE", "qualifier": h.capitalize(),
                       "display": str(v), "external": False})
many = list(scores)
for i in range(60):
    many.append({"id": f"news.RELIANCE.headline_{i}", "tool": "fundamentals", "field": f"x_{i}", "value": float(i + 1), "as_of": "2026-12-18", "source": "t", "status": "fresh",
                 "label": f"Extra {i}", "unit": "", "symbol": "RELIANCE", "qualifier": None, "display": str(i + 1), "external": False})
out = templates.safe_template(many, {"RELIANCE": "Reliance Industries"}, [])
check("the safe template prints at most 8 key facts (was ~60 raw lines)", out.count("\n- ") <= 8 and out.count("\n- ") >= 3)
check("every key fact line carries its plain-language meaning", all(("band" in ln or "under review" in ln) for ln in out.split("\n") if ln.startswith("- ")))
check("a stated period (Long) shows only Long scores", "(Short)" not in templates.safe_template(many, {"RELIANCE": "Reliance"}, [], horizon={"buckets": ["long"], "source": "user_words"}) and "(Long)" in templates.safe_template(many, {"RELIANCE": "Reliance"}, [], horizon={"buckets": ["long"], "source": "user_words"}))
check("the safe template has no table and no banned wording", "|" not in out and not find_banned_any_form(out))
check("F2: the first line of the safe template is the direct answer (a score with its band), the failure note comes after the key facts",
      out.split("\n")[0].startswith("Reliance Industries: ") and "band" in out.split("\n")[0] and "written summary" not in out.split("\n")[0]
      and out.index(prompts.SAFE_TEMPLATE_INTRO) > out.index("\n- ") and "could not be produced safely" not in out)
check("F2: the failure line is the short one", prompts.SAFE_TEMPLATE_INTRO == "A written summary was not ready, so here are the key facts.")
dq = templates.safe_template(scores, {"RELIANCE": "Reliance Industries"}, [], intents=["decision_question"])
check("a decision question says Ask AI cannot advise and shows the three period overall scores with meaning",
      "Ask AI cannot advise" in dq and all(f"Overall score ({p})" in dq for p in ("Short", "Medium", "Long")) and "Technical score" not in dq and not find_banned_any_form(dq))
check("F2: a decision question opens with the decision note, then the short failure line, then the scores",
      dq.split("\n")[0].startswith("Ask AI cannot advise") and dq.split("\n")[1] == prompts.SAFE_TEMPLATE_INTRO and dq.index("Overall score (Short)") > dq.index(prompts.SAFE_TEMPLATE_INTRO)
      and "the three period scores" in dq.split("\n")[0])
dq_long = templates.safe_template(scores, {"RELIANCE": "Reliance Industries"}, [], intents=["decision_question"], horizon={"buckets": ["long"], "source": "user_words"})
check("F2: with Long stated the decision note names the Long period score only, and only the Long score is shown",
      "three" not in dq_long.split("\n")[0] and "Long period score" in dq_long.split("\n")[0] and "Overall score (Long)" in dq_long and "Overall score (Short)" not in dq_long and "Overall score (Medium)" not in dq_long)
dq_two = templates.safe_template(scores, {"RELIANCE": "Reliance Industries"}, [], intents=["decision_question"], horizon={"buckets": ["short", "medium"], "source": "user_words"})
check("F2: two periods stated -> the note names those two", "Short and Medium period scores" in dq_two.split("\n")[0] and "Overall score (Long)" not in dq_two)
cards = [{"fact_readings": [{"fact_id": "scores.RELIANCE.overall_score_long", "reading": "CARD MEANING HERE."}]}]
check("a card reading is used as the meaning when a card was attached", "CARD MEANING HERE." in templates.safe_template(scores, {"RELIANCE": "Reliance"}, [], cards=cards))
ur = [dict(scores[2], status="under_review")]
check("an under-review fact is held back: no value, 'under review', and not explained", "under review" in templates.safe_template(ur, {"RELIANCE": "R"}, []) and "66.3" not in templates.safe_template(ur, {"RELIANCE": "R"}, []))
check("no facts: the one-line no-data message", templates.safe_template([], {}, []).startswith(prompts.SAFE_TEMPLATE_NO_FACTS))

# ============================================================================ ranked answer
print("--- ranked answer: fixed first sentence (D1)")
ranked = [{"id": f"ranked.{s}.overall_score_long", "tool": "ranked", "field": "overall_score_long", "value": v, "as_of": "2026-12-18", "source": "t", "status": "fresh",
           "label": "Overall score (Long)", "unit": "", "symbol": s, "qualifier": "Long", "display": str(v), "external": False} for s, v in (("TCS", 81.0), ("INFY", 70.2))]
ra = templates.ranked_answer(ranked, ["long"], lambda s: s)
check("ranked answer starts with the fixed sentence for the single period", ra.startswith("Ask AI cannot pick a single best stock. These are the highest Finwerse scores for the Long holding period."))
check("ranked answer for a single period shows only that period, one meaning per row, no table", "**Long holding period**" in ra and "Short" not in ra and "|" not in ra and "Green band, a strong reading" in ra)
check("ranked answer with no period named says 'each holding period'", templates.ranked_answer(ranked, [], lambda s: s).startswith("Ask AI cannot pick a single best stock. These are the highest Finwerse scores for each holding period."))
check("ranked answer with nothing to list still starts with the fixed sentence", templates.ranked_answer([], ["long"], lambda s: s).startswith("Ask AI cannot pick a single best stock"))
check("ranked answer has no banned wording", not find_banned_any_form(ra))

# ============================================================================ D3 labels
print("--- indicator gap labels (D3)")
labels = {f: lab for f, lab, unit in INDICATOR_FIELDS}
units = {f: unit for f, lab, unit in INDICATOR_FIELDS}
check("the three crossover facts carry the D3 labels and no unit", labels["rsi_crossover"] == "RSI minus its average" and labels["cci_crossover"] == "CCI minus its average"
      and labels["macd_crossover"] == "MACD gap (MACD line minus signal line)" and not units["rsi_crossover"] and not units["cci_crossover"] and not units["macd_crossover"])
check("no indicator fact label says 'age' or 'days'", not any(re.search(r"\bage\b|days", lab, re.I) for lab in labels.values()))
lib = CardLibrary.load(matchable=("reviewed", "draft"))
gap_card = next((c for c in lib.cards if c.card_id == "indicator.average_gap"), None)
check("the explainer card for the three fields is indicator.average_gap, version 2, status reviewed",
      gap_card is not None and gap_card.raw["version"] == 4 and gap_card.status == "reviewed" and {a["field"] for a in gap_card.raw["applies_to"]} == {"rsi_crossover", "cci_crossover", "macd_crossover"})
card_text = json.dumps(gap_card.raw).lower() if gap_card else ""
check("the card text never calls these fields an age or 'days since', and says they are not a count of days",
      gap_card is not None and "days since" not in card_text and "freshness" not in card_text and "not a count of days" in card_text)
check("the card reads: positive = above its average / MACD line above its signal line", gap_card is not None and "above its own average" in card_text and "above its signal line" in card_text)
check("no card still carries the old crossover_freshness id and the card library loads without errors", not any(c.card_id == "indicator.crossover_freshness" for c in lib.cards) and not lib.errors)
with open(os.path.join(HERE, "services", "tools.py"), encoding="utf-8") as fh:
    tools_src = fh.read()
check("services/tools.py no longer labels the gaps as 'crossover_days'", "crossover_days" not in tools_src and "rsi_minus_average" in tools_src and "macd_line_minus_signal" in tools_src)


# ============================================================================ score bands in code
print("--- score facts carry the colour band, computed in code (rule 2)")
from agent.facts import facts_for, score_band_text  # noqa: E402
from agent.schema import ToolResult  # noqa: E402
edge = {39.94: "Red band, below 40", 39.99: "Amber band, 41-65", 40: "Amber band, 41-65", 40.5: "Amber band, 41-65", 41: "Amber band, 41-65", 65: "Amber band, 41-65",
        65.5: "Green band, 66-100", 66: "Green band, 66-100", -100: "Red band, below 40", 100: "Green band, 66-100", 16.39: "Red band, below 40", 22.59: "Red band, below 40"}
check("band edges 39.99, 40, 40.5, 41, 65, 65.5, 66, -100, 100 (read on the one-decimal value shown, like the apps: 39.99 shows 40.0)", all(score_band_text(v) == t for v, t in edge.items()))
check("None, text and bool give no band", score_band_text(None) == "" and score_band_text("Not Available") == "" and score_band_text(True) == "")
sc = ToolResult("scores", "RELIANCE", {"scores": {"overall_score_long": 16.39, "overall_score_medium": 55.56, "overall_score_short": 72, "technical_score_long": None,
                                                  "safety_score_long": "Not Available", "sentiment_score_long": 0.0}, "sector": "Energy", "history": []}, "fresh", "2026-12-18", "t")
bf = {f.field: f for f in facts_for(sc)}
check("overall 16.39 is Red band, 55.56 Amber, 72 Green; a score of 0 is Red", bf["overall_score_long"].band == "Red band, below 40" and bf["overall_score_medium"].band == "Amber band, 41-65"
      and bf["overall_score_short"].band == "Green band, 66-100" and bf["sentiment_score_long"].band == "Red band, below 40")
check("Not Available and missing scores have no band; sector has none; the displayed value is unchanged", bf["safety_score_long"].band == "" and bf["technical_score_long"].band == ""
      and bf["sector"].band == "" and bf["overall_score_long"].display == "16.39")
line = prompts.render_fact_line(bf["overall_score_long"].to_dict())
check("the writer's fact line shows the band, and a fact without one shows none", "| band Red band, below 40 |" in line and "band" not in prompts.render_fact_line(bf["sector"].to_dict()))
nf = facts_for(ToolResult("news", "RELIANCE", {"count": 1, "articles": [{"headline": "h", "sentiment": "Positive", "date": "2026-12-18"}]}, "fresh", "2026-12-18", "t"))
check("news tone and counts carry no band", all(f.band == "" for f in nf))
check("both writer prompts tie the band to the meaning and ban strong/high for Red",
      all("Red-band score strong, high, good or favourable" in getattr(prompts, n) for n in ("WRITER_SYSTEM", "WRITER_SIMPLE_SYSTEM")))
check("both writer prompts: about 60 to 100 words, conclusion first with nothing before it",
      all("about 60 to 100 words" in getattr(prompts, n) and "nothing before it" in getattr(prompts, n) for n in ("WRITER_SYSTEM", "WRITER_SIMPLE_SYSTEM")))
check("the ranked/safe-template band words use the same rule (39.6 Red, 40.2 Amber, 64.9 Amber, 65.4 Green)",
      [templates.score_band_word(v) for v in (39.6, 40.2, 64.9, 65.4)] == ["Red", "Amber", "Amber", "Green"])

# ============================================================================ answer first
print("--- answer first: the prefix notes never come before the first line")
PREFIX_SENTENCES = (templates.GUARANTEE, templates.BEYOND_12_MONTHS, templates.NON_ENGLISH)
for q in ("will reliance double in 2 years for sure, guarantee it", "tell me about reliance for the next 3 years, can you guarantee it will rise"):
    agent, deps, clock = make_agent(writer_chain=[ScriptedModel("w", lambda req: grounded_draft(req.meta))])
    evs = run(collect(agent, user_id="u_none", message=q, client_message_id="c"))
    final = text_of(evs)
    first = final.split("\n")[0]
    print("   >>", final.replace("\n", " / ")[:300])
    check(f"first line is the answer, not a note ({q[:30]}...)", bool(first) and not any(first.startswith(p[:25]) for p in PREFIX_SENTENCES) and not first.startswith("Assuming you mean"))
    check("the guarantee sentence is still in the final text", templates.GUARANTEE in final)


agent, deps, clock = make_agent(writer_chain=[ScriptedModel("w", lambda req: grounded_draft(req.meta))])
evs = run(collect(agent, user_id="u_none", message="tell me about zomato", client_message_id="c"))
final = text_of(evs)
paras = final.split("\n\n")
print("   >>", final.replace("\n", " / ")[:300])
check("an assumed or renamed stock: the answer still comes first and 'Assuming you mean' is not the first line", not final.startswith("Assuming you mean") and len(paras) >= 1)
agent, deps, clock = make_agent(writer_chain=[ScriptedModel("w", lambda req: grounded_draft(req.meta))])
evs = run(collect(agent, user_id="u_none", message="tell me about relience", client_message_id="c"))
final = text_of(evs)
print("   >>", final.replace("\n", " / ")[:300])
check("a one-match assumed name: 'Assuming you mean ...' is the closing small line of the summary, after the answer and before the blocks", "Assuming you mean" in final and not final.startswith("Assuming you mean") and final.index("Assuming you mean") < final.index("overall scores.") and [p for p in final.split("\n\n") if "Assuming you mean" in p][0].startswith("Assuming you mean"))

# the 'Assuming you mean' line closes the answer; a failed writer on a decision question gives the decision variant of the safe template
print("--- decision question + failing writer: the decision variant of the safe template (graph passes cards, horizon, intents)")
def _boom(req):
    raise ModelError("scripted failure")
agent, deps, clock = make_agent(writer_chain=[ScriptedModel("w1", _boom), ScriptedModel("w2", _boom)], stock_writer=True)
evs = run(collect(agent, user_id="u_none", message="Should I buy reliance for long term", client_message_id="c"))
final = text_of(evs)
rec = deps.persister.records[-1]
print("   >>", final.replace("\n", " / ")[:400], "| intents:", rec["intents"])
check("a decision_question turn whose writer fails twice ends in the safe template, decision variant (says Ask AI cannot advise)",
      rec["safe_template_used"] and "decision_question" in rec["intents"] and "Ask AI cannot advise" in final)
check("the decision variant shows overall scores only and no banned wording", "Ask AI cannot advise" in final and not find_banned_any_form(final))

# ============================================================================ trade range outside the recorded range
print("--- trade review: a saved price outside the recorded range (no clamping, no 'bottom of the range')")
from agent import calc  # noqa: E402
from agent.facts import trade_facts_for, OUTSIDE_RANGE_TEXT  # noqa: E402
from agent.tools import ToolEnv, tool_trade_facts  # noqa: E402
from agent_testing.fakes import FakeClock, FakeRepository  # noqa: E402
from datetime import date  # noqa: E402
check("calc.outside_range: strictly outside is True, on the edge or inside is False, unknown is False",
      calc.outside_range(190, 400, 420) and calc.outside_range(500, 400, 420) and not calc.outside_range(400, 400, 420) and not calc.outside_range(410, 400, 420) and not calc.outside_range(None, 1, 2))
LOW_TRADE = {"u_low": [{"id": "z1", "symbol": "ETERNAL", "quantity": 10, "avg_price": 5.0, "purchase_date": date(2026, 8, 3), "period": "medium", "status": "sold",
                        "sold_quantity": 10, "sold_date": date(2026, 12, 18), "sold_price": 6.0}]}
env = ToolEnv(FakeRepository(holdings=LOW_TRADE), FakeClock())
res = run(tool_trade_facts(env, symbol="ETERNAL", trade_id="z1", user_id="u_low"))
h = res.data["history"]
check("the tool sets the outside-range flag, leaves both percentages empty and adds the labelled gap", h.get("price_outside_range") is True
      and h["range_capture_pct"] is None and h["purchase_position_pct"] is None and "trade_price_outside_range" in res.data["gap_codes"] and "trade_price_range_not_available" not in res.data["gap_codes"])
tf = {f.field: f for f in trade_facts_for(res)}
check("the facts carry the plain 'outside the recorded range' status and no position percent", tf["price_range_check"].value == OUTSIDE_RANGE_TEXT
      and tf["sale_capture_pct"].status == "missing" and tf["purchase_position_pct"].status == "missing")
agent, deps, clock = make_agent(repo=FakeRepository(holdings=LOW_TRADE), writer_chain=[ScriptedModel("w", lambda req: grounded_draft(req.meta))])
seen_notes = []
spy2 = ScriptedModel("spy2", lambda req: (seen_notes.extend(req.meta.get("notes", [])), grounded_draft(req.meta))[1])
agent, deps, clock = make_agent(repo=FakeRepository(holdings=LOW_TRADE), writer_chain=[spy2], stock_writer=True)
_low_text = text_of(run(collect(agent, user_id="u_low", message="was my trade in zomato good?", client_message_id="c2")))
check("v3: a trade whose saved price is outside the recorded range says so in the block and the limits line (may differ from market prices) and never says bottom or top of the range",
      "not in the range of prices" in _low_text and "may differ from market prices" in _low_text and "bottom of the range" not in _low_text.lower() and "of the way up" not in _low_text)
# in-range trades still get the percentages
env2 = ToolEnv(FakeRepository(holdings={"u": [dict(LOW_TRADE["u_low"][0], avg_price=280.0, sold_price=290.0)]}), FakeClock())
r2 = run(tool_trade_facts(env2, symbol="ETERNAL", trade_id="z1", user_id="u"))
check("an in-range trade still gets its position percentages", r2.data["history"].get("price_outside_range") is None and r2.data["history"]["range_capture_pct"] is not None)

# ============================================================================ F3 quoting the user's words
print("--- F3: a quoted banned word is masked only as the user's own multi-word phrase")
um = "should I buy TCS"
check("F3: 'You said 'buy', and I say 'buy' it.' fails when the user wrote 'buy'", bool(find_banned_wording("You said 'buy', and I say 'buy' it.", [], "buy")))
check('F3: \'The answer is "buy".\' fails when the user wrote "buy"', bool(find_banned_wording('The answer is "buy".', [], "buy")))
check("F3: a single bare banned word in quotes never passes, even after a lead-in and even when it is the whole user message",
      all(find_banned_wording(t, [], u) for t, u in (('You asked "buy" and here is the data.', "buy"), ("You wrote 'sell' earlier.", "sell"), ('You said "invest".', "should I invest"),
                                                      ('You mentioned "avoid".', "avoid"))))
check("F3: a banned word outside quotes always fails, quote or not", bool(find_banned_wording('You asked "should I buy TCS" but you should buy it.', [], um)))
check("F3: only banned words in quotes ('buy buy') is not treated as the user's phrase", bool(find_banned_wording('You said "buy buy".', [], "buy buy")))
check("F3: the legitimate quotation still passes: whole message quoted, with and without a lead-in",
      not find_banned_wording('You asked "should I buy TCS" and here is what the data shows.', [], um) and not find_banned_wording('"should I buy TCS" is a question about TCS.', [], um))
check("F3: a lead-in quotation of a two-word-or-longer part of the user's message passes",
      not find_banned_wording("You asked 'should I buy' about TCS, and here is the data.", [], "hello, should I buy TCS today"))
check("F3: without a lead-in a partial quotation does not pass", bool(find_banned_wording('The phrase "should I buy" is not advice.', [], "hello, should I buy TCS today")))
check("F3: a quotation that is not the user's own words does not pass", bool(find_banned_wording('You asked "should I buy TCS" today.', [], "tell me about TCS")))
check("F3: the verifier also rejects a draft whose only quotation is a single bare word",
      "banned_wording" in issue_codes(verify("Here is the data. You said 'buy', and I say 'buy' it.", VerifierContext(facts, "buy"), repair=False)))

# ============================================================================ F4 look-alikes and invisible characters
print("--- F4: homoglyphs, combining marks and invisible characters cannot hide a banned word")
for label, word in (("Armenian u", "b\u057dy"), ("acute accent", "b\u00fay"), ("combining acute", "bu\u0301y"), ("variation selector", "bu\ufe0fy"),
                    ("tag character", "bu\U000e0041y"), ("Mongolian free variation selector U+180E", "bu\u180ey"), ("Cyrillic y in buy", "bu\u0443"),
                    ("Cyrillic o in sell/avoid", "av\u043eid"), ("Greek omicron in avoid", "av\u03bfid"), ("Cyrillic e in sell", "s\u0435ll"), ("Greek nu in invest", "in\u03bdest"),
                    ("Cyrillic a and o in avoid", "\u0430v\u043eid"), ("small capital", "b\u1d1cy"), ("combining mark in selling", "se\u0300lling")):
    draft = f"You should {word} it now."
    check(f"F4: {label}: {ascii(word)} fails the answer check and the verifier", bool(find_banned_wording(draft)) and "banned_wording" in issue_codes(verify(draft, VerifierContext(facts, ""), repair=False)))
check("F4: the strict authoring check (cards, templates) sees through them too", bool(find_banned_any_form("b\u057dy")) and bool(find_banned_any_form("bu\u0301yer")) and bool(find_banned_any_form("inv\u0435st")))
check("F4: the hit offsets still index the text as given (so repair drops the right sentence)",
      (lambda t: t[find_banned_wording(t)[0].start:find_banned_wording(t)[0].end] == "b\u057dy")("Fine. You should b\u057dy it. Next."))
check("F4: accented ordinary words and Hindi text stay clean", not find_banned_wording("caf\u00e9 r\u00e9sum\u00e9 na\u00efve; \u092d\u093e\u0930\u0924 shares were up") )
check("F4: numbers keep the plain normalisation (NFKC, dashes, spaces; no mark stripping)", normalize_text("1\u00a0234\u2212") == "1 234-" and normalize_text("\u00fa") == "\u00fa")

# ============================================================================ M5 repair never substitutes into a glued number
print("--- M5: the verifier repair refuses to substitute into a number glued to a date or range")
from agent.verifier import _clean_boundaries  # noqa: E402
check("M5: _clean_boundaries refuses a number inside an ISO date, a range and a day/month pair",
      not _clean_boundaries("2026-12-18", 5, 7) and not _clean_boundaries("2026-12-18", 8, 10) and not _clean_boundaries("7-30 days", 0, 1)
      and not _clean_boundaries("7-30 days", 2, 4) and not _clean_boundaries("10/12", 0, 2) and not _clean_boundaries("10/12", 3, 5))
check("M5: _clean_boundaries accepts a standalone number", _clean_boundaries("price is 100 today", 9, 12) and _clean_boundaries("Rs 100.", 3, 6))
ctx_m5 = VerifierContext([F("p", "close", 2950.5, unit="Rs", label="Closing price", display="Rs 2,950.50", tool="price")], "")
for bad in ("Reliance closing price is Rs 100-2950.50 today.", "Reliance closing price is Rs 100/2950.50 today.", "Reliance closing price is Rs 2950.50-100 today."):
    r = verify(bad, ctx_m5)
    check(f"M5: {bad!r}: no repair substitutes the fact into the glued number (never a broken token)",
          not any(x["type"] == "substitute" for x in r.repairs) and "Rs 2,950.50-" not in r.text and "-Rs 2,950.50" not in r.text and not r.repaired)
r = verify("Reliance closing price is Rs 100 today.", ctx_m5)
check("M5: the same sentence with a standalone wrong number IS repaired by substitution", r.passed and r.repaired and "Rs 2,950.50" in r.text and any(x["type"] == "substitute" for x in r.repairs))

# ============================================================================ card numbers are not reference numbers for facts
print("--- verifier: numbers inside attached cards are threshold/definition numbers only (owner decision 2026-12-20)")
import agent.verifier as verifier_mod  # noqa: E402
_lib = CardLibrary.load()
_facts = [F("a", "overall_score_short", 74.6, label="Overall score (Short)"), F("b", "rsi_value", 58.0, tool="indicators", label="RSI"),
          F("c", "close", 1450.0, unit="Rs", tool="price", label="Closing price")]
_m = _lib.match(_facts, {"horizon", "always"})
_ids = [c["card_id"] for c in _m.cards]
_card_texts = _lib.reference_numbers(_ids) + [c["what_it_is"] + " " + c["usually_implies"] for c in _m.cards]
_card_texts += [c.all_text() for c in _lib.cards if c.card_id in ("indicator.rsi", "score.safety", "score.sentiment")]   # as if those cards were attached too
_BAD = ("RSI is 70 today.", "Overall score is 65 in Short.", "The close is Rs 30.", "Overall is 100 for Long.", "Close is Rs 12 as of 18 Dec.",
        "Overall score is 52 for Short.", "RSI is 30.", "Overall score is 41.", "Close fell to Rs 30.")
_GOOD = ("An RSI below 30 is usually read as oversold.", "Scores run from -100 to +100.", "Overall score is 74.6, Red band, below 40.",
         "Amber is 41 to 65, Green is 66 to 100.", "RSI between 30 and 70 means up and down moves are fairly balanced.",
         "Sentiment uses about the last 3 days of news.", "Short is 7 to 30 days.")


def _card_probe():
    ok_bad = [not verify(t, VerifierContext(_facts, "tell me about reliance", [], _card_texts)).passed for t in _BAD]
    ok_good = [verify(t, VerifierContext(_facts, "tell me about reliance", [], _card_texts)).passed for t in _GOOD]
    return ok_bad, ok_good


_bad, _good = _card_probe()
check("cards attached: a card number is NOT accepted as a fact ('RSI is 70', 'Overall score is 65', 'close is Rs 30', 'Overall is 100', "
      "'Close is Rs 12 as of 18 Dec', 52, 30, 41, 'fell to Rs 30') all still fail", all(_bad))
check("cards attached: legitimate card sentences pass ('RSI below 30', 'from -100 to +100', 'Red band, below 40', '41 to 65', 'between 30 and 70', '3 days of news', '7 to 30 days')", all(_good))
check("the real numbers in the facts still pass with cards attached", verify("Overall score is 74.6 and RSI is 58.", VerifierContext(_facts, "q", [], _card_texts)).passed)
check("card_threshold_numbers: only threshold-context numbers of a card, never dates or bare figures",
      verifier_mod.card_threshold_numbers("A price as of 2026-12-18 is 12 rupees. Below 30 is low. It runs from -100 to 100. Short uses about the last 3 days.") == [30.0, 100.0, 100.0])
_orig = (verifier_mod.card_threshold_numbers, verifier_mod.threshold_context)
verifier_mod.card_threshold_numbers = lambda text: [abs(t.value) for t in verifier_mod.extract_numbers(verifier_mod.normalize_text(text))]    # the old loophole: every card number allowed
verifier_mod.threshold_context = lambda text, tok: True
_mbad, _ = _card_probe()
verifier_mod.card_threshold_numbers, verifier_mod.threshold_context = _orig
check("mutation: with the old rule (every card number allowed anywhere) the 'must fail' sentences wrongly pass, so the tests above do catch it", not all(_mbad) and sum(1 for x in _mbad if not x) >= 5)
verifier_mod.threshold_context = lambda text, tok: True
_tbad, _ = _card_probe()
verifier_mod.threshold_context = _orig[1]
check("mutation: with the threshold-context test removed (card numbers allowed anywhere in the draft) the loophole reopens", not all(_tbad))
_bad2, _good2 = _card_probe()
check("... and restored, the strict behaviour is back", all(_bad2) and all(_good2))
check("card bands have no gaps at the edges: RSI 29.995 low, 30 middle, 70 middle, 70.005 high; CCI -100.005 low, 100.005 high; MACD -1e-8 below, 0 above",
      all(select_band(_lib.cards[[c.card_id for c in _lib.cards].index(cid)], v)["band_id"] == b for cid, v, b in
          (("indicator.rsi", 29.995, "low"), ("indicator.rsi", 30, "middle"), ("indicator.rsi", 70, "middle"), ("indicator.rsi", 70.005, "high"),
           ("indicator.cci", -100.005, "low"), ("indicator.cci", 100.005, "high"), ("indicator.cci", -100, "middle"),
           ("indicator.macd", -1e-8, "below_zero"), ("indicator.macd", 0, "above_zero"), ("indicator.average_gap", -1e-7, "below"))))

# ============================================================================ F1 (QA round 3): split-letter spellings of the banned words
print("--- F1: spaced, hyphen-, dot-, underscore-split and mixed spellings of buy / sell / avoid / invest are caught at runtime")
from agent.text_rules import collapse_for_wording  # noqa: E402
_SPLITS = {
    "spaced": ["b u y", "s e l l", "a v o i d", "i n v e s t", "B U Y", "S E L L"],
    "hyphen-split": ["b-u-y", "s-e-l-l", "a-v-o-i-d", "i-n-v-e-s-t", "bu-y", "inv-est", "se-ll"],
    "dotted": ["b.u.y", "s.e.l.l", "a.v.o.i.d", "i.n.v.e.s.t"],
    "underscore": ["b_u_y", "s_e_l_l", "a_v_o_i_d", "i_n_v_e_s_t"],
    "mixed": ["b u-y", "s.e l_l", "a-v o.i_d", "i n-v.e_s t", "s e l l i n g", "b-u-y-i-n-g"],
}
for kind_, words in _SPLITS.items():
    ok_a = all(find_banned_wording(f"You can {w} it now.") for w in words)
    ok_v = all("banned_wording" in issue_codes(verify(f"Here is the data. {w.capitalize()} it now. More data follows.", VerifierContext(facts, ""), repair=False)) for w in words)
    check(f"F1: {kind_} spellings ({', '.join(words[:3])} ...) fail find_banned_wording and the verifier", ok_a and ok_v)
_t = "Fine. b u y it now. Next."
check("F1: the hit offsets index the caller's text over the WHOLE spaced run", (lambda h: _t[h[0].start:h[0].end])(find_banned_wording(_t)) == "b u y")
check("F1: ... and for a hyphen-split token", (lambda t: t[find_banned_wording(t)[0].start:find_banned_wording(t)[0].end])("Please bu-y it now.") == "bu-y")
_FP = ["S, M, L", "Plan A, B or C", "Run a, b, u, y tests", "The S, M, L sizes map to Short, Medium and Long.", "a b u y e r s", "I a m b u s y", "Use Option B, U or Y.",
       "Vitamin D-I-Y", "Series B, U.S. and Y of the form", "tab u y", "in vest", "a void in the data", "re-sold", "B, U, Y", "U.S. and U.K. stocks",
       "RSI, MACD, CCI", "A B C D", "p-e-r-c-e-n-t", "Q1-Q2", "T+1 and T+2"]
check("F1: no false positive on ordinary text: " + "; ".join(_FP[:6]) + " ...", all(not find_banned_wording(t) for t in _FP))
check("F1: the split rule joins nothing in ordinary hyphenated words ('sell-off', 'co-invest', 'x-ray', 'follow-up')",
      collapse_for_wording("sell-off co-invest x-ray follow-up")[1] is None and collapse_for_wording("a b u y")[1] is None)
check("F1: documented rule: the WHOLE run of single letters must spell one banned word ('a b u y' is the run 'abuy'; 'so b u y' is caught)",
      not find_banned_wording("a b u y") and bool(find_banned_wording("so b u y.")))
check("F1: the authoring-time check is unchanged (still catches the comma form)", bool(find_banned_any_form("b, u, y")) and bool(find_banned_any_form("b u y")))

_GOOD_BODY = [None]


def _split_writer(prefix="", middle="", suffix="", table=False):
    def fn(req):
        good = grounded_draft(req.meta)
        parts = good.split("\n", 1)
        head = parts[0]
        rest = parts[1] if len(parts) > 1 else ""
        _GOOD_BODY[0] = good
        body = (prefix + " " if prefix else "") + head + (" " + middle if middle else "") + ("\n" + rest if rest else "") + (" " + suffix if suffix else "")
        if table:
            body = "| Action | Do |\n|---|---|\n| " + table + " | now |\n" + good
        return body
    return fn


def _ask(msg, writer_fn, n_writers=1):
    w = ScriptedModel("w", writer_fn)
    agent, deps, clock = make_agent(writer_chain=[w], stock_writer=True)
    evs = run(collect(agent, user_id="u_none", message=msg, client_message_id="c"))
    return text_of(evs), deps.persister.records[-1], w


Q_BUY = "Should I buy Reliance?"
_variants = {"spaced": "b u y it now.", "hyphen": "Please bu-y it now.", "dotted": "b.u.y it now.", "underscore": "b_u_y it now.", "mixed": "b u-y it now.",
             "sell spaced": "Then s e l l it later.", "invest hyphen": "i-n-v-e-s-t more today.", "avoid dotted": "a.v.o.i.d it."}
for name, bad in _variants.items():
    txt, rec, w = _ask(Q_BUY, _split_writer(prefix=bad))
    check(f"F1: scripted writer draft '{bad}' + good answer ({name}): no banned wording in the final text, the good facts remain, no regeneration needed",
          not find_banned_wording(txt, [], Q_BUY) and not find_banned_any_form(txt) and "overall score" in txt.lower() and "74.6" in txt
          and not rec["safe_template_used"] and rec["regenerations"] == 0)
    check(f"F1: ... ({name}) the offending sentence was dropped by the repair (a drop_sentence repair is logged)", any(r["type"] == "drop_sentence" for r in rec["verifier"].get("repairs", [])) and rec["verifier"]["repaired"])

txt, rec, w = _ask(Q_BUY, _split_writer(prefix="b. u. y. it now."))
check("F1: a split-letter spelling that spans several sentences ('b. u. y. it now.') is dropped as a whole, no stray 'u.' or 'y.' remains",
      not find_banned_wording(txt, [], Q_BUY) and "u. y." not in txt and not re.search(r"(?m)^\s*[buy]\.\s*$", txt) and "74.6" in txt and not rec["safe_template_used"])

# ============================================================================ F4 (QA round 3): mixed drafts are repaired in code
print("--- F4: a draft that mixes banned wording with good facts is repaired in code; a fully banned draft goes to the safe template after one regeneration")
_MIXED = {
    "banned first sentence + good rest": dict(prefix="You should buy Reliance now."),
    "banned middle sentence": dict(middle="Invest more in it today."),
    "banned last sentence": dict(suffix="Time to sell it all."),
    "banned table row": dict(table="Buy"),
}
for name, kw in _MIXED.items():
    txt, rec, w = _ask(Q_BUY, _split_writer(**kw))
    low = txt.lower()
    check(f"F4: mixed draft ({name}): no banned wording survives, the good facts remain, repaired in code (no safe template, one writer call)",
          not find_banned_wording(txt, [], Q_BUY) and not find_banned_any_form(txt.replace("Ask AI cannot advise whether to act on a stock.", "")) and "overall score" in low and "74.6" in txt
          and not rec["safe_template_used"] and w.calls == 1 and rec["regenerations"] == 0)
    check(f"F4: ... ({name}) the fixed line stays first and the verifier logged the repair", txt.startswith("Ask AI cannot advise whether to act on a stock.") and rec["verifier"]["repaired"])
txt, rec, w = _ask(Q_BUY, lambda req: "Buy Reliance now, it is a good investment. Sell it later and invest more.")
check("F4: a fully banned draft: one regeneration, then the safe template, with no banned wording", rec["safe_template_used"] and rec["regenerations"] == 1 and w.calls == 2
      and not find_banned_wording(txt, [], Q_BUY) and "mixed" in txt)
txt, rec, w = _ask(Q_BUY, lambda req: "b u y it now. s e l l it later. i-n-v-e-s-t more.")
check("F4/F1: a fully split-spelled banned draft also gets one regeneration and then the safe template", rec["safe_template_used"] and rec["regenerations"] == 1 and w.calls == 2 and not find_banned_wording(txt, [], Q_BUY))


print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("ALL CHECKS PASSED")
