"""Read access to stock_master, which backend.sync_stock_master writes."""

import re

from psycopg.rows import dict_row

from backend import db
from backend.sync_stock_master import Stock


async def fetch_stocks(codes: list[str]) -> dict[str, Stock]:
    """Return the canonical rows for these codes; unknown codes are simply absent."""
    if not codes:
        return {}
    async with db.connection(row_factory=dict_row) as conn:
        cursor = await conn.execute(
            "SELECT stock_code, corp_code, isin_cd, crno, corp_name, asset_type, induty_code, "
            "listed_shares::numeric, market FROM stock_master WHERE stock_code = ANY(%s)", (codes,))
        return {row["stock_code"]: Stock(**row) for row in await cursor.fetchall()}


# What may follow a short name; anything else continues an ordinary word ("레이저" is not "레이").
PARTICLES = ("은|는|이|가|을|를|의|도|만|과|와|랑|이랑|하고|에|에서|한테|에게|보다|처럼|로|으로|부터|까지|"
             "라고|라는|주가|주식")


def match_labels(query: str, labels: list[tuple[str, str]]) -> list[str]:
    """Codes whose (label, code) occurs in the query, in order; of overlapping labels only the longest counts.

    Latin letters and digits never match inside a longer word or number. A name of two or fewer
    characters must also be a whole word, optionally followed by a particle, because it is often
    part of an ordinary one.
    """
    query, spans = query.lower(), []
    for label, code in labels:
        if not (label := label.strip().lower()):
            continue
        before = r"(?<!\w)" if len(label) <= 2 else r"(?<![0-9a-z])" if label[0].isascii() else ""
        after = r"(?![0-9a-z])" if label[-1].isascii() else ""
        if len(label) <= 2:
            after += rf"(?=(?:{PARTICLES})?(?!\w))"
        if label.isdigit():
            after += "(?!원)"  # a six-digit amount, not a code
        spans += [(*found.span(), code) for found in re.finditer(before + re.escape(label) + after, query)]
    kept = []
    for span in sorted(spans, key=lambda s: (s[0] - s[1], s[0])):
        if all(span[1] <= other[0] or other[1] <= span[0] for other in kept):
            kept.append(span)
    return list(dict.fromkeys(code for _, _, code in sorted(kept)))


async def mentioned_stocks(query: str) -> list[Stock]:
    """Stocks, held or not, that the question names by name or code, in question order."""
    if not query.strip():
        return []
    async with db.connection(row_factory=dict_row) as conn:
        cursor = await conn.execute(
            "SELECT stock_code, corp_code, isin_cd, crno, corp_name, asset_type, induty_code, "
            "listed_shares::numeric, market FROM stock_master "
            "WHERE strpos(lower(%(q)s), lower(corp_name)) > 0 OR strpos(lower(%(q)s), lower(stock_code)) > 0",
            {"q": query})
        stocks = {row["stock_code"]: Stock(**row) for row in await cursor.fetchall()}
    labels = [(label, code) for code, stock in stocks.items() for label in (stock.corp_name, code)]
    return [stocks[code] for code in match_labels(query, labels)]


async def search_stocks(query: str) -> list[dict]:
    """Exact code first, then exact, prefix and substring name matches; at most eight."""
    if not query:
        return []
    async with db.connection(row_factory=dict_row) as conn:
        cursor = await conn.execute(
            """SELECT stock_code, corp_name, market
               FROM stock_master
               WHERE stock_code = upper(%(q)s)
                  OR strpos(lower(corp_name), lower(%(q)s)) > 0
               ORDER BY CASE WHEN stock_code = upper(%(q)s) THEN 0
                             WHEN lower(corp_name) = lower(%(q)s) THEN 1
                             WHEN starts_with(lower(corp_name), lower(%(q)s)) THEN 2
                             ELSE 3 END,
                        length(corp_name), stock_code
               LIMIT 8""", {"q": query})
        return await cursor.fetchall()
