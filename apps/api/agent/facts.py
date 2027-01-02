"""Turn tool results into labelled facts and gaps (spec/agent.md node 10 `annotate`, first half).

A fact carries value, as-of date, source and status; a value with no status is `missing`. Labels are
plain words and never contain buy, sell, avoid or invest (checked by the verify script) because
they are printed by the safe template.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from .schema import Fact, ToolResult, gap
from .text_rules import horizon_days_to_bucket

HORIZONS = ("short", "medium", "long")
TF_NAMES = {"D": "Daily", "W": "Weekly", "M": "Monthly"}

INDICATOR_FIELDS: List[Tuple[str, str, str]] = [
    ("rsi_value", "RSI", ""), ("rsi_sma", "RSI average", ""), ("rsi_crossover", "RSI minus its average", ""),
    ("cci_value", "CCI", ""), ("cci_sma", "CCI average", ""), ("cci_crossover", "CCI minus its average", ""),
    ("macd_line", "MACD line", ""), ("macd_signal", "MACD signal line", ""), ("macd_crossover", "MACD gap (MACD line minus signal line)", ""),
]
FUNDAMENTAL_FIELDS: List[Tuple[str, str, str]] = [
    ("pe_ratio", "PE ratio", ""), ("market_cap", "Market cap", "crore"), ("sales", "Sales", "crore"), ("eps", "EPS", "Rs"),
    ("opm", "Operating profit margin", "%"), ("roce", "ROCE", "%"), ("roe", "ROE", "%"),
    ("debt_to_equity", "Debt to equity", ""), ("fii_holding_pct", "FII holding", "%"),
]


def indian_group(value: float, decimals: int) -> str:
    sign = "-" if value < 0 else ""
    s = f"{abs(value):.{decimals}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return sign + whole + ("." + frac if frac else "")


def _trim(value: float, decimals: int) -> str:
    s = f"{value:.{decimals}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def fmt(value: Any, unit: str = "") -> str:
    """Display string of a value; the form the safe template prints and the verifier substitutes."""
    if value is None:
        return "not available"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if not isinstance(value, (int, float)):
        return str(value)
    v = float(value)
    if unit == "Rs":
        return f"Rs {indian_group(v, 2)}"
    if unit == "crore":
        return f"Rs {_trim(v, 2)} crore"
    if unit == "%":
        return f"{_trim(v, 2)}%"
    if unit == "days":
        return f"{_trim(v, 1)} days"
    return _trim(v, 2 if abs(v) < 1000 else 0)


RUPEE = "\u20b9"
MINUS = "\u2212"


def rupees(value: Any) -> str:
    """A rupee amount as the app shows it: "\u20b91,286.40"."""
    return f"{RUPEE}{indian_group(float(value), 2)}"


def score_band(value: Any) -> Optional[str]:
    """Platform rule 2 colour band of a score, on the one-decimal value that is shown, the same rule the apps use (apps/mobile theme/score-band.ts):
    under 40 Red, up to 65 Amber (so 40 to 41 falls to Amber), above 65 Green. None for anything that is not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(f"{float(value):.1f}")        # the band is read on the SAME one-decimal value the user is shown (39.96 shows 40.0 and is Amber, like the apps)
    return "Red" if v < 40 else "Amber" if v <= 65 else "Green"


BAND_RANGE_TEXT = {"Red": "Red band, below 40", "Amber": "Amber band, 41-65", "Green": "Green band, 66-100"}


def score_band_text(value: Any) -> str:
    """The band in words for a score fact, e.g. 'Red band, below 40'; empty when the value is not a number."""
    b = score_band(value)
    return BAND_RANGE_TEXT[b] if b else ""


def _fid(tool: str, symbol: Optional[str], field: str, qualifier: Optional[str] = None) -> str:
    return ".".join([tool, symbol or "-", field] + ([qualifier] if qualifier else []))


