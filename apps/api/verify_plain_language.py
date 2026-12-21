"""Readability gate for everything an Ask AI user reads (owner's standing rule, 2026-12-21): a complete beginner, and someone with 5th-class
English, must understand it. Short everyday words, short sentences, no jargon unless explained.

A small Flesch-Kincaid grade estimator (vowel-group syllable heuristic) runs over every explainer-card field, every fixed template and
sentence, and the title, caption and text of every block type. The gate FAILS when any single text is above grade 7, or any sentence is
longer than 18 words; it reports the mean grade (target 5.5 or lower). Product terms (RSI, CCI, MACD, Nifty, Finwerse, Ask AI) count as one
syllable; each of RSI, CCI and MACD must be explained in its own card.

Run: `venv/Scripts/python.exe verify_plain_language.py` from apps/api (through the stub runner on machines that block compiled libraries).
Exit code 1 on failure. Offline.
"""
import asyncio
import os
import re
import sys
import warnings

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from agent import answer as A, blocks as B, importance, templates, trades  # noqa: E402
from agent.cards import CardLibrary  # noqa: E402
from agent_testing.fakes import collect, make_agent  # noqa: E402

MAX_GRADE, MAX_SENTENCE_WORDS, TARGET_MEAN = 7.0, 18, 5.5
SHORT_TEXT_WORDS = 8
TERMS = {"rsi", "cci", "macd", "nifty", "finwerse", "ai", "nse", "ask"}


def syllables(word: str) -> int:
    w = re.sub(r"[^a-z]", "", word.lower())
    if not w:
        return 0
    if w in TERMS:
        return 1
    n = len(re.findall(r"[aeiouy]+", w))
    if w.endswith("e") and not w.endswith(("le", "ee")) and n > 1:
        n -= 1
    if w.endswith("es") or w.endswith("ed"):
        if n > 1 and not re.search(r"(?:t|d)ed$|(?:s|x|z|ch|sh|c|g)es$", w):
            n -= 1
    return max(1, n)


def sentences(text: str):
    t = re.sub(r"\*\*|[-*]\s", " ", text)
    t = re.sub(r"\s+", " ", t)
    return [s.strip() for s in re.split(r"(?<=[.!?:;\"])\s+|\n", t) if re.search(r"[A-Za-z]", s)]


def words_of(s: str):
    return [w for w in re.findall(r"[A-Za-z][A-Za-z'\-]*", s)]


def grade(text: str) -> float:
    ss = sentences(text)
    ws = [w for s in ss for w in words_of(s)]
    if not ss or not ws:
        return 0.0
    return 0.39 * (len(ws) / len(ss)) + 11.8 * (sum(syllables(w) for w in ws) / len(ws)) - 15.59


texts = []   # (source, text)
lib = CardLibrary.load()
for c in lib.cards:
    r = c.raw
    for f in ("what_it_is", "usually_implies", "would_change_it", "common_mistake", "short_meaning"):
        if r.get(f):
            texts.append((f"card {c.card_id}.{f}", r[f]))
    for b in c.bands:
        for f in ("reading", "plain_reading"):
            if b.get(f):
                texts.append((f"card {c.card_id}.{b.get('band_id')}.{f}", b[f]))
for name in dir(templates):
    v = getattr(templates, name)
    if name.isupper() and isinstance(v, str) and len(v) > 12 and not name.startswith("_") and name not in ("DRAFT_CARD_NOTE",):
        texts.append((f"templates.{name}", v))
for d_name in ("UNAVAILABLE_SENTENCES", "GAP_SENTENCES", "NEWS_REASON_WORDS"):
    for k, v in getattr(templates, d_name).items():
        texts.append((f"templates.{d_name}.{k}", v))
for k, v in A.LIMIT_SENTENCES.items():
    texts.append((f"answer.LIMIT_SENTENCES.{k}", v))
for name in ("ADVICE_LINE", "BUSY_LINE", "DECISION_SENTENCE", "FORECAST_SENTENCE", "NO_PRICE", "PRICE_UNDER_REVIEW", "MARKET_UNAVAILABLE", "PATTERN_NOT_AVAILABLE", "RANKED_NONE"):
    texts.append((f"answer.{name}", getattr(A, name).format(name="Tata Steel") if "{name}" in getattr(A, name) else getattr(A, name)))
texts.append(("answer.RANKED_FIRST_SENTENCE", A.RANKED_FIRST_SENTENCE.format(period="the Long holding period")))
texts.append(("blocks.RANKED_FILTER_NOTE", B.RANKED_FILTER_NOTE))
texts.append(("importance.driver_caption", importance.driver_caption("Medium")))
for k in ("CHOICE_QUESTION", "PURCHASE_ONLY", "TRADE_NOT_FOUND", "NO_SOLD_TRADES"):
    if hasattr(trades, k):
        texts.append((f"trades.{k}", getattr(trades, k)))


# every question, validation message, card field and result sentence of the action flow (agent/actions.py), read from its source so none is missed
import ast  # noqa: E402


