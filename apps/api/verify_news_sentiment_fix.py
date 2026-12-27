"""Developer probe for the news sentiment, tagging and freshness fix (2026-12-27; spec/capabilities/sentiment-feed.md
N1-N19, spec/api.md sentiment-feed additions, spec/data.md "News sentiment fix").

Run from apps/api:  venv/Scripts/python.exe verify_news_sentiment_fix.py   (exit code 1 on failure)
Fake data only: a fake Groq client, a recording session whose SQL is compiled against the PostgreSQL dialect, no
network, no database. It cannot prove real PostgreSQL or real Groq behaviour (the Part D validation run does that).
"""
import asyncio
import csv
import io
import os
import re
import sys
import tempfile
import types
import warnings
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.environ["DATABASE_URL"] = "postgresql://probe:probe@127.0.0.1:5432/probe"
os.environ.setdefault("SUPABASE_URL", "https://probe.example.supabase.co")
for _v in ("SENTIMENT_AI_ENABLED", "NEWS_ROW_PER_STOCK", "SENTIMENT_RETRY_PER_RUN", "SENTIMENT_MIN_INTERVAL_S"):
    os.environ.pop(_v, None)
for _name, _attr in (("finvader", "finvader"), ("trafilatura", "extract")):      # compiled libs blocked on some machines
    try:
        __import__(_name)
    except Exception:   # noqa: BLE001
        _m = types.ModuleType(_name)
        setattr(_m, _attr, lambda *a, **k: None)
        sys.modules[_name] = _m

from fastapi import HTTPException  # noqa: E402
from sqlalchemy.dialects import postgresql  # noqa: E402
from sqlalchemy.orm import Query, Session  # noqa: E402

import models  # noqa: E402
from services import news_sentiment as ns  # noqa: E402
from services.scoring import compute_overall_score  # noqa: E402

PG = postgresql.dialect()
UTC = timezone.utc
failures = []


def check(label, cond):
    print(f"[{'PASS' if cond else 'FAIL'}] {label}")
    if not cond:
        failures.append(label)


# ====================================================================================== recording session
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

    def update(self, values, **kw):
        where = str(self.whereclause.compile(dialect=PG, compile_kwargs={"literal_binds": True}))
        sql = f"UPDATE {self.column_descriptions[0]['entity'].__tablename__} SET ... WHERE {where}"
        self.session.writes.append(("update", sql, values))
        self.session.log.append(("update", sql))
        self.session.responder("update", sql, values)
        return 1


class RSession(Session):
    def __init__(self, responder=lambda kind, sql, *a: None):
        super().__init__(query_cls=RQuery)
        self.responder, self.log, self.writes = responder, [], []
        self.commits = self.rollbacks = 0

    def execute(self, stmt, *a, **k):
        comp = stmt.compile(dialect=PG)
        sql = str(comp)
        if re.match(r"\s*(INSERT|UPDATE|DELETE)", sql):
            self.writes.append(("execute", sql, dict(comp.params)))
        return FakeExec(self.responder("execute", sql, dict(comp.params)))

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        pass


# ====================================================================================== fake Groq
class RateLimitError(Exception):
    status_code = 429


class FakeGroq:
    """answers: a function (model, user_prompt) -> str or an exception to raise."""

    def __init__(self, answer):
        self.answer, self.calls = answer, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        out = self.answer(kw["model"], kw["messages"][1]["content"])
        if isinstance(out, Exception):
            raise out
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=out))])


def ans(rel, score, label):
    return f'{{"relevance": "{rel}", "score": {score}, "label": "{label}"}}'


def scorer_with(fn, interval=0.0):
    client = FakeGroq(fn)
    return ns.NewsSentimentScorer(client_factory=lambda: client, limiter=ns.SentimentLimiter(interval=interval)), client


NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
NA = "Not Available"

# ====================================================================================== Part A: which rows count (N1, N2)
print("--- Part A: only subject rows at the current version count")


def row(days, rel, ver, score, polarity=0.9):
    return {"article_date": NOW - timedelta(days=days), "relevance": rel, "sentiment_version": ver, "sentiment_score": score, "polarity": polarity}


from services.batch_processor import assemble_sentiment_scores  # noqa: E402
import services.batch_processor as bpmod  # noqa: E402

legacy = [row(1, None, None, None, 0.97), row(2, None, None, None, 0.98), row(10, None, None, None, 0.5)]
s = assemble_sentiment_scores(ns.counted_articles(legacy), NOW)
check("N2: with only legacy rows (high old polarity), all three sentiment timeframes are 'Not Available'", (s["short"], s["medium"], s["long"]) == (NA, NA, NA))
for tf, tech, saf in (("short", 40.0, 60.0), ("medium", -20.0, 55.0), ("long", 70.0, 30.0)):
    sent = s[tf] if s[tf] != NA else None
    check(f"N2: overall_{tf} equals compute_overall_score(tech, safety, 'Not Available' -> None)", compute_overall_score(tech, saf, sent, tf) == compute_overall_score(tech, saf, None, tf))
others = [row(1, "mentioned", ns.SENTIMENT_VERSION, 80), row(1, "not_relevant", ns.SENTIMENT_VERSION, 80),
          row(1, "subject", "ai-0", 80), row(1, "subject", None, 80), row(1, "subject", ns.SENTIMENT_VERSION, None)]
