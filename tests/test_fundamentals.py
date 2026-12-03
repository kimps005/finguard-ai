"""The price card screen and the holding bands carry the chat scorecard's fundamental warning."""

import asyncio
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend import dart_rag, fundamentals, llm, portfolio_market, price_bands, price_card
from backend.finance_calc import calculate_scorecard
from backend.main import price_band_events
from backend.sync_stock_master import Stock

from test_price_bands import MemoryRedis, NOW, collect, flow, holding, market, parse


STOCK = Stock("018880", "00000001", "KR7018880005", None, "한온시스템", "STOCK", "261", D(1000))
ETF = Stock("069500", None, "KR7069500007", None, "KODEX 200", "ETF", None, D(0))
RISK = "펀더멘털 위험(오버행 희석률 12.5%)이 큰 종목이라 매수 검토가는 기술적 참고선일 뿐입니다."
UNKNOWN = ("실적·오버행 점수를 확인하지 못했습니다. 매수 검토가는 가격 흐름만 반영했으며 "
           "펀더멘털 위험이 없다는 뜻은 아닙니다.")
# 125 convertible shares out of 1,000 listed: 12.5% dilution scores 0 for overhang.
EVENT = {"corp_code": "00000001", "rcept_no": "20261110000001", "event_type": "CB",
         "board_resolution_date": date(2026, 11, 1), "convertible_shares": D(125)}


def reports():
    statement = {"account_id": "dart_OperatingIncomeLoss", "sj_div": "IS",
                 "thstrm_amount": "10", "thstrm_add_amount": "60"}
    # Q4 2025 is 100 - 60 = 40; the prior year's Q4 is 50 - 30 = 20, so earnings rise YoY.
    amounts = {2025: ("100", "60"), 2024: ("50", "30")}
    return {(year, period, "CFS"): {"status": "000", "list": [row]}
            for year, (annual, ytd) in amounts.items()
            for period, row in (("11011", statement | {"bsns_year": str(year), "thstrm_amount": annual}),
                                ("11014", statement | {"bsns_year": str(year), "thstrm_add_amount": ytd}))}


@pytest.fixture
def screen(monkeypatch):
    """A selected-stock screen whose DART, lockup and overhang inputs are mocked; no DB, no LLM."""
    data = market()
    data.broker.redis = MemoryRedis()
    data.external.get_lockup = AsyncMock(return_value={"status": "ok", "releases": []})
    monkeypatch.setattr(price_card, "fetch_stocks", AsyncMock(return_value={"018880": STOCK, "069500": ETF}))
    monkeypatch.setattr(fundamentals, "fetch_stocks", AsyncMock(return_value={"018880": STOCK, "069500": ETF}))
    monkeypatch.setattr(portfolio_market, "financial_reports", AsyncMock(return_value=reports()))
    monkeypatch.setattr(portfolio_market, "outstanding_events", AsyncMock(return_value=[EVENT]))
    monkeypatch.setattr(dart_rag, "search", AsyncMock(return_value=[]))
    monkeypatch.setattr(llm, "invoke", AsyncMock(side_effect=llm.LLMUnavailable("offline")))
    return data


def chat_scorecard():
    """The scorecard chat's quant_scorecard_node computes from the same inputs."""
    return calculate_scorecard(STOCK, holding("018880", "0.5", corp_code="00000001"), flow(), as_of=NOW.date(),
                               reports=reports(), releases=[], overhang_events=[EVENT])


def frames(data, code=None):
    return parse(asyncio.run(collect(price_band_events(data, code))))


def test_selected_card_carries_the_chat_scorecards_warning(screen):
    chat = price_bands.with_fundamental_warning({"levels": {"buy": {"price": D(1)}}}, chat_scorecard())
    assert chat["levels"]["buy"]["warning"] == RISK  # the chat card, from calculate_scorecard
    final = frames(screen, "018880")[-1][1]["band"]
    assert final["levels"]["buy_zone"]["warning"] == RISK and RISK in final["warnings"]
    assert final["fundamental"] == {"status": "risk", "message": RISK}


def test_holding_bands_carry_the_same_warning(screen):
    screen.broker.get_balance.return_value = SimpleNamespace(holdings=(
        holding("018880", "0.5", corp_code="00000001"),))
    final = frames(screen)[-1][1]["bands"][0]
    assert final["levels"]["buy"]["warning"] == RISK and final["warnings"] == [RISK]
    assert final["fundamental"] == {"status": "risk", "message": RISK}


def test_prices_are_unchanged_by_the_warning(screen, monkeypatch):
    warned = frames(screen, "018880")[-1][1]["band"]["levels"]
    monkeypatch.setattr(fundamentals, "lookup", AsyncMock(return_value=fundamentals.NOT_APPLICABLE))
    screen.broker.redis = MemoryRedis()
    plain = frames(screen, "018880")[-1][1]["band"]["levels"]
    assert {k: v["price"] for k, v in warned.items()} == {k: v["price"] for k, v in plain.items()}


def test_screen_reads_the_scores_chat_cached(screen):
    """Chat wrote its scorecard; the screen shows that number even when its own inputs would differ."""
    card = chat_scorecard()
    card["dilution_pct"] = D("30")
    asyncio.run(fundamentals.remember(screen.broker, NOW.date(), {"018880": card}))
    portfolio_market.outstanding_events.side_effect = AssertionError("cached scores need no inputs")
    final = frames(screen, "018880")[-1][1]["band"]
    assert final["fundamental"]["message"] == RISK.replace("12.5", "30")


