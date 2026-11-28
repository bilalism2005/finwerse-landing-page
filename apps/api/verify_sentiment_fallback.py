"""Developer probe for the short-Sentiment fallback to medium
(spec/capabilities/daily-batch-data-refresh.md rule 12).

Run directly: `python verify_sentiment_fallback.py` from apps/api.
No DB, no network: exercises assemble_sentiment_scores() (the single place the
fallback is applied in services/batch_processor.py), the real
compute_timeframe_sentiment windows (3/15/30 days) and compute_overall_score.
"""
import inspect
from datetime import datetime, timedelta, timezone

import services.batch_processor as bpmod
from services.batch_processor import assemble_sentiment_scores
from services.scoring import compute_overall_score, compute_timeframe_sentiment

failures = []


def check(label, condition):
    print(f"[{'PASS' if condition else 'FAIL'}] {label}")
    if not condition:
        failures.append(label)


NA = "Not Available"
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def art(days_old, polarity):
    return {"title": "", "date": (NOW - timedelta(days=days_old)).isoformat(), "sentiment": {"polarity": polarity}}


# --- Case 1: only a 10-day-old article -> short takes medium's value
s = assemble_sentiment_scores([art(10, 0.6)], NOW)
own_short = compute_timeframe_sentiment([art(10, 0.6)], 3, NOW)
check("raw 3-day window has nothing for a 10-day-old article", own_short == NA)
check("10-day-old article: short == medium (not 'Not Available')", s["short"] != NA and s["short"] == s["medium"])
two = [art(10, 0.6), art(14, -0.2)]  # two articles so the 15-day and 30-day weightings differ
s2 = assemble_sentiment_scores(two, NOW)
check("two articles (10d, 14d): short == medium == the real 15-day value; long is its own, different 30-day value",
      s2["short"] == s2["medium"] == compute_timeframe_sentiment(two, 15, NOW)
      and s2["long"] == compute_timeframe_sentiment(two, 30, NOW) and s2["long"] != s2["medium"])

# --- Case 2: article within 3 days -> short is its own value (no fallback)
arts = [art(1, 0.8), art(10, -0.5)]
s = assemble_sentiment_scores(arts, NOW)
own = compute_timeframe_sentiment(arts, 3, NOW)
check("article within 3 days: short is its own 3-day value", own != NA and s["short"] == own)
check("...and it differs from medium (so it was not replaced)", s["short"] != s["medium"])

# --- Case 3: nothing within 15 days -> short, medium stay Not Available
s = assemble_sentiment_scores([], NOW)
check("no articles: short, medium, long all 'Not Available'", (s["short"], s["medium"], s["long"]) == (NA, NA, NA))

# --- Case 4: 20-day-old article -> short & medium NA, long has a value (no fallback chain)
s = assemble_sentiment_scores([art(20, 0.4)], NOW)
check("20-day-old article: short 'Not Available'", s["short"] == NA)
check("20-day-old article: medium 'Not Available' (medium never falls back to long)", s["medium"] == NA)
check("20-day-old article: long is a number", s["long"] != NA and isinstance(s["long"], float))

# --- long is never touched by the fallback
for arts_ in ([art(10, 0.6)], [art(1, 0.2)], [art(20, 0.4)], []):
    s = assemble_sentiment_scores(arts_, NOW)
    check(f"long identical to its own 30-day computation ({len(arts_)} article(s))",
          s["long"] == compute_timeframe_sentiment(arts_, 30, NOW))

# --- Overall uses the fallback at the short weight (30%), not the Tech+Safety re-weighting
tech, safety = 40.0, 70.0
s = assemble_sentiment_scores([art(10, 0.6)], NOW)
fb = s["short"]
expected = tech * 0.60 + fb * 0.30 + safety * 0.10
overall_short = compute_overall_score(tech, safety, s["short"] if s["short"] != NA else None, "short")
check("short Overall == 0.60*tech + 0.30*fallback_sentiment + 0.10*safety", abs(overall_short - expected) < 1e-9)
check("short Overall == compute_overall_score(tech, safety, medium_value, 'short')",
      abs(overall_short - compute_overall_score(tech, safety, s["medium"], "short")) < 1e-9)
reweighted = compute_overall_score(tech, safety, None, "short")
check("...and it is NOT the Technical+Safety-only re-weighting", abs(overall_short - reweighted) > 1e-6)
check("medium Overall unaffected by the fallback (uses medium at 10%)",
      abs(compute_overall_score(tech, safety, s["medium"], "medium") - (tech * 0.60 + s["medium"] * 0.10 + safety * 0.30)) < 1e-9)

# --- applied in exactly one place, before Overall and the write
src = inspect.getsource(bpmod.BatchProcessor._stage_news_safety)
check("_stage_news_safety (Job B stage, formerly inside _process_stock_impl) builds sentiment only via assemble_sentiment_scores (single call site)",
      src.count("assemble_sentiment_scores(") == 1 and "compute_timeframe_sentiment(" not in src)
check("assemble_sentiment_scores is called before Overall is computed and before the stock_scores write",
      src.index("assemble_sentiment_scores(") < src.index("compute_overall_score(") < src.index("score_record.sentiment_score_short"))

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print("  -", f)
    raise SystemExit(1)
print("ALL CHECKS PASSED")