for r in others:
    check(f"N1: a row with relevance={r['relevance']!r} version={r['sentiment_version']!r} score={r['sentiment_score']!r} never counts",
          assemble_sentiment_scores(ns.counted_articles(legacy + [r]), NOW) == s)
neg = assemble_sentiment_scores(ns.counted_articles(legacy + [row(1, "subject", ns.SENTIMENT_VERSION, -60)]), NOW)
check("N1: a subject row at the current version with score -60 gives a negative Sentiment (-60 = score/100 * 100)",
      neg["short"] != NA and neg["short"] < 0 and abs(neg["short"] - (-60.0)) < 1e-9)
check("N1: counted_articles feeds sentiment_score / 100 and never the old polarity",
      ns.counted_articles([row(0, "subject", ns.SENTIMENT_VERSION, 40, polarity=0.99)])[0]["sentiment"]["polarity"] == 0.4)
import inspect  # noqa: E402
src = inspect.getsource(bpmod.BatchProcessor._stage_news_safety)
check("the batch's sentiment read filters relevance = 'subject' and the current SENTIMENT_VERSION and no longer reads art.polarity",
      'N.relevance == "subject"' in src and "N.sentiment_version == news_sentiment.SENTIMENT_VERSION" in src
      and "art.polarity" not in src and "news_sentiment.counted_articles(" in src)

# ====================================================================================== Part B: the answer check (N6, N7)
print("--- Option A: a label only on subject rows at the current version (owner 2026-12-27)")
V_ = ns.SENTIMENT_VERSION
check("shown_label: a subject row at the current version keeps its label", ns.shown_label("subject", V_, "negative") == "negative")
check("shown_label: a mentioned row shows no label", ns.shown_label("mentioned", V_, "positive") is None)
check("shown_label: not_relevant / not re-scored / older version show no label",
      ns.shown_label("not_relevant", V_, "neutral") is None and ns.shown_label(None, None, None) is None
      and ns.shown_label("subject", "ai-0", "positive") is None)
check("shown_label: an unknown label value shows nothing", ns.shown_label("subject", V_, "great") is None)
for _path in ("routers/sentiment.py", "agent/repo.py", "services/tools.py"):
    _src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), _path), encoding="utf-8").read()
    check(f"{_path} passes every label through shown_label", "shown_label(" in _src)
_rs = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "routers/sentiment.py"), encoding="utf-8").read()
check("routers/sentiment.py never returns a raw sentiment_label", ": a.sentiment_label," not in _rs and ": article.sentiment_label," not in _rs)

print("--- Part B: the answer check")
V = ns.validate_answer
check("a valid answer passes", V(ans("subject", -60, "negative")) == {"relevance": "subject", "score": -60, "label": "negative"})
check("score out of range is invalid", V(ans("subject", 150, "positive")) is None and V(ans("subject", -101, "negative")) is None)
check("positive with a score below 0 is invalid", V(ans("subject", -5, "positive")) is None)
check("negative with a score above 0 is invalid", V(ans("subject", 5, "negative")) is None)
check("neutral beyond +-30 is invalid, within is valid", V(ans("subject", 31, "neutral")) is None and V(ans("subject", -30, "neutral")) is not None)
check("not JSON / wrong fields / bool score / fractional score are invalid",
      V("not json") is None and V('{"relevance": "subject", "label": "neutral"}') is None
      and V('{"relevance": "subject", "score": true, "label": "positive"}') is None and V(ans("subject", 40.5, "positive")) is None
      and V(ans("about", 10, "positive")) is None)
check("a whole-number float (40.0) is accepted as 40", V(ans("subject", 40.0, "positive"))["score"] == 40)
check("N7: list headlines are recognised case-insensitively", ns.is_list_headline("Top Stocks To Watch today: HDFC Bank, Tata Group")
      and ns.is_list_headline("Buzzing stocks: Infosys, TCS") and not ns.is_list_headline("TCS wins a large contract"))

print("--- Part B: the scorer (fake Groq)")
body = "X" * 1000 + "Y" * 500 + " SECRET-TAIL"
sc, cl = scorer_with(lambda m, p: ans("subject", 50, "positive"))
r = sc.score("TCS", "Tata Consultancy Services", "TCS wins a large contract", body)
up = cl.calls[0]["messages"][1]["content"]
check("N5: the request carries only company, symbol, headline and at most 1,200 body characters",
      r.status == "ok" and up == ns.build_user_prompt("TCS", "Tata Consultancy Services", "TCS wins a large contract", body)
      and "SECRET-TAIL" not in up and up.count("X") + up.count("Y") == 1200
      and [ln.split(":")[0] for ln in up.splitlines()] == ["Company", "Symbol", "Headline", "Story start"])
check("N4: the first model is openai/gpt-oss-120b, JSON answer asked for",
      cl.calls[0]["model"] == "openai/gpt-oss-120b" and cl.calls[0]["response_format"] == {"type": "json_object"} and r.model == "openai/gpt-oss-120b")
