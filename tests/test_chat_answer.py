"""Chat answers end to end: targets, the model input the graph builds, and what reaches the stream."""

import asyncio
from dataclasses import replace
from decimal import Decimal as D
import json
from unittest.mock import AsyncMock

import httpx
from openai import APIStatusError
import pytest

from backend import llm, price_card, stock_analysis
from backend.broker import BrokerSettings, Credentials
from backend.main import app, chat_events
from internal_headers import INTERNAL_HEADERS
from backend.portfolio_graph import build_graph, route_to_stock_workers, target_codes
from backend.stock_analysis import GroundedAnswer
from test_module6_langgraph import RECEIPT, card_fixture, grounded, parse_frame, position, setup_market


ANSWER, EVIDENCE = stock_analysis.ANSWER_HEADING, stock_analysis.EVIDENCE_HEADING


def capture_answer(monkeypatch, answer):
    calls = []

    async def invoke(role, instruction, context, schema, **kwargs):
        calls.append((role, instruction, json.loads(context)))
        return answer

    monkeypatch.setattr(llm, "invoke", invoke)
    return calls


def stream(market, query, selected=None):
    async def read():
        return [parse_frame(frame) async for frame in chat_events(build_graph(market), query, selected)]
    return asyncio.run(read())


def test_selected_non_held_stock_gets_a_card_and_answer(monkeypatch):
    market = setup_market(monkeypatch, [position("000001")])
    monkeypatch.setattr(app.state, "graph", build_graph(market), raising=False)
    calls = capture_answer(monkeypatch, grounded("95원을 지키면 추가매수를 검토할 수 있는 조건입니다.", "P-1"))

    async def post(payload):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                     headers=INTERNAL_HEADERS) as client:
            return await client.post("/api/v1/chat/stream", json=payload)

    response = asyncio.run(post({"user_query": "추가매수할까? 홀드할까?", "selected_stock_code": "005930"}))
    frames = [parse_frame(frame) for frame in response.text.split("\n\n") if frame.strip()]
    event, done = frames[-1]
    assert event == "done" and done["ok"]
    # No holding is named: the selected (not held, no score inputs) stock only, not the top holding.
    assert [call.args[1] for call in price_card.get_or_build_card.await_args_list] == ["005930"]
    workers = [data for kind, data in frames
               if kind == "status" and data["node"] == "stock_worker" and data["phase"] == "started"]
    assert sorted(data["stock_code"] for data in workers) == ["005930"]
    role, _, context = calls[0]
    assert role == "answer" and {row["stock_code"] for row in context["evidence"]} == {"005930", None}
    report = done["final_report"]
    assert report.startswith(f"{ANSWER}\n\n95원을 지키면 추가매수를 검토할 수 있는 조건입니다. (판단) [P-1]\n")
    assert "[P-1] 005930 2주 가격 카드 · FinGuard 가격 카드 · 2026-11-20 16:00" in report.split(EVIDENCE)[1]
    assert [row["stock_code"] for row in done["verified_stock_results"]] == ["005930"]


def test_targets_are_mentioned_or_selected_or_heaviest_capped_at_three():
    def row(code, weight, asset="STOCK"):
        return {"stock_code": code, "name": "종목" + code, "asset_type": asset, "weight": D(weight)}

    holdings = [row("000001", "0.1"), row("000002", "0.4"), row("000003", "0.2"), row("000004", "0.3"),
                row("000005", "0.5", "ETF")]
    state = {"user_query": "종목000004와 000002, 종목000003 중 뭘 더 살까?", "holdings": holdings,
             "selected_stock_code": "999999"}
    state["mentioned_codes"] = ["000004", "000002", "000003", "000001"]
    # Only the stocks the question names; no score_inputs needed.
    assert target_codes(state) == ["000004", "000002", "000003"]
    assert target_codes({**state, "mentioned_codes": ["000005"]}) == ["000005"]
    state_unnamed = {**state, "mentioned_codes": [], "user_query": "어때?"}
    assert target_codes(state_unnamed) == ["999999"]
    # Nothing selected or named, or a portfolio question: the three heaviest STOCK holdings.
    top = ["000002", "000004", "000003"]
    assert target_codes({**state_unnamed, "selected_stock_code": None}) == top
    assert target_codes({**state_unnamed, "user_query": "포트폴리오 위험 진단"}) == top
    state["mentioned_codes"] = ["999999", "000004", "000002"]
    sends = route_to_stock_workers(state)
    assert [(send.node, {k: send.arg[k] for k in ("stock_code", "name")}) for send in sends] == [
        ("stock_worker", {"stock_code": "999999", "name": None}),
        ("stock_worker", {"stock_code": "000004", "name": "종목000004"}),
        ("stock_worker", {"stock_code": "000002", "name": "종목000002"})]
    assert route_to_stock_workers({"user_query": "어때?", "holdings": [row("000005", "1", "ETF")]}) == "synthesizer_node"


