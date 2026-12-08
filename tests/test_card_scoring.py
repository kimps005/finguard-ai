"""Card scoring: weekday schedule, daily loop, hit-rate aggregation and its API."""

import asyncio
from datetime import date, datetime, timezone
from decimal import Decimal as D
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import httpx
import psycopg
import pytest

from backend import card_scoring
from backend.card_scoring import next_run_after, rate, summarize
from backend.main import app
from internal_headers import INTERNAL_HEADERS


KST = ZoneInfo("Asia/Seoul")


def run(coro):
    if sys.platform == "win32":  # libpq async connections require a selector loop.
        with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
            return runner.run(coro)
    return asyncio.run(coro)


def test_next_run_is_same_weekday_before_scoring_time():
    assert next_run_after(datetime(2026, 12, 4, 15, 0, tzinfo=KST)) == datetime(2026, 12, 4, 15, 45, tzinfo=KST)


def test_next_run_after_friday_close_is_monday():
    assert next_run_after(datetime(2026, 12, 4, 15, 45, tzinfo=KST)) == datetime(2026, 12, 7, 15, 45, tzinfo=KST)
    assert next_run_after(datetime(2026, 12, 5, 9, 0, tzinfo=KST)) == datetime(2026, 12, 7, 15, 45, tzinfo=KST)
    assert next_run_after(datetime(2026, 12, 6, 23, 0, tzinfo=KST)) == datetime(2026, 12, 7, 15, 45, tzinfo=KST)


def test_next_run_accepts_utc_input():
    assert next_run_after(datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc)) == datetime(2026, 12, 4, 15, 45, tzinfo=KST)


def test_score_daily_scores_then_sleeps_until_next_run_and_survives_errors(monkeypatch):
    now = datetime(2026, 12, 4, 16, 0, tzinfo=KST)
    broker = SimpleNamespace(clock=lambda: now)
    score = AsyncMock(side_effect=[RuntimeError("broker down"), 2])
    monkeypatch.setattr(card_scoring, "score_pending", score)
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(card_scoring.score_daily(broker, sleep=sleep))
    assert score.await_count == 2
    assert [call.args for call in score.await_args_list] == [(broker, date(2026, 12, 4))] * 2
    # Monday 15:45 minus Friday 16:00; the failed first run still schedules the next one.
    assert sleeps == [258300.0, 258300.0]


def test_save_score_quotes_its_column_names(monkeypatch):
    from contextlib import asynccontextmanager
    from psycopg import sql

    conn = SimpleNamespace(execute=AsyncMock())

    @asynccontextmanager
    async def connection():
        yield conn

    monkeypatch.setattr(card_scoring.db, "connection", connection)
    result = {column: True for column in card_scoring.RESULT_COLUMNS}
    run(card_scoring.save_score({"stock_code": "005930", "as_of": date(2026, 11, 2)}, result))
    query, params = conn.execute.await_args.args
    assert isinstance(query, sql.Composable)
    assert query.as_string(None) == (
        'UPDATE price_card_log SET scored_at = now(), "low_held" = %(low_held)s, '
        '"local_low_held" = %(local_low_held)s, "high_reached" = %(high_reached)s, '
        '"local_high_reached" = %(local_high_reached)s WHERE stock_code = %(stock_code)s AND as_of = %(as_of)s')
    assert params == {**result, "stock_code": "005930", "as_of": date(2026, 11, 2)}


def test_rate_rounds_half_up_to_one_decimal():
    assert rate(1, 3) == D("33.3") and rate(2, 3) == D("66.7") and rate(0, 0) is None
    assert rate(1, 8) == D("12.5") and rate(1, 16) == D("6.3")


AI = {"low_source": "ai", "high_source": "ai"}
ROWS = [
    {**AI, "low_held": True, "local_low_held": False, "high_reached": True, "local_high_reached": False},
    {**AI, "low_source": "local", "low_held": False, "local_low_held": False,
     "high_reached": False, "local_high_reached": True},
    {"low_source": "local", "high_source": "local",
     "low_held": False, "local_low_held": False, "high_reached": False, "local_high_reached": False},
]


def tally(hits, total, value):
    return {"hits": hits, "total": total, "rate": value}


def test_summarize_counts_ai_only_on_ai_sourced_levels():
    summary = summarize(ROWS)
    assert summary["scored"] == 3
    low, high = summary["metrics"]
    assert (low["key"], low["label"]) == ("low_held", "매수가 유지")
    assert (high["key"], high["label"]) == ("high_reached", "매도가 도달")
    assert low["ai"] == tally(1, 1, D("100.0")) and low["local_same"] == tally(0, 1, D("0.0"))
    assert low["local_all"] == tally(0, 3, D("0.0"))
    assert high["ai"] == tally(1, 2, D("50.0")) and high["local_same"] == tally(1, 2, D("50.0"))
    assert high["local_all"] == tally(1, 3, D("33.3"))


