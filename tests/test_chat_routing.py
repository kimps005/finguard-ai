"""Chat question routing and which stocks the answer is about."""

import asyncio
from decimal import Decimal as D
from time import perf_counter
from unittest.mock import AsyncMock

import psycopg
import pytest

from backend import portfolio_graph, price_card, stock_master
from backend.portfolio_graph import build_graph, route_to_stock_workers, router_node, target_codes
from backend.sync_stock_master import UPSERT, Stock
from test_module6_langgraph import position, setup_market
from test_stock_master_repo import ROWS, run


def row(code, weight, asset="STOCK"):
    return {"stock_code": code, "name": "종목" + code, "asset_type": asset, "weight": D(weight)}


HOLDINGS = [row("000001", "0.1"), row("000002", "0.4"), row("000003", "0.2"), row("000004", "0.3"),
            row("000005", "0.5", "ETF")]
TOP = ["000002", "000004", "000003"]
MASTER = [*ROWS, ("018880", "00161125", "KR7018880005", None, "한온시스템", "STOCK", "303", 1000, "KOSPI"),
          ("035420", "00266961", "KR7035420009", None, "NAVER", "STOCK", "631", 1000, "KOSPI"),
          ("034730", "00181712", "KR7034730002", None, "SK", "STOCK", "649", 1000, "KOSPI"),
          ("001680", "00121941", "KR7001680008", None, "대상", "STOCK", "107", 1000, "KOSPI"),
          ("228670", "00990819", "KR7228670006", None, "레이", "STOCK", "271", 1000, "KOSDAQ")]


def targets(query, mentioned=(), selected=None, holdings=HOLDINGS):
    return target_codes({"user_query": query, "holdings": holdings, "selected_stock_code": selected,
                         "mentioned_codes": list(mentioned)})


@pytest.mark.parametrize("query", [
    "주가 언제쯤 오를까?", "더 보유할까 팔까?", "수익률 언제 회복될까?", "이 종목 비중 줄여야 해?",
    "지금 한온시스템이 급등하는 이유가 뭐고 내가 지금 본전인데 언제 팔아야 해?",
    # A figure such as 비중 or 평단 next to a judgment word is still a judgment question.
    "이 종목 비중 너무 큰데 어떡하지?", "평단 대비 손실인데 어떻게 해야 해?", "비중 이 정도면 괜찮아?",
    "보유 비중 대응 전략 알려줘", "예수금으로 뭘 하는 게 좋을까?", "현금 비중 줄일까?",
    "지금 손실 중인데 대응 전략 알려줘"])
def test_judgment_questions_are_diagnosed(query):
    assert asyncio.run(router_node({"user_query": query}))["intent_type"] == "deep_diagnosis"


@pytest.mark.parametrize("query", ["잔고 보여줘", "삼성전자 현재가", "보유 비중 알려줘", "예수금 얼마야",
                                   "평가손익 보여줘", "현금 잔액 알려줘", "삼성전자 평단 얼마야?"])
def test_lookups_stay_fast(query):
    assert asyncio.run(router_node({"user_query": query}))["intent_type"] == "fast_lookup"


@pytest.mark.parametrize("query", [
    "삼성전자 물타기하면 평단 어떻게 돼?", "추매 시뮬레이션 해줘", "10주 추가매수하면 비중 괜찮아?",
    "삼성전자 40% 추매하면?", "삼성전자 200만원 더 사면 평단은?",
    "삼성전자 100만원 더 담으면 평단 얼마야?", "삼성전자 예수금 30%로 추가로 매수하면?",
    "삼성전자에 50만원 추가로 사면?", "삼성전자 100만원 산다면 평단가는?", "삼성전자 100만원 매수한다면?",
    "삼성전자 100만원 구매하면?", "삼성전자 100만원 사들이면?", "삼성전자 평단 낮추려면 얼마 사야 해?"])
def test_purchase_questions_are_simulated(query):
    assert asyncio.run(router_node({"user_query": query}))["intent_type"] == "simulation"


@pytest.mark.parametrize("query", ["담보대출 금리 영향 있어?", "추가 상장 물량 있어?", "삼성전자 매수 시점 언제야?"])
def test_lookalike_words_are_not_simulated(query):
    assert asyncio.run(router_node({"user_query": query}))["intent_type"] != "simulation"


def test_mentioned_stocks_replace_the_selected_stock_and_are_capped():
    assert targets("종목 왜 올라?", ["018880"], "999999") == ["018880"]
    assert targets("비교해줘", ["4", "3", "2", "1"], "999999") == ["4", "3", "2"]
    # A named stock also wins over the portfolio wording.
    assert targets("내 계좌에서 한온시스템 어때?", ["018880"], "999999") == ["018880"]


def test_followup_prefers_carried_codes_over_selected():
    state = {"user_query": "그거 어때?", "holdings": HOLDINGS, "mentioned_codes": [],
             "selected_stock_code": "999999", "carried_codes": ["000003"]}
    assert target_codes(state) == ["000003"]
    assert target_codes(state | {"mentioned_codes": ["000001"]}) == ["000001"]


