"""Pure rules for IndianAPI news articles, shared by the daily batch (stock_news ingestion), the queue drain and the
Ask AI live news client, so one definition decides what a relevant, new article is.

No imports beyond the standard library: safe to import anywhere (the batch module needs compiled libraries that are
not available on every machine, this one does not).
"""

# IndianAPI's recentNews feed mixes generic market-wide wraps (index commentary, multi-stock listicles) with genuine
# company-specific articles. They are not about THIS stock, so they are excluded before a sentiment call is spent.
MARKET_WRAP_PREFIXES = (
    "sensex", "nifty", "gift nifty", "stock market today",
    "breakout stocks to buy or sell", "stocks to buy today",
)

# IndianAPI only ever returns a relative path; every sample observed resolved against Livemint.
ARTICLE_URL_BASE = "https://www.livemint.com"


def is_generic_market_wrap(headline: str) -> bool:
    h = (headline or "").strip().lower()
    return any(h.startswith(p) for p in MARKET_WRAP_PREFIXES)


def resolve_article_url(url: str) -> str:
    url = (url or "").strip()
    return url if url.startswith("http") else f"{ARTICLE_URL_BASE}{url}"
