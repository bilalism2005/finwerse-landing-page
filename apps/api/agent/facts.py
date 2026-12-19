"""Turn tool results into labelled facts and gaps (spec/agent.md node 10 `annotate`, first half).

A fact carries value, as-of date, source and status; a value with no status is `missing`. Labels are
plain words and never contain buy, sell, avoid or invest (checked by the verify script) because
they are printed by the safe template.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from .schema import Fact, ToolResult, gap

HORIZONS = ("short", "medium", "long")
TF_NAMES = {"D": "Daily", "W": "Weekly", "M": "Monthly"}

INDICATOR_FIELDS: List[Tuple[str, str, str]] = [
    ("rsi_value", "RSI", ""), ("rsi_sma", "RSI average", ""), ("rsi_crossover", "RSI crossover age", "days"),
    ("cci_value", "CCI", ""), ("cci_sma", "CCI average", ""), ("cci_crossover", "CCI crossover age", "days"),
    ("macd_line", "MACD line", ""), ("macd_signal", "MACD signal line", ""), ("macd_crossover", "MACD crossover age", "days"),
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
    return Fact(
        id=_fid(res.tool, sym, field, qualifier), tool=res.tool, field=field, value=value,
        as_of=as_of if as_of is not None else res.as_of, source=res.source, status=st, label=label,
        unit=unit, symbol=sym, qualifier=qualifier, display=display if display is not None else fmt(value, unit), external=external)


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
        for h in HORIZONS:
            row = d[h]
            q = h.capitalize()
            for fld, label in (("overall_score", "Portfolio overall score"), ("technical_score", "Portfolio technical score"),
                               ("safety_score", "Portfolio safety score"), ("sentiment_score", "Portfolio sentiment score"),
                               ("green_score", "Portfolio green-part score"), ("red_score", "Portfolio red-part score"),
                               ("diversification_score", "Portfolio diversification score")):
                out.append(_mk(res, fld, row.get(fld), f"{label} ({q})", "", q))
            sectors = row.get("sectors") or []
            if sectors:
                top = sectors[0]
                out.append(_mk(res, "largest_sector", top["sector"], "Largest sector", "", q))
                out.append(_mk(res, "largest_sector_share", round(top["weight"] * 100, 1), "Largest sector share of the portfolio", "%", q))
    return out


def build_facts(results: Sequence[Dict[str, Any]]) -> Tuple[List[Fact], List[Dict[str, Any]]]:
    facts: List[Fact] = []
    gaps: List[Dict[str, Any]] = []
    for raw in results:
        res = ToolResult(**raw) if isinstance(raw, dict) else raw
        if res.status == "unavailable":
            gaps.append(gap(f"unavailable:{res.reason}", res.tool, res.symbol))
        elif res.status == "error":
            gaps.append(gap(f"tool_error:{res.reason}", res.tool, res.symbol))
        elif res.status == "missing" and not res.data.get("holdings"):
            gaps.append(gap(res.reason or "missing", res.tool, res.symbol))
        else:
            facts.extend(facts_for(res))
    return facts, gaps


def merge_facts(old: Sequence[Dict[str, Any]], new: Sequence[Fact]) -> List[Dict[str, Any]]:
    by_id = {f["id"]: f for f in old}
    for f in new:
        by_id[f.id] = f.to_dict()
    return list(by_id.values())
