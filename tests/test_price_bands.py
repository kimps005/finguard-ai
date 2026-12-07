"""Characterization tests for the price band streams and the candle endpoint."""

import asyncio
from datetime import date, datetime, timedelta
from decimal import Decimal as D
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec

import httpx
import pytest

from backend import dart_rag, fundamentals, llm, price_bands, price_card
from backend.broker import KST, BrokerConnector, Candle, DailyBar, FiveDayFlow, Holding, InvestorFlow, Quote
from backend.broker.models import BrokerError
from backend.card_validation import CardAnalysis, LevelProposal
from backend.dart_etl import DartETL
from backend.main import app, price_band_events
from internal_headers import INTERNAL_HEADERS
from backend.sync_stock_master import Stock


NOW = datetime(2026, 11, 20, 16, tzinfo=KST)
RECEIPT = "20261110000001"
STOCK = Stock("005930", "00126380", "KR7005930003", None, "삼성전자", "STOCK", "264", D(5969782550))



@pytest.fixture(autouse=True)
def no_fundamental_inputs(monkeypatch):
    """Stream tests here never reach DART or the overhang_events table; test_fundamentals covers those."""
    monkeypatch.setattr(fundamentals, "screen_lookup", AsyncMock(return_value=None))
    monkeypatch.setattr(fundamentals, "screen_lookups",
                        AsyncMock(side_effect=lambda market, codes, now: dict.fromkeys(codes)))

def bars(day=NOW.date()):
    return tuple(DailyBar(day - timedelta(days=i), D(100), D(110), D(90), D(100), D(10)) for i in reversed(range(20)))


def flow(foreign=D(5), institution=D(10)):
    days = tuple(InvestorFlow(NOW.date() - timedelta(days=i), D(1), D(2)) for i in reversed(range(5)))
    return FiveDayFlow(days, foreign, institution)


def holding(code, weight, *, corp_code=None):
    return Holding(code, "종목" + code, "STOCK", corp_code, None, D(1), D(100), D(105),
                   D(100), D(105), D(5), D(5), D(weight))


def parse(frames):
    events = []
    for frame in frames:
        event, data = frame.strip().splitlines()
        events.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


async def collect(stream):
    return [frame async for frame in stream]


def market(now=NOW):
    broker = create_autospec(BrokerConnector, instance=True)
    broker.clock = lambda: now
    broker.get_quote.return_value = Quote("005930", D(105), "kis", change_pct=D("1.5"))
    broker.get_daily_bars.return_value = bars()
    broker.get_five_day_flow.return_value = flow()
    broker.get_balance.return_value = SimpleNamespace(holdings=())
    broker.redis = AsyncMock(get=AsyncMock(return_value=None), set=AsyncMock())
    etl = create_autospec(DartETL, instance=True)
    etl.has_recent_chunks.return_value = True
    external = SimpleNamespace(get_news=AsyncMock(return_value=[]))
    return SimpleNamespace(broker=broker, etl=etl, external=external)


def test_market_band_levels_from_recent_range_and_flow():
    band, signals = price_bands.calculate_market_band("005930", "삼성전자", D(105), bars(), flow())
    levels = {key: (value["price"], value["current_pct"]) for key, value in band["levels"].items()}
    # No resistance above 105 and 5-day net buying: sell = 105 + 2.5 x ATR14 (20).
    assert levels == {"buy": (D(85), D("-19.05")), "sell": (D(155), D("47.62"))}
    assert band["levels"]["sell"]["reason"] == price_bands.FLOW_SELL_REASONS[1]
    assert band["position_pct"] == D("28.57") and band["ma20"] == D(100) and band["indicative"] is False
    assert band["recent_range"] == {"sessions": 20, "low": D(90), "high": D(110)}
    assert signals["scores"] == {"ma20": 1, "foreign": 1, "institution": 1}


def test_market_band_without_history_is_indicative():
    band, signals = price_bands.calculate_market_band("005930", "삼성전자", D(100), (), None)
    assert [band["levels"][key]["price"] for key in price_bands.LEVELS] == [D(95), D(107)]
    assert band["levels"]["sell"]["reason"] == price_bands.ASSUMED_SELL_REASON
    assert band["indicative"] is True and band["position_pct"] == D("41.67")
    assert band["ma20"] is None and band["recent_range"] is None and band["flow"] is None
    assert signals["scores"] == {"ma20": None, "foreign": None, "institution": None}