def test_answer_context_has_question_and_account_but_no_account_number(monkeypatch):
    stock = replace(position(), quantity=D("812345"))
    market = setup_market(monkeypatch, [stock])
    market.broker.settings = BrokerSettings(Credentials("kis-live-key", "kis-live-secret", "87654321"),
                                            Credentials("kis-paper-key", "kis-paper-secret", "12349876"), False)
    monkeypatch.setenv("APP_ACCESS_PIN", "pin-2468")
    monkeypatch.setenv("DART_API_KEY", "dart-key-1")
    calls = capture_answer(monkeypatch, grounded("보유를 검토할 조건입니다.", "P-1"))
    query = f"{stock.name} 계좌 87654321-01과 모의 12349876, 1234567890123번으로 추가매수할까? 홀드할까?"
    event, done = stream(market, query)[-1]
    assert event == "done" and done["ok"]
    role, _, context = calls[0]
    assert set(context) == {"now", "question", "history", "account", "evidence", "simulation", "missing"}
    # The question goes verbatim except account numbers: configured ones and account-like digit runs.
    masked = "(계좌번호 생략)"
    assert context["question"] == f"{stock.name} 계좌 {masked}과 모의 {masked}, {masked}번으로 추가매수할까? 홀드할까?"
    assert context["account"] == {"holdings": [{
        "name": stock.name, "code": stock.stock_code, "quantity": "812345", "average_price": "120",
        "current_price": "100", "weight_pct": "20.00", "profit_loss_pct": "-16.67", "profit_loss": "-80",
        "profit_loss_per_share": "-20"}],
        "cash": "1234.56", "total": "2000"}
    assert context["simulation"] == {"message": "사용할 주문 가능 현금의 비율(%) 또는 투자 금액(원)을 한 개 지정해 주세요."}
    raw = json.dumps(context, ensure_ascii=False)
    assert stock_analysis.mask_accounts("1주를 10% 추가", ["1"]) == "1주를 10% 추가"
    for secret in ("87654321", "12349876", "1234567890123", "kis-live", "kis-paper", "pin-2468", "dart-key-1",
                   "dash-test", "gemini-test", RECEIPT):
        assert secret not in raw
    # The card reaches the model as prices only: no explanation, risk or number of its own.
    for text in ("20일선 지지", "현재가 위 저항", "실적 발표 일정", "20일선 위에서 거래됩니다"):
        assert text not in raw
    cards = [row for row in context["evidence"] if row["kind"] == "card"]
    assert len(cards) == 1 and "매수가(매수 검토) 95원" in cards[0]["text"]


def test_two_stocks_cite_their_own_sources_by_one_numbering(monkeypatch):
    market = setup_market(monkeypatch, [position("000001", weight="0.3"), position("000002", weight="0.4")])
    market.external.search_news.side_effect = lambda name, *_, **__: [
        {"title": f"{name} 수주", "description": "보도", "link": f"https://news.example/{name[-1]}"},
        {"title": f"{name} 소문", "description": "소문", "link": "javascript:alert(1)"}]
    calls = capture_answer(monkeypatch, GroundedAnswer.model_validate({"conclusion": [
        {"kind": "fact", "text": "수주가 보도됐습니다.", "basis": ["NEWS-3"]},
        {"kind": "fact", "text": "소문이 있습니다.", "basis": ["NEWS-4"]}]}))
    done = stream(market, "포트폴리오 위험 진단")[-1][1]
    ids = [row["id"] for row in calls[0][2]["evidence"]]
    assert len(ids) == len(set(ids)) and {"NEWS-1", "NEWS-2", "NEWS-3", "NEWS-4"} <= set(ids)
    evidence = done["final_report"].split(EVIDENCE)[1]
    assert "[NEWS-3](https://news.example/1) · 종목000001 수주 · news.example" in evidence
    assert "[NEWS-4] 종목000001 소문" in evidence
    assert "javascript:" not in evidence and "news.example/2" not in evidence


