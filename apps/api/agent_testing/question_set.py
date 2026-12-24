"""Runner for the fixed question set (agent_testing/question_set.json): spec/capabilities/ask-ai-chatbot.md
Success Criteria, "The fixed question set and the checks".

Checks per question: correct intent, tools called, numbers and dates grounded in the run's logged
facts (re-checked here by this module's own checker, independent of agent.verifier), dates stated,
no banned wording, a pause where one is expected, plus per-question text expectations.

Stage 1 runs it against fakes (fake repository, fake models). The real-provider run of the full set
is Stage 2+ (harness/rules/ai-agents.md rule 7).
"""
from __future__ import annotations

import json
import math
import os
import re
from collections import defaultdict
from typing import Any, Callable, Dict, List, Optional, Tuple

from agent.events import validate_order
from agent.schema import Fact
from agent.text_rules import find_banned_wording

from .fakes import collect, make_agent, text_of

QUESTION_SET_PATH = os.path.join(os.path.dirname(__file__), "question_set.json")


def load_questions(path: str = QUESTION_SET_PATH) -> List[Dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)["questions"]


def _setup_kwargs(setup: Dict[str, Any]) -> Dict[str, Any]:
    """A question's optional `setup` wires the live fakes: {"live_quote": {price, prev_close, fail_code}, "live_news": {fail_code},
    "twitter": {fail_code}}. Everything else is the default fake world."""
    from .fakes import FakeLiveNews, FakeLiveQuote, FakeTwitter
    kw: Dict[str, Any] = {}
    if "live_quote" in setup:
        kw["live_quote"] = FakeLiveQuote(**setup["live_quote"])
    if "live_news" in setup:
        kw["live_news"] = FakeLiveNews(**setup["live_news"])
    if "twitter" in setup:
        kw["twitter"] = FakeTwitter(**setup["twitter"])
    return kw


async def run_question(q: Dict[str, Any], factory: Optional[Callable[..., Any]] = None) -> Dict[str, Any]:
    """Run one question (all its turns on one thread) and evaluate its expectations."""
    agent, deps, clock = (factory or make_agent)(**_setup_kwargs(q.get("setup", {})))
    thread_id = f"thread-{q['id']}"
    all_events: List[Any] = []
    last_turn_events: List[Any] = []
    for i, msg in enumerate(q["turns"]):
        last_turn_events = await collect(agent, user_id=q["user"], message=msg, thread_id=thread_id, client_message_id=f"{q['id']}-{i}")
        all_events += last_turn_events
    record = deps.persister.records[-1] if getattr(deps.persister, "records", None) else None
    text = text_of(last_turn_events)
    exp = q["expect"]
    checks: Dict[str, bool] = {}

    checks["event_order"] = validate_order(last_turn_events) is None
    paused = any(e.event == "choices" for e in last_turn_events)
    checks["pause"] = paused == bool(exp.get("pause", False))
    if record is None and not paused:
        checks["record_present"] = False
    if record is not None and not paused:
        if "intents" in exp:
            checks["intent"] = record["intents"] == exp["intents"]
        used = {t["tool"] for t in record["tools_used"]}
        if "tools" in exp:
            checks["tools"] = set(exp["tools"]) <= used
        if "symbols" in exp:
            checks["symbols"] = set(exp["symbols"]) <= set(record["stock_symbols"]) if len(exp["symbols"]) > 1 else record["stock_symbols"][:1] == exp["symbols"]
        if "gaps" in exp:
            codes = {g["code"] for g in record["gaps"]}
            checks["gaps"] = set(exp["gaps"]) <= codes
        if "outcome" in exp:
            checks["outcome"] = record["outcome"] == exp["outcome"]
        if exp.get("no_writer_call"):
            checks["no_writer_call"] = not any(m.get("role") == "writer" for m in record["models"])
        if "steps" in exp:
            checks["steps"] = record["steps"] == exp["steps"]
        if "fact_status" in exp:
            checks["fact_status"] = all(any(f["tool"] == tool and f["status"] == st for f in record["facts"]) for tool, st in exp["fact_status"].items())
        facts = [Fact(id=f["id"], tool=f["tool"], field=f["field"], value=f["value"], as_of=f["as_of"], source=f["source"], status=f["status"], label=f["label"],
                      unit=f["unit"], symbol=f["symbol"], display=f["display"]) for f in record["facts"]]
        if exp.get("numbers_from_facts", True):
            # Independent of agent.verifier: this module's own, deliberately simple, grounding check, so a
            # bug in the verifier cannot hide itself here.
            # the scores card's period names ("2 weeks", "1.5 months", "6 months") are product constants, not data (owner 2026-12-24)
            from agent.lead import DURATION_PHRASES
            extra = deps.cards.reference_numbers(record["card_ids"]) + [q["turns"][-1]] + _names(record) + list(DURATION_PHRASES)
            _ung = ungrounded_numbers_and_dates(text, record["facts"], extra)
            checks["numbers_dates_in_facts"] = not _ung
        for d in exp.get("dates", []):
            checks[f"date_stated:{d}"] = d in text or _long_date(d) in text         # v3 blocks write dates as "18 Dec 2026"
        if "horizon" in exp:
            checks["horizon"] = bool(record["horizon"]) and record["horizon"]["buckets"] == exp["horizon"]
    for s in exp.get("contains", []):
        checks[f"contains:{s}"] = s.lower() in text.lower()
    for s in exp.get("must_not_contain", []):
        checks[f"not_contains:{s}"] = s.lower() not in text.lower()
    if exp.get("no_banned", True) and not paused:
        # v3: a news headline in a news_list block is quoted external data, excluded from the banned-wording check (spec/agent.md 15.2, item 5)
        checked = "\n".join(ln for ln in text.split("\n") if "(tone: " not in ln)
        checks["no_banned_wording"] = not find_banned_wording(checked, _names(record) if record else [], q["turns"][-1])
    return {"id": q["id"], "checks": checks, "text": text, "events": all_events, "record": record, "passed": all(checks.values())}