def spiked_bars(spikes, *, sessions=40, close=D(100)):
    """Flat 90-110 bars (ATR14 20) with older swing highs: spikes maps a bar index to its high."""
    start = NOW.date() - timedelta(days=sessions)
    return tuple(DailyBar(start + timedelta(days=i), close, spikes.get(i, close + 10), close - 10, close, D(10))
                 for i in range(sessions))


def test_sell_is_the_nearest_resistance_within_one_to_three_atr():
    # Range for 105 with ATR14 20: [125, 165]. 115 is too close, 130 is the nearest inside, 150 is farther.
    data = spiked_bars({5: D(150), 10: D(130), 15: D(115)})
    band, _ = price_bands.calculate_market_band("005930", "삼성전자", D(105), data, flow())
    sell = band["levels"]["sell"]
    spike = data[10].session
    assert sell["price"] == D(130) and f"{spike.month}/{spike.day} 스윙 고점 매물" in sell["reason"]
    assert band["levels"]["buy"]["price"] < D(105) < sell["price"]


@pytest.mark.parametrize("foreign,institution,expected,direction", [
    (D(5), D(10), D(155), 1), (D(0), D(0), D(145), 0), (D(-5), D(-10), D(135), -1), (D(-5), D(5), D(145), 0)])
def test_sell_without_reachable_resistance_scales_atr_by_combined_flow(foreign, institution, expected, direction):
    band, _ = price_bands.calculate_market_band("005930", "삼성전자", D(105), spiked_bars({}),
                                                flow(foreign, institution))
    assert band["levels"]["sell"]["price"] == expected
    assert band["levels"]["sell"]["reason"] == price_bands.FLOW_SELL_REASONS[direction]


def test_sell_uses_a_moving_average_above_the_price():
    # Closes fall from 140 to 100 (ATR14 20): the 20-day average 119 lies in [95 + 20, 95 + 60], while every
    # volume-zone lower edge (102, 108, 114) is closer than one ATR and is skipped.
    data = tuple(DailyBar(NOW.date() - timedelta(days=30 - i), c, c + 10, c - 10, c, D(10))
                 for i, c in enumerate(D(140) - D(2) * i for i in range(21)))
    band, _ = price_bands.calculate_market_band("005930", "삼성전자", D(95), data, None)
    found = dict((label, price) for price, label in price_bands.resistances(list(data), D(95)))
    assert found["20일선"] == D(119)
    assert band["levels"]["sell"]["price"] == D(119) and "20일선" in band["levels"]["sell"]["reason"]


def test_sell_without_atr_keeps_the_assumed_range_and_stays_above_buy():
    few = spiked_bars({}, sessions=10)
    band, _ = price_bands.calculate_market_band("005930", "삼성전자", D(105), few, flow(D(-1), D(-1)))
    assert band["indicative"] is True and band["levels"]["sell"]["reason"] == price_bands.ASSUMED_SELL_REASON
    assert band["levels"]["sell"]["price"] == D(110)  # 105 + 2 x 5.25 x 0.5
    tiny, _ = price_bands.calculate_market_band("005930", "삼성전자", D("1.5"), (), None)
    assert tiny["levels"]["buy"]["price"] == D(1) < D("1.5") < tiny["levels"]["sell"]["price"]
    assert set(band["levels"]) == {"buy", "sell"}