def test_summarize_skips_null_results_and_empty_ai_rows():
    local_only = [{"low_source": "local", "high_source": "local", "low_held": None, "local_low_held": True,
                   "high_reached": None, "local_high_reached": None}]
    low, high = summarize(local_only)["metrics"]
    assert low["ai"] == tally(0, 0, None) and low["local_same"] == tally(0, 0, None)
    assert low["local_all"] == tally(1, 1, D("100.0")) and high["local_all"] == tally(0, 0, None)


def test_summarize_empty_has_null_rates():
    s = summarize([])
    assert s["scored"] == 0 and len(s["metrics"]) == 2
    assert all(m[k]["rate"] is None for m in s["metrics"] for k in ("ai", "local_same", "local_all"))


TODAY = date(2026, 12, 1)


def hit_rate_client(monkeypatch, report=None, now=datetime(2026, 12, 1, 0, 30, tzinfo=timezone.utc)):
    """Call the endpoint through ASGI without the lifespan, with a stubbed report."""
    mock = AsyncMock(return_value=report if report is not None else {"scored": 0})
    monkeypatch.setattr(card_scoring, "hit_rate_report", mock)
    # raising=False: app.state has no broker without the lifespan; monkeypatch removes it afterwards so
    # later tests (e.g. /health/ready) do not see this stub.
    monkeypatch.setattr(app.state, "broker", SimpleNamespace(clock=lambda: now), raising=False)

    async def get(query):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                     headers=INTERNAL_HEADERS) as client:
            return await client.get("/api/v1/price-cards/hit-rate" + query)

    return mock, lambda query="": asyncio.run(get(query))


def test_hit_rate_endpoint_validates_and_serializes(monkeypatch):
    mock, get = hit_rate_client(monkeypatch, {"scored": 3, "rate": D("33.3")})
    response = get("?days=all")
    assert response.status_code == 200
    assert response.json() == {"scored": 3, "rate": "33.3"}
    assert response.headers["cache-control"] == "no-store"
    # 00:30 UTC is 09:30 KST, the same calendar day.
    mock.assert_awaited_with(None, None, TODAY)

    get("?days=30&stock_code=a0b1c2")
    mock.assert_awaited_with(30, "A0B1C2", TODAY)
    get()
    mock.assert_awaited_with(90, None, TODAY)

    calls = mock.await_count
    for query in ("?days=7", "?stock_code=12345", "?days=all&stock_code=1234567"):
        assert get(query).status_code == 422
    assert mock.await_count == calls


def test_hit_rate_endpoint_uses_the_kst_date(monkeypatch):
    mock, get = hit_rate_client(monkeypatch, now=datetime(2026, 11, 30, 16, 0, tzinfo=timezone.utc))
    get("?days=30")
    mock.assert_awaited_with(30, None, TODAY)


def test_hit_rate_endpoint_reports_database_errors(monkeypatch):
    mock, get = hit_rate_client(monkeypatch)
    mock.side_effect = psycopg.OperationalError("secret dsn")
    response = get("?days=30")
    assert response.status_code == 503
    assert response.json() == {"message": "카드 적중률을 불러올 수 없습니다."}
    assert "secret" not in response.text


def test_hit_rate_report_filters_period_and_stock(db):
    rows = [  # code, as_of, scored, low_source, high_source
        ("005930", date(2026, 11, 2), True, "ai", "ai"),
        ("005930", date(2026, 11, 20), False, "ai", "ai"),
        ("000660", date(2026, 10, 1), True, "ai", "ai"),
        ("000660", date(2026, 11, 25), True, "local", "ai"),
    ]
    db.execute("INSERT INTO stock_master(stock_code, isin_cd, corp_name, listed_shares) "
               "VALUES ('005930', 'KR7005930003', '삼성전자', 10)")
    for code, as_of, scored, low_source, high_source in rows:
        db.execute(
            "INSERT INTO price_card_log(stock_code, as_of, current_price, low, high, local_low, local_high, "
            "low_source, high_source, model, scored_at, low_held, high_reached, local_low_held, "
            "local_high_reached) VALUES (%s, %s, 100, 90, 110, 91, 109, %s, %s, 'm', "
            "CASE WHEN %s THEN now() END, CASE WHEN %s THEN true END, CASE WHEN %s THEN true END, "
            "CASE WHEN %s THEN false END, CASE WHEN %s THEN false END)",
            (code, as_of, low_source, high_source, scored, scored, scored, scored, scored))

    async def report(days, stock_code):
        return await card_scoring.hit_rate_report(days, stock_code, TODAY)

    monthly = run(report(30, None))
    assert monthly["since"] == date(2026, 11, 1) and monthly["period_days"] == 30
    assert monthly["scored"] == 2 and monthly["pending"] == 1 and monthly["min_sample"] == 20
    assert monthly["last_scored_at"] is not None
    assert [(s["stock_code"], s["name"], s["scored"]) for s in monthly["stocks"]] == [
        ("000660", None, 1), ("005930", "삼성전자", 1)]
    low = monthly["metrics"][0]
    assert low["ai"]["total"] == 1 and low["local_all"]["total"] == 2

    single = run(report(None, "000660"))
    assert single["since"] is None and single["scored"] == 2 and single["pending"] == 0
    assert single["stocks"] == [] and single["stock_code"] == "000660"
