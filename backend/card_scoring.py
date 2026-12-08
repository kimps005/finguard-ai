"""Price-card scoring: grade logged cards against the next 10 sessions, daily and on demand, and report hit rates."""

import asyncio
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
import logging

from psycopg import sql
from psycopg.rows import dict_row

from backend import db
from backend.card_log import HORIZON_SESSIONS, score_window
from backend.market_time import KST, confirmed_day


logger = logging.getLogger(__name__)
# The window grows toward the confirmed day, so a long holiday cluster only delays scoring; capped at this span.
MAX_FETCH_DAYS = 45
# (AI column, local column, the level's source column). A level whose source is 'local' carries the
# local price in its AI column, so AI rates count only rows where that level came from the analyst.
# Cards logged before the 2-week ceiling was removed keep their ceiling columns; they are no longer scored.
METRICS = (("low_held", "local_low_held", "low_source"), ("high_reached", "local_high_reached", "high_source"))
RESULT_COLUMNS = tuple(column for ai, local, _ in METRICS for column in (ai, local))
LABELS = {"low_held": "매수가 유지", "high_reached": "매도가 도달"}
# The daily bar is confirmed at 15:40 KST; scoring waits five more minutes.
SCORING_TIME = time(15, 45)
# Below this many scored cards the AI-vs-local gap is too noisy to read.
MIN_SAMPLE = 20


async def unscored_rows(confirmed: date) -> list[dict]:
    """Rows without a score whose 10-session window can have closed."""
    async with db.connection(row_factory=dict_row) as conn:
        cursor = await conn.execute(
            "SELECT * FROM price_card_log WHERE scored_at IS NULL AND as_of < %s ORDER BY as_of, stock_code",
            (confirmed,))
        return await cursor.fetchall()


def window_bars(as_of: date, bars, confirmed: date) -> list:
    """The first 10 final sessions strictly after as_of; an in-progress bar is never included."""
    final = sorted((bar for bar in bars if as_of < bar.session <= confirmed), key=lambda bar: bar.session)
    return final[:HORIZON_SESSIONS]


async def fetch_window(broker, row: dict, confirmed: date) -> list:
    start = row["as_of"] + timedelta(days=1)
    end = min(confirmed, row["as_of"] + timedelta(days=MAX_FETCH_DAYS))
    if start > end:
        return []
    bars = await broker.get_daily_bars(row["stock_code"], start, end)
    return window_bars(row["as_of"], bars, confirmed)


async def save_score(row: dict, result: dict) -> None:
    # Column names go through sql.Identifier, never string formatting.
    assignments = sql.SQL(", ").join(
        sql.SQL("{} = {}").format(sql.Identifier(column), sql.Placeholder(column)) for column in RESULT_COLUMNS)
    query = sql.SQL("UPDATE price_card_log SET scored_at = now(), {} "
                    "WHERE stock_code = %(stock_code)s AND as_of = %(as_of)s").format(assignments)
    async with db.connection() as conn:
        await conn.execute(query, {**result, "stock_code": row["stock_code"], "as_of": row["as_of"]})


async def score_pending(broker, confirmed: date) -> int:
    scored = 0
    for row in await unscored_rows(confirmed):
        try:
            result = score_window(row, await fetch_window(broker, row, confirmed))
        except Exception as exc:
            logger.warning("Skipping %s %s (%s)", row["stock_code"], row["as_of"], type(exc).__name__)
            continue
        if result is not None:
            await save_score(row, result)
            scored += 1
    return scored


def next_run_after(now: datetime) -> datetime:
    """The earliest weekday 15:45 KST strictly after now; holidays are not skipped (no new bar scores nothing)."""
    local = now.astimezone(KST)
    day = local.date()
    while True:
        candidate = datetime.combine(day, SCORING_TIME, tzinfo=KST)
        if day.weekday() < 5 and candidate > local:
            return candidate
        day += timedelta(days=1)


async def score_daily(broker, *, sleep=asyncio.sleep) -> None:
    """Score now (catching up missed days), then after every weekday close; a failed run never ends the loop."""
    while True:
        try:
            await score_pending(broker, confirmed_day(broker.clock().astimezone(KST)))
        except Exception as exc:
            logger.warning("Card scoring failed (%s)", type(exc).__name__)
        now = broker.clock()
        await sleep((next_run_after(now) - now).total_seconds())


def rate(hits: int, total: int) -> Decimal | None:
    """Hit percentage to one decimal place, half up; None when nothing was counted."""
    if not total:
        return None
    return (Decimal(hits * 100) / Decimal(total)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def tally(rows: list[dict], column: str) -> dict:
    values = [row[column] for row in rows if row[column] is not None]
    hits = sum(1 for value in values if value)
    return {"hits": hits, "total": len(values), "rate": rate(hits, len(values))}


def summarize(rows: list[dict]) -> dict:
    """AI rate over AI-sourced levels, local rate over the same rows, and local rate over every row."""
    metrics = []
    for ai, local, source in METRICS:
        sourced = [row for row in rows if row.get(source) == "ai"]
        metrics.append({"key": ai, "label": LABELS[ai], "ai": tally(sourced, ai),
                        "local_same": tally(sourced, local), "local_all": tally(rows, local)})
    return {"scored": len(rows), "metrics": metrics}


async def hit_rate_report(days: int | None, stock_code: str | None, today: date) -> dict:
    """Hit rates of scored cards since today - days (all time when None), optionally for one stock."""
    since = today - timedelta(days=days) if days is not None else None
    conditions, params = [], {}
    if since is not None:
        conditions.append("l.as_of >= %(since)s")
        params["since"] = since
    if stock_code is not None:
        conditions.append("l.stock_code = %(stock_code)s")
        params["stock_code"] = stock_code
    where = " AND ".join(["TRUE", *conditions])
    async with db.connection(row_factory=dict_row) as conn:
        cursor = await conn.execute(
            "SELECT l.*, m.corp_name FROM price_card_log l LEFT JOIN stock_master m USING (stock_code) "
            f"WHERE l.scored_at IS NOT NULL AND {where}", params)
        rows = await cursor.fetchall()
        cursor = await conn.execute(
            "SELECT count(*) FILTER (WHERE scored_at IS NULL) AS pending, max(scored_at) AS last_scored_at "
            f"FROM price_card_log l WHERE {where}", params)
        status = await cursor.fetchone()
    stocks = []
    if stock_code is None:
        by_stock: dict[str, list[dict]] = {}
        for row in rows:
            by_stock.setdefault(row["stock_code"], []).append(row)
        stocks = [{"stock_code": code, "name": group[0]["corp_name"], **summarize(group)}
                  for code, group in by_stock.items()]
        stocks.sort(key=lambda item: (-item["scored"], item["stock_code"]))
    return {"period_days": days, "stock_code": stock_code, "since": since, "min_sample": MIN_SAMPLE,
            "pending": status["pending"], "last_scored_at": status["last_scored_at"],
            **summarize(rows), "stocks": stocks}