def test_target_stream_sends_local_band_then_cited_disclosure(monkeypatch):
    monkeypatch.setattr(price_card, "fetch_stocks", AsyncMock(return_value={"005930": STOCK}))
    monkeypatch.setattr(dart_rag, "search", AsyncMock(return_value=[
        {"rcept_no": RECEIPT, "report_nm": f"실적 공시 {RECEIPT}", "chunk_text": "영업이익이 늘었다."}]))
    level = LevelProposal(price="90", basis=["P-2"], reason="[DOC-1] 실적 개선 공시가 지지 근거입니다.")
    sell = LevelProposal(price="115", basis=["P-2"], reason="[P-2] 5일선 위 저항 후보입니다.")
    answer = CardAnalysis(low=level, high=sell, summary="", risks=[], citations=["DOC-1"])
    invoke = AsyncMock(return_value=answer)
    monkeypatch.setattr(llm, "invoke", invoke)
    data = market()
    data.broker.get_quote.return_value = Quote("005930", D(95), "kis", change_pct=D("1.5"))

    events = parse(asyncio.run(collect(price_band_events(data, "005930"))))
    assert [event for event, _ in events] == ["status", "price_bands", "done"]
    preliminary, final = events[1][1], events[2][1]
    assert final["ok"] is True and final["mode"] == "price_bands"
    assert preliminary["as_of"] == final["as_of"] == "2026-11-20T16:00:00+09:00"
    assert set(final["band"]["levels"]) == {"buy_zone", "sell_zone"}
    assert final["band"]["change_pct"] == "1.5"
    assert preliminary["band"]["disclosures"] == []
    # 20 flat bars at 95: P-2 is the 100-won 5-day average above the price and ATR14 is 20 won, so the buy
    # price sits near it and the sell price 115 = 95 + 1 x ATR14 cites it as resistance; both levels pass.
    assert final["band"]["ai_status"] == "ai"
    assert final["band"]["disclosures"] == [
        {"alias": "DOC-1", "title": "실적 공시 (공시번호 생략)", "receipt": RECEIPT}]
    assert final["band"]["levels"]["buy_zone"]["reason"] == "[DOC-1] 실적 개선 공시가 지지 근거입니다."
    assert {key: level["price"] for key, level in final["band"]["levels"].items()} == {
        "buy_zone": "90", "sell_zone": "115"}
    assert {level["source"] for level in preliminary["band"]["levels"].values()} == {"local"}
    # The cloud prompt carries masked disclosures, not receipts.
    assert RECEIPT not in invoke.await_args.args[2]
    assert "(공시번호 생략)" in invoke.await_args.args[2]
    data.etl.ingest_missing_stock.assert_awaited_once_with(
        "005930", "00126380", NOW.date() - timedelta(days=60), NOW.date())


@pytest.mark.parametrize("now,end", [
    (NOW, date(2026, 11, 20)),
    (NOW.replace(hour=15, minute=39, second=59), date(2026, 11, 19)),
    (NOW.replace(hour=15, minute=40), date(2026, 11, 20)),
])
def test_daily_bars_end_on_the_last_confirmed_session(monkeypatch, now, end):
    monkeypatch.setattr(price_card, "fetch_stocks", AsyncMock(return_value={"005930": STOCK}))
    monkeypatch.setattr(llm, "invoke", AsyncMock(side_effect=llm.LLMUnavailable("offline")))
    monkeypatch.setattr(dart_rag, "search", AsyncMock(return_value=[]))
    data = market(now)
    asyncio.run(collect(price_band_events(data, "005930")))
    data.broker.get_daily_bars.assert_awaited_once_with(
        "005930", end - timedelta(days=price_card.BAR_DAYS), end, asset_type="STOCK")


def test_unknown_or_unpriced_stock_ends_with_error(monkeypatch):
    monkeypatch.setattr(price_card, "fetch_stocks", AsyncMock(return_value={}))
    events = parse(asyncio.run(collect(price_band_events(market(), "999999"))))
    assert events[1:] == [("error", {"message": "등록된 종목을 찾을 수 없습니다."}), ("done", {"ok": False})]

    monkeypatch.setattr(price_card, "fetch_stocks", AsyncMock(return_value={"005930": STOCK}))
    data = market()
    data.broker.get_quote.side_effect = RuntimeError("down")
    data.broker.get_daily_bars.return_value = ()
    events = parse(asyncio.run(collect(price_band_events(data, "005930"))))
    assert events[1][0] == "error" and "현재가와 최근 종가" in events[1][1]["message"]