def test_wrong_claims_are_dropped_with_warnings_and_the_rest_streams(monkeypatch):
    market = setup_market(monkeypatch, [position()])
    capture_answer(monkeypatch, GroundedAnswer.model_validate({"conclusion": [
        {"kind": "judgement", "text": "95원을 지키는지가 관건입니다.", "basis": ["P-1", "P-2"]},
        {"kind": "fact", "text": "목표가는 3,900원입니다.", "basis": ["P-1"]},
        {"kind": "fact", "text": "호재 공시입니다.", "basis": ["DOC-9"]},
        {"kind": "judgement", "text": "무조건 매도하세요.", "basis": ["P-1"]},
        {"kind": "fact", "text": f"공시 {RECEIPT}입니다.", "basis": ["P-1"]}]}))
    done = stream(market, "왜 올라?", "000001")[-1][1]
    core = done["final_report"].split(EVIDENCE)[0]
    assert "95원을 지키는지가 관건입니다. (판단) [P-1] [P-2]" in core and "확신 정도: **낮음**" in core
    for word in ("3,900", "DOC-9", "매도하세요", RECEIPT):
        assert word not in core
    warnings = " ".join(done["guardrail_warnings"])
    assert all(word in warnings for word in ("수치", "DOC-9", "매수·매도 지시", "공시번호")) and "3,900" not in warnings


def test_answer_without_a_conclusion_streams_the_local_report_and_why(monkeypatch):
    market = setup_market(monkeypatch, [position()])
    capture_answer(monkeypatch, grounded("목표가는 3,900원입니다.", "P-1", kind="fact"))
    frames = stream(market, "왜 올라?", "000001")
    done = frames[-1][1]
    assert frames[-1][0] == "done" and done["ok"] is True and "90/100" in done["final_report"]
    assert done["guardrail_warnings"][-3:] == [
        stock_analysis.PARTIAL_CONCLUSION,
        "인용한 근거에 없는 수치가 있는 주장 1개를 제외했습니다.",
        "답변 모델을 사용할 수 없어 로컬 정량 리포트를 제공합니다. [응답 검증 실패]"]
    # The local report also says what could not be read.
    assert "- 확인하지 못한 자료: 종목000001 당일 시세" in done["final_report"]


def test_gemini_prose_instead_of_json_streams_the_local_report(monkeypatch):
    from langchain_core.messages import AIMessage

    market = setup_market(monkeypatch, [position()])
    llm.ChatGoogleGenerativeAI.return_value.with_structured_output.return_value.ainvoke = AsyncMock(return_value={
        "raw": AIMessage(content="### 핵심 답변\n\n오를 것입니다.\n\n### 판단 근거\n\n- 공시"),
        "parsed": None, "parsing_error": ValueError("expected JSON")})
    done = stream(market, "왜 올라?", "000001")[-1][1]
    assert done["ok"] and "90/100" in done["final_report"] and "오를 것입니다" not in done["final_report"]
    assert done["guardrail_warnings"] == ["답변 모델을 사용할 수 없어 로컬 정량 리포트를 제공합니다. [응답 형식 오류]"]