def _mk(res: ToolResult, field: str, value: Any, label: str, unit: str = "", qualifier: Optional[str] = None,
        status: Optional[str] = None, as_of: Optional[str] = None, external: bool = False,
        symbol: Optional[str] = None, display: Optional[str] = None) -> Fact:
    sym = symbol if symbol is not None else res.symbol
    st = status or res.status
    if st not in ("fresh", "stale", "missing", "under_review"):
        st = "missing"
    if value is None:
        st = "missing"
    band = score_band_text(value) if "score" in field and st != "missing" else ""
    return Fact(
        id=_fid(res.tool, sym, field, qualifier), tool=res.tool, field=field, value=value,
        as_of=as_of if as_of is not None else res.as_of, source=res.source, status=st, label=label,
        unit=unit, symbol=sym, qualifier=qualifier, display=display if display is not None else fmt(value, unit), external=external, band=band)


def _score_value(raw: Any) -> Tuple[Any, Optional[str]]:
    """Scores are floats; sentiment is stored as text. 0 stays 0; 'Not Available' is missing."""
    if raw is None:
        return None, None
    if isinstance(raw, str):
        if raw.strip().lower() in ("not available", "n/a", ""):
            return "Not Available", "missing"
        try:
            return float(raw), None
        except ValueError:
            return raw, None
    return float(raw), None


