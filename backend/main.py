import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from decimal import DecimalException
import logging
import os
from typing import Annotated, Literal
from weakref import WeakValueDictionary

from fastapi import FastAPI, Path, Query, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
import psycopg
from redis.exceptions import RedisError

from backend import bot_api, card_scoring, dart_rag, db, metrics, price_card
from backend import health as health_checks
from backend.broker import BrokerConfigurationError, BrokerConnector, BrokerError
from backend.connectors import ExternalConnectors
from backend.conversation import MAX_TURNS
from backend.dart_etl import DartETL
from backend.internal_auth import InternalTokenMiddleware, configured_token
from backend.market_time import KST, candle_poll_delay
from backend.portfolio_graph import build_graph, target_codes
from backend.portfolio_market import MarketData
from backend.price_bands import StockPriceUnavailable, price_band_updates, stock_price_band_updates
from backend.redaction import redacted
from backend.report import account_view
from backend.serialization import dump
from backend.stock_master import search_stocks
from backend.timing import timed
from backend.toss_broker import TossSettings, toss_account


logger = logging.getLogger(__name__)
candle_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
PUBLIC_FIELDS = ["intent_type", "account_summary", "holdings", "quant_scorecards", "macro_context",
                 "simulation_result", "verified_stock_results", "guardrail_warnings", "final_report", "followup"]


async def keep_krx_session(market_data, interval=300, margin=900):
    """PyKRX logs in to KRX lazily (~8s); keep it ready so quote requests stay under their timeouts."""
    while True:
        try:
            await asyncio.to_thread(market_data.keep_session, margin)
        except Exception as exc:
            logger.warning("KRX session refresh failed (%s)", type(exc).__name__)
        await asyncio.sleep(interval)


async def warm_models(state):
    """Background model load; a failure (no GPU, missing weights) leaves loading to the first request."""
    state.models_warmup = "loading"
    try:
        with timed("startup.warm_models"):
            await dart_rag.warm_up()
    except Exception as exc:
        state.models_warmup = "failed"
        logger.warning("Model warm-up failed (%s)", type(exc).__name__)
    else:
        state.models_warmup = "ready"


@asynccontextmanager
async def lifespan(app: FastAPI):
    configured_token()
    provider = os.getenv("BROKER_PROVIDER", "toss").strip().lower()
    if provider == "toss":
        connector = BrokerConnector.from_env(account=toss_account(TossSettings.from_env()))
    elif provider == "kis":
        connector = BrokerConnector.from_env()
    else:
        raise ValueError("BROKER_PROVIDER must be toss or kis")
    async with AsyncExitStack() as resources:
        # Exit runs in reverse: ETL tasks stop, then the broker clients, then the pool.
        await db.open_pool()
        resources.push_async_callback(db.close_pool)
        broker = await resources.enter_async_context(connector)
        app.state.broker = broker
        app.state.dart_etl = DartETL(broker.redis, broker.http, os.getenv("DART_API_KEY"))
        app.state.external_connectors = ExternalConnectors.from_env(broker.http, broker.redis)
        app.state.market = MarketData(broker, app.state.dart_etl, app.state.external_connectors)
        app.state.graph = build_graph(app.state.market)
        keep_session = getattr(broker.market_data, "keep_session", None)
        krx_task = asyncio.create_task(keep_krx_session(broker.market_data)) if keep_session else None
        warm_task = asyncio.create_task(warm_models(app.state))
        scoring_task = asyncio.create_task(card_scoring.score_daily(broker))
        try:
            yield
        finally:
            warm_task.cancel()
            scoring_task.cancel()
            for task in list(price_card.card_warmups.values()):
                task.cancel()
            if krx_task:
                krx_task.cancel()
            await app.state.dart_etl.close()