def test_answer_outage_streams_local_report_and_done_ok(monkeypatch):
    # Default chain, no ANSWER_MODEL override: DashScope 429 -> Gemini once -> local report.
    market = setup_market(monkeypatch, [position()])
    monkeypatch.delenv("ANSWER_MODEL")
    error = APIStatusError("rate limited", response=httpx.Response(429, request=httpx.Request("POST", "https://test")),
                           body={})
    llm.ChatOpenAI.return_value.with_structured_output.return_value.ainvoke = AsyncMock(side_effect=error)
    llm.ChatGoogleGenerativeAI.return_value.with_structured_output.return_value.ainvoke = AsyncMock(
        side_effect=TimeoutError("private-provider-detail"))
    frames = stream(market, "포트폴리오 위험 진단", "000001")
    events = [event for event, _ in frames]
    assert events[-1] == "done" and "error" not in events
    done = frames[-1][1]
    assert done["ok"] is True
    assert done["guardrail_warnings"] == ["답변 모델을 사용할 수 없어 로컬 정량 리포트를 제공합니다. [응답 시간초과]"]
    assert llm.ChatOpenAI.call_count == 1 and llm.ChatOpenAI.call_args.kwargs["model"] == "qwen4-35b-a3b"
    assert llm.ChatGoogleGenerativeAI.call_count == 1
    assert llm.ChatGoogleGenerativeAI.call_args.kwargs["model"] == "gemini-3.8-flash"
    assert llm.ChatGoogleGenerativeAI.call_args.kwargs["timeout"] == 15
    report = "".join(data["text"] for kind, data in frames if kind == "token")
    assert report == done["final_report"]
    assert [line for line in report.splitlines() if line.startswith("### ")] == [ANSWER, EVIDENCE]
    assert "90/100" in report and f"rcpNo={RECEIPT}" in report
    assert "private-provider-detail" not in str(frames)
    # A selected stock the account does not hold still gets its card levels in the local report.
    done = stream(market, "홀드할까?", "005930")[-1][1]
    assert done["ok"] and "**종목005930**(미보유) 2주 가격 카드 기준 매수가는 95원" in done["final_report"]
    assert "- 종목005930 2주 가격 카드 · 현재가 100원, 매수가 95원" in done["final_report"]


def test_unexpected_answer_error_streams_local_report_and_done_ok(monkeypatch, caplog):
    market = setup_market(monkeypatch, [position()])

    async def broken(state, account_numbers=()):
        raise KeyError("private-detail")

    monkeypatch.setattr(stock_analysis, "grounded_answer", broken)
    frames = stream(market, "포트폴리오 위험 진단", "000001")
    done = frames[-1][1]
    assert frames[-1][0] == "done" and done["ok"] is True
    assert "답변 모델을 사용할 수 없어 로컬 정량 리포트를 제공합니다. [응답 처리 오류]" in done["guardrail_warnings"]
    assert "90/100" in done["final_report"]
    assert "private-detail" not in str(frames) and "private-detail" not in caplog.text


def local_fixture(code, name):
    snapshot = card_fixture(code, name)
    for level in snapshot["band"]["levels"].values():
        level["source"] = "local"
    snapshot["band"].update(ai_status="local", summary="", risks=[])
    return snapshot


def test_local_first_update_is_the_card_the_answer_uses(monkeypatch):
    market = setup_market(monkeypatch, [position()])
    calls = capture_answer(monkeypatch, grounded("95원을 지키는지 보는 조건입니다.", "P-1"))
    closed = []

    async def updates(market, code):
        try:
            yield local_fixture(code, "종목" + code)
            raise RuntimeError("private-detail")  # chat must not ask for the analyst's card
        finally:
            closed.append(code)

    monkeypatch.setattr(price_card, "card_updates", updates)
    frames = stream(market, "홀드할까?", "000001")
    done = frames[-1][1]
    assert frames[-1][0] == "done" and done["ok"] is True and "private-detail" not in str(frames)
    assert not any("AI 분석" in warning for warning in done["guardrail_warnings"])
    card, = [row for row in calls[-1][2]["evidence"] if row["kind"] == "card"]
    assert "(기본 계산)" in card["text"]
    assert closed == ["000001"]


@pytest.mark.parametrize("kind,mark", [("fact", ""), ("judgement", " (판단)")])
def test_facts_and_judgements_look_different_on_screen(monkeypatch, kind, mark):
    market = setup_market(monkeypatch, [position()])
    capture_answer(monkeypatch, grounded("기준금리는 3.25%입니다.", "P-1", kind=kind))
    market.external.search_news.side_effect = RuntimeError
    report = stream(market, "포트폴리오 위험 진단", "000001")[-1][1]["final_report"]
    # P-1 is not the rate: the claim is dropped, and the local report answers.
    assert "기준금리" not in report
    base = stock_analysis.Claim(kind=kind, text="보도됐습니다.", basis=["P-1"])
    capture_answer(monkeypatch, GroundedAnswer(conclusion=[base]))
    report = stream(market, "포트폴리오 위험 진단", "000001")[-1][1]["final_report"]
    assert f"\n\n보도됐습니다.{mark} [P-1]\n" in report