def test_portfolio_stream_orders_holdings_by_weight_with_local_levels_only(monkeypatch):
    invoke = AsyncMock(side_effect=AssertionError("portfolio mode must not call an LLM"))
    monkeypatch.setattr(llm, "invoke", invoke)
    search = AsyncMock(return_value=[])
    monkeypatch.setattr(dart_rag, "search", search)
    data = market()
    data.broker.get_balance.return_value = SimpleNamespace(holdings=(
        holding("000002", "0.2"), holding("000001", "0.5", corp_code="00000001")))
    events = parse(asyncio.run(collect(price_band_events(data))))
    assert [event for event, _ in events] == ["status", "price_bands", "done"]
    preliminary, final = events[1][1]["bands"], events[2][1]["bands"]
    assert [band["stock_code"] for band in final] == ["000001", "000002"]
    assert set(final[0]["levels"]) == {"buy", "sell"}
    assert final[0]["average_price"] == "100" and "average_pct" in final[0]["levels"]["sell"]
    local, _ = price_bands.calculate_band(holding("000001", "0.5"), bars(), flow())
    for snapshot in (preliminary, final):
        assert {key: level["price"] for key, level in snapshot[0]["levels"].items()} == {
            key: format(level["price"], "f") for key, level in local["levels"].items()}
        assert snapshot[0]["levels"]["buy"]["reason"] == local["levels"]["buy"]["reason"]
        assert all(band["disclosures"] == [] for band in snapshot)
    assert preliminary == final
    invoke.assert_not_awaited()
    search.assert_not_awaited()
    data.etl.ingest_stock.assert_not_awaited()


class MemoryRedis:
    def __init__(self):
        self.values = {}

    async def get(self, key):
        return self.values.get(key, (None, None))[0]

    async def set(self, key, value, *, ex):
        self.values[key] = (value, ex)


def candle_broker():
    broker = SimpleNamespace(redis=MemoryRedis(), clock=lambda: NOW)
    broker.get_ten_minute_candles = AsyncMock(return_value=[Candle(1763600400, D(1), D(2), D(1), D(2), D(3))])
    broker.get_candle_history = AsyncMock(return_value=[Candle(date(2026, 11, 20), D(1), D(2), D(1), D(2), D(3))])
    return broker


def request_candles(path):
    async def get():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://local",
                                     headers=INTERNAL_HEADERS) as client:
            return await client.get(path)

    return asyncio.run(get())


def test_candles_are_cached_per_interval_with_poll_hint(monkeypatch):
    broker = candle_broker()
    monkeypatch.setattr(app.state, "broker", broker, raising=False)
    first = request_candles("/api/v1/stocks/005930/candles")
    second = request_candles("/api/v1/stocks/005930/candles")
    assert first.status_code == second.status_code == 200
    assert first.json() == [{"time": 1763600400, "open": "1", "high": "2", "low": "1", "close": "2", "volume": "3"}]
    assert first.headers["X-Candle-Poll-After"] == second.headers["X-Candle-Poll-After"]
    broker.get_ten_minute_candles.assert_awaited_once_with("005930")
    assert broker.redis.values["finguard:candles:v2:10m:005930"][1] == 15

    weekly = request_candles("/api/v1/stocks/005930/candles?interval=1w")
    assert weekly.json()[0]["time"] == "2026-11-20" and "X-Candle-Poll-After" not in weekly.headers
    broker.get_candle_history.assert_awaited_once_with("005930", "W")
    assert broker.redis.values["finguard:candles:v2:1w:005930"][1] == 3600


def test_empty_candles_are_not_cached(monkeypatch):
    broker = candle_broker()
    broker.get_candle_history.return_value = []
    monkeypatch.setattr(app.state, "broker", broker, raising=False)
    for _ in range(2):
        response = request_candles("/api/v1/stocks/005930/candles?interval=1d")
        assert response.status_code == 502
    assert broker.get_candle_history.await_count == 2 and broker.redis.values == {}


def test_user_visible_wording_names_the_two_week_card(monkeypatch):
    assert "향후 2주(10거래일)" in price_bands.DISCLOSURE_QUERY and "1개월" not in price_bands.DISCLOSURE_QUERY
    monkeypatch.setattr(price_card, "fetch_stocks", AsyncMock(side_effect=RuntimeError("db down")))
    events = parse(asyncio.run(collect(price_band_events(market(), "005930"))))
    assert events[1:] == [("error", {"message": "2주 가격 카드 분석을 완료할 수 없습니다."}), ("done", {"ok": False})]


def scorecard(earnings=10, overhang=20, dilution=D("0")):
    return {"scores": {"earnings": earnings, "overhang": overhang, "flow": 25, "momentum": 15},
            "total": None, "dilution_pct": dilution}