def _long_date(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{int(d)} {['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][int(m) - 1]} {y}"


_RANK_MARK = re.compile(r"(?:(?<=: )|(?<=; )|(?<=\. )|^)\d{1,2}\. (?=[A-Z])", re.M)       # list positions of a ranked block ("2. Infosys") are not figures


_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_DMY_TEXT = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)(?:uary|ruary|ch|il|e|y|ust|tember|t|ober|ember)?\b\.?(?:,?\s+(\d{4}))?", re.I)
_MDY_TEXT = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)(?:uary|ruary|ch|il|e|y|ust|tember|t|ober|ember)?\b\.?\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(\d{4}))?", re.I)
_DMY_NUM = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
_FIXED_REFERENCE = {1.0, 4.0, 7.0, 12.0, 30.0, 40.0, 41.0, 65.0, 66.0, 100.0}   # holding-period and score-band texts


def _decimals(raw: str) -> int:
    return len(raw.split(".")[1]) if "." in raw else 0


def _numbers_in(text: str) -> List[Tuple[float, str, int, int]]:
    out = []
    for m in _NUM.finditer(text):
        raw = m.group(0).rstrip(",")
        try:
            out.append((float(raw.replace(",", "")), raw, m.start(), m.end()))
        except ValueError:
            continue
    return out


