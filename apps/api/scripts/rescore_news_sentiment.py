"""One-off re-score of stored stock_news rows with the AI scorer (spec/capabilities/sentiment-feed.md Part C and D).
Run by hand, never from the cron.

    cd apps/api && venv/Scripts/python.exe -m scripts.rescore_news_sentiment [options]

Default is a DRY RUN: reads rows, calls the models, writes the answers to a local CSV (--out, default
rescore_dry_run.csv) and makes no database write. A dry run skips ids already in its output file, so it resumes.

  --apply              write the five columns (relevance, sentiment_score, sentiment_label, sentiment_version,
                       sentiment_scored_at); one commit per --batch-size rows; rows already at the current
                       SENTIMENT_VERSION are skipped unless --force, so a re-run continues where it stopped
  --batch-size N       default 50
  --limit N            at most N rows
  --since YYYY-MM-DD   only rows with article_date on or after this day
  --ids-file PATH      only these ids: a CSV with an `id` column (e.g. research/news-sentiment-validation/sample.csv)
                       or one id per line
  --compare-csv PATH   validation (Part D, N12-N13): a DRY RUN over the ids of this hand-labelled CSV (columns id,
                       label, relevance, clearly_negative), then prints the label and relevance confusion matrices, the
                       label agreement and every clearly_negative=yes row the model labelled positive. Never writes the
                       database. Answers already in --out are reused (no second model call).
  --force              with --apply: also re-score rows already at the current version

Exit codes: 0 done; 2 "Rate limited, run again later" (both models answered 429; re-run to continue); 1 bad arguments.
Any other failure on one row is logged by id and the run continues. Logs carry row ids and symbols only, never text.
"""
import argparse
import csv
import logging
import os
import sys
from collections import Counter
from datetime import datetime, timezone

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from services import news_sentiment as ns  # noqa: E402

logger = logging.getLogger("rescore_news_sentiment")

OUT_FIELDS = ["id", "symbol", "status", "relevance", "score", "label", "model"]
LABELS = ns.LABEL_VALUES
RELEVANCES = ns.RELEVANCE_VALUES
GATE_AGREEMENT = 0.75