def facts_for(res: ToolResult) -> List[Fact]:
    d = res.data
    out: List[Fact] = []
    if res.tool == "price":
        hist = "under_review" if d.get("history_under_review") else None
        out += [_mk(res, "close", d["close"], "Closing price", "Rs"),
                _mk(res, "prev_close", d.get("prev_close"), "Previous closing price", "Rs", as_of=d.get("prev_date"), status=hist),
                _mk(res, "change_pct", d.get("change_pct"), "Change from the previous close", "%", status=hist)]
    elif res.tool == "scores":
        for kind in ("overall", "technical", "safety", "sentiment"):
            for h in HORIZONS:
                raw = d["scores"].get(f"{kind}_score_{h}")
                value, forced = _score_value(raw)
                label = f"{kind.capitalize()} score ({h.capitalize()})"
                f = _mk(res, f"{kind}_score_{h}", value, label, "", h.capitalize(), status=forced)
                if raw is None:
                    f.display = "not available"
                out.append(f)
        if d.get("sector"):
            out.append(_mk(res, "sector", d["sector"], "Sector"))
        for row in d.get("history", []):
            for h in HORIZONS:
                v = row.get(f"technical_score_{h}")
                out.append(_mk(res, f"technical_score_{h}_on_{row['date']}", v,
                               f"Technical score ({h.capitalize()}) on {row['date']}", "", h.capitalize(), as_of=row["date"]))
    elif res.tool == "probability":
        # The scores card (probability-scores.md rules 71-72): the day's rank and BOTH move lines (rise and fall), each with its price level
        # from the score date's close and how often it came true in past cases, plus how often similar cases beat most stocks and the
        # Nifty 50. Field names carry no "score" so these N-in-100 numbers never get a -100..100 colour band.
        if d.get("base_close") is not None:
            out.append(_mk(res, "base_close", d["base_close"], "Closing price the levels are measured from", "Rs",
                           as_of=d.get("base_date"), display=rupees(d["base_close"])))
            out.append(_mk(res, "base_date", d.get("base_date"), "Date of that closing price", as_of=d.get("base_date")))
        for h in HORIZONS:
            r = d["rows"].get(h)
            if not r:
                continue
            H = h.capitalize()
            out.append(_mk(res, f"rank_{h}", r.get("rank"), f"Rank among all stocks today ({H}); 1 is the highest", "", H))
            out.append(_mk(res, f"rank_total_{h}", r.get("total"), f"Number of stocks ranked today ({H})", "", H))
            if r.get("up_pct") is not None or r.get("dn_pct") is not None:
                conf = r.get("move_conf") or 60
                out.append(_mk(res, f"move_cases_{h}", conf, f"Similar past cases out of 100 that reached each level ({H})", "", H))
                for side, rise in (("up", True), ("dn", False)):
                    pct = r.get(f"{side}_pct")
                    if pct is None:
                        continue
                    pct = float(pct)
                    word = "rise" if rise else "fall"
                    out.append(_mk(res, f"move_{side}_{h}", pct if rise else -pct,
                                   f"Biggest {word} the price reached at some point in {conf} of 100 similar past cases ({H})",
                                   "%", H, display=f"{'+' if rise else MINUS}{pct:.1f}%"))
                    out.append(_mk(res, f"move_{side}_came_true_{h}", r.get(f"{side}_came_true"),
                                   f"Times in 100 that this {word} reading came true before ({H})", "", H))
                    lvl = r.get(f"{side}_price")
                    if lvl is not None:
                        out.append(_mk(res, f"level_{side}_{h}", lvl, f"Price the {word} reached from that close ({H})", "Rs", H,
                                       display=rupees(lvl)))
            # Like the stock page, each comparison is given from its telling side: at or above the average stock, how often similar
            # cases did BETTER (field beat_*); below it, how often they did WORSE (field worse_*, 100 - N, against 100 - M).
            for key, n, avg, better, worse in (("most", r.get("beat_most"), r.get("beat_most_avg"), "did better than most stocks", "did worse than most stocks"),
                                               ("nifty", r.get("beat_nifty"), r.get("beat_nifty_avg"), "beat the Nifty 50", "did worse than the Nifty 50")):
                if n is None:
                    continue
                ref = avg if avg is not None else 50
                if n >= ref:
                    out.append(_mk(res, f"beat_{key}_{h}", n, f"Times in 100 similar past cases {better} ({H})", "", H))
                    if avg is not None:
                        out.append(_mk(res, f"beat_{key}_avg_{h}", avg, f"The same count for the average stock ({H})", "", H))
                else:
                    out.append(_mk(res, f"worse_{key}_{h}", 100 - n, f"Times in 100 similar past cases {worse} ({H})", "", H))
                    if avg is not None:
                        out.append(_mk(res, f"worse_{key}_avg_{h}", 100 - avg, f"The same count for the average stock ({H})", "", H))
    elif res.tool == "indicators":
        for tf, row in d["timeframes"].items():
            for fld, base, unit in INDICATOR_FIELDS:
                out.append(_mk(res, fld, row.get(fld), f"{base} ({TF_NAMES[tf]})", unit, tf, as_of=row.get("date")))
    elif res.tool == "fundamentals":
        for fld, label, unit in FUNDAMENTAL_FIELDS:
            out.append(_mk(res, fld, d.get(fld), label, unit))
        out.append(_mk(res, "period", d.get("period"), "Reporting period"))
    elif res.tool == "news":
        out.append(_mk(res, "count", d["count"], "Stored news articles read"))
        for i, a in enumerate(d["articles"], 1):
            out.append(_mk(res, f"headline_{i}", a["headline"], f"News headline {i}", as_of=a["date"], external=True))
            out.append(_mk(res, f"tone_{i}", a["sentiment"], f"Tone of news headline {i}", as_of=a["date"]))
    elif res.tool == "twitter":
        out.append(_mk(res, "count", d["count"], "Recent tweets read"))
        for i, t in enumerate(d["tweets"], 1):
            out.append(_mk(res, f"tweet_{i}", t, f"Recent tweet {i}", external=True))
    elif res.tool == "filings":
        for i, f in enumerate(d["filings"], 1):
            out.append(_mk(res, f"type_{i}", f["type"], f"Filing {i} type", as_of=f["date"]))
            out.append(_mk(res, f"summary_{i}", f["summary"], f"Filing {i} text", as_of=f["date"], external=True))
    elif res.tool == "portfolio":
        out.append(_mk(res, "count", d["count"], "Number of holdings"))
        for h in d["holdings"]:
            s = h["symbol"]
            out += [
                _mk(res, "quantity", h["quantity"], "Quantity held", symbol=s),
                _mk(res, "avg_price", h["avg_price"], "Average price paid", "Rs", symbol=s, as_of=None),
                _mk(res, "current_price", h["current_price"], "Current price", "Rs", symbol=s),
                _mk(res, "gain_loss_pct", h["gain_loss_pct"], "Gain or loss against the average price", "%", symbol=s),
                _mk(res, "period", h["period"].capitalize(), "Intended holding period", symbol=s, as_of=None),
                _mk(res, "overall_score", h["overall_score"], "Overall score in the intended holding period", symbol=s,
                    status="under_review" if h.get("under_review") else None),
            ]
    elif res.tool == "portfolio_health":
        # A holding under review makes the portfolio-level scores derive from held-back scores: label them so.
        ur = "under_review" if d.get("under_review_symbols") else None
        for h in HORIZONS:
            row = d[h]
            q = h.capitalize()
            for fld, label in (("overall_score", "Portfolio overall score"), ("technical_score", "Portfolio technical score"),
                               ("safety_score", "Portfolio safety score"), ("sentiment_score", "Portfolio sentiment score"),
                               ("green_score", "Portfolio green-part score"), ("red_score", "Portfolio red-part score"),
                               ("diversification_score", "Portfolio diversification score")):
                out.append(_mk(res, fld, row.get(fld), f"{label} ({q})", "", q, status=ur))
            sectors = row.get("sectors") or []
            if sectors:
                top = sectors[0]
                out.append(_mk(res, "largest_sector", top["sector"], "Largest sector", "", q))
                out.append(_mk(res, "largest_sector_share", round(top["weight"] * 100, 1), "Largest sector share of the portfolio", "%", q))
        # Each holding's share of the portfolio (the same on every horizon) and its overall score per horizon.
        for hold in (d["short"].get("holdings") or []):
            sym = hold["stock_symbol"]
            if hold.get("weight") is not None:
                out.append(_mk(res, "holding_share", round(hold["weight"] * 100, 1), "Share of the portfolio", "%", symbol=sym))
        for h in HORIZONS:
            for hold in (d[h].get("holdings") or []):
                sym = hold["stock_symbol"]
                out.append(_mk(res, "holding_overall_score", hold.get("overall_score"), f"Holding's overall score ({h.capitalize()})", "", h.capitalize(),
                               symbol=sym, status="under_review" if sym in (d.get("under_review_symbols") or []) else None))
        out.append(_mk(res, "holdings_under_review", len(d.get("under_review_symbols") or []), "Holdings under review"))
    elif res.tool == "market":
        out.append(_mk(res, "level", d["level"], "Nifty 50 level", display=f"{indian_group(float(d['level']), 2)} points"))
        out.append(_mk(res, "prev_close", d.get("prev_close"), "Nifty 50 previous close", as_of=None,
                       display=f"{indian_group(float(d['prev_close']), 2)} points" if d.get("prev_close") is not None else None))
        out.append(_mk(res, "change_pct", d.get("change_pct"), "Nifty 50 change from the previous close", "%"))
    elif res.tool == "ranked":
        for h, rows in d.get("lists", {}).items():
            q = h.capitalize()
            for r in rows:
                out.append(_mk(res, f"overall_score_{h}", r["score"], f"Overall score ({q})", "", q, as_of=r.get("computed_at"), symbol=r["symbol"]))
    elif res.tool == "impulse":
        # The analyzer's own cut-offs (under 30 / under 180 days) are an internal detail; the user sees the product's
        # three buckets from the days held (C10: under 30 days Short, 30 days to 4 months Medium, over 4 months Long).
        tag = d.get("tag")                          # tells the trades of one trade review apart; a plain analyzer question has none
        extra_only = bool(d.get("extra_only"))      # a trade review: the trade's own facts come from `trade_facts`, only the analyzer's part is added
        q = horizon_days_to_bucket(d["days_held"]) if isinstance(d.get("days_held"), (int, float)) else None
        if not extra_only:
            out.append(_mk(res, "holding_bucket", q.capitalize() if q else None, "Holding period of this trade", qualifier=tag))
            out.append(_mk(res, "days_held", d.get("days_held"), "Days the trade was held", "days", qualifier=tag))
            out.append(_mk(res, "purchase_date", d.get("buy_date"), "Purchase date", as_of=None, qualifier=tag))
            out.append(_mk(res, "sale_date", d.get("sell_date"), "Sale date", as_of=None, qualifier=tag))
            out.append(_mk(res, "purchase_price", d.get("buy_price"), "Purchase price", "Rs", as_of=None, qualifier=tag))
            out.append(_mk(res, "sale_price", d.get("sell_price"), "Sale price", "Rs", as_of=None, qualifier=tag))
            out.append(_mk(res, "quantity", d.get("quantity"), "Quantity", as_of=None, qualifier=tag))
            out.append(_mk(res, "profit", d.get("actual_profit"), "Profit or loss on the trade", "Rs", as_of=None, qualifier=tag))
        out.append(_mk(res, "verdict", d.get("verdict"), "Impulse Analyzer result", as_of=None, qualifier=tag))
        if d.get("outcome") == "analyzed":
            if not d.get("compact"):
                out.append(_mk(res, "good_purchase_level", d.get("right_buy_level"), "Technical score level counted as a well-timed purchase", as_of=None, qualifier=tag))
                out.append(_mk(res, "good_sale_level", d.get("right_sell_level"), "Technical score level counted as a well-timed sale", as_of=None, qualifier=tag))
            if not extra_only:
                out.append(_mk(res, "purchase_score", d.get("buy_score"), "Technical score on the purchase date", as_of=d.get("buy_score_date") or None, qualifier=tag))
                out.append(_mk(res, "sale_score", d.get("sell_score"), "Technical score on the sale date", as_of=d.get("sell_score_date") or None, qualifier=tag))
            out.append(_mk(res, "avoidable_cost", d.get("rupee_cost"), "Avoidable cost of the timing", "Rs", as_of=None, qualifier=tag))
            cf = d.get("counterfactual")
            if cf and not d.get("compact"):
                out.append(_mk(res, "cf_purchase_date", cf.get("buy_date"), "Better-timed purchase date", as_of=None, qualifier=tag))
                out.append(_mk(res, "cf_purchase_price", cf.get("buy_price"), "Price on that purchase date", "Rs", as_of=None, qualifier=tag))
                out.append(_mk(res, "cf_sale_date", cf.get("sell_date"), "Better-timed sale date", as_of=None, qualifier=tag))
                out.append(_mk(res, "cf_sale_price", cf.get("sell_price"), "Price on that sale date", "Rs", as_of=None, qualifier=tag))
                out.append(_mk(res, "cf_profit", cf.get("profit"), "Profit or loss with that timing, same amount of money", "Rs", as_of=None, qualifier=tag))
    elif res.tool == "trade_facts":
        out += trade_facts_for(res)
    return out


