"""Follow-up questions: the request's history, the stocks it carries over, and what the answer model sees."""

import asyncio

import httpx
import pytest

from backend.main import ChatRequest, app, chat_events


def post(payload):
    async def send():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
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
