"""Follow-up questions: the request's history, the stocks it carries over, and what the answer model sees."""

import asyncio
from decimal import Decimal as D
import json

import httpx
import pytest

from backend import price_card
from backend.main import ChatRequest, ChatTurn, app, chat_events
from backend.portfolio_graph import build_graph, target_codes
from backend.stock_analysis import GroundedAnswer, grounded_answer
from internal_headers import INTERNAL_HEADERS
from test_chat_answer import capture_answer
from test_grounded_answer import NEWS, PRICE, RECEIPT, capture, fact, graph_state, judgement
from test_module6_langgraph import grounded, parse_frame, position, setup_market


def post(payload):
    async def send():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                     headers=INTERNAL_HEADERS) as client:
            return await client.post("/api/v1/chat/stream", json=payload)
    return asyncio.run(send())


TURN = {"question": "삼성전자 어때?", "stock_codes": ["005930"]}


@pytest.mark.parametrize("history", [
    [TURN] * 4,  # more than three turns
    [{**TURN, "answer": "이전 답변"}],  # an answer body is not accepted
    [{**TURN, "stock_codes": ["5930"]}], [{**TURN, "stock_codes": ["005930!"]}],
    [{**TURN, "stock_codes": ["000001", "000002", "000003", "000004", "000005", "000006"]}],
    [{**TURN, "question": "   "}], [{**TURN, "question": "가" * 4001}], [{"stock_codes": ["005930"]}],
    "삼성전자 어때?",
])
def test_malformed_history_is_refused(history):
    assert post({"user_query": "그 종목 손절가는?", "history": history}).status_code == 422


def test_history_is_optional_and_trimmed():
    assert ChatRequest(user_query="어때?").history == []
    body = ChatRequest(user_query="어때?", history=[{"question": "  삼성전자 어때?  ", "stock_codes": []}, TURN])
    assert [(turn.question, turn.stock_codes) for turn in body.history] == [("삼성전자 어때?", []),
                                                                            ("삼성전자 어때?", ["005930"])]


def test_history_reaches_the_graph_with_upper_case_codes():
    seen = []

    class Graph:
        async def astream(self, request, **kwargs):
            seen.append(request)
            yield "values", {}

    body = ChatRequest(user_query="그 종목은?", history=[{"question": "에코프로비엠 어때?", "stock_codes": ["a47310"]}])

    async def read():
        return [frame async for frame in chat_events(Graph(), body.user_query, None, body.history)]

    asyncio.run(read())
    assert seen[0]["history"] == [{"question": "에코프로비엠 어때?", "stock_codes": ["A47310"]}]
    asyncio.run(read_without_history(Graph()))
    assert seen[1]["history"] == []


async def read_without_history(graph):
    return [frame async for frame in chat_events(graph, "어때?")]


# --- which stocks a follow-up is about ---------------------------------------------------------

def holding(code, weight):
    return {"stock_code": code, "name": "종목" + code, "asset_type": "STOCK", "weight": D(weight)}


HOLDINGS = [holding("000001", "0.5"), holding("000002", "0.3")]
HISTORY = [{"question": "에코프로 어때?", "stock_codes": ["086520"]},
           {"question": "삼성전자랑 SK하이닉스 비교해줘", "stock_codes": ["005930", "000660"]},
           {"question": "내 계좌 잔고", "stock_codes": []}]


def targets(query, history=HISTORY, mentioned=(), selected=None):
    return target_codes({"user_query": query, "holdings": HOLDINGS, "selected_stock_code": selected,
                         "mentioned_codes": list(mentioned), "history": history})


@pytest.mark.parametrize("query", [
    "그 종목은?", "그럼 손절가는?", "그러면 언제 팔아?", "아까 그거 다시 봐줘", "방금 말한 거 왜 올랐어?",
    "그거 더 살까?", "해당 종목 전망은?", "그 회사 공시 있어?", "앞에서 말한 종목 리스크는?", "근데 왜 빠져?",
])
def test_a_follow_up_takes_the_latest_turn_with_stocks(query):
    # The last turn named no stock; the one before did. The oldest topic does not mix in.
    assert targets(query) == ["005930", "000660"]


def test_a_follow_up_beats_the_selected_card_but_not_a_named_stock():
    assert targets("그럼 손절가는?", selected="035420") == ["005930", "000660"]
    assert targets("그럼 NAVER는?", mentioned=["035420"], selected="000001") == ["035420"]
    assert targets("그 종목 말고 한온시스템은?", mentioned=["018880"]) == ["018880"]


@pytest.mark.parametrize("query", ["손절가는?", "언제 오를까?", "그리드 전략 알려줘", "그 거래량 많은 이유는?",
                                   "이 종목 어때?", "그래프 해석해줘"])