def test_router_carries_previous_intent():
    sim = {"user_query": "한온시스템 주문 가능 현금의 20%로 추매하면?", "intent_type": "simulation",
           "target_codes": ["018880"]}
    state = asyncio.run(router_node({"user_query": "그거 30%로 하면?", "history": [sim]}))
    assert (state["intent_type"], state["followup"], state["carried_codes"]) == ("simulation", True, ["018880"])


def test_question_without_a_stock_uses_only_the_selected_stock():
    assert targets("언제 오를까?", selected="999999") == ["999999"]


@pytest.mark.parametrize("query", ["내 계좌 진단", "포트폴리오 위험", "보유 종목 어때?"])
@pytest.mark.parametrize("selected", [None, "999999", "000001"])
def test_portfolio_question_uses_the_heaviest_stocks(query, selected):
    assert targets(query, selected=selected) == TOP


def test_nothing_selected_or_mentioned_uses_the_heaviest_stocks():
    assert targets("어때?") == TOP
    # The account view warms cards before any graph run, without mentioned_codes.
    assert target_codes({"user_query": "", "holdings": HOLDINGS}) == TOP
    assert route_to_stock_workers({"user_query": "어때?", "holdings": HOLDINGS[-1:]}) == "synthesizer_node"


@pytest.mark.parametrize("query,codes", [
    ("삼성전자우 왜 올라?", ["005935"]),
    ("삼성전자랑 한온시스템", ["005930", "018880"]),
    ("한온시스템이랑 삼성전자", ["018880", "005930"]),
    ("삼성전자랑한온시스템", ["005930", "018880"]),
    ("삼성전자우보다 삼성전자가 나아?", ["005935", "005930"]),
    ("005930이랑 naver, 또 005930", ["005930", "035420"]),
    # Neither digits inside a longer number nor letters inside a longer word are a stock.
    ("계좌 1005930123 SKT", []),
    ("005930원어치 추매하면?", []),
    ("SK는 어때?", ["034730"]),
    ("상승대상 확인", []),
    ("대상은 어때?", ["001680"]),
    ("레이저 장비 전망", []),
    ("레이랑 대상", ["228670", "001680"]),
    ("레이한테 호재야?", ["228670"]),
    ("오늘 왜 올라?", []),
    ("", [])])
def test_mentioned_stocks_prefers_longer_names_in_question_order(db, query, codes):
    db.cursor().executemany(UPSERT, MASTER)
    assert [stock.stock_code for stock in run(stock_master.mentioned_stocks(query))] == codes


def patch_master(monkeypatch, result=None, error=None):
    lookup = AsyncMock(return_value=result, side_effect=error)
    monkeypatch.setattr(portfolio_graph, "mentioned_stocks", lookup)
    return lookup


def carded(query, market, selected=None):
    asyncio.run(build_graph(market).ainvoke({"user_query": query, "selected_stock_code": selected}))
    return sorted(call.args[1] for call in price_card.get_or_build_card.await_args_list)


def test_graph_answers_about_a_mentioned_stock_that_is_not_held(monkeypatch):
    market = setup_market(monkeypatch, [position()])
    patch_master(monkeypatch, [Stock("018880", "00161125", None, None, "한온시스템", "STOCK", "303", D(1000))])
    assert carded("한온시스템 왜 올라?", market, "000001") == ["018880"]


def test_graph_merges_master_and_held_names_in_question_order(monkeypatch):
    # The broker's name is missing from stock_master; the held label is still found.
    market = setup_market(monkeypatch, [position()])
    patch_master(monkeypatch, [Stock("018880", "00161125", None, None, "한온시스템", "STOCK", "303", D(1000))])
    assert carded("종목000001과 한온시스템 어때?", market, "999999") == ["000001", "018880"]


def test_held_name_inside_a_longer_master_name_is_not_a_mention(monkeypatch):
    market = setup_market(monkeypatch, [position()])
    patch_master(monkeypatch, [Stock("000009", None, None, None, "종목000001우", "STOCK", "303", D(1000))])
    assert carded("종목000001우 왜 올라?", market) == ["000009"]


@pytest.mark.parametrize("error", [psycopg.OperationalError("down"), TimeoutError()])
def test_database_error_falls_back_to_held_names(monkeypatch, error):
    market = setup_market(monkeypatch, [position("000001"), position("000002", weight="0.5")])
    patch_master(monkeypatch, error=error)
    assert carded("종목000001 왜 올라?", market, "999999") == ["000001"]


@pytest.mark.parametrize("query,calls", [("잔고 보여줘", 0), ("삼성전자 현재가", 0), ("언제 오를까?", 1)])
def test_only_diagnosis_looks_up_mentioned_stocks(monkeypatch, query, calls):
    market = setup_market(monkeypatch, [position()])
    lookup = patch_master(monkeypatch, [])
    carded(query, market)
    assert lookup.await_count == calls


def test_slow_lookup_does_not_hold_the_answer(monkeypatch):
    async def slow(query):
        await asyncio.sleep(5)

    monkeypatch.setattr(portfolio_graph, "mentioned_stocks", slow)
    monkeypatch.setattr(portfolio_graph, "MENTION_TIMEOUT", 0.05, raising=False)
    started = perf_counter()
    assert asyncio.run(portfolio_graph.find_mentions("종목000001 왜 올라?", HOLDINGS)) == ["000001"]
    assert perf_counter() - started < 2