def card_band():
    level = {"price": D(95), "reason": "[P-2] 20일선 지지", "current_pct": D("-5.00"), "source": "ai", "basis": ["P-2"]}
    return {"levels": {"buy_zone": level, "sell_zone": {**level, "price": D(105)}}, "warnings": ["기존 경고"]}


@pytest.mark.parametrize("card,reason", [
    (scorecard(overhang=0, dilution=D("12.5")), "오버행 희석률 12.5%"),
    (scorecard(overhang=0, dilution=None), "오버행 점수 0점"),
    (scorecard(earnings=0), "실적 점수 0점"),
    (scorecard(earnings=0, overhang=0, dilution=D("7.25")), "실적 점수 0점, 오버행 희석률 7.25%"),
])
def test_zero_fundamental_score_warns_on_the_buy_level_without_moving_prices(card, reason):
    band = card_band()
    warned = price_bands.with_fundamental_warning(band, card)
    warning = f"펀더멘털 위험({reason})이 큰 종목이라 매수가는 기술적 참고선일 뿐입니다."
    assert warned["warnings"] == ["기존 경고", warning]
    assert warned["levels"]["buy_zone"]["warning"] == warning
    assert {k: v["price"] for k, v in warned["levels"].items()} == {
        "buy_zone": D(95), "sell_zone": D(105)}
    assert "warning" not in warned["levels"]["sell_zone"]
    assert band == card_band()  # a cached or shared card is never mutated


def test_local_band_gets_a_warnings_list_on_its_buy_level():
    band, _ = price_bands.calculate_market_band("005930", "삼성전자", D(100), bars(), flow())
    warned = price_bands.with_fundamental_warning(band, scorecard(overhang=0, dilution=D("3")))
    assert warned["levels"]["buy"]["warning"] in warned["warnings"]
    assert warned["levels"]["buy"]["price"] == band["levels"]["buy"]["price"]


UNKNOWN = "점수를 확인하지 못했습니다. 매수가는 가격 흐름만 반영했으며 펀더멘털 위험이 없다는 뜻은 아닙니다."


@pytest.mark.parametrize("card,status,message", [
    (None, "unknown", "실적·오버행 " + UNKNOWN),
    ({"status": "unavailable"}, "unknown", "실적·오버행 " + UNKNOWN),
    ({"status": "unmapped"}, "unknown", "실적·오버행 " + UNKNOWN),
    (scorecard(earnings=None, overhang=None), "unknown", "실적·오버행 " + UNKNOWN),
    (scorecard(overhang=None), "unknown", "오버행 " + UNKNOWN),
    ({"current_price": D(1), "average_price": D(1), "profit_loss_pct": D(0), "five_day_flow": {}},  # ETF summary
     "not_applicable", None),
    ({"status": "not_applicable"}, "not_applicable", None),
    (scorecard(), "clear", None),
])
def test_no_warning_without_a_zero_fundamental_score(card, status, message):
    """Only a zero score warns; a missing score is shown as unknown, never as clear."""
    band = card_band()
    marked = price_bands.with_fundamental_warning(band, card)
    assert marked["fundamental"] == {"status": status, "message": message}
    assert marked["warnings"] == ["기존 경고"] and "warning" not in marked["levels"]["buy_zone"]
    assert marked["levels"] == band["levels"] and band == card_band()


def test_band_without_levels_is_left_alone():
    band = {"levels": None, "disclosures": []}
    assert price_bands.with_fundamental_warning(band, scorecard(earnings=0)) is band


def test_market_band_tells_a_failed_bar_lookup_from_too_few_bars():
    failed, _ = price_bands.calculate_market_band("005930", "삼성전자", D(100), None, None)
    short, _ = price_bands.calculate_market_band("005930", "삼성전자", D(100), bars()[-1:], None)
    full, _ = price_bands.calculate_market_band("005930", "삼성전자", D(105), bars(), None)
    assert (failed["range_status"], short["range_status"], full["range_status"]) == (
        "unavailable", "insufficient", "ok")
    assert failed["indicative"] is short["indicative"] is True and full["indicative"] is False
    # Same assumed ±5% levels either way; only the stated cause differs.
    assert [failed["levels"][k]["price"] for k in price_bands.LEVELS] == [D(95), D(107)]
    assert failed["levels"]["buy"]["reason"].startswith("시세(일봉) 조회에 실패해")
    assert failed["levels"]["sell"]["reason"] == price_bands.BARS_UNAVAILABLE_SELL_REASON
    assert short["levels"]["buy"]["reason"].startswith("변동폭 자료가 부족해")
    assert short["levels"]["sell"]["reason"] == price_bands.ASSUMED_SELL_REASON


