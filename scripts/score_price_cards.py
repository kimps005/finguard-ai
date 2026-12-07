"""Score logged price cards against the 10 sessions after as_of and print AI-vs-local hit rates."""

import asyncio
import logging
import os
from pathlib import Path
import sys

from psycopg.rows import dict_row

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import db
from backend.broker import BrokerConnector
from backend.card_scoring import (METRICS, MAX_FETCH_DAYS, RESULT_COLUMNS, fetch_window, save_score,  # noqa: F401
                                  score_pending, unscored_rows, window_bars)
from backend.market_time import KST, confirmed_day
from backend.toss_broker import TossSettings, toss_account


def hit_rate(rows: list[dict], column: str) -> str:
    values = [row[column] for row in rows if row[column] is not None]
    return f"{sum(values) * 100 / len(values):.1f}% ({sum(values)}/{len(values)})" if values else "-"


async def summary_rows() -> list[dict]:
    async with db.connection(row_factory=dict_row) as conn:
        cursor = await conn.execute("SELECT * FROM price_card_log WHERE scored_at IS NOT NULL")
        return await cursor.fetchall()


def summary_table(rows: list[dict]) -> str:
    """AI rate over AI-sourced levels, local rate over the same rows, and local rate over every row."""
    lines = [f"scored cards: {len(rows)}",
             f"{'metric':<14}{'AI (AI levels)':>20}{'local (same)':>20}{'local (all)':>20}"]
    for ai, local, source in METRICS:
        sourced = [row for row in rows if row.get(source) == "ai"]
        lines.append(f"{ai:<14}{hit_rate(sourced, ai):>20}{hit_rate(sourced, local):>20}"
                     f"{hit_rate(rows, local):>20}")
    return "\n".join(lines)


async def main() -> None:
    await db.open_pool()
    try:
        # Same provider switch as backend.main: Toss by default, KIS when BROKER_PROVIDER=kis.
        provider = os.getenv("BROKER_PROVIDER", "toss").strip().lower()
        if provider not in ("toss", "kis"):
            raise ValueError("BROKER_PROVIDER must be toss or kis")
        account = toss_account(TossSettings.from_env()) if provider == "toss" else None
        async with BrokerConnector.from_env(account=account) as broker:
            scored = await score_pending(broker, confirmed_day(broker.clock().astimezone(KST)))
        print(f"newly scored: {scored}")
        print(summary_table(await summary_rows()))
    finally:
        await db.close_pool()


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main())
