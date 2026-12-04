"""Prepare one account snapshot for Module 3 using the Module 2, 4 and 5 clients."""

import asyncio
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal
import logging

from psycopg.rows import dict_row

from backend import db
from backend.broker import BrokerConnector, DailyBar, FiveDayFlow, Holding
from backend.connectors import ExternalConnectors
from backend.dart_etl import DartETL
from backend.finance_calc import ANNUAL, THIRD, DartReports, LockupRelease
from backend.market_time import KST, confirmed_day
from backend.stock_master import fetch_stocks
from backend.sync_stock_master import Stock


logger = logging.getLogger(__name__)
# The market phase and the workers' evidence run one after the other within evidence.COLLECT_SECONDS (15s),
# so every optional source here ends by this deadline and leaves the rest to the workers.
MARKET_SECONDS = 9
INGEST_TIMEOUT = 6
# Ingestion stops this long before the deadline: the events already stored still need one query.
EVENT_RESERVE = 2
# Ingestion also stops this long before the deadline: the DART RAG lockup fallback waits for it and then
# runs two searches. Measured 2026-12-04 on the RTX 5060 Laptop, models warm: two concurrent searches
# (bge-m3 query + 48 reranked 1,800-char chunks each, one gpu_semaphore) took 3.18-3.52s, median 3.28s
# over 10 runs. A background resume_ingest batch can hold the GPU for part of the rest.
LOCKUP_RESERVE = 4


@dataclass
class ScoreInputs:
    stock: Stock
    flow: FiveDayFlow
    bars: tuple[DailyBar, ...] = ()
    reports: DartReports | None = None
    releases: list[LockupRelease] | None = None
    events: list[dict] | None = None


async def outstanding_events(corp_code: str, on: date) -> list[dict]:
    async with db.connection(row_factory=dict_row) as conn:
        cursor = await conn.execute(
            "SELECT corp_code, event_type, bond_type_issue_no, convertible_shares, conversion_price, "
            "refixing_floor_price, adjusted_price, adjusted_shares, adjusted_date, adjustment_uncertain, "
            "board_resolution_date, exercise_start_date, exercise_end_date, rcept_no "
            "FROM overhang_events WHERE corp_code = %s AND board_resolution_date <= %s "
            "AND (exercise_end_date IS NULL OR exercise_end_date >= %s) "
            "ORDER BY board_resolution_date DESC, id", (corp_code, on, on))
        return await cursor.fetchall()


async def financial_reports(etl: DartETL, corp_code: str, on: date) -> DartReports:
    """Annual and Q3 reports of the comparison year and, for the YoY Q4 score, the year before it."""
    reports = {}

    async def load(year, period, basis):
        reports[year, period, basis] = await etl.financial_statement(corp_code, year, period, basis)

    for year in (on.year - 1, on.year - 2):
        for basis in ("CFS", "OFS"):
            async with asyncio.TaskGroup() as group:
                for key in ((y, period, basis) for y in (year, year - 1) for period in (ANNUAL, THIRD)):
                    if key not in reports:
                        group.create_task(load(*key))
            pair = [reports[year, period, basis] for period in (ANNUAL, THIRD)]
            if all(item["status"] == "000" and item["list"] for item in pair):
                return reports
        if on.month > 3 or any(reports[year, ANNUAL, div]["status"] != "013"
                               for div in ("CFS", "OFS")):
            break
    return reports