def test_a_question_that_does_not_point_back_keeps_the_old_targets(query):
    assert targets(query) == ["000001", "000002"]
    assert targets(query, selected="035420") == ["035420"]


@pytest.mark.parametrize("query", ["그럼 내 계좌 전체는?", "그럼 포트폴리오 위험은?", "그거 말고 보유 종목 다 봐줘"])
def test_a_portfolio_follow_up_uses_the_holdings(query):
    assert targets(query, selected="035420") == ["000001", "000002"]


@pytest.mark.parametrize("history", [None, [], [{"question": "잔고", "stock_codes": []}]])
def test_without_earlier_stocks_a_follow_up_is_answered_as_before(history):
    assert targets("그럼 손절가는?", history=history) == ["000001", "000002"]
    assert targets("그럼 손절가는?", history=history, selected="035420") == ["035420"]
    assert target_codes({"user_query": "그럼 손절가는?", "holdings": HOLDINGS}) == ["000001", "000002"]


def test_carried_stocks_are_capped_like_named_ones():
    history = [{"question": "다섯 종목 비교", "stock_codes": ["000011", "000012", "000013", "000014", "000015"]}]
    assert targets("그럼 뭘 팔까?", history) == ["000011", "000012", "000013"]


def test_graph_answers_a_follow_up_about_the_earlier_stock(monkeypatch):
    market = setup_market(monkeypatch, [position("000001")])
    capture_answer(monkeypatch, grounded("95원을 지키면 보유를 검토할 수 있는 조건입니다.", "P-1"))
    history = [ChatTurn(question="삼성전자 어때?", stock_codes=["005930"])]

    async def read():
        return [parse_frame(frame) async for frame in chat_events(build_graph(market), "그럼 손절가는?", None, history)]

    frames = asyncio.run(read())
    event, done = frames[-1]
    assert event == "done" and done["ok"]
    assert [call.args[1] for call in price_card.get_or_build_card.await_args_list] == ["005930"]
    assert [row["stock_code"] for row in done["verified_stock_results"]] == ["005930"]


# --- what the answer model sees ------------------------------------------------------------------

def test_earlier_questions_reach_the_answer_model_masked_without_answers(monkeypatch):
    calls = capture(monkeypatch, GroundedAnswer(conclusion=[fact()]))
    history = [{"question": f"오래된 질문 {n}", "stock_codes": []} for n in range(2)] + [
        {"question": f"한온시스템 87654321-01 계좌로 공시 {RECEIPT} 봤어", "stock_codes": ["018880"],
         "answer": "이전 답변 본문"},
        {"question": "내 계좌 9876543210 잔고", "stock_codes": []}]
    asyncio.run(grounded_answer(graph_state(PRICE, NEWS, query="그럼 손절가는?", history=history), ["87654321"]))
    _, prompt, context, _ = calls[0]
    # Three at most, oldest first, each the masked question and its codes only.
    assert context["previous_questions"] == [
        {"question": "오래된 질문 1", "stock_codes": []},
        {"question": "한온시스템 (계좌번호 생략) 계좌로 공시 (공시번호 생략) 봤어", "stock_codes": ["018880"]},
        {"question": "내 계좌 (계좌번호 생략) 잔고", "stock_codes": []}]
    raw = json.dumps(context, ensure_ascii=False)
    for secret in (RECEIPT, "87654321", "9876543210", "이전 답변 본문", "오래된 질문 0"):
        assert secret not in raw, secret
    assert "previous_questions" in prompt


def test_without_history_the_answer_model_input_is_unchanged(monkeypatch):
    calls = capture(monkeypatch, GroundedAnswer(conclusion=[fact()]))
    asyncio.run(grounded_answer(graph_state(PRICE, NEWS, history=[])))
    asyncio.run(grounded_answer(graph_state(PRICE, NEWS)))
    for call in calls:
        assert set(call[2]) == {"now", "question", "account", "evidence", "simulation", "missing"}


def test_an_earlier_questions_number_is_not_a_source(monkeypatch):
    texts = ["3,300원 아래면 손절을 검토하는 조건입니다.", "질문하신 3,400원 아래면 비중 축소를 검토합니다."]
    capture(monkeypatch, GroundedAnswer(conclusion=[judgement(t) for t in texts]))
    history = [{"question": "한온시스템 3,300원까지 빠지면?", "stock_codes": ["018880"]}]
    checked = asyncio.run(grounded_answer(graph_state(
        PRICE, NEWS, query="그럼 3,400원이면 손절가는?", history=history)))
    # The current question's figure passes; the earlier question's does not.
    assert [c.text for c in checked.answer.conclusion] == texts[1:]
