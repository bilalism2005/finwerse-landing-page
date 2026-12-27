import logging
import os
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from typing import List, Optional
from pydantic import BaseModel
from groq import Groq

from database import get_db
from auth import get_current_user
import models
from services import banned_wording

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/portfolio/health", tags=["health"])

# Initialize Groq client safely (prevents startup crash if env var is missing on Render)
_groq_client = None
def get_groq_client():
    global _groq_client
    if _groq_client is None:
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            raise HTTPException(status_code=500, detail="GROQ_API_KEY environment variable not set on server.")
        _groq_client = Groq(api_key=api_key)
    return _groq_client

# Models
class StockHealthInfo(BaseModel):
    stock_symbol: str
    quantity: int
    avg_price: float
    invested_value: float
    weight: float
    overall_score: Optional[int]
    technical_score: Optional[int]
    safety_score: Optional[int]
    sentiment_score: Optional[str]
    sector: Optional[str]

class SectorInfo(BaseModel):
    sector: str
    invested_value: float
    weight: float

class PortfolioHealthResponse(BaseModel):
    overall_score: int
    technical_score: int
    safety_score: int
    sentiment_score: Optional[int]
    green_score: int
    red_score: int
    diversification_score: int
    sector_summary_sentence: str
    sectors: List[SectorInfo]
    holdings: List[StockHealthInfo]
    # Share (0-1) of the money in holdings with no sector on record; they are left out of `sectors`
    # and the diversification score instead of being shown as an "Unknown" sector.
    no_sector_weight: float = 0.0

class BottleneckRequest(BaseModel):
    timeframe: str

class BottleneckResponse(BaseModel):
    report: str

def safe_int(value) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None

def compute_portfolio_health(db: Session, user_id: str, timeframe: str) -> PortfolioHealthResponse:
    if timeframe not in ["short", "medium", "long"]:
        raise HTTPException(status_code=400, detail="Invalid timeframe. Must be short, medium, or long")
    
    # 1. Fetch held positions
    holdings = db.query(models.PortfolioHolding).filter(
        models.PortfolioHolding.user_id == user_id,
        models.PortfolioHolding.status == "held"
    ).all()
    
    if not holdings:
        # Return 0s for empty state
        return PortfolioHealthResponse(
            overall_score=0, technical_score=0, safety_score=0, sentiment_score=None,
            green_score=0, red_score=0, diversification_score=0,
            sector_summary_sentence="You have no holdings.",
            sectors=[], holdings=[]
        )
    
    # 2. Fetch scores and compute weights
    total_invested = 0.0
    stock_infos = []
    
    for h in holdings:
        invested = h.quantity * h.avg_price
        total_invested += invested
        
        # Get scores
        score = db.query(models.StockScore).filter(models.StockScore.stock_symbol == h.stock_symbol).first()
        
        overall = getattr(score, f"overall_score_{timeframe}") if score else None
        tech = getattr(score, f"technical_score_{timeframe}") if score else None
        safe = getattr(score, f"safety_score_{timeframe}") if score else None
        sent = getattr(score, f"sentiment_score_{timeframe}") if score else None
        
        stock_infos.append(StockHealthInfo(
            stock_symbol=h.stock_symbol,
            quantity=h.quantity,
            avg_price=h.avg_price,
            invested_value=invested,
            weight=0.0, # Will compute after total
            overall_score=safe_int(overall),
            technical_score=safe_int(tech),
            safety_score=safe_int(safe),
            sentiment_score=sent,
            sector=(score.sector or None) if score else None
        ))
        
    if total_invested == 0:
        total_invested = 1.0 # Prevent division by zero if prices are 0
        
    for info in stock_infos:
        info.weight = info.invested_value / total_invested
        
    # 3. Compute Portfolio Weighted Scores
    def weighted_avg(attr: str) -> int:
        total_w = 0.0
        weighted_sum = 0.0
        for info in stock_infos:
            val = getattr(info, attr)
            if val is not None:
                weighted_sum += val * info.weight
                total_w += info.weight
        if total_w == 0:
            return 0
        return int(round(weighted_sum / total_w))
        
    overall_score = weighted_avg('overall_score')
    technical_score = weighted_avg('technical_score')
    safety_score = weighted_avg('safety_score')
    
    # Sentiment requires parsing String to int, excluding "Not Available"
    sent_sum = 0.0
    sent_weight = 0.0
    for info in stock_infos:
        if info.sentiment_score and info.sentiment_score != "Not Available":
            val = safe_int(info.sentiment_score)
            if val is not None:
                sent_sum += val * info.weight
                sent_weight += info.weight
                
    sentiment_score = int(round(sent_sum / sent_weight)) if sent_weight > 0 else None
    
    # 4. Green / Red Split Scores
    # Green: only positive overall_score
    green_infos = [i for i in stock_infos if i.overall_score is not None and i.overall_score > 0]
    green_total_weight = sum(i.weight for i in green_infos)
    if green_total_weight > 0:
        green_score = int(round(sum((i.overall_score * i.weight) for i in green_infos) / green_total_weight))
    else:
        green_score = 0
        
    # Red: only negative overall_score
    red_infos = [i for i in stock_infos if i.overall_score is not None and i.overall_score < 0]
    red_total_weight = sum(i.weight for i in red_infos)
    if red_total_weight > 0:
        red_score = int(round(sum((i.overall_score * i.weight) for i in red_infos) / red_total_weight))
    else:
        red_score = 0
        
    # 5. Diversification (HHI) over holdings WITH a sector on record. Holdings with no sector are left
    # out (never shown as an "Unknown" sector); their share is reported in no_sector_weight.
    sector_investments = {}
    no_sector_value = 0.0
    for info in stock_infos:
        if info.sector:
            sector_investments[info.sector] = sector_investments.get(info.sector, 0.0) + info.invested_value
        else:
            no_sector_value += info.invested_value
    known_total = sum(sector_investments.values())
    no_sector_weight = (no_sector_value / total_invested) if total_invested else 0.0

    sectors = []
    hhi = 0.0
    for sec, val in sector_investments.items():
        w = val / known_total
        sectors.append(SectorInfo(sector=sec, invested_value=val, weight=w))
        hhi += w * w

    # Sort sectors by weight descending
    sectors.sort(key=lambda x: x.weight, reverse=True)

    # Diversification Score = 100 * (1 - (HHI - 0.10) / (1.0 - 0.10)); 0 when no holding has a sector.
    raw_div = 100.0 * (1.0 - (hhi - 0.10) / 0.90) if sectors else 0.0
    diversification_score = max(0, min(100, int(round(raw_div))))

    # Sector Sentence
    if sectors:
        max_sec = sectors[0]
        sector_summary_sentence = f"A well-diversified portfolio keeps each sector around 10-12%. Your largest sector concentration is {int(max_sec.weight*100)}% in {max_sec.sector}, {'well above' if max_sec.weight > 0.20 else 'close to'} that."
        if no_sector_value > 0:
            sector_summary_sentence += f" {no_sector_weight*100:.0f}% of your money is in stocks with no sector on record, so it is left out."
    else:
        sector_summary_sentence = "No sector is on record for your holdings yet."

    # 6. Sort holdings worst-to-best by overall score (Serial Position Effect)
    stock_infos.sort(key=lambda x: x.overall_score if x.overall_score is not None else 999)

    return PortfolioHealthResponse(
        overall_score=overall_score,
        technical_score=technical_score,
        safety_score=safety_score,
        sentiment_score=sentiment_score,
        green_score=green_score,
        red_score=red_score,
        diversification_score=diversification_score,
        sector_summary_sentence=sector_summary_sentence,
        sectors=sectors,
        holdings=stock_infos,
        no_sector_weight=no_sector_weight,
    )

