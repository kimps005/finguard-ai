"""Ingest DART filings for one stock using Module 1's issuer mapping."""

import argparse
import asyncio
from contextlib import suppress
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
from redis.exceptions import LockNotOwnedError

from backend import dart_rag, db
from backend.dart_chunks import chunk_document


DART_API = "https://opendart.fss.or.kr/api/"
# endpoint, shares, price, exercise-period prefix as published by OpenDART DS005
BONDS = {
    "CB": ("cvbdIsDecsn.json", "cvisstk_cnt", "cv_prc", "cvrqpd"),
    "BW": ("bdwtIsDecsn.json", "nstk_isstk_cnt", "ex_prc", "expd"),
    "EB": ("exbdIsDecsn.json", "extg_stkcnt", "ex_prc", "exrqpd"),
}
UPSERT_EVENT = """
INSERT INTO overhang_events (corp_code, bond_type_issue_no, board_resolution_date,
    event_type, convertible_shares, conversion_price, exercise_start_date, exercise_end_date, rcept_no)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (corp_code, bond_type_issue_no, board_resolution_date) DO UPDATE SET
    event_type = EXCLUDED.event_type, convertible_shares = EXCLUDED.convertible_shares,
    conversion_price = EXCLUDED.conversion_price, exercise_start_date = EXCLUDED.exercise_start_date,
    exercise_end_date = EXCLUDED.exercise_end_date, rcept_no = EXCLUDED.rcept_no,
    updated_at = CURRENT_TIMESTAMP
WHERE overhang_events.rcept_no <= EXCLUDED.rcept_no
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


def parse_event(corp_code: str, kind: str, row: dict) -> tuple:
    _, share_field, price_field, period = BONDS[kind]
    if row["corp_code"] != corp_code:
        raise ValueError("DART returned a different issuer")
    board_date = _date(row["bddd"])
    if board_date is None:
        raise ValueError("missing board resolution date")
    shares = Decimal(str(row[share_field]).replace(",", ""))
    if not shares.is_finite() or shares != shares.to_integral_value() or not 0 <= shares < 2**63:
        raise ValueError("invalid convertible share count")
    price_text = _optional(row.get(price_field))
    price = Decimal(price_text.replace(",", "")) if price_text is not None else None
    if price is not None and (not price.is_finite() or price < 0 or price >= 10**16
                              or price != price.quantize(Decimal("0.01"))):
        raise ValueError("price outside NUMERIC(18,2)")
    return (corp_code, _optional(row.get("bd_tm")), board_date, kind, int(shares), price,
            _date(row.get(period + "_bgd")), _date(row.get(period + "_edd")), _receipt(row["rcept_no"]))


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
                await self._index_report(corp_code, report)
            if page >= pages:
                break
            page += 1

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
        for name in ("004_module4.sql", "005_stock_market.sql", "006_price_card_log.sql"):
            conn.execute((migrations / name).read_text(encoding="utf-8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--migrate", required=True, action="store_true")
    parser.parse_args()
    migrate()