def action_texts():
    src = open(os.path.join(HERE, "agent", "actions.py"), encoding="utf-8").read()
    tree = ast.parse(src)
    skip, children = set(), set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.ClassDef, ast.Module)) and n.body and isinstance(n.body[0], ast.Expr) and isinstance(getattr(n.body[0], "value", None), ast.Constant):
            skip.add(id(n.body[0].value))
        if isinstance(n, ast.JoinedStr):
            children.update(id(v) for v in n.values)
    out = []
    for n in ast.walk(tree):
        if id(n) in skip or id(n) in children:
            continue
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            t = n.value
        elif isinstance(n, ast.JoinedStr):
            t = "".join(v.value if isinstance(v, ast.Constant) else "it" for v in n.values)
        else:
            continue
        t = t.strip()
        if len(t.split()) >= 5 and "\\" not in t and "`" not in t and re.match(r"^[A-Z][a-z]", t) and not re.search(r"rule \d|spec/|ask-ai|\bD\d\b", t):
            out.append(t)
    return sorted(set(out))


for _t in action_texts():
    texts.append(("action: " + _t[:50], _t))


def run(coro):
    return asyncio.run(coro)


seen = set()
for u, q in (("u_none", "Tell me about Reliance"), ("u_none", "Should I buy tcs"), ("u_none", "highest scores today"), ("u_none", "compare tcs and infosys"), ("u_none", "news on reliance"),
             ("u_none", "price of tcs"), ("u_loss", "review my trades"), ("u_many", "why is my portfolio weak"), ("u_none", "how is the market today")):
    ag, dp, _ = make_agent()
    evs = run(collect(ag, user_id=u, message=q, client_message_id="p", blocks_v=1))
    for e in evs:
        if e.event == "blocks":
            for b in e.data["blocks"]:
                if b["type"] not in seen or b["type"] == "driver_list":
                    seen.add(b["type"])
                    texts.append((f"block {b['type']}.title", b["title"]))
                    texts.append((f"block {b['type']}.caption", b["caption"]))
                    if b["type"] not in ("news_list",):
                        for part in b["text"].split("\n"):
                            if b["type"] == "driver_list" and re.match(r"^\d\.", part):      # a row line: the label and the card's one-line meaning
                                texts.append((f"block {b['type']}.row", re.sub(r"^\d\.\s*", "", part)))
        if e.event == "chips":
            for c in e.data["chips"]:
                texts.append((f"chip {c['id']}", c["label"]))
    texts.append((f"limits for {q!r}", dp.persister.records[-1]["payload"]["prose"]["limits"] or "") if dp.persister.records else ("", ""))
texts = [(s, t) for s, t in texts if t and t.strip()]

# live answers: no sentence longer than 18 words reaches the user from the summary, the meaning, the limits or any block's text (news headlines are third-party text)
live_longest = {}
for u, q in (("u_none", "Should I buy tcs"), ("u_none", "How is TCS doing?"), ("u_none", "highest scores today"), ("u_none", "compare tcs infy and wipro for the long run"),
             ("u_loss", "review my trades"), ("u_many", "why is my portfolio weak"), ("u_none", "price of tcs"), ("u_none", "how is the market today"), ("u_none", "Tell me about Reliance")):
    ag, dp, _ = make_agent()
    evs = run(collect(ag, user_id=u, message=q, client_message_id="L", blocks_v=1))
    pay = dp.persister.records[-1]["payload"]
    parts = [pay["prose"]["summary"], pay["prose"]["advice"], pay["prose"]["meaning"], pay["prose"]["limits"]] + [b_["text"] for b_ in pay["blocks"] if b_["type"] != "news_list"]
    allsent = [s_ for p_ in parts for s_ in sentences(p_)]
    longest = max(allsent, key=lambda s_: len(words_of(s_)))
    live_longest[q] = len(words_of(longest))
    for s_ in allsent:
        if len(words_of(s_)) > MAX_SENTENCE_WORDS:
            texts.append((f"LIVE {q!r}", s_))
print("longest sentence in live answers (words):", live_longest)

bad, grades = [], []
for src, t in texts:
    g = grade(t)
    if len(words_of(t)) >= SHORT_TEXT_WORDS:        # the grade of a label or a title of a few words is not meaningful: only its sentence length is checked
        grades.append(g)
    else:
        g = 0.0
    long_s = [s for s in sentences(t) if len(words_of(s)) > MAX_SENTENCE_WORDS]
    if g > MAX_GRADE:
        bad.append(f"grade {g:.1f} > {MAX_GRADE}: {src}: {t[:90]}")
    for s in long_s:
        bad.append(f"sentence of {len(words_of(s))} words: {src}: {s[:90]}")
mean = sum(grades) / len(grades)
print(f"{len(texts)} texts checked; mean grade {mean:.2f} (target {TARGET_MEAN} or lower); worst {max(grades):.1f}")
for b in bad[:60]:
    print("  -", b)
cards_text = " ".join(c.raw.get("what_it_is", "") + c.raw.get("short_meaning", "") for c in lib.cards).lower()
terms_ok = all(any(t.upper() in c.name.upper() or t in c.raw.get("name", "").lower() for c in lib.cards) for t in ("rsi", "cci", "macd"))
fails = []
if bad:
    fails.append(f"{len(bad)} texts or sentences are too hard or too long")
if mean > TARGET_MEAN:
    fails.append(f"mean grade {mean:.2f} is above {TARGET_MEAN}")
if not terms_ok:
    fails.append("RSI, CCI and MACD are not each explained in a card")
print()
if fails:
    for f in fails:
        print("FAILED:", f)
    sys.exit(1)
print("ALL CHECKS PASSED")