@router.get("", response_model=PortfolioHealthResponse)
def get_portfolio_health(
    timeframe: str,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user)
):
    return compute_portfolio_health(db, user_id, timeframe)


TIMEFRAMES = ("short", "medium", "long")
TIMEFRAME_LABELS = {"short": "Short (7-30 days)", "medium": "Medium (1-4 months)", "long": "Long (4-12 months)"}

EMPTY_PORTFOLIO_REPORT = (
    "There are no holdings in this portfolio yet, so there is nothing to report on. "
    "Once stocks appear in the portfolio, this report describes which holdings are weakest, "
    "why, and what is worth watching across the three timeframes."
)

BOTTLENECK_SYSTEM_PROMPT = """You are the Finwerse portfolio analyst. The user opened "What's holding your portfolio back" on their Portfolio Health screen. Your job is to DESCRIBE what is holding the portfolio's score down. You never tell the user what to do.

Platform wording rules (hard rules, no exceptions):
- Never use these words or any form of them: buy, sell, avoid, invest, hold (as a verb), exit, add, trim, reduce, liquidate, dump, accumulate, recommend, advise, should, must.
- Never give an instruction or a suggestion about trades or the portfolio ("consider selling", "you should", "it may be time to"). Write only what the data shows and what is worth watching.
- You may use the words "holding" and "holdings" as nouns for the stocks in the portfolio.
- Do not call any stock a good or bad choice.

Content to cover, in this order, in plain language:
1. What is weak and why: name the 1 to 3 weakest holdings (or the only holding, if there is just one) and say which part is weakest (trend and momentum, safety, or the sentiment picture) and how large a share of the portfolio it is. If every holding is strong, say plainly that nothing stands out as weak and name the relatively softest one.
2. What to watch: concentration in one sector, a weak holding that is also a large share of the portfolio, or a score close to a band edge.
3. How the holdings compare across the three timeframes (Short 7-30 days, Medium 1-4 months, Long 4-12 months): say where a holding looks weaker or stronger in one timeframe than in the others.

Meaning of the numbers: scores run from -100 to +100. Below 40 is the red band (weak), 40 to 65 is amber (okayish), above 65 is green (strong). Whenever you quote a number, say in the same sentence what it means in plain words. Weights are the share of the portfolio's money in that stock.

Format: a short paragraph, then 2 to 4 short bullet lines starting with "- ", then a short paragraph on timeframes. Under 220 words. No headings, no tables. Never use the word "bottleneck"."""