def parse_args(argv):
    p = argparse.ArgumentParser(description="Re-score stored news with the AI scorer (dry run by default).")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--out", default="rescore_dry_run.csv")
    p.add_argument("--batch-size", type=int, default=50)
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--since", default=None)
    p.add_argument("--ids-file", default=None)
    p.add_argument("--compare-csv", default=None)
    p.add_argument("--force", action="store_true")
    a = p.parse_args(argv)
    if a.compare_csv and a.apply:
        p.error("--compare-csv is always a dry run; do not combine it with --apply")
    if a.batch_size <= 0:
        p.error("--batch-size must be positive")
    if a.since:
        try:
            a.since = datetime.strptime(a.since, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            p.error("--since must be YYYY-MM-DD")
    return a


def read_ids(path):
    """A CSV with an `id` column, or one id per line. Blank lines and non-numbers are ignored."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        text = f.read()
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []
    header = [h.strip().lower() for h in lines[0].split(",")]
    ids = []
    if "id" in header:
        for row in csv.DictReader(text.splitlines()):
            v = (row.get("id") or row.get("ID") or "").strip()
            if v.isdigit():
                ids.append(int(v))
    else:
        for ln in lines:
            v = ln.split(",")[0].strip()
            if v.isdigit():
                ids.append(int(v))
    return list(dict.fromkeys(ids))


def read_labels(path):
    """The hand-labelled sample: {id: {label, relevance, clearly_negative, symbol}}."""
    out = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            v = (row.get("id") or "").strip()
            if not v.isdigit():
                continue
            out[int(v)] = {"label": (row.get("label") or "").strip().lower(),
                           "relevance": (row.get("relevance") or "").strip().lower(),
                           "clearly_negative": (row.get("clearly_negative") or "").strip().lower() in ("yes", "y", "true", "1"),
                           "symbol": (row.get("symbol") or "").strip()}
    return out


def read_out(path):
    """Answers already in the dry-run output: {id: row dict}."""
    if not os.path.exists(path):
        return {}
    done = {}
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            v = (row.get("id") or "").strip()
            if v.isdigit():
                done[int(v)] = row
    return done


def load_rows(db, args, ids):
    import models
    N, M = models.StockNews, models.SymbolMapping
    q = (db.query(N.id, N.stock_symbol, N.headline, N.full_text, N.summary, M.company_name)
         .outerjoin(M, M.stock_symbol == N.stock_symbol))
    if ids is not None:
        q = q.filter(N.id.in_(ids))
    if args.since is not None:
        q = q.filter(N.article_date >= args.since)
    if args.apply and not args.force:
        q = q.filter((N.sentiment_version.is_(None)) | (N.sentiment_version != ns.SENTIMENT_VERSION))
    q = q.order_by(N.id.asc())
    if args.limit is not None:
        q = q.limit(args.limit)
    return q.all()


def confusion(pairs, values):
    """pairs: [(human, model)] -> printable matrix lines (rows = person, columns = model)."""
    m = Counter(pairs)
    w = max(len(v) for v in values) + 2
    lines = ["person \\ model".ljust(w + 4) + "".join(v.rjust(w) for v in values)]
    for h in values:
        lines.append(h.ljust(w + 4) + "".join(str(m[(h, mv)]).rjust(w) for mv in values))
    return lines


def compare_report(labels, answers):
    """labels: read_labels(); answers: {id: {status, relevance, label, model}}. Returns (lines, gate_passed)."""
    scored = [(i, labels[i], answers[i]) for i in labels if i in answers and answers[i].get("status") == "ok"]
    missing = [i for i in labels if i not in answers or answers[i].get("status") != "ok"]
    label_pairs = [(h["label"], a["label"]) for _, h, a in scored if h["label"] in LABELS]
    rel_pairs = [(h["relevance"], a["relevance"]) for _, h, a in scored if h["relevance"] in RELEVANCES]
    agree = sum(1 for h, m in label_pairs if h == m)
    total = len(labels)
    bad = [(i, h["symbol"] or a.get("symbol", "")) for i, h, a in scored if h["clearly_negative"] and a["label"] == "positive"]
    models_used = Counter(a.get("model") or "" for _, _, a in scored)
    pct = (agree / total * 100.0) if total else 0.0
    gate_a = total > 0 and agree >= GATE_AGREEMENT * total
    gate_b = not bad
    lines = [f"COMPARE rows_in_sample={total} scored={len(scored)} not_scored={len(missing)}"
             + (f" (ids: {', '.join(str(i) for i in missing[:20])}{' ...' if len(missing) > 20 else ''})" if missing else ""),
             "Label confusion (rows = person, columns = model):", *confusion(label_pairs, LABELS),
             f"Label agreement: {agree} of {total} = {pct:.1f}% (gate: at least {GATE_AGREEMENT * 100:.0f}% of the sample)",
             "Relevance confusion (reported, not gated):", *confusion(rel_pairs, RELEVANCES),
             f"Relevance agreement: {sum(1 for h, m in rel_pairs if h == m)} of {len(rel_pairs)}",
             f"Clearly negative stories labelled positive: {len(bad)}"
             + (" -> " + ", ".join(f"id {i} ({s})" for i, s in bad) if bad else ""),
             "Models used: " + ", ".join(f"{k or 'unknown'}={v}" for k, v in sorted(models_used.items())),
             f"GATE (a) agreement >= {GATE_AGREEMENT * 100:.0f}%: {'PASS' if gate_a else 'FAIL'}; "
             f"(b) no clearly negative story labelled positive: {'PASS' if gate_b else 'FAIL'}; "
             f"overall: {'PASS' if gate_a and gate_b else 'FAIL'} (version {ns.SENTIMENT_VERSION})"]
    return lines, gate_a and gate_b


def run(argv=None, session_factory=None, scorer=None, out=print):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if session_factory is None:
        from dotenv import load_dotenv
        load_dotenv()
        from database import SessionLocal
        session_factory = SessionLocal
    scorer = scorer or ns.NewsSentimentScorer()

    labels = read_labels(args.compare_csv) if args.compare_csv else None
    if labels is not None:
        ids = list(labels)
    elif args.ids_file:
        ids = read_ids(args.ids_file)
    else:
        ids = None
    # Resume: only answered rows are skipped; a row that failed before is tried again.
    previous = {i: r for i, r in read_out(args.out).items() if r.get("status") == "ok"} if not args.apply else {}

    counts = Counter()
    label_split = Counter()
    answers = {}
    for i, row in previous.items():
        answers[i] = row
    rate_limited = False
    db = session_factory()
    try:
        rows = load_rows(db, args, ids)
        pending = 0
        writer_file = None
        writer = None
        if not args.apply:
            new_file = not os.path.exists(args.out)
            writer_file = open(args.out, "a", encoding="utf-8", newline="")
            writer = csv.DictWriter(writer_file, fieldnames=OUT_FIELDS)
            if new_file:
                writer.writeheader()
        try:
            for row_id, symbol, headline, full_text, summary, company_name in rows:
                if not args.apply and row_id in previous:
                    counts["skipped_already_done"] += 1
                    continue
                res = scorer.score(symbol, company_name or symbol, headline or "", ns.choose_body(full_text, summary), ref=str(row_id))
                if res.status == "rate_limited":
                    rate_limited = True
                    break
                if res.status in ("invalid", "failed"):
                    counts[res.status] += 1
                    logger.warning("row %s (%s): %s", row_id, symbol, res.status)
                    if writer is not None:
                        writer.writerow({"id": row_id, "symbol": symbol, "status": res.status, "relevance": "", "score": "", "label": "", "model": ""})
                    continue
                counts["scored"] += 1
                counts[res.relevance] += 1
                if res.relevance != "not_relevant":
                    label_split[res.label] += 1
                answers[row_id] = {"status": "ok", "relevance": res.relevance, "label": res.label, "model": res.model, "symbol": symbol}
                if writer is not None:
                    writer.writerow({"id": row_id, "symbol": symbol, "status": "ok", "relevance": res.relevance,
                                     "score": res.score, "label": res.label, "model": res.model})
                    writer_file.flush()
                else:
                    import models
                    N = models.StockNews
                    q = db.query(N).filter(N.id == row_id)
                    if not args.force:
                        q = q.filter((N.sentiment_version.is_(None)) | (N.sentiment_version != ns.SENTIMENT_VERSION))
                    # Part C: a failure on one row is logged by id and the run goes on (QA 2026-12-27);
                    # the savepoint keeps the rest of the uncommitted batch.
                    try:
                        with db.begin_nested():
                            q.update(ns.columns_for(res, datetime.now(timezone.utc)), synchronize_session=False)
                    except Exception as e:  # noqa: BLE001
                        counts["failed"] += 1
                        logger.warning("row %s (%s): write failed (%s)", row_id, symbol, type(e).__name__)
                        continue
                    pending += 1
                    if pending >= args.batch_size:
                        db.commit()
                        pending = 0
            if args.apply and pending:
                db.commit()
        finally:
            if writer_file is not None:
                writer_file.close()
    except Exception:
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        raise
    finally:
        db.close()

    out(f"RESCORE mode={'apply' if args.apply else 'dry_run'} version={ns.SENTIMENT_VERSION} "
        f"scored={counts['scored']} subject={counts['subject']} mentioned={counts['mentioned']} "
        f"not_relevant={counts['not_relevant']} invalid={counts['invalid']} failed={counts['failed']} "
        f"skipped_already_done={counts['skipped_already_done']} "
        f"labels positive={label_split['positive']} neutral={label_split['neutral']} negative={label_split['negative']}")
    if labels is not None:
        lines, _ = compare_report(labels, answers)
        for ln in lines:
            out(ln)
    if rate_limited:
        out("Rate limited, run again later")
        return 2
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    sys.exit(run())