OUTSIDE_RANGE_TEXT = "your saved price is outside the price range recorded for that period"


def trade_facts_for(res: ToolResult) -> List[Fact]:
    """Facts of one closed trade (ask-ai-chatbot.md rule 26): the user's own saved dates, quantity, prices and result; days held and
    the holding bucket by days held; the technical score of that bucket on both dates; the sale's and the purchase's place in the
    range of closes between the dates (percent; adjusted high and low prices never become facts). A trade of a stock under review
    carries one status-labelled `price_history` fact instead of the price-history facts."""
    d = res.data
    tag = d.get("tag")
    sym = d.get("symbol") or res.symbol
    ended = d.get("sell_date") or ""
    # The label names the trade by its sale date (a fact) so the writer can tell several trades of one review apart.
    who = f"{sym} trade closed on {ended}" if tag else "Closed trade"
    out: List[Fact] = []

    def add(field: str, value: Any, label: str, unit: str = "", **kw: Any) -> None:
        out.append(_mk(res, field, value, f"{who}: {label}", unit, qualifier=tag, as_of=kw.pop("as_of", None), **kw))

    b = d.get("holding_bucket")
    add("purchase_date", d.get("buy_date"), "purchase date")
    add("sale_date", d.get("sell_date"), "sale date")
    add("days_held", d.get("days_held"), "days held", "days")
    add("holding_bucket", b.capitalize() if b else "Under 7 days (shorter than the Short period)", "holding period by days held")
    add("quantity", d.get("quantity"), "shares in the trade")
    add("purchase_price", d.get("buy_price"), "your purchase price per share", "Rs")
    add("sale_price", d.get("sell_price"), "your sale price per share", "Rs")
    add("gain_loss_rs", d.get("gain_loss_rs"), "gain or loss in rupees (your own prices)", "Rs")
    add("gain_loss_pct", d.get("gain_loss_pct"), "gain or loss in percent (your own prices)", "%")
    if d.get("under_review"):
        add("price_history", "withheld while the stock is under review", "price history and score history", status="under_review")
        return out
    h = d.get("history") or {}
    sb = (d.get("score_bucket") or "short").capitalize()
    add("technical_score_on_purchase", h.get("buy_score"), f"technical score ({sb}) on the purchase date", as_of=h.get("buy_score_date"))
    add("technical_score_on_sale", h.get("sell_score"), f"technical score ({sb}) on the sale date", as_of=h.get("sell_score_date"))
    if h.get("price_outside_range"):
        add("price_range_check", OUTSIDE_RANGE_TEXT, "how your saved prices compare with the recorded price range")
    add("sale_capture_pct", h.get("range_capture_pct"),
        "how far up the range of daily closes between purchase and sale your sale price was (0% = the lowest close, 100% = the highest)", "%")
    add("purchase_position_pct", h.get("purchase_position_pct"),
        "where your purchase price sat in that range of daily closes (0% = the lowest close, 100% = the highest)", "%")
    add("high_close_date", h.get("high_close_date"), "date of the highest daily close while you held")
    add("low_close_date", h.get("low_close_date"), "date of the lowest daily close while you held")
    return out