def test_screen_caches_what_it_computed(screen):
    frames(screen, "018880")
    key = fundamentals.CACHE_KEY.format(code="018880", on=NOW.date().isoformat())
    assert screen.broker.redis.values[key][1] == fundamentals.CACHE_TTL
    cached = asyncio.run(fundamentals.cached(screen.broker, "018880", NOW.date()))
    assert cached == {"scores": {"earnings": chat_scorecard()["scores"]["earnings"], "overhang": 0},
                      "dilution_pct": D("12.5")}


@pytest.mark.parametrize("failure", ["events", "everything"])
def test_failed_lookup_is_marked_unknown_not_safe(screen, failure):
    portfolio_market.outstanding_events.side_effect = RuntimeError("db down")
    if failure == "everything":
        portfolio_market.financial_reports.side_effect = RuntimeError("dart down")
    final = frames(screen, "018880")[-1][1]["band"]
    message = UNKNOWN if failure == "everything" else UNKNOWN.replace("실적·오버행", "오버행")
    assert final["fundamental"] == {"status": "unknown", "message": message}
    assert "warning" not in final["levels"]["buy_zone"] and message not in final["warnings"]
    # A partial result is never cached: the next selection tries again.
    assert not [key for key in screen.broker.redis.values if key.startswith("finguard:fundamentals")]


def test_slow_lookup_never_delays_the_first_frame(screen, monkeypatch):
    release = asyncio.Event()

    async def hang(*args, **kwargs):
        await release.wait()

    monkeypatch.setattr(fundamentals, "lookup", hang)
    monkeypatch.setattr(fundamentals, "LOOKUP_TIMEOUT", 0.2)

    async def run():
        stream = price_band_events(screen, "018880")
        await anext(stream)
        first = await asyncio.wait_for(anext(stream), 0.1)  # well before the lookup could finish
        rest = [frame async for frame in stream]
        return parse([first, *rest])

    preliminary, final = asyncio.run(run())
    assert preliminary[0] == "price_bands" and preliminary[1]["band"]["fundamental"]["status"] == "pending"
    assert "warning" not in preliminary[1]["band"]["levels"]["buy_zone"]
    assert final[0] == "done" and final[1]["band"]["fundamental"] == {"status": "unknown", "message": UNKNOWN}


def test_holding_bands_first_frame_does_not_wait(screen, monkeypatch):
    release = asyncio.Event()

    async def hang(*args, **kwargs):
        await release.wait()

    monkeypatch.setattr(fundamentals, "lookup", hang)
    monkeypatch.setattr(fundamentals, "LOOKUP_TIMEOUT", 0.2)
    screen.broker.get_balance.return_value = SimpleNamespace(holdings=(
        holding("018880", "0.5", corp_code="00000001"),))

    async def run():
        stream = price_band_events(screen)
        await anext(stream)
        first = await asyncio.wait_for(anext(stream), 0.1)
        return parse([first, *[frame async for frame in stream]])

    (_, preliminary), (_, final) = asyncio.run(run())
    assert preliminary["bands"][0]["fundamental"]["status"] == "pending"
    assert final["bands"][0]["fundamental"]["status"] == "unknown"


def test_etf_gets_no_warning_and_no_lookup(screen):
    screen.broker.get_quote.return_value = SimpleNamespace(current_price=D(105), change_pct=D("0"), session=None)
    final = frames(screen, "069500")[-1][1]["band"]
    assert final["fundamental"] == {"status": "not_applicable", "message": None}
    assert "warning" not in final["levels"]["buy_zone"]
    assert not [warning for warning in final["warnings"] if "펀더멘털" in warning]
    portfolio_market.outstanding_events.assert_not_awaited()
    portfolio_market.financial_reports.assert_not_awaited()


def test_healthy_stock_is_marked_clear(screen):
    portfolio_market.outstanding_events.return_value = []
    final = frames(screen, "018880")[-1][1]["band"]
    assert final["fundamental"] == {"status": "clear", "message": None}
    assert "warning" not in final["levels"]["buy_zone"]
    assert not [warning for warning in final["warnings"] if "펀더멘털" in warning]


def test_screen_scores_overhang_against_the_quote_like_chat(screen):
    """A conversion far above the quote (105 < 1,000 x 0.8) leaves the dilution, as in chat's scorecard."""
    portfolio_market.outstanding_events.return_value = [EVENT | {"conversion_price": D(1000)}]
    final = frames(screen, "018880")[-1][1]["band"]
    assert final["fundamental"] == {"status": "clear", "message": None}


def test_screen_without_a_quote_keeps_every_conversion(screen):
    """No price to compare: the conversion stays in the dilution, the conservative reading."""
    portfolio_market.outstanding_events.return_value = [EVENT | {"conversion_price": D(1000)}]
    screen.broker.get_quote.side_effect = RuntimeError("down")
    part = asyncio.run(fundamentals.compute(screen, STOCK, NOW))
    assert part["scores"]["overhang"] == 0 and part["dilution_pct"] == D("12.5")


def test_lookup_fits_inside_the_card_build_budget():
    assert fundamentals.LOOKUP_TIMEOUT < price_card.BUILD_TIMEOUT
    assert fundamentals.LOOKUP_SECONDS < fundamentals.LOOKUP_TIMEOUT