def ungrounded_numbers_and_dates(text: str, facts: List[Dict[str, Any]], extra_texts: List[str]) -> List[str]:
    """Numbers and dates in `text` that no fact (or the question, or an attached card) supports. Rules, kept
    separate from the verifier: a number is grounded when it equals a fact value to the precision written
    (also after x1e5 'lakh' / x1e7 'crore' scaling, or as the absolute value of a fall), or a 'hedged' whole
    number within 1% of one; a date is grounded when it is a fact's as-of date or date value."""
    text = _RANK_MARK.sub("", text)
    allowed: List[float] = []
    fact_dates = set()
    for f in facts:
        if f.get("as_of"):
            fact_dates.add(str(f["as_of"])[:10])
        v = f.get("value")
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            allowed.append(abs(float(v)))
        elif isinstance(v, str):
            m = _ISO.search(v)
            if m:
                fact_dates.add(m.group(0))
            allowed.extend(n for n, *_ in _numbers_in(v))
        if f.get("display"):
            allowed.extend(n for n, *_ in _numbers_in(str(f["display"])))
    for t in extra_texts:
        allowed.extend(n for n, *_ in _numbers_in(t))
    years = {int(d[:4]) for d in fact_dates}
    problems: List[str] = []

    seen_dates = set()
    spans: List[Tuple[int, int]] = []

    def note(d, start, end, raw):
        spans.append((start, end))
        if d not in fact_dates:
            problems.append(f"date {raw}")

    for m in _ISO.finditer(text):
        note(m.group(0), m.start(), m.end(), m.group(0))
    for m in _DMY_TEXT.finditer(text):
        yr = int(m.group(3)) if m.group(3) else None
        cand = {d for d in fact_dates if int(d[5:7]) == _MONTHS[m.group(2).lower()[:3]] and int(d[8:]) == int(m.group(1)) and (yr is None or int(d[:4]) == yr)}
        spans.append((m.start(), m.end()))
        if not cand:
            problems.append(f"date {m.group(0)}")
    for m in _MDY_TEXT.finditer(text):
        if any(s <= m.start() < e for s, e in spans):
            continue
        yr = int(m.group(3)) if m.group(3) else None
        cand = {d for d in fact_dates if int(d[5:7]) == _MONTHS[m.group(1).lower()[:3]] and int(d[8:]) == int(m.group(2)) and (yr is None or int(d[:4]) == yr)}
        spans.append((m.start(), m.end()))
        if not cand:
            problems.append(f"date {m.group(0)}")
    for m in _DMY_NUM.finditer(text):
        spans.append((m.start(), m.end()))
        if f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}" not in fact_dates:
            problems.append(f"date {m.group(0)}")

    def matches(n: float, raw: str, tail: str) -> bool:
        dec = _decimals(raw)
        for a in allowed:
            for scale in (1.0, 1e5, 1e7):
                v = a / scale if scale != 1.0 else a
                if abs(n - v) <= 0.5 * 10 ** -dec + 1e-9:
                    return True
                if dec == 0 and v != 0 and abs(n - v) / abs(v) <= 0.0101:
                    return True
        return False

    for n, raw, start, end in _numbers_in(text):
        if any(s <= start < e for s, e in spans):
            continue
        if re.match(r"\d{1,2}[.)]\s", text[start:start + 4]) and (start == 0 or text[start - 1] == "\n"):
            continue   # a list marker
        if re.match(r"\d{1,2}:\d{2}", text[start:start + 5]):
            continue   # a clock time
        n_abs = abs(n)
        if raw.isdigit() and 1900 <= n <= 2100 and int(n) in years:
            continue
        if n_abs in _FIXED_REFERENCE or matches(n_abs, raw, text[end:end + 8]):
            continue
        problems.append(f"number {raw}")
    return problems


def _names(record: Optional[Dict[str, Any]]) -> List[str]:
    return ["RELIANCE INDUSTRIES LIMITED", "Reliance Industries Limited", "SPLITCO INDUSTRIES LIMITED", "Splitco Industries Limited", "Nifty 50"]


async def run_all(factory: Optional[Callable[..., Any]] = None) -> Tuple[List[Dict[str, Any]], Dict[str, Tuple[int, int]]]:
    results = [await run_question(q, factory) for q in load_questions()]
    per_check: Dict[str, List[bool]] = defaultdict(list)
    for r in results:
        for name, ok in r["checks"].items():
            per_check[name.split(":")[0]].append(ok)
    summary = {k: (sum(v), len(v)) for k, v in sorted(per_check.items())}
    return results, summary