app = FastAPI(title="FinGuard AI", lifespan=lifespan)
app.add_middleware(InternalTokenMiddleware)
app.include_router(bot_api.router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready")
async def health_ready(request: Request):
    code, body = await health_checks.readiness(request.app.state)
    return JSONResponse(body, status_code=code, headers={"Cache-Control": "no-store"})


@app.get("/api/v1/account")
async def account_snapshot(request: Request):
    market = request.app.state.market
    try:
        balance = await market.broker.get_balance()
    except BrokerConfigurationError as exc:
        logger.warning("%s", exc)
        return JSONResponse(
            {"code": exc.code, "mode": exc.mode},
            status_code=503,
            headers={"Cache-Control": "no-store"},
        )
    except BrokerError as exc:
        logger.warning("Account lookup failed (%s)", type(exc).__name__)
        return JSONResponse({"code": "account_lookup_failed"}, status_code=502,
                            headers={"Cache-Control": "no-store"})
    snapshot = account_view(balance)
    # The dashboard loads the account once after unlock; start the cards its first question will use.
    price_card.warm_cards(market, target_codes({"user_query": "", "holdings": snapshot["holdings"]}))
    orderable_cash = None
    try:
        orderable_cash = await market.orderable_cash()
    except Exception as exc:
        logger.warning("Orderable cash lookup failed (%s)", type(exc).__name__)
    snapshot["account_summary"]["orderable_cash"] = orderable_cash
    return Response(dump(snapshot), media_type="application/json", headers={"Cache-Control": "no-store"})


@app.get("/api/v1/stocks/search")
async def stock_search(q: Annotated[str, Query(min_length=1, max_length=100)]):
    try:
        return await search_stocks(q.strip())
    except Exception as exc:
        logger.warning("Stock search failed (%s)", type(exc).__name__)
        return JSONResponse({"message": "종목 검색을 완료할 수 없습니다."}, status_code=503)


@app.get("/api/v1/stocks/{stock_code}/candles")
async def stock_candles(request: Request, stock_code: Annotated[str, Path(pattern=r"^[0-9A-Za-z]{6}$")],
                        interval: Literal["10m", "1d", "1w", "1y"] = "10m"):
    broker = request.app.state.broker
    code = stock_code.upper()
    cache_key = f"finguard:candles:v2:{interval}:{code}"
    ttl = {"10m": 15, "1d": 3600, "1w": 3600, "1y": 86400}[interval]
    lock = candle_locks.setdefault(cache_key, asyncio.Lock())
    async with lock:
        try:
            content = await broker.redis.get(cache_key)
        except RedisError:
            content = None
        if content in (None, "", b"", "[]", b"[]"):
            try:
                if interval == "10m":
                    candles = await broker.get_ten_minute_candles(code)
                else:
                    candles = await broker.get_candle_history(code, {"1d": "D", "1w": "W", "1y": "Y"}[interval])
            except (BrokerError, KeyError, TypeError, ValueError, DecimalException) as exc:
                logger.warning("%s candles lookup failed (%s)", interval, redacted(exc))
                candles = []
            content = dump(candles)
            if candles:
                try:
                    await broker.redis.set(cache_key, content, ex=ttl)
                except RedisError:
                    pass
    headers = {"Cache-Control": "no-store"}
    if interval == "10m":
        headers["X-Candle-Poll-After"] = str(candle_poll_delay(broker.clock()))
    if content in ("[]", b"[]"):
        return JSONResponse({"message": "가격 차트를 불러올 수 없습니다."}, status_code=502, headers=headers)
    return Response(content, media_type="application/json", headers=headers)


@app.get("/api/v1/price-cards/hit-rate")
async def card_hit_rate(request: Request, days: Literal["30", "90", "all"] = "90",
                        stock_code: Annotated[str, Query(pattern=r"^[0-9A-Za-z]{6}$")] | None = None):
    today = request.app.state.broker.clock().astimezone(KST).date()
    try:
        report = await card_scoring.hit_rate_report(
            None if days == "all" else int(days), stock_code.upper() if stock_code else None, today)
    except psycopg.Error as exc:
        logger.warning("Card hit rate lookup failed (%s)", type(exc).__name__)
        return JSONResponse({"message": "카드 적중률을 불러올 수 없습니다."}, status_code=503,
                            headers={"Cache-Control": "no-store"})
    return Response(dump(report), media_type="application/json", headers={"Cache-Control": "no-store"})


class TurnModel(BaseModel):
    """One earlier turn the client sends back; the server validates it instead of trusting it."""
    model_config = ConfigDict(extra="forbid")
    user_query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    intent_type: Literal["fast_lookup", "deep_diagnosis", "simulation"]
    target_codes: list[Annotated[str, StringConstraints(pattern=r"^[0-9A-Za-z]{6}$")]] = Field(max_length=3)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    # The stock whose price card is on screen; the answer covers it even when it is not held.
    selected_stock_code: Annotated[str, StringConstraints(pattern=r"^[0-9A-Za-z]{6}$")] | None = None
    history: list[TurnModel] = Field(default=[], max_length=MAX_TURNS)


class PriceBandRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["price_bands"]
    target_stock_code: Annotated[str, StringConstraints(
        strip_whitespace=True, pattern=r"^[0-9A-Za-z]{6}$")] | None = None


def sse(event, data):
    return f"event: {event}\ndata: {dump(data)}\n\n"


async def chat_events(graph, query, selected_stock_code=None, history=(), request_id=None):
    run = metrics.begin(request_id)
    request_id = run.request_id
    outcome = "cancelled"  # stays so when the client closes the stream before it ends
    final = {}
    request = {"user_query": query,
               "selected_stock_code": selected_stock_code.upper() if selected_stock_code else None,
               "history": [turn.model_dump() for turn in history]}
    try:
        yield sse("status", {"node": "router_node", "phase": "started"})
        with timed("chat.total"):
            async for mode, data in graph.astream(
                request, stream_mode=["tasks", "custom", "values"], output_keys=PUBLIC_FIELDS,
            ):
                if mode == "tasks":
                    node = data["name"]
                    started = "input" in data
                    if node.startswith("__") or (started and node == "router_node"):
                        continue
                    phase = "started" if started else ("failed" if data.get("error") else "completed")
                    status = {"node": node, "phase": phase, "task_id": data["id"]}
                    if started and node == "stock_worker":
                        # Name the stock once; the client keeps it for this task's later phases.
                        job = data["input"]
                        status.update(stock_code=job["stock_code"], stock_name=job["name"])
                    yield sse("status", status)
                elif mode == "custom":
                    yield sse("token", data)
                elif mode == "values":
                    final = data
        if "final_report" not in final:
            raise RuntimeError("Graph ended before synthesis")
        outcome = "ok"
        yield sse("done", {"ok": True, "request_id": request_id, **{k: final[k] for k in PUBLIC_FIELDS}})
    except Exception as exc:
        outcome = "failed"
        # Provider errors can contain credential-bearing URLs. Keep them out of SSE and logs.
        logger.error("Portfolio stream failed (%s)", type(exc).__name__)
        yield sse("error", {"message": "계좌 분석을 완료할 수 없습니다.", "request_id": request_id})
        yield sse("done", {"ok": False, "request_id": request_id})
    finally:
        # Written on the object, not through the context: a closed stream may be finalized elsewhere.
        run.intent_type = final.get("intent_type")
        run.target_count = len(final.get("verified_stock_results") or [])
        run.warnings = len(final.get("guardrail_warnings") or [])
        metrics.finish(run, outcome)


async def price_band_events(market, target_stock_code=None):
    yield sse("status", {"node": "market_data_node", "phase": "started"})
    try:
        preliminary = True
        updates = (stock_price_band_updates(market, target_stock_code.upper()) if target_stock_code
                   else price_band_updates(market))
        async for snapshot in updates:
            if preliminary:
                yield sse("price_bands", snapshot)
                preliminary = False
            else:
                yield sse("done", {"ok": True, "mode": "price_bands", **snapshot})
    except StockPriceUnavailable as exc:
        yield sse("error", {"message": str(exc)})
        yield sse("done", {"ok": False})
    except Exception as exc:
        logger.error("Short-term analysis stream failed (%s)", type(exc).__name__)
        yield sse("error", {"message": "2주 가격 카드 분석을 완료할 수 없습니다."})
        yield sse("done", {"ok": False})


@app.post("/api/v1/chat/stream", response_class=StreamingResponse)
async def chat_stream(body: ChatRequest | PriceBandRequest, request: Request):
    request_id = metrics.new_request_id()
    events = (price_band_events(request.app.state.market, body.target_stock_code) if isinstance(body, PriceBandRequest)
              else chat_events(request.app.state.graph, body.user_query, body.selected_stock_code, body.history,
                          request_id))
    return StreamingResponse(events, media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Request-ID": request_id})