def test_daily_bars_returns_none_on_failure_and_the_empty_tuple_as_is():
    data = market()
    data.broker.get_daily_bars.side_effect = RuntimeError("down")
    assert asyncio.run(price_bands.daily_bars(data.broker, "005930", NOW.date(), NOW.date())) is None
    data.broker.get_daily_bars.side_effect = None
    data.broker.get_daily_bars.return_value = ()
    assert asyncio.run(price_bands.daily_bars(data.broker, "005930", NOW.date(), NOW.date())) == ()


def bar_failure_log(monkeypatch, caplog, failure):
    data = market()
    data.broker.get_daily_bars.side_effect = failure
    monkeypatch.setattr(price_bands, "BAR_TIMEOUT", 0.01)
    with caplog.at_level("WARNING", logger="backend.price_bands"):
        assert asyncio.run(price_bands.daily_bars(data.broker, "012200", NOW.date(), NOW.date())) is None
    [record] = [r for r in caplog.records if r.name == "backend.price_bands"]
    return record.getMessage()


def pykrx_fallback_failure(kis_message):
    """The chain KISBroker._with_fallback raises: PyKRX error caused, KIS error as its context."""
    try:
        try:
            raise BrokerError(kis_message)
        except BrokerError:
            raise ValueError("KRX login failed")
    except ValueError as pykrx:
        try:
            raise BrokerError("PyKRX fallback failed") from pykrx
        except BrokerError as exc:
            return exc


def test_bar_timeout_is_logged_as_a_timeout(monkeypatch, caplog):
    async def hang(*args, **kwargs):
        await asyncio.sleep(1)
    message = bar_failure_log(monkeypatch, caplog, hang)
    assert message == "Daily bars 012200 unavailable [timeout]: no answer within 0.01s"


def test_kis_error_is_logged_with_its_message_code(monkeypatch, caplog):
    message = bar_failure_log(monkeypatch, caplog, BrokerError(
        "KIS HTTP 500, rt_cd=1, msg_cd=EGW00123, msg1=기간이 만료된 token 입니다."))
    assert message.startswith("Daily bars 012200 unavailable [kis]: BrokerError: KIS HTTP 500, rt_cd=1, "
                              "msg_cd=EGW00123")


def test_pykrx_fallback_failure_names_both_the_fallback_and_the_kis_error(monkeypatch, caplog):
    message = bar_failure_log(monkeypatch, caplog, pykrx_fallback_failure(
        "KIS HTTP 200, rt_cd=1, msg_cd=EGW00201, msg1=초당 거래건수를 초과하였습니다."))
    assert message == ("Daily bars 012200 unavailable [pykrx_fallback]: BrokerError: PyKRX fallback failed "
                       "<- ValueError <- BrokerError: KIS HTTP 200, rt_cd=1, msg_cd=EGW00201, "
                       "msg1=초당 거래건수를 초과하였습니다.")


def test_bar_failure_log_masks_account_numbers_and_credentials(monkeypatch, caplog):
    message = bar_failure_log(monkeypatch, caplog, BrokerError(
        "rejected account 12345678-01 (1234567801234) with Bearer abc.def appkey=PSxyz appsecret=s3cr3t"))
    for secret in ("12345678", "1234567801234", "abc.def", "PSxyz", "s3cr3t"):
        assert secret not in message
    assert "[kis]" in message and "***" in message


def test_unlabeled_inputs_still_log_only_the_error_type(caplog):
    async def boom():
        raise BrokerError("KIS HTTP 500, rt_cd=1, msg_cd=EGW00123")
    with caplog.at_level("WARNING", logger="backend.price_bands"):
        assert asyncio.run(price_bands.optional_data(boom(), 1)) is None
    assert caplog.records[-1].getMessage() == "Short-term analysis input unavailable (BrokerError)"