def _band_word(score: Optional[int]) -> str:
    if score is None:
        return "no score yet"
    if score < 40:
        return "red band, weak"
    if score <= 65:
        return "amber band, okayish"
    return "green band, strong"


def _health_by_timeframe(db: Session, user_id: str) -> dict:
    """Read-only aggregation of already-batch-computed scores for all three timeframes."""
    return {tf: compute_portfolio_health(db, user_id, tf) for tf in TIMEFRAMES}


def build_bottleneck_context(requested: str, by_tf: dict) -> str:
    primary = by_tf[requested]
    lines = [f"Requested timeframe: {TIMEFRAME_LABELS[requested]}",
             f"Number of holdings: {len(primary.holdings)}",
             f"Portfolio overall score ({requested}): {primary.overall_score} ({_band_word(primary.overall_score)})",
             f"Diversification score: {primary.diversification_score} (0-100, higher means more spread across sectors)",
             f"Largest sectors: " + ", ".join(f"{s.sector} {s.weight*100:.0f}%" for s in primary.sectors[:3]),
             "", "Holdings, worst to best for the requested timeframe:"]
    per_tf = {tf: {h.stock_symbol: h for h in by_tf[tf].holdings} for tf in TIMEFRAMES}
    for h in primary.holdings:
        parts = []
        for tf in TIMEFRAMES:
            x = per_tf[tf].get(h.stock_symbol)
            o = x.overall_score if x else None
            parts.append(f"{tf} {o if o is not None else 'n/a'} ({_band_word(o)})")
        lines.append(
            f"- {h.stock_symbol} | sector {h.sector or 'not on record'} | weight {h.weight*100:.1f}% | "
            f"overall by timeframe: {'; '.join(parts)} | requested-timeframe technical {h.technical_score}, safety {h.safety_score}"
        )
    return "\n".join(lines)


def _weakest_part(h) -> str:
    """H5: name the holding's weakest part (trend and momentum, or safety) for the fixed text."""
    parts = [(v, name) for v, name in ((h.technical_score, "trend and momentum"), (h.safety_score, "safety")) if v is not None]
    if not parts:
        return ""
    v, name = min(parts)
    return f"; its weakest part is {name}"


def build_fallback_report(requested: str, by_tf: dict) -> str:
    """Descriptive report from structured data only, no AI text. Never contains banned wording."""
    primary = by_tf[requested]
    holdings = primary.holdings
    if not holdings:
        return EMPTY_PORTFOLIO_REPORT
    scored = [h for h in holdings if h.overall_score is not None]
    parts = []
    parts.append(
        f"For the {TIMEFRAME_LABELS[requested]} timeframe the portfolio's overall score is "
        f"{primary.overall_score}, which sits in the {_band_word(primary.overall_score)} range. "
        "Scores run from -100 to +100; below 40 is red (weak), 40 to 65 is amber (okayish) and above 65 is green (strong)."
    )
    if scored:
        weakest = scored[: min(3, len(scored))]
        if len(holdings) == 1:
            h = weakest[0]
            parts.append(f"The portfolio has a single holding, {h.stock_symbol}, so its score of {h.overall_score} ({_band_word(h.overall_score)}) is the portfolio's score.")
        elif all(h.overall_score > 65 for h in scored):
            h = weakest[0]
            parts.append(f"Every holding is in the green band, so nothing stands out as weak. The softest is {h.stock_symbol} at {h.overall_score}, which is still strong.")
        else:
            bullets = [
                f"- {h.stock_symbol}: score {h.overall_score} ({_band_word(h.overall_score)}), {h.weight*100:.0f}% of the portfolio, "
                f"technical {h.technical_score if h.technical_score is not None else 'n/a'}, safety {h.safety_score if h.safety_score is not None else 'n/a'}"
                f"{_weakest_part(h)}."
                for h in weakest
            ]
            parts.append("The weakest holdings are:\n" + "\n".join(bullets))
    else:
        parts.append("None of the holdings has a score yet, so no holding can be described as weak or strong.")
    if primary.sectors:
        s0 = primary.sectors[0]
        parts.append(f"Worth watching: the largest sector is {s0.sector} at {s0.weight*100:.0f}% of the portfolio, and the diversification score is {primary.diversification_score} out of 100 (higher means money is spread across more sectors).")
    tf_bits = []
    for tf in TIMEFRAMES:
        p = by_tf[tf]
        tf_scored = [h for h in p.holdings if h.overall_score is not None]
        weak_name = f", weakest holding {tf_scored[0].stock_symbol} at {tf_scored[0].overall_score}" if tf_scored else ""
        tf_bits.append(f"{TIMEFRAME_LABELS[tf]}: overall {p.overall_score} ({_band_word(p.overall_score)}){weak_name}")
    parts.append("Across timeframes: " + "; ".join(tf_bits) + ".")
    return "\n\n".join(parts)


