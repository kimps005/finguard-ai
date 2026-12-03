"""Earnings and overhang scores for the price card screens, shared with chat's scorecard through Redis.

Chat's quant_scorecard_node writes the fundamental part of every scorecard it computes; the selected-stock
card and the holding bands read it first and otherwise compute it with finance_calc.fundamental_scores from
the same DART reports, lockup releases and overhang_events chat uses. A lookup that fails or times out
returns None, which the screen marks as "unknown" and never as "no risk".
"""

import asyncio
from dataclasses import asdict
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
import logging

from backend import portfolio_market
from backend.finance_calc import fundamental_scores
from backend.portfolio_market import EVENT_RESERVE, INGEST_TIMEOUT, MARKET_SECONDS
from backend.serialization import dump
from backend.stock_master import fetch_stocks
from backend.sync_stock_master import Stock


logger = logging.getLogger(__name__)
CACHE_KEY = "finguard:fundamentals:v1:{code}:{on}"
# Long enough for the screen opened after a chat; short enough that a new filing shows up the same session.
CACHE_TTL = 600
# The inputs share chat's market-phase budget; the outer limit adds the cache read and write.
# Both run beside the card build (BUILD_TIMEOUT), so they never lengthen a card that calls the analyst.
REDIS_TIMEOUT = 2
LOOKUP_SECONDS = MARKET_SECONDS
LOOKUP_TIMEOUT = LOOKUP_SECONDS + 2 * REDIS_TIMEOUT + 1  # cache read, inputs, cache write
NOT_APPLICABLE = {"status": "not_applicable"}


def fundamental_part(scorecard) -> dict | None:
    """The cacheable slice of a chat scorecard: both scores known, plus the dilution they rest on."""
    scores = (scorecard or {}).get("scores") or {}
    if scores.get("earnings") is None or scores.get("overhang") is None:
        return None
    return {"scores": {"earnings": scores["earnings"], "overhang": scores["overhang"]},
            "dilution_pct": scorecard.get("dilution_pct")}


async def remember(broker, on: date, scorecards: dict) -> None:
    """Store chat's scores for the card screens; a cache failure only logs."""
    try:
        writes = [broker.redis.set(CACHE_KEY.format(code=code, on=on.isoformat()), dump(part), ex=CACHE_TTL)
                  for code, card in scorecards.items() if (part := fundamental_part(card)) is not None]
        async with asyncio.timeout(REDIS_TIMEOUT):
            await asyncio.gather(*writes)
    except Exception as exc:
        logger.warning("Fundamental score cache write failed (%s)", type(exc).__name__)


async def cached(broker, code: str, on: date) -> dict | None:
    try:
        async with asyncio.timeout(REDIS_TIMEOUT):
            raw = await broker.redis.get(CACHE_KEY.format(code=code, on=on.isoformat()))
        if not raw:
            return None
        part = json.loads(raw)
        dilution = part.get("dilution_pct")
        return {"scores": part["scores"], "dilution_pct": None if dilution is None else Decimal(dilution)}
    except Exception as exc:
        logger.warning("Fundamental score cache read failed (%s)", type(exc).__name__)
        return None


async def compute(market, stock: Stock, now: datetime) -> dict:
    """Chat's earnings and overhang inputs for one stock; a part whose input fails stays None, as in chat."""
    on = now.date()
    clock = asyncio.get_running_loop().time
    deadline = clock() + LOOKUP_SECONDS

    async def optional(start, default=None):
        # `start` builds the call inside the try, so a client that cannot even start the call counts as a failure.
        try:
            async with asyncio.timeout_at(deadline):
                return await start()
        except Exception as exc:
            logger.warning("Fundamental score input unavailable (%s)", type(exc).__name__)
            return default

    async def events():
        # Same as chat: a timed-out ingest keeps what it stored; the stored events are read either way.
        async def ingest():
            async with asyncio.timeout_at(min(clock() + INGEST_TIMEOUT, deadline - EVENT_RESERVE)):
                await market.etl.ingest_stock(stock.stock_code, on - timedelta(days=90), on)

        await optional(ingest)
        return await optional(lambda: portfolio_market.outstanding_events(stock.corp_code, on))

    reports, overhang_events, lockup, quote = await asyncio.gather(
        optional(lambda: portfolio_market.financial_reports(market.etl, stock.corp_code, on)),
        events(),
        optional(lambda: market.external.get_lockup(asdict(stock), as_of=on), {"status": "unavailable"}),
        # Chat scores overhang against the holding's current price; without a quote every conversion
        # stays in the dilution (the conservative reading), never out of it.
        optional(lambda: market.broker.get_quote(stock.stock_code, asset_type=stock.asset_type)))
    releases = lockup["releases"] if lockup["status"] == "ok" else None
    price = getattr(quote, "current_price", None)
    scores = fundamental_scores(stock, as_of=on, reports=reports, releases=releases,
                                overhang_events=overhang_events,
                                current_price=price if price is not None and price > 0 else None)
    return {"scores": {"earnings": scores["earnings"], "overhang": scores["overhang"]},
            "dilution_pct": scores["dilution_pct"]}


async def lookup(market, stock: Stock, now: datetime) -> dict:
    """Cached scores, else freshly computed ones (cached when complete). ETFs and ETNs have none."""
    if stock.asset_type != "STOCK":
        return NOT_APPLICABLE
    if not stock.corp_code:
        return {"scores": {"earnings": None, "overhang": None}, "dilution_pct": None}
    on = now.date()
    if (part := await cached(market.broker, stock.stock_code, on)) is not None:
        return part
    part = await compute(market, stock, now)
    if fundamental_part(part) is not None:
        await remember(market.broker, on, {stock.stock_code: part})
    return part


async def screen_lookup(market, stock: Stock, now: datetime) -> dict | None:
    """Never raises: None means the scores could not be checked in time."""
    try:
        async with asyncio.timeout(LOOKUP_TIMEOUT):
            return await lookup(market, stock, now)
    except Exception as exc:
        logger.warning("Fundamental scores unavailable (%s)", type(exc).__name__)
        return None


async def screen_lookups(market, codes: list[str], now: datetime) -> dict[str, dict | None]:
    """Each holding's scores; a code missing from stock_master is unknown, like chat's unmapped holding."""
    try:
        async with asyncio.timeout(REDIS_TIMEOUT + 1):
            stocks = await fetch_stocks(codes)
    except Exception as exc:
        logger.warning("Fundamental score stock lookup failed (%s)", type(exc).__name__)
        return dict.fromkeys(codes)
    found = [stocks[code] for code in codes if code in stocks]
    results = await asyncio.gather(*(screen_lookup(market, stock, now) for stock in found))
    return {**dict.fromkeys(codes), **{stock.stock_code: part for stock, part in zip(found, results)}}