class MarketData:
    def __init__(self, broker: BrokerConnector, etl: DartETL, external: ExternalConnectors):
        self.broker = broker
        self.etl = etl
        self.external = external

    async def collect(self):
        """Gather one snapshot; a failing source degrades its holding instead of the diagnosis.

        Only the balance and stock_master lookups are fatal. Every other source records a
        Korean warning and leaves its score input unknown, so the scorecard leaves that part
        (and the total) unset rather than guessing.
        """
        now = self.broker.clock().astimezone(KST)
        on = now.date()
        warnings: list[str] = []
        clock = asyncio.get_running_loop().time
        deadline = clock() + MARKET_SECONDS

        async def optional(operation, warning, default=None, late=None):
            # `late`, when given, replaces `warning` for a source the deadline cut off.
            try:
                async with asyncio.timeout_at(deadline):
                    return await operation
            except Exception as exc:  # CancelledError is not an Exception and still propagates.
                logger.warning("Score input unavailable (%s)", type(exc).__name__)
                warnings.append(late if late and isinstance(exc, TimeoutError) else warning)
                return default

        async def ingest(stock):
            # Module 4 owns the issuer lock, index and correction-safe event upserts. A timed-out
            # ingest keeps the receipts it finished and the rest is indexed in the background: a filing
            # longer than INGEST_TIMEOUT would otherwise start over in every request.
            window = on - timedelta(days=90), on
            stop = deadline - max(EVENT_RESERVE, LOCKUP_RESERVE)
            try:
                async with asyncio.timeout_at(min(clock() + INGEST_TIMEOUT, stop)):
                    finished = await self.etl.ingest_stock(stock.stock_code, *window)
            except TimeoutError:
                self.etl.resume_ingest(stock.stock_code, stock.corp_code, *window)
                raise
            if not finished:
                raise RuntimeError("Another ingest holds the issuer lock")

        async def stored_events(stock, ingested):
            await ingested
            return await optional(outstanding_events(stock.corp_code, on),
                                  f"{stock.corp_name} 오버행 이벤트를 불러오지 못해 오버행 점수를 산정하지 않았습니다.")

        async def score_inputs(stock, issuer):
            # issuer: the (ingested, events) tasks shared by the issuer's listings, or None.
            code, name = stock.stock_code, stock.corp_name
            async with asyncio.TaskGroup() as group:
                flow = group.create_task(optional(
                    self.broker.get_five_day_flow(code, as_of=now, asset_type=stock.asset_type),
                    f"{name} 최근 5거래일 확정 수급을 불러오지 못해 정량 점수에서 제외했습니다."))
                if stock.asset_type == "STOCK":
                    # Both MA windows must end on a completed trading session.
                    end = confirmed_day(now)
                    bars = group.create_task(optional(
                        self.broker.get_daily_bars(code, end - timedelta(days=60), end, asset_type=stock.asset_type),
                        f"{name} 일봉을 불러오지 못해 모멘텀 점수를 산정하지 않았습니다.", ()))
                    # Shielded: a lockup cut off by the deadline must not cancel the issuer's shared ingest.
                    indexed = asyncio.shield(issuer[0]) if issuer else None
                    lockup = group.create_task(optional(
                        self.external.get_lockup(asdict(stock), as_of=on, indexed=indexed),
                        f"{name} 보호예수 자료를 불러오지 못해 오버행 점수를 산정하지 않았습니다.",
                        late=f"{name} 보호예수 조회가 제한 시간 안에 끝나지 않아 오버행 점수를 산정하지 않았습니다."))
                    events = await issuer[1] if issuer else None
            if flow.result() is None:
                return None
            inputs = ScoreInputs(stock, flow.result())
            if stock.asset_type == "STOCK":
                inputs.bars = bars.result()
                inputs.events = events
                # None: the lookup failed and already left its warning.
                status = lockup.result() and lockup.result()["status"]
                if status == "ok":
                    inputs.releases = lockup.result()["releases"]
                elif status == "unavailable":
                    # Neither FSC nor the indexed filings hold a release schedule for the next 30 days.
                    warnings.append(f"{name} 보호예수 해제 일정을 확인할 자료가 없어 오버행 점수를 산정하지 않았습니다.")
            return inputs

        async with asyncio.TaskGroup() as group:
            macro = group.create_task(optional(self.external.get_macro_context(as_of=on),
                                               "환율·금리 자료를 불러오지 못했습니다."))
            balance = await self.broker.get_balance()
            master = await fetch_stocks([item.stock_code for item in balance.holdings])
            issuers, reports, jobs = {}, {}, {}
            for code, stock in master.items():
                corp = stock.corp_code
                if stock.asset_type == "STOCK" and corp and corp not in issuers:
                    ingested = group.create_task(optional(
                        ingest(stock), f"{stock.corp_name} 최신 공시 적재가 끝나지 않아 저장된 공시로 분석했습니다."))
                    issuers[corp] = ingested, group.create_task(stored_events(stock, ingested))
                    reports[corp] = group.create_task(optional(
                        financial_reports(self.etl, corp, on),
                        f"{stock.corp_name} 재무제표를 불러오지 못해 실적 점수를 산정하지 않았습니다."))
                jobs[code] = group.create_task(score_inputs(stock, issuers.get(corp)))
        inputs = {code: job.result() for code, job in jobs.items() if job.result() is not None}
        for item in inputs.values():
            if item.stock.corp_code in reports:
                item.reports = reports[item.stock.corp_code].result()
        return balance, on, macro.result(), inputs, list(dict.fromkeys(warnings))

    async def orderable_cash(self, holding: Holding | None = None) -> Decimal:
        return await self.broker.get_orderable_cash(holding)
