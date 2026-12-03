"""Ingest DART filings for one stock using Module 1's issuer mapping."""

import argparse
import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from io import BytesIO
import json
import logging
from pathlib import Path
import re
from xml.etree import ElementTree
from zipfile import ZipFile, is_zipfile

import httpx
import psycopg
from psycopg.rows import dict_row
from redis.exceptions import LockNotOwnedError

from backend import dart_rag, db
from backend.dart_chunks import chunk_document


DART_API = "https://opendart.fss.or.kr/api/"
# endpoint, shares, price, exercise-period prefix, refixing floor as published by OpenDART DS005.
# The floor (시가하락에 따른 전환가액·행사가액 조정 / 최저 조정가액) exists on the CB and BW decisions
# since 2020-07-06; the EB decision has no such field.
FLOOR_FIELD = "act_mktprcfl_cvprc_lwtrsprc"
BONDS = {
    "CB": ("cvbdIsDecsn.json", "cvisstk_cnt", "cv_prc", "cvrqpd", FLOOR_FIELD),
    "BW": ("bdwtIsDecsn.json", "nstk_isstk_cnt", "ex_prc", "expd", FLOOR_FIELD),
    "EB": ("exbdIsDecsn.json", "extg_stkcnt", "ex_prc", "exrqpd", None),
}
# Exchange filings that announce a new conversion/exercise/exchange price for an issued bond.
ADJUSTMENT_REPORTS = (("신주인수권행사가액의조정", "BW"), ("전환가액의조정", "CB"), ("교환가액의조정", "EB"))
UPSERT_EVENT = """
INSERT INTO overhang_events (corp_code, bond_type_issue_no, board_resolution_date,
    event_type, convertible_shares, conversion_price, refixing_floor_price,
    exercise_start_date, exercise_end_date, rcept_no)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (corp_code, bond_type_issue_no, board_resolution_date) DO UPDATE SET
    event_type = EXCLUDED.event_type, convertible_shares = EXCLUDED.convertible_shares,
    conversion_price = EXCLUDED.conversion_price, refixing_floor_price = EXCLUDED.refixing_floor_price,
    exercise_start_date = EXCLUDED.exercise_start_date,
    exercise_end_date = EXCLUDED.exercise_end_date, rcept_no = EXCLUDED.rcept_no,
    updated_at = CURRENT_TIMESTAMP
WHERE overhang_events.rcept_no <= EXCLUDED.rcept_no
"""
# conversion_price stays the published one; the adjustment lives beside it. The receipt guard keeps
# an older adjustment filing from overwriting a newer one, whatever order they are ingested in.
ADJUST_EVENT = """
UPDATE overhang_events SET adjusted_price = %(adjusted_price)s, adjusted_shares = %(adjusted_shares)s,
    adjusted_date = %(adjusted_date)s, adjusted_rcept_no = %(adjusted_rcept_no)s,
    adjustment_uncertain = FALSE, updated_at = CURRENT_TIMESTAMP
WHERE id = %(id)s AND (adjusted_rcept_no IS NULL OR adjusted_rcept_no < %(adjusted_rcept_no)s)
"""
# An unreadable or unmatched adjustment keeps the last confirmed price but flags it as unknown.
FLAG_EVENT = """
UPDATE overhang_events SET adjusted_rcept_no = %(adjusted_rcept_no)s, adjustment_uncertain = TRUE,
    updated_at = CURRENT_TIMESTAMP
WHERE id = %(id)s AND (adjusted_rcept_no IS NULL OR adjusted_rcept_no < %(adjusted_rcept_no)s)
"""
INSERT_CHUNK = """
INSERT INTO dart_chunks (corp_code, rcept_no, chunk_no, report_nm, rcept_dt,
    chunk_text, embedding, search_tsv)
VALUES (%s, %s, %s, %s, %s, %s, %s::vector, to_tsvector('simple', %s))
"""
LOCK_SECONDS = 600
# document.xml answers HTTP 200 with <result><status>014</status></result> when a filing,
# typically an [첨부정정], has no original file. Every other status must be retried.
MISSING_DOCUMENT = "014"
logger = logging.getLogger(__name__)