check("N5: body choice: full text, else summary, else headline alone",
      ns.choose_body("full", "sum") == "full" and ns.choose_body(None, "sum") == "sum" and ns.choose_body("  ", None) == "")

sc, cl = scorer_with(lambda m, p: ans("subject", -20, "positive") if m.endswith("120b") else ans("subject", -20, "negative"))
r = sc.score("TCS", "TCS", "h", "b")
check("N6: a label that disagrees with the score is rejected and sent to the fallback model once",
      r.status == "ok" and r.label == "negative" and r.model == "openai/gpt-oss-20b" and [c["model"] for c in cl.calls] == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"])
sc, cl = scorer_with(lambda m, p: ans("subject", 150, "positive") if m.endswith("120b") else ans("subject", 90, "positive"))
r = sc.score("TCS", "TCS", "h", "b")
check("N6: a score outside -100..100 is rejected and sent to the fallback model", r.status == "ok" and r.score == 90 and len(cl.calls) == 2)
sc, cl = scorer_with(lambda m, p: "nonsense")
r = sc.score("TCS", "TCS", "h", "b")
check("N6: both answers invalid -> 'invalid', exactly two calls (the fallback once)", r.status == "invalid" and len(cl.calls) == 2)
sc, cl = scorer_with(lambda m, p: TimeoutError("slow") if m.endswith("120b") else ans("mentioned", 0, "neutral"))
r = sc.score("TCS", "TCS", "h", "b")
check("N4: an error or timeout on the first model falls back", r.status == "ok" and r.relevance == "mentioned" and r.model == "openai/gpt-oss-20b")
sc, cl = scorer_with(lambda m, p: ans("subject", 10, "neutral"))
r = sc.score("HDFCBANK", "HDFC Bank", "Top stocks to watch today: HDFC Bank, Tata Group", "")
check("N7: 'Top stocks to watch today: HDFC Bank, Tata Group' is stored as mentioned even when the model says subject", r.relevance == "mentioned")
check("N7: the prompt tells the model the same", "never the subject" in ns.SYSTEM_PROMPT and "stocks to watch" in ns.SYSTEM_PROMPT)

sc, cl = scorer_with(lambda m, p: RateLimitError("429"))
r = sc.score("TCS", "TCS", "h", "b")
n_calls = len(cl.calls)
r2 = sc.score("INFY", "Infosys", "h", "b")
check("N11: both models answering 429 in the same minute -> rate_limited, and no further sentiment call this run",
      r.status == "rate_limited" and sc.limiter.stopped and n_calls == 2 and r2.status == "rate_limited" and len(cl.calls) == 2)

clock = {"t": 100.0}
sleeps = []


def fake_sleep(d):
    sleeps.append(round(d, 6))
    clock["t"] += d


lim = ns.SentimentLimiter(interval=1.5, clock=lambda: clock["t"], sleep=fake_sleep)
lim.wait(); lim.wait(); clock["t"] += 0.5; lim.wait()
check("N11: at most one call per 1.5 s (second call waits 1.5 s, a third 0.5 s later waits 1.0 s)", sleeps == [1.5, 1.0])
os.environ["SENTIMENT_MIN_INTERVAL_S"] = "2.5"
check("N11: SENTIMENT_MIN_INTERVAL_S sets the interval; default 1.5", ns.SentimentLimiter().interval == 2.5)
os.environ.pop("SENTIMENT_MIN_INTERVAL_S")
check("defaults: SENTIMENT_AI_ENABLED off, SENTIMENT_RETRY_PER_RUN 50, NEWS_ROW_PER_STOCK off, version ai-1",
      ns.ai_enabled() is False and ns.retry_per_run() == 50 and ns.row_per_stock() is False and ns.SENTIMENT_VERSION == "ai-1" and ns.SentimentLimiter().interval == 1.5)
check("columns_for: subject sets all five; not_relevant keeps score and label NULL",
      ns.columns_for(ns.ScoreResult("ok", "subject", -40, "negative", "m"), NOW) == {"relevance": "subject", "sentiment_score": -40, "sentiment_label": "negative", "sentiment_version": "ai-1", "sentiment_scored_at": NOW}
      and ns.columns_for(ns.ScoreResult("ok", "not_relevant", 5, "neutral", "m"), NOW)["sentiment_score"] is None)

# ====================================================================================== ingestion (N8, N9) and dedup
print("--- ingestion: the AI scorer behind SENTIMENT_AI_ENABLED")
bpmod.httpx = SimpleNamespace(get=lambda *a, **k: SimpleNamespace(status_code=404, text=""))
bpmod.trafilatura = SimpleNamespace(extract=lambda *a, **k: None)


def ingest_responder(kind, sql, *a):
    return None   # nothing stored yet


def make_bp(answer=None):
    sess = RSession(ingest_responder)
    bp = bpmod.BatchProcessor(sess)
    bp.score_sentiment = lambda s, n, t: 0.33
    if answer is not None:
        bp._news_scorer, client = scorer_with(answer)
        bp._client = client
    return bp, sess


ITEM = {"headline": "TCS wins a large contract", "url": "/news/tcs-1", "summary": "Tata Consultancy Services signed a deal.", "date": "2026-12-26T09:00:00"}
os.environ["SENTIMENT_AI_ENABLED"] = "true"
bp, sess = make_bp(lambda m, p: ans("subject", 60, "positive"))
code = bp._ingest_news_item("TCS", "Tata Consultancy Services", ITEM, NOW)
ins = [w for w in sess.writes if "INSERT INTO stock_news" in w[1]]
check("N8: a subject answer is stored with all five columns set and polarity = score/100",
      code == "inserted" and len(ins) == 1 and ins[0][2]["relevance"] == "subject" and ins[0][2]["sentiment_score"] == 60
      and ins[0][2]["sentiment_label"] == "positive" and ins[0][2]["sentiment_version"] == "ai-1" and ins[0][2]["sentiment_scored_at"] is not None
      and ins[0][2]["polarity"] == 0.6)
check("the insert has no conflict target (works with the source_url index now and the (url, symbol) index later)",
      "ON CONFLICT DO NOTHING" in ins[0][1] and "ON CONFLICT (" not in ins[0][1])
dedup_sql = [s_ for k, s_ in sess.log if k == "first" and "FROM stock_news" in s_][0]
check("phase 1 (NEWS_ROW_PER_STOCK off): the duplicate check is by source_url only, as today",
      "stock_news.source_url = 'https://www.livemint.com/news/tcs-1'" in dedup_sql and "stock_news.stock_symbol" not in dedup_sql)
os.environ["NEWS_ROW_PER_STOCK"] = "true"
bp, sess = make_bp(lambda m, p: ans("subject", 60, "positive"))
bp._ingest_news_item("TCS", "Tata Consultancy Services", ITEM, NOW)
dedup_sql = [s_ for k, s_ in sess.log if k == "first" and "FROM stock_news" in s_][0]
check("phase 2 (NEWS_ROW_PER_STOCK on): the duplicate check is by (source_url, stock_symbol), so a second stock gets its own row",
      "stock_news.source_url = 'https://www.livemint.com/news/tcs-1'" in dedup_sql and "stock_news.stock_symbol = 'TCS'" in dedup_sql)
os.environ.pop("NEWS_ROW_PER_STOCK")

bp, sess = make_bp(lambda m, p: ans("not_relevant", 0, "neutral"))
code = bp._ingest_news_item("TCS", "Tata Consultancy Services", ITEM, NOW)
check("N8: a not_relevant answer for a NEW article stores nothing", code == "ai_not_relevant" and not sess.writes)
bp, sess = make_bp(lambda m, p: "garbage")
code = bp._ingest_news_item("TCS", "Tata Consultancy Services", ITEM, NOW)
ins = [w for w in sess.writes if "INSERT INTO stock_news" in w[1]]
check("N8: both models fail -> the article is still stored, the five columns NULL (shown, no label, not counted)",
      code == "inserted_unscored" and len(ins) == 1 and all(ins[0][2][c] is None for c in ns.EMPTY_COLUMNS) and ins[0][2]["headline"] == ITEM["headline"])
bp, sess = make_bp(lambda m, p: ans("subject", 60, "positive"))
up = bp._client
bp._ingest_news_item("TCS", "Tata Consultancy Services", {**ITEM, "summary": "Z" * 3000}, NOW)
check("N5 in the batch: the request body is the summary cut to 1,200 characters when there is no full text",
      bp._client.calls[0]["messages"][1]["content"].count("Z") == 1200)
os.environ.pop("SENTIMENT_AI_ENABLED")
bp, sess = make_bp(lambda m, p: (_ for _ in ()).throw(AssertionError("AI must not be called")))
code = bp._ingest_news_item("TCS", "Tata Consultancy Services", ITEM, NOW)
ins = [w for w in sess.writes if "INSERT INTO stock_news" in w[1]]
check("N9: with the switch off the old scorer runs, no AI call, and the five columns stay NULL",
      code == "inserted" and not bp._client.calls and ins[0][2]["polarity"] == 0.33 and all(ins[0][2][c] is None for c in ns.EMPTY_COLUMNS))

# ====================================================================================== retries (N10)
print("--- retries in the daily job (N10)")
RETRY_ROWS = [(11, "TCS", "TCS wins", None, "summary", "Tata Consultancy Services"), (12, "INFY", "Infosys probe", "full", None, None),
              (13, "SBIN", "Banks strike", None, None, "State Bank of India")]


def retry_responder(kind, sql, *a):
    if kind == "all" and "FROM stock_news" in sql:
        return list(RETRY_ROWS)
    return None


sess = RSession(retry_responder)
bp = bpmod.BatchProcessor(sess)
stats = bp.retry_unscored_news(now=NOW)
check("N10: with the switch off the retry makes no query and no call", stats["examined"] == 0 and not sess.log)
os.environ["SENTIMENT_AI_ENABLED"] = "1"
sess = RSession(retry_responder)
bp = bpmod.BatchProcessor(sess)
answers = iter([ans("subject", -70, "negative"), ans("not_relevant", 0, "neutral"), "bad", "bad"])
bp._news_scorer, cl = scorer_with(lambda m, p: next(answers))
stats = bp.retry_unscored_news(now=NOW)
sel = [s_ for k, s_ in sess.log if k == "all"][0]
check("N10: picks rows of the last 30 days with sentiment_version NULL, oldest first, at most SENTIMENT_RETRY_PER_RUN (50)",
      "stock_news.sentiment_version IS NULL" in sel and "stock_news.article_date >= '2026-11-27" in sel
      and "ORDER BY stock_news.article_date ASC" in sel and "LIMIT 50" in sel)
ups = [w for w in sess.writes if w[0] == "update"]
check("N10: a scored row is updated (keyed, still-NULL guard), a not_relevant row keeps its row marked not_relevant, an invalid row stays NULL",
      stats == {"examined": 3, "scored": 1, "not_relevant": 1, "unscored": 1, "rate_limited": 0} and len(ups) == 2
      and "stock_news.id = 11" in ups[0][1] and "stock_news.sentiment_version IS NULL" in ups[0][1] and ups[0][2]["sentiment_label"] == "negative"
      and ups[1][2]["relevance"] == "not_relevant" and sess.commits == 2)
check("N10: the retry is wired into Job B and the combined run, after the queue drain and before the stock loop",
      "retry_unscored_news(processor)" in open(os.path.join(HERE, "services", "batch_jobs.py"), encoding="utf-8").read()
      and "retry_unscored_news(processor)" in open(os.path.join(HERE, "scripts", "run_daily_batch.py"), encoding="utf-8").read())
sess = RSession(retry_responder)
bp = bpmod.BatchProcessor(sess)
bp._news_scorer, cl = scorer_with(lambda m, p: RateLimitError("429"))
stats = bp.retry_unscored_news(now=NOW)
check("N11: a rate-limit stop ends the retry pass at once, nothing written", stats["rate_limited"] == 1 and stats["examined"] == 1 and not sess.writes)
os.environ.pop("SENTIMENT_AI_ENABLED")

# ====================================================================================== Part C: re-score script
print("--- Part C: scripts/rescore_news_sentiment.py")
from scripts import rescore_news_sentiment as rs  # noqa: E402

STORE = {}


def reset_store():
    STORE.clear()
    for i, (sym, h) in enumerate([("TCS", "TCS wins"), ("INFY", "Infosys probe"), ("SBIN", "Bank strike"), ("HDFCBANK", "Top stocks to watch: HDFC Bank")], start=101):
        STORE[i] = {"id": i, "symbol": sym, "headline": h, "version": None, "label": None}


def rs_responder(kind, sql, *a):
    if kind == "all" and "FROM stock_news" in sql:
        ids = None
        m = re.search(r"stock_news\.id IN \(([^)]*)\)", sql)
        if m:
            ids = {int(x) for x in m.group(1).split(",")}
        out = []
        for i, r in sorted(STORE.items()):
            if ids is not None and i not in ids:
                continue
            if "sentiment_version IS NULL OR" in sql and r["version"] == ns.SENTIMENT_VERSION:
                continue
            out.append((i, r["symbol"], r["headline"], None, None, None))
        m = re.search(r"LIMIT (\d+)", sql)
        return out[:int(m.group(1))] if m else out
    if kind == "update":
        i = int(re.search(r"stock_news\.id = (\d+)", sql).group(1))
        STORE[i]["version"], STORE[i]["label"] = a[0]["sentiment_version"], a[0]["sentiment_label"]
    return None


LABEL_FOR = {"TCS wins": ans("subject", 50, "positive"), "Infosys probe": ans("subject", -60, "negative"),
             "Bank strike": ans("subject", -80, "negative"), "Top stocks to watch: HDFC Bank": ans("subject", 0, "neutral")}


def run_script(argv, scorer=None, sessions=None):
    sess = RSession(rs_responder)
    if sessions is not None:
        sessions.append(sess)
    sc = scorer or scorer_with(lambda m, p: LABEL_FOR[p.split("Headline: ")[1].splitlines()[0]])[0]
    lines = []
    code = rs.run(argv, session_factory=lambda: sess, scorer=sc, out=lines.append)
    return code, lines, sess


tmp = tempfile.mkdtemp()
out_csv = os.path.join(tmp, "dry.csv")
reset_store()
code, lines, sess = run_script(["--out", out_csv])
with open(out_csv, encoding="utf-8") as f:
    dry_rows = list(csv.DictReader(f))
check("dry run (default): no database write and no commit; the answers go to the CSV",
      code == 0 and not sess.writes and sess.commits == 0 and len(dry_rows) == 4 and all(r["version"] is None for r in STORE.values()))
check("the final line has counts and the label split; the list headline is 'mentioned'",
      "scored=4 subject=3 mentioned=1 not_relevant=0 invalid=0 failed=0" in lines[0] and "positive=1 neutral=1 negative=2" in lines[0])
code, lines, sess = run_script(["--out", out_csv])
check("a second dry run skips ids already in its output file (resumable)", "scored=0" in lines[0] and "skipped_already_done=4" in lines[0])
reset_store()
code, lines, sess = run_script(["--apply", "--batch-size", "3"])
check("--apply writes the five columns, one commit per batch (4 rows, batch 3 -> 2 commits)",
      code == 0 and sum(1 for w in sess.writes if w[0] == "update") == 4 and sess.commits == 2 and all(r["version"] == "ai-1" for r in STORE.values()))
check("--apply updates only rows not yet at the current version (guard in the UPDATE)",
      all("sentiment_version IS NULL OR stock_news.sentiment_version != 'ai-1'" in w[1] for w in sess.writes if w[0] == "update"))
code, lines, sess = run_script(["--apply"])
check("idempotent: a second --apply run scores 0 rows", code == 0 and "scored=0" in lines[0] and not sess.writes)
code, lines, sess = run_script(["--apply", "--force", "--limit", "1"])
check("--force re-scores rows already at the version; --limit caps the rows", "scored=1" in lines[0])

reset_store()
calls = {"n": 0}


def limited(m, p):
    calls["n"] += 1
    return RateLimitError("429") if calls["n"] > 2 else LABEL_FOR[p.split("Headline: ")[1].splitlines()[0]]


sc_lim = scorer_with(limited)[0]
code, lines, sess = run_script(["--apply"], scorer=sc_lim)
check("both models 429 -> exit code 2 and 'Rate limited, run again later'; the rows done so far are committed",
      code == 2 and lines[-1] == "Rate limited, run again later" and sum(1 for r in STORE.values() if r["version"]) == 2 and sess.commits == 1)
code, lines, sess = run_script(["--apply"])
check("after the stop, a re-run continues from the remaining rows", code == 0 and "scored=2" in lines[0] and all(r["version"] for r in STORE.values()))

ids_txt = os.path.join(tmp, "ids.txt")
with open(ids_txt, "w", encoding="utf-8") as f:
    f.write("102\n104\n\nx\n")
check("--ids-file reads one id per line", rs.read_ids(ids_txt) == [102, 104])
sample = os.path.join(HERE, "..", "..", "research", "news-sentiment-validation", "sample.csv")
if os.path.exists(sample):
    ids = rs.read_ids(sample)
    check("--ids-file reads the hand-labelled sample CSV's id column (100 ids)", len(ids) == 100 and all(isinstance(i, int) for i in ids))
else:
    print("[SKIP] research/news-sentiment-validation/sample.csv not present")
reset_store()
code, lines, sess = run_script(["--ids-file", ids_txt, "--out", os.path.join(tmp, "ids.csv")])
check("--ids-file limits the run to those ids", "scored=2" in lines[0] and "stock_news.id IN (102, 104)" in [s_ for k, s_ in sess.log if k == "all"][0])

print("--- Part D helper: --compare-csv")
cmp_csv = os.path.join(tmp, "labels.csv")
with open(cmp_csv, "w", encoding="utf-8", newline="") as f:
    w = csv.writer(f)
    w.writerow(["id", "symbol", "group", "label", "relevance", "clearly_negative"])
    w.writerow([101, "TCS", "random", "positive", "subject", "no"])
    w.writerow([102, "INFY", "random", "negative", "subject", "yes"])
    w.writerow([103, "SBIN", "bad_word", "negative", "subject", "yes"])
    w.writerow([104, "HDFCBANK", "list", "neutral", "mentioned", "no"])
reset_store()
cmp_out = os.path.join(tmp, "cmp.csv")
code, lines, sess = run_script(["--compare-csv", cmp_csv, "--out", cmp_out])
text = "\n".join(lines)
check("compare: a dry run (no database write) over the sample's ids", code == 0 and not sess.writes and "stock_news.id IN (101, 102, 103, 104)" in [s_ for k, s_ in sess.log if k == "all"][0])
check("compare: prints the label and relevance confusion matrices and the agreement",
      "Label confusion" in text and "Relevance confusion" in text and "Label agreement: 4 of 4 = 100.0%" in text and "GATE" in text and "overall: PASS" in text)
LABEL_FOR["Bank strike"] = ans("subject", 40, "positive")
reset_store()
code, lines, sess = run_script(["--compare-csv", cmp_csv, "--out", os.path.join(tmp, "cmp2.csv")])
text = "\n".join(lines)
check("compare: a clearly negative story labelled positive is listed by id and fails gate (b)",
      "Clearly negative stories labelled positive: 1 -> id 103 (SBIN)" in text and "(b) no clearly negative story labelled positive: FAIL" in text and "overall: FAIL" in text)
check("compare: agreement 3 of 4 = 75.0% meets gate (a) (at least 75%)", "Label agreement: 3 of 4 = 75.0%" in text and "agreement >= 75%: PASS" in text)
code2, lines2, sess2 = run_script(["--compare-csv", cmp_csv, "--out", os.path.join(tmp, "cmp2.csv")],
                                  scorer=scorer_with(lambda m, p: (_ for _ in ()).throw(AssertionError("no second call")))[0])
check("compare: answers already in --out are reused (no second model call) and the report is the same",
      code2 == 0 and "scored=0" in lines2[0] and "Label agreement: 3 of 4 = 75.0%" in "\n".join(lines2))
try:
    with redirect_stdout(io.StringIO()):
        rs.parse_args(["--compare-csv", cmp_csv, "--apply"])
    bad = False
except SystemExit:
    bad = True
check("compare is always a dry run: --compare-csv with --apply is refused", bad)
LABEL_FOR["Bank strike"] = ans("subject", -80, "negative")

# ====================================================================================== feed endpoints (N18, N19)
print("--- feed endpoints")
import routers.sentiment as feed  # noqa: E402


def art(i, sym, url, rel=None, label=None, days=0):
    return SimpleNamespace(id=i, stock_symbol=sym, article_date=NOW - timedelta(days=days), polarity=0.9, source_url=url, headline=f"h{i}",
                           sentiment_label=label, relevance=rel, sentiment_version=(ns.SENTIMENT_VERSION if rel else None), full_text="FULL", summary="SUM")


ROWS = [art(1, "SBIN", "u1", "subject", "negative"), art(2, "PNB", "u1", "subject", "negative"), art(3, "TCS", "u2", None, None, 1)]


def feed_responder(kind, sql, *a):
    if kind == "all" and "stock_news.source_url IN" in sql:
        return [("u1", "BANKBARODA"), ("u1", "CANBK"), ("u1", "PNB"), ("u1", "SBIN"), ("u1", "UNIONBANK")]
    if kind == "all" and "FROM stock_news" in sql:
        return list(ROWS)
    if kind == "all" and "FROM portfolio_holdings" in sql:
        return [SimpleNamespace(stock_symbol="TCS"), SimpleNamespace(stock_symbol="SBIN")]
    if kind == "scalar" and "max(stock_news.article_date)" in sql:
        return NOW - timedelta(days=26)
    return None


sess = RSession(feed_responder)
items = feed.get_market_sentiment(sess)
msql = [s_ for k, s_ in sess.log if k == "all"][0]
check("market: subject and not-yet-scored rows only (mentioned and not_relevant never), newest first",
      "stock_news.relevance IS NULL OR stock_news.relevance = 'subject'" in msql and "ORDER BY stock_news.article_date DESC" in msql)
check("market: each story once (deduplicated by source_url)", [i["source_url"] for i in items] == ["u1", "u2"])
check("market: other_symbols lists other subject stocks of the story, at most 2, never the row's own",
      items[0]["other_symbols"] == ["BANKBARODA", "CANBK"] and items[1]["other_symbols"] == [])
check("list items carry sentiment_label and relevance, keep polarity, and never full_text or summary",
      set(items[0]) == {"id", "stock_symbol", "article_date", "polarity", "source_url", "headline", "sentiment_label", "relevance", "other_symbols"}
      and items[1]["sentiment_label"] is None)

_m = feed._item(art(90, "SBIN", "u90", rel="mentioned", label="positive"))
_s = feed._item(art(91, "SBIN", "u91", rel="subject", label="positive"))
_o = art(92, "SBIN", "u92", rel="subject", label="positive"); _o.sentiment_version = "ai-0"
check("Option A: a mentioned row is sent with no label; a subject row at the current version keeps it; an older version has none",
      _m["sentiment_label"] is None and _m["relevance"] == "mentioned" and _s["sentiment_label"] == "positive"
      and feed._item(_o)["sentiment_label"] is None)

feed.resolve_symbol_with_candidates = lambda db, q: {"status": "EXACT", "symbol": "SBIN"} if q.upper() in ("SBI", "SBIN") else {"status": "NOT_FOUND"}
sess = RSession(feed_responder)
items = feed.search_sentiment(q="sbi", db=sess)
ssql = [s_ for k, s_ in sess.log if k == "all"][0]
check("search that resolves to a symbol: that stock's subject, mentioned and not-yet-scored rows (never not_relevant)",
      "stock_news.stock_symbol IN ('SBIN')" in ssql and "stock_news.relevance IN ('subject', 'mentioned')" in ssql and "ilike" not in ssql.lower())
sess = RSession(feed_responder)
items = feed.search_sentiment(q="bank", db=sess)
ssql = [s_ for k, s_ in sess.log if k == "all"][0]
check("keyword search: matches symbol/URL text as before, hides not_relevant, once per story",
      "ilike" in ssql.lower() and "stock_news.relevance != 'not_relevant'" in ssql and [i["source_url"] for i in items] == ["u1", "u2"])
sess = RSession(feed_responder)
items = feed.get_portfolio_sentiment("user-a", sess)
psql = [s_ for k, s_ in sess.log if k == "all" and "FROM stock_news" in s_][0]
check("portfolio: per held stock rows (one per story and stock), subject + mentioned + not-yet-scored",
      re.search(r"stock_news\.stock_symbol IN \('(SBIN|TCS)', '(SBIN|TCS)'\)", psql) is not None and "'mentioned'" in psql
      and [(i["stock_symbol"], i["source_url"]) for i in items] == [("SBIN", "u1"), ("PNB", "u1"), ("TCS", "u2")])

feed._freshness_cache.update({"at": None, "value": None})
sess = RSession(feed_responder)
out = feed.get_freshness(sess)
fsql = [s_ for k, s_ in sess.log if k == "scalar"][0]
check("freshness: one max(article_date) over subject and not-yet-scored rows",
      out == {"newest_article_date": NOW - timedelta(days=26)} and "max(stock_news.article_date)" in fsql
      and "stock_news.relevance IS NULL OR stock_news.relevance = 'subject'" in fsql)
sess2 = RSession(feed_responder)
out2 = feed.get_freshness(sess2)
check("freshness: kept in server memory for 10 minutes (no second query)", out2 == out and not sess2.log)
from services.etag import wanted  # noqa: E402
check("freshness is under the weak-ETag read prefixes", wanted("/sentiment-feed/freshness"))
from main import app  # noqa: E402
paths = {(r.path, tuple(sorted(getattr(r, "methods", []) or []))) for r in app.routes}
check("GET /sentiment-feed/freshness is registered on the app", ("/sentiment-feed/freshness", ("GET",)) in paths)


def article_responder(target):
    def resp(kind, sql, *a):
        if kind == "first" and "FROM stock_news" in sql:
            return target
        if kind == "all" and "FROM stock_news" in sql:
            return [("SBIN", "subject"), ("PNB", "subject"), ("HDFCBANK", "mentioned"), ("ICICIBANK", "mentioned")]
        return None
    return resp


d = feed.get_article_detail(1, RSession(article_responder(art(1, "SBIN", "u1", "subject", "negative"))))
check("article: adds sentiment_label, relevance, also_mentioned (mentioned rows) and other_symbols (other subject rows)",
      d["sentiment_label"] == "negative" and d["relevance"] == "subject" and d["also_mentioned"] == ["HDFCBANK", "ICICIBANK"]
      and d["other_symbols"] == ["PNB"] and d["full_text"] == "FULL")
try:
    feed.get_article_detail(9, RSession(article_responder(art(9, "SBIN", "u9", "not_relevant"))))
    code404 = None
except HTTPException as e:
    code404 = e.status_code
check("article: a not_relevant row is 404", code404 == 404)

# ====================================================================================== readers (N3)
print("--- readers move to sentiment_label (N3)")
from agent.tools import sentiment_label_word  # noqa: E402
check("Ask AI tone: positive/neutral/negative map to the words; no label is 'Unscored' (the chip says unknown)",
      [sentiment_label_word(x) for x in ("positive", "neutral", "negative", None, "")] == ["Positive", "Neutral", "Negative", "Unscored", "Unscored"])
repo_src = open(os.path.join(HERE, "agent", "repo.py"), encoding="utf-8").read()
check("Ask AI repository reads sentiment_label (not polarity) and hides not_relevant rows",
      "N.sentiment_label" in repo_src and 'N.relevance != "not_relevant"' in repo_src and "N.polarity" not in repo_src)
tools_src = inspect.getsource(__import__("agent.tools", fromlist=["tool_news"]).tool_news)
check("Ask AI news tool uses the label, not polarity", "sentiment_label_word(r.get(\"label\"))" in tools_src and "polarity" not in tools_src)
from services import tools as old_tools  # noqa: E402
old_tools.resolve_symbol = lambda db, s: s.upper()


def old_responder(kind, sql, *a):
    if kind == "all" and "FROM stock_news" in sql:
        return [art(1, "TCS", "u1", "subject", "negative"), art(2, "TCS", "u2", None, None)]
    return None


sess = RSession(old_responder)
res = asyncio.new_event_loop().run_until_complete(old_tools.tool_news_sentiment(sess, "tcs"))
osql = [s_ for k, s_ in sess.log if k == "all"][0]
check("old chatbot news tool: tone from sentiment_label ('Not rated' when none), not_relevant hidden",
      [a["sentiment"] for a in res["recent_news_articles"]] == ["Negative", "Not rated"] and "stock_news.relevance != 'not_relevant'" in osql)

# ====================================================================================== model and DDL
print("--- model and DDL")
cols = models.StockNews.__table__.c
check("StockNews has the five new nullable columns",
      all(c in cols and cols[c].nullable for c in ("relevance", "sentiment_score", "sentiment_label", "sentiment_version", "sentiment_scored_at")))
check("phase 1 keeps source_url unique (production code on main inserts with ON CONFLICT (source_url))", cols["source_url"].unique is True)
ddl = open(os.path.join(HERE, "migrations_manual", "2026-12-27_news_sentiment_fix.sql"), encoding="utf-8").read()
ddl_code = "\n".join(ln for ln in ddl.splitlines() if not ln.strip().startswith("--"))
check("phase-1 DDL is additive: ADD COLUMN IF NOT EXISTS x5, guarded CHECK constraints, no DROP, no change to the source_url index",
      ddl_code.count("ADD COLUMN IF NOT EXISTS") == 5 and "DROP" not in ddl_code.upper() and "ix_stock_news_source_url" not in ddl_code
      and ddl_code.count("IF NOT EXISTS (SELECT 1 FROM pg_constraint") == 3 and "UNIQUE" not in ddl_code.upper())
ddl2 = open(os.path.join(HERE, "migrations_manual", "2026-12-27_news_sentiment_fix_phase2.sql"), encoding="utf-8").read()
check("phase-2 DDL (the (source_url, stock_symbol) key) is a separate file that says not to apply it while main inserts with ON CONFLICT (source_url)",
      "DO NOT APPLY" in ddl2 and "stock_news_url_symbol_uq ON stock_news (source_url, stock_symbol)" in ddl2)

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f_ in failures:
        print("  - " + f_)
    sys.exit(1)
print("ALL CHECKS PASSED")