REQUIRED_LIVE_TOOLS = frozenset({"price", "market"})   # a missing live quote is a real failure of what the user asked for


def _is_not_configured(res: Any) -> bool:
    """A provider with no credentials in this environment is 'not available yet', not a failure to read data."""
    reason = str(res.reason or "")
    return bool(reason) and (reason.endswith("_not_configured") or reason == "twitter_unavailable") and res.tool not in REQUIRED_LIVE_TOOLS


def build_facts(results: Sequence[Dict[str, Any]]) -> Tuple[List[Fact], List[Dict[str, Any]]]:
    facts: List[Fact] = []
    gaps: List[Dict[str, Any]] = []
    for raw in results:
        res = ToolResult(**raw) if isinstance(raw, dict) else raw
        if res.status == "under_review" and not res.data:
            gaps.append(gap(res.reason or "under_review", res.tool, res.symbol))
        elif res.status == "unavailable":
            gaps.append(gap(f"unavailable:{res.reason}", res.tool, res.symbol))
        elif res.status == "error" and _is_not_configured(res):
            gaps.append(gap(f"unavailable:{res.reason}", res.tool, res.symbol))   # an optional source that is simply not set up here
        elif res.status == "error":
            gaps.append(gap(f"tool_error:{res.reason}", res.tool, res.symbol))
        elif res.status == "missing" and not res.data.get("holdings"):
            gaps.append(gap(res.reason or "missing", res.tool, res.symbol))
        else:
            facts.extend(facts_for(res))
            if res.tool == "trade_facts":
                gaps.extend(gap(code, res.tool, res.symbol) for code in res.data.get("gap_codes", []))
            if res.tool == "market":
                gaps.append(gap("nifty_history_not_stored", "market"))
    return facts, gaps


def merge_facts(old: Sequence[Dict[str, Any]], new: Sequence[Fact]) -> List[Dict[str, Any]]:
    by_id = {f["id"]: f for f in old}
    for f in new:
        by_id[f.id] = f.to_dict()
    return list(by_id.values())