def _optional(value):
    value = str(value).strip() if value is not None else ""
    return None if value in {"", "-", "해당없음"} else value


def _date(value):
    value = _optional(value)
    if value is None:
        return None
    match = re.fullmatch(r"(\d{4})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})\s*[일.]?", value)
    if match:
        return date(*map(int, match.groups()))
    return date.fromisoformat(value)


def _receipt(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{14}", value):
        raise ValueError("DART receipt must have 14 digits")
    return value


def _price(value):
    text = _optional(value)
    price = Decimal(text.replace(",", "")) if text is not None else None
    if price is not None and (not price.is_finite() or price < 0 or price >= 10**16
                              or price != price.quantize(Decimal("0.01"))):
        raise ValueError("price outside NUMERIC(18,2)")
    return price


def parse_event(corp_code: str, kind: str, row: dict) -> tuple:
    _, share_field, price_field, period, floor_field = BONDS[kind]
    if row["corp_code"] != corp_code:
        raise ValueError("DART returned a different issuer")
    board_date = _date(row["bddd"])
    if board_date is None:
        raise ValueError("missing board resolution date")
    shares = Decimal(str(row[share_field]).replace(",", ""))
    if not shares.is_finite() or shares != shares.to_integral_value() or not 0 <= shares < 2**63:
        raise ValueError("invalid convertible share count")
    price = _price(row.get(price_field))
    floor = _price(row.get(floor_field)) if floor_field else None
    return (corp_code, _optional(row.get("bd_tm")), board_date, kind, int(shares), price, floor,
            _date(row.get(period + "_bgd")), _date(row.get(period + "_edd")), _receipt(row["rcept_no"]))


def adjustment_kind(report_nm: str) -> str | None:
    """CB, BW or EB when the filing announces an adjusted conversion/exercise/exchange price."""
    name = re.sub(r"\s+", "", report_nm)
    return next((kind for title, kind in ADJUSTMENT_REPORTS if title in name), None)


@dataclass(frozen=True)
class Adjustment:
    adjusted_on: date | None
    # issue number (digits only) -> (adjusted price, adjusted share count); None where unreadable
    issues: dict[str, tuple[Decimal | None, int | None]]


def _issue_number(value) -> str | None:
    digits = re.sub(r"\D", "", str(value or ""))
    return digits.lstrip("0") or None if digits else None


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _adjusted_columns(table: list[list[str]]):
    """(header row index, issue column, adjusted column, is share column) or None."""
    for i, row in enumerate(table):
        issue = next((j for j, cell in enumerate(row) if "회차" in cell), None)
        adjusted = next((j for j, cell in enumerate(row) if re.search(r"조정\s*후", cell)), None)
        if issue is None or adjusted is None:
            continue
        header = " ".join(" ".join(cells) for cells in table[:i + 1])
        if "주식수" in row[adjusted]:
            return i, issue, adjusted, True
        if "가액" in header:
            return i, issue, adjusted, False
    return None


def parse_adjustment(chunks: list[str]) -> Adjustment:
    """Read the adjusted price (and share count when given) per issue from an adjustment filing.

    Raise ValueError when no adjusted-price table is found: the caller then treats the filing as
    uncertain instead of guessing.
    """
    prices, shares, adjusted_on = {}, {}, None
    for chunk in chunks:
        table = [_cells(line) for line in chunk.splitlines()
                 if line.startswith("|") and not re.fullmatch(r"[|\s:-]+", line)]
        for row in table:
            if adjusted_on is None and row and "조정일" in row[0]:
                for cell in row[1:]:
                    with suppress(ValueError):
                        adjusted_on = _date(cell)
                        break
        columns = _adjusted_columns(table)
        if columns is None:
            continue
        header, issue_col, value_col, is_shares = columns
        for row in table[header + 1:]:
            if max(issue_col, value_col) >= len(row) or (issue := _issue_number(row[issue_col])) is None:
                continue
            try:
                if is_shares:
                    value = Decimal(row[value_col].replace(",", ""))
                    value = int(value) if value.is_finite() and value == value.to_integral_value() \
                        and 0 < value < 2**63 else None
                else:
                    value = _price(row[value_col])
                    value = value if value else None
            except (ArithmeticError, ValueError):
                value = None
            (shares if is_shares else prices)[issue] = value
    if not prices:
        raise ValueError("no adjusted price table in the DART filing")
    return Adjustment(adjusted_on, {issue: (price, shares.get(issue)) for issue, price in prices.items()})


def plan_adjustment(kind: str, receipt: str, filed: date, parsed: Adjustment | None,
                    events: list[dict]) -> dict[int, dict]:
    """Event id -> new adjustment values for one adjustment filing.

    An issue gets the adjusted price only when exactly one bond of that kind carries the filing's
    issue number. Otherwise every bond the filing could belong to is flagged uncertain: all of that
    kind when the filing could not be parsed, the same-numbered ones when the match is ambiguous or
    the price unreadable, and the unnumbered ones when no bond carries the number. Bonds already
    adjusted by a newer filing are left alone.
    """
    candidates = [e for e in events if e["event_type"] == kind and e["board_resolution_date"] <= filed]
    confirmed = {"adjusted_date": (parsed.adjusted_on if parsed else None) or filed,
                 "adjusted_rcept_no": receipt, "adjustment_uncertain": False}
    uncertain = {"adjusted_rcept_no": receipt, "adjustment_uncertain": True}
    plan = {}
    if parsed is None:
        plan = {e["id"]: uncertain for e in candidates}
    else:
        for issue, (price, shares) in parsed.issues.items():
            same = [e for e in candidates if _issue_number(e["bond_type_issue_no"]) == issue]
            if len(same) == 1 and price is not None:
                plan[same[0]["id"]] = {"adjusted_price": price, "adjusted_shares": shares, **confirmed}
            else:
                for e in same or [e for e in candidates if _issue_number(e["bond_type_issue_no"]) is None]:
                    plan.setdefault(e["id"], uncertain)
    newer = {e["id"] for e in candidates if e["adjusted_rcept_no"] and e["adjusted_rcept_no"] >= receipt}
    return {id: values for id, values in plan.items() if id not in newer}


def _document_status(data: bytes) -> str | None:
    """The OpenDART status code when document.xml returned a status XML instead of a ZIP."""
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        return None
    status = root.findtext("status") if root.tag == "result" else None
    return status.strip() if status and status.strip() else None


def _document_chunks(archive: bytes) -> list[str]:
    chunks = []
    with ZipFile(BytesIO(archive)) as package:
        for name in package.namelist():
            if name.lower().endswith((".xml", ".html", ".htm")):
                data = package.read(name)
                try:
                    markup = data.decode("utf-8-sig")
                except UnicodeDecodeError:
                    markup = data.decode("cp949")
                chunks.extend(chunk_document(markup))
    if not chunks:
        raise ValueError("DART archive contains no document text")
    return chunks


class DartETL:
    def __init__(self, redis, http, api_key):
        self.redis = redis
        self.http = http
        self.api_key = api_key
        self._pending_ingests: dict[str, asyncio.Task] = {}
        # Filings that answered 014. They can never be indexed, so on-demand ingestion does not retry them.
        self._without_document: set[str] = set()
        self._lock_calls: set[asyncio.Task] = set()
        self._resuming: dict[str, asyncio.Task] = {}
        self._resume_turn = asyncio.Semaphore(1)

    async def has_recent_chunks(self, corp_code: str, start: date, end: date) -> bool:
        async with db.connection() as conn:
            cursor = await conn.execute(
                "SELECT 1 FROM dart_chunks WHERE corp_code = %s AND rcept_dt BETWEEN %s AND %s LIMIT 1",
                (corp_code, start, end))
            return await cursor.fetchone() is not None

    async def ingest_missing_stock(self, stock_code: str, corp_code: str, start: date, end: date):
        if not self.api_key:
            return
        # Chunks of some filings do not mean every filing is indexed, so an indexed issuer is checked too.
        # It already has something to search: the caller does not wait for the rest.
        indexed = await self.has_recent_chunks(corp_code, start, end)
        task = self.start_ingest(stock_code, corp_code, start, end, only_missing=indexed)
        if not indexed:
            # A short-lived SSE request can finish while the issuer continues indexing.
            await asyncio.shield(task)

    def start_ingest(self, stock_code: str, corp_code: str, start: date, end: date, *,
                     only_missing: bool = False) -> asyncio.Task:
        """Index the issuer in the background, one task per issuer. Callers wait without cancelling it.

        `only_missing` first asks DART whether any filing with a document is still unindexed.
        """
        async def ingest():
            try:
                async with asyncio.timeout(LOCK_SECONDS):
                    if only_missing and not any(
                            row["has_document"] for row in await self.unindexed_filings(corp_code, start, end)):
                        return
                    await self.ingest_stock(stock_code, start, end)
            except Exception as exc:
                logger.warning("On-demand DART ingestion failed (%s)", type(exc).__name__)
            finally:
                self._pending_ingests.pop(corp_code, None)

        task = self._pending_ingests.get(corp_code)
        if task is None:
            task = self._pending_ingests[corp_code] = asyncio.create_task(ingest())
        return task

    def resume_ingest(self, stock_code: str, corp_code: str, start: date, end: date) -> None:
        """Finish a cut-off ingest in the background, one issuer at a time.

        Issuers resumed together would share the GPU and could all run out of LOCK_SECONDS before any
        large filing is committed. start_ingest() does not queue, so a question's own stocks go first.
        """
        async def resume():
            async with self._resume_turn:
                await asyncio.shield(self.start_ingest(stock_code, corp_code, start, end))

        if corp_code not in self._resuming:
            task = self._resuming[corp_code] = asyncio.create_task(resume())
            task.add_done_callback(lambda _: self._resuming.pop(corp_code, None))

    async def unindexed_filings(self, corp_code: str, start: date, end: date) -> list[dict]:
        """Filings DART lists for the issuer that have no chunk yet, newest first.

        `has_document` is False for a filing already known to have no original file.
        """
        params = {"corp_code": corp_code, "bgn_de": start.strftime("%Y%m%d"), "end_de": end.strftime("%Y%m%d")}
        listed, page, pages = {}, 1, 1
        while page <= pages:
            reports, pages = await self._list("list.json", **params, page_no=page, page_count=100)
            for report in reports:
                if report["corp_code"] != corp_code:
                    raise ValueError("DART returned a filing from a different issuer")
                listed[_receipt(report["rcept_no"])] = report
            page += 1
        if not listed:
            return []
        async with db.connection() as conn:
            cursor = await conn.execute("SELECT DISTINCT rcept_no FROM dart_chunks WHERE rcept_no = ANY(%s)",
                                        (list(listed),))
            indexed = {receipt for receipt, in await cursor.fetchall()}
        rows = [{"rcept_no": receipt, "report_nm": report["report_nm"].strip(),
                 "rcept_dt": date.fromisoformat(report["rcept_dt"]),
                 "has_document": receipt not in self._without_document}
                for receipt, report in listed.items() if receipt not in indexed]
        return sorted(rows, key=lambda row: (row["rcept_dt"], row["rcept_no"]), reverse=True)

    async def close(self):
        tasks = (*self._resuming.values(), *self._pending_ingests.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Cancelled ingests may still be giving their issuer lock back.
        while self._lock_calls:
            await asyncio.gather(*self._lock_calls, return_exceptions=True)

    async def _request(self, endpoint, **params):
        if not self.api_key:
            raise ValueError("DART_API_KEY is required")
        try:
            response = await self.http.get(DART_API + endpoint, timeout=30,
                                           params={"crtfc_key": self.api_key, **params})
        except httpx.RequestError:
            raise RuntimeError(f"DART request failed for {endpoint}") from None
        if not response.is_success:
            raise RuntimeError(f"DART {endpoint} returned HTTP {response.status_code}")
        return response.content

    async def financial_statement(self, corp_code: str, year: int, period: str, basis: str) -> dict:
        """One fnlttSinglAcntAll response ({"status", "list"}) with amounts as Decimal."""
        raw = await self._request("fnlttSinglAcntAll.json", corp_code=corp_code, bsns_year=str(year),
                                  reprt_code=period, fs_div=basis)
        return json.loads(raw, parse_float=Decimal)

    async def _list(self, endpoint, **params):
        payload = json.loads(await self._request(endpoint, **params), parse_float=Decimal)
        if payload["status"] == "013":
            return [], 0
        if payload["status"] != "000":
            raise RuntimeError(f"DART {endpoint} returned status {payload['status']}")
        return payload["list"], int(payload.get("total_page", 1))

    async def ingest_stock(self, stock_code: str, start: date, end: date) -> bool:
        """Return False for excluded/unmapped securities or an already running issuer."""
        if start > end:
            raise ValueError("start must precede end")
        async with db.connection() as conn:
            cursor = await conn.execute(
                "SELECT corp_code FROM stock_master WHERE stock_code = %s "
                "AND asset_type = 'STOCK' AND corp_code IS NOT NULL", (stock_code,))
            issuer = await cursor.fetchone()
        if not issuer:
            return False
        corp_code, = issuer
        # redis-py uses SET NX PX and token-checked Lua for extension and release.
        lock = self.redis.lock(f"etl_lock:{corp_code}", timeout=LOCK_SECONDS, thread_local=False)
        # A cancelled SET NX may already have reached Redis and an interrupted release would keep the
        # issuer locked for LOCK_SECONDS, so both run to the end outside the cancelled caller.
        acquiring = self._tracked(lock.acquire(blocking=False))
        try:
            if not await asyncio.shield(acquiring):
                return False
        except asyncio.CancelledError:
            self._tracked(self._release_acquired(acquiring, lock))
            raise
        try:
            async with asyncio.TaskGroup() as tasks:
                renewal = tasks.create_task(self._renew(lock))
                try:
                    await self._ingest(corp_code, start, end)
                finally:
                    renewal.cancel()
        finally:
            await asyncio.shield(self._tracked(self._release(lock)))
        return True

    @staticmethod
    async def _release(lock):
        with suppress(LockNotOwnedError):
            await lock.release()

    def _tracked(self, operation) -> asyncio.Task:
        """A lock command that finishes even when its caller is cancelled (await it through shield)."""
        task = asyncio.create_task(operation)
        self._lock_calls.add(task)
        task.add_done_callback(self._lock_calls.discard)
        return task

    async def _release_acquired(self, acquiring, lock):
        if await acquiring:
            await self._release(lock)

    @staticmethod
    async def _renew(lock):
        while True:
            await asyncio.sleep(LOCK_SECONDS // 3)
            await lock.reacquire()

    async def _ingest(self, corp_code, start, end):
        params = {"corp_code": corp_code, "bgn_de": start.strftime("%Y%m%d"),
                  "end_de": end.strftime("%Y%m%d")}
        events = []
        for kind, (endpoint, *_) in BONDS.items():
            rows, _ = await self._list(endpoint, **params)
            events.extend(parse_event(corp_code, kind, row) for row in rows)
        if events:
            async with db.connection() as conn, conn.cursor() as cursor:
                await cursor.executemany(UPSERT_EVENT, events)

        page = 1
        while True:
            reports, pages = await self._list("list.json", **params, page_no=page, page_count=100)
            for report in reports:
                if report["corp_code"] != corp_code:
                    raise ValueError("DART returned a filing from a different issuer")
                if kind := adjustment_kind(report["report_nm"]):
                    await self._apply_adjustment(corp_code, kind, report)
                await self._index_report(corp_code, report)
            if page >= pages:
                break
            page += 1

    async def _apply_adjustment(self, corp_code, kind, report):
        """Record an adjustment filing on the bond it names, or flag the bonds it may concern."""
        receipt = _receipt(report["rcept_no"])
        data = await self._request("document.xml", rcept_no=receipt)
        parsed = None
        if is_zipfile(BytesIO(data)):
            try:
                parsed = parse_adjustment(await asyncio.to_thread(_document_chunks, data))
            except ValueError:
                logger.warning("DART adjustment filing %s could not be parsed; marked uncertain", receipt)
        elif (status := _document_status(data)) != MISSING_DOCUMENT:
            raise RuntimeError(f"DART document.xml returned status {status}" if status
                               else "DART document.xml returned neither a ZIP nor a status")
        async with db.connection(row_factory=dict_row) as conn:
            cursor = await conn.execute(
                "SELECT id, event_type, bond_type_issue_no, board_resolution_date, adjusted_rcept_no "
                "FROM overhang_events WHERE corp_code = %s AND event_type = %s", (corp_code, kind))
            events = await cursor.fetchall()
            plan = plan_adjustment(kind, receipt, date.fromisoformat(report["rcept_dt"]), parsed, events)
            for id, values in plan.items():
                await conn.execute(FLAG_EVENT if values["adjustment_uncertain"] else ADJUST_EVENT,
                                   {"id": id, **values})

    async def _index_report(self, corp_code, report):
        receipt = _receipt(report["rcept_no"])
        async with db.connection() as conn:
            cursor = await conn.execute("SELECT 1 FROM dart_chunks WHERE rcept_no = %s LIMIT 1", (receipt,))
            if await cursor.fetchone():
                return  # Receipts are immutable; a correction has its own receipt.
        data = await self._request("document.xml", rcept_no=receipt)
        if not is_zipfile(BytesIO(data)):
            status = _document_status(data)
            if status == MISSING_DOCUMENT:
                # Skip only this filing so older filings of the issuer are still indexed.
                logger.warning("Skipping DART filing %s: document.xml returned status %s (no file)",
                               receipt, status)
                self._without_document.add(receipt)
                return
            if status is not None:
                raise RuntimeError(f"DART document.xml returned status {status}")
            raise RuntimeError("DART document.xml returned neither a ZIP nor a status")
        chunks = await asyncio.to_thread(_document_chunks, data)
        report_date = date.fromisoformat(report["rcept_dt"])
        # Embed before opening a transaction. GPU inference is serialized and slow, and a
        # pooled connection must not sit idle in a transaction while it waits.
        rows = []
        for start in range(0, len(chunks), dart_rag.BATCH_SIZE):
            batch = chunks[start:start + dart_rag.BATCH_SIZE]
            vectors = await dart_rag.embed(batch)
            for i, (text, vector) in enumerate(zip(batch, vectors, strict=True), start):
                tokens = await dart_rag.keywords(text)
                rows.append((corp_code, receipt, i, report["report_nm"], report_date,
                             text, json.dumps(vector, allow_nan=False), " ".join(tokens)))
        # One transaction per receipt. A failed embedding or insert leaves no partial searchable filing.
        async with db.connection() as conn, conn.cursor() as cursor:
            await cursor.executemany(INSERT_CHUNK, rows)


def migrate():
    migrations = Path(__file__).with_name("migrations")
    with psycopg.connect(autocommit=True) as conn:
        for name in ("004_module4.sql", "005_stock_market.sql", "006_price_card_log.sql",
                     "007_overhang_refixing.sql", "008_price_card_two_levels.sql"):
            conn.execute((migrations / name).read_text(encoding="utf-8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--migrate", required=True, action="store_true")
    parser.parse_args()
    migrate()
