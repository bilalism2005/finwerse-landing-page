"""Which stocks trade enough to be listed in a "highest scores" list. One rule for the home screen
(GET /stocks/top?liquid=true) and the chat's ranked list: median daily traded value (close x volume) over the last
LIQUIDITY_DAYS daily candles of at least the floor, with at least MIN_CANDLES candles (owner decision 2026-12-21:
this is the only thing that hides a stock from the list)."""
from typing import Iterable, Set

from sqlalchemy import func

import models
from agent import config

MIN_CANDLES = 20


def liquid_symbols(db, symbols: Iterable[str]) -> Set[str]:
    symbols = list(symbols)
    if not symbols:
        return set()
    C = models.StockCandle
    rn = func.row_number().over(partition_by=C.stock_symbol, order_by=C.date.desc()).label("rn")
    sub = (db.query(C.stock_symbol.label("sym"), (C.close * C.volume).label("tv"), rn)
           .filter(C.stock_symbol.in_(symbols), C.timeframe == "D").subquery())
    rows = (db.query(sub.c.sym, func.percentile_cont(0.5).within_group(sub.c.tv), func.count())
            .filter(sub.c.rn <= config.LIQUIDITY_DAYS).group_by(sub.c.sym).all())
    return {sym for sym, median, n in rows
            if median is not None and n >= MIN_CANDLES and float(median) >= config.LIQUIDITY_FLOOR_RS}


def liquid_flag_columns(candidates):
    """The same rule as liquid_symbols, as SQL parts for ONE statement over a bounded candidate set (GET /stocks/top-ranked,
    probability-scores.md rule 73b). `candidates` is a CTE/sub-query with a `stock_symbol` column. Returns (liq, flag): `liq` is a
    grouped sub-query (sym, median_tv, n) over each candidate's last LIQUIDITY_DAYS daily candles (a LATERAL read, so each
    candidate uses the candle index), to be LEFT JOINed on liq.c.sym; `flag` is true when the median close x volume is at or
    above the floor with at least MIN_CANDLES candles, false otherwise (also false with no candles at all)."""
    from sqlalchemy import and_, select, true

    C = models.StockCandle
    recent = (select((C.close * C.volume).label("tv"))
              .where(C.stock_symbol == candidates.c.stock_symbol, C.timeframe == "D")
              .order_by(C.date.desc()).limit(config.LIQUIDITY_DAYS)
              .lateral("liq_recent"))
    liq = (select(candidates.c.stock_symbol.label("sym"),
                  func.percentile_cont(0.5).within_group(recent.c.tv).label("median_tv"),
                  func.count().label("n"))
           .select_from(candidates.join(recent, true()))
           .group_by(candidates.c.stock_symbol)
           .subquery("liq"))
    flag = func.coalesce(and_(liq.c.median_tv >= config.LIQUIDITY_FLOOR_RS, liq.c.n >= MIN_CANDLES), False)
    return liq, flag