PRIMARY_MODEL = "openai/gpt-oss-120b"
FALLBACK_MODEL = "openai/gpt-oss-20b"


def _call_groq(system_prompt: str, user_prompt: str, model: Optional[str] = None) -> str:
    """`model` given: that model only (the H5 regeneration). Otherwise the primary, falling back on an error."""
    client = get_groq_client()
    messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}]
    if model is not None:
        completion = client.chat.completions.create(model=model, messages=messages, temperature=0.3, max_tokens=1500)
    else:
        try:
            completion = client.chat.completions.create(model=PRIMARY_MODEL, messages=messages, temperature=0.3, max_tokens=1500)
        except Exception:
            completion = client.chat.completions.create(model=FALLBACK_MODEL, messages=messages, temperature=0.3, max_tokens=1500)
    choice = completion.choices[0]
    if getattr(choice, "finish_reason", None) == "length":
        logger.warning("bottleneck report reply was cut off at the token limit; using the data summary")
        return ""  # a cut-off reply is never shown; finalize_report falls back to the data summary
    return choice.message.content or ""


def _guard(raw: str, symbols) -> Optional[str]:
    try:
        text, _code = banned_wording.guard_text(raw, symbols, label="bottleneck_report")
        if text is not None and "bottleneck" in text.lower():
            # H2: the word is not shown to users; the report counts as failing the check.
            logger.warning("bottleneck report used the internal name; treated as failing the wording check")
            return None
        return text
    except Exception:
        logger.exception("banned_wording guard raised; using the data summary")
        return None


def finalize_report(raw: str, requested: str, by_tf: dict, regenerate=None) -> str:
    """Wording guard (portfolio-health.md H5): check, repair in code; a report that still fails is regenerated once
    with the fallback model (`regenerate()`, when given) and checked again; else the AI-free fixed text built from
    the scores. Logs a reason code only."""
    symbols = [h.stock_symbol for h in by_tf[requested].holdings]
    text = _guard(raw, symbols)
    if text is None and regenerate is not None:
        logger.warning("bottleneck report failed the wording check; regenerating once with the fallback model")
        try:
            text = _guard(regenerate() or "", symbols)
        except Exception as e:  # noqa: BLE001
            logger.error("bottleneck report regeneration failed: %s", type(e).__name__)
            text = None
    if text is not None:
        return text
    fallback = build_fallback_report(requested, by_tf)
    if banned_wording.has_banned(fallback, symbols):  # defensive: should be unreachable
        logger.error("bottleneck fallback itself failed the wording check")
        return EMPTY_PORTFOLIO_REPORT if not by_tf[requested].holdings else (
            "The report could not be produced in an approved wording right now. The Portfolio Health scores above show the current picture."
        )
    return fallback


@router.post("/bottleneck-report", response_model=BottleneckResponse)
def get_bottleneck_report(
    request: BottleneckRequest,
    db: Session = Depends(get_db),
    user_id: str = Depends(get_current_user)
):
    by_tf = _health_by_timeframe(db, user_id) if request.timeframe in TIMEFRAMES else None
    if by_tf is None:
        compute_portfolio_health(db, user_id, request.timeframe)  # raises the documented 400
    if not by_tf[request.timeframe].holdings:
        return BottleneckResponse(report=EMPTY_PORTFOLIO_REPORT)

    user_prompt = build_bottleneck_context(request.timeframe, by_tf) + "\n\nWrite the report now."
    try:
        raw = _call_groq(BOTTLENECK_SYSTEM_PROMPT, user_prompt)
    except Exception as e:
        logger.error("bottleneck report generation failed: %s", type(e).__name__)
        raise HTTPException(status_code=500, detail="Failed to generate the report. Please try again.")
    return BottleneckResponse(report=finalize_report(
        raw, request.timeframe, by_tf,
        regenerate=lambda: _call_groq(BOTTLENECK_SYSTEM_PROMPT, user_prompt, model=FALLBACK_MODEL)))
