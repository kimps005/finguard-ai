import asyncio
from datetime import datetime
import json
import logging
import re
from zoneinfo import ZoneInfo

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from pydantic import BaseModel
import pytest

from backend import llm, metrics, stock_analysis, timing
from tests.test_llm import clear_models, status_error


SCHEMA_KEYS = {
    "request_id", "started_at", "kind", "status", "intent_type", "target_count", "total_seconds", "stages", "llm",
    "fallback", "fallback_reasons", "local_report", "local_report_reason", "kept_claims", "dropped_claims",
    "dropped_sentences", "dropped_by_reason", "warnings",
}


@pytest.fixture(autouse=True)
def fresh_context():
    token = metrics._current.set(None)
    yield
    metrics._current.reset(token)


def lines(tmp_path):
    return [line for file in sorted((tmp_path / "metrics").glob("requests-*.jsonl"))
            for line in file.read_text(encoding="utf-8").splitlines()]


def test_stage_records_chat_stages_and_llm_calls():
    run = metrics.begin()
    metrics.stage("chat.worker", 0.5, "ok", {})
    metrics.stage("chat.worker", 1.5, "ok", {})
    metrics.stage("llm", 2.0, "failed", {"role": "answer", "model": "q", "code": "005930"})
    metrics.stage("chat.total", 9, "ok", {})
    metrics.stage("card.news", 1, "ok", {})
    record = run.record("ok")
    assert record["stages"] == {"chat.worker": 1.5}
    assert record["llm"] == {"q": {"calls": 1, "failures": 1, "seconds": 2.0, "input_tokens": 0, "output_tokens": 0}}


def test_timed_feeds_current_metrics():
    run = metrics.begin()
    with timing.timed("chat.answer"):
        pass
    assert "chat.answer" in run.record("ok")["stages"]


def test_tokens_sum_usage_entries():
    run = metrics.begin()
    metrics.tokens("q", {"q-2026": {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13},
                         "x": {"input_tokens": 1, "output_tokens": 1}})
    entry = run.record("ok")["llm"]["q"]
    assert (entry["input_tokens"], entry["output_tokens"]) == (11, 4)


def test_answer_splits_claims_and_sentences():
    run = metrics.begin()
    metrics.answer(kept=4, dropped={"number": 2, "order": 1, "sentence": 3, "foreign": 1, "basis": 0},
                   local_reason="429 한도초과")
    record = run.record("ok")
    assert record["dropped_claims"] == 3 and record["dropped_sentences"] == 4
    assert record["dropped_by_reason"] == {"number": 2, "order": 1, "sentence": 3, "foreign": 1}
    assert record["local_report"] is True and record["local_report_reason"] == "429 한도초과"
    assert record["kept_claims"] == 4


def test_finish_writes_one_line_once(tmp_path):
    run = metrics.begin("abc123abc123")
    first = metrics.finish(run, "ok")
    assert metrics.finish(run, "ok") is None
    [line] = lines(tmp_path)
    assert set(json.loads(line)) == SCHEMA_KEYS == set(first)
    today = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d")
    assert (tmp_path / "metrics" / f"requests-{today}.jsonl").exists()


def test_closed_metrics_ignore_late_records(tmp_path):
    run = metrics.begin()
    record = metrics.finish(run, "ok")
    before = lines(tmp_path)
    metrics.stage("llm", 1.0, "ok", {"model": "late"})
    metrics.fallback("quota")
    assert metrics.current() is None
    assert run.record("ok")["llm"] == record["llm"] == {} and record["fallback"] is False
    assert lines(tmp_path) == before


def test_write_failure_is_logged_not_raised(tmp_path, monkeypatch, caplog):
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("METRICS_DIR", str(blocker))
    run = metrics.begin()
    with caplog.at_level(logging.WARNING, logger="backend.metrics"):
        record = metrics.finish(run, "ok")
    assert record["status"] == "ok"
    [warning] = [r.getMessage() for r in caplog.records]
    assert warning.startswith("Request metrics write failed (") and str(blocker) not in warning


class Reply(BaseModel):
    text: str


def fake_dashscope(monkeypatch, *, usage=None, error=None):
    async def invoke_dashscope(role, model, key, messages, schema, *, timeout):
        if error:
            raise error
        chat = GenericFakeChatModel(messages=iter([AIMessage(content="ok", usage_metadata=usage,
                                                         response_metadata={"model_name": "provider-model"})]))
        await chat.ainvoke("x")
        return Reply(text="ok")

    clear_models(monkeypatch)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "dash")
    monkeypatch.setattr(llm, "invoke_dashscope", invoke_dashscope)


def test_invoke_records_tokens_from_usage_callback(monkeypatch):
    fake_dashscope(monkeypatch, usage={"input_tokens": 120, "output_tokens": 30, "total_tokens": 150})
    run = metrics.begin()
    asyncio.run(llm.invoke("answer", "지시", "문맥", Reply))
    entry = run.record("ok")["llm"][llm.model_name("answer")]
    assert (entry["calls"], entry["input_tokens"], entry["output_tokens"]) == (1, 120, 30)


def test_invoke_records_fallback_kind(monkeypatch):
    fake_dashscope(monkeypatch, error=TimeoutError())
    monkeypatch.setenv("GEMINI_API_KEY", "gem")

    async def invoke_gemini(role, model, messages, schema, *, timeout=30):
        return Reply(text="g")

    monkeypatch.setattr(llm, "invoke_gemini", invoke_gemini)
    run = metrics.begin()
    assert asyncio.run(llm.invoke("answer", "지시", "문맥", Reply)).text == "g"
    record = run.record("ok")
    assert record["fallback"] is True and record["fallback_reasons"] == ["timeout"]
    assert record["llm"][llm.model_name("answer")]["calls"] == 1
    assert record["llm"][llm.model_name("answer")]["failures"] == 1
    assert record["llm"][llm.model_name("fallback")]["calls"] == 1


def test_invoke_without_dashscope_key_records_no_key(monkeypatch):
    clear_models(monkeypatch)
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)

    async def invoke_gemini(role, model, messages, schema, *, timeout=30):
        return Reply(text="g")

    monkeypatch.setattr(llm, "invoke_gemini", invoke_gemini)
    run = metrics.begin()
    asyncio.run(llm.invoke("answer", "지시", "문맥", Reply))
    assert run.record("ok")["fallback_reasons"] == ["no_dashscope_key"]


def test_fallback_kind():
    from httpx import Request
    from openai import APITimeoutError

    assert llm.fallback_kind(status_error(429)) == "quota"
    assert llm.fallback_kind(APITimeoutError(Request("POST", llm.BASE_URL))) == "timeout"
    assert llm.fallback_kind(status_error(503)) == "server_error"


# --- Task 3: drops and the local report ---------------------------------------------------------

def test_check_answer_reports_dropped_counts():
    from test_grounded_answer import judgement
    from test_grounded_answer import check

    checked = check(judgement(), judgement("무조건 매도하세요."))
    assert checked.dropped == {"order": 1}
    assert check(judgement()).dropped == {}


def run_graph(market, query="왜 올라?", selected="000001"):
    from backend.portfolio_graph import build_graph

    return asyncio.run(build_graph(market).ainvoke({"user_query": query, "selected_stock_code": selected}))


def test_synthesizer_records_drops_and_local_report(monkeypatch):
    from test_module6_langgraph import grounded, position, setup_market

    market = setup_market(monkeypatch, [position()])

    async def unavailable(role, instruction, context, schema, **kwargs):
        raise llm.LLMUnavailable("x", reason="429 한도초과")

    monkeypatch.setattr(llm, "invoke", unavailable)
    run = metrics.begin()
    run_graph(market)
    record = run.record("ok")
    assert record["local_report"] is True and record["local_report_reason"] == "429 한도초과"

    async def answered(role, instruction, context, schema, **kwargs):
        return stock_analysis.GroundedAnswer(conclusion=[
            stock_analysis.Claim(kind="judgement", text="지지선을 지키는지가 관건입니다.", basis=["P-1"]),
            stock_analysis.Claim(kind="judgement", text="무조건 매도하세요.", basis=["P-1"])])

    monkeypatch.setattr(llm, "invoke", answered)
    run = metrics.begin()
    run_graph(market)
    record = run.record("ok")
    assert record["local_report"] is False and record["local_report_reason"] is None
    assert record["kept_claims"] == 1 and record["dropped_claims"] == 1 and record["dropped_by_reason"] == {"order": 1}


def test_synthesizer_records_unexpected_answer_error(monkeypatch):
    from test_module6_langgraph import position, setup_market

    market = setup_market(monkeypatch, [position()])

    async def broken(state, account_numbers=()):
        raise KeyError("private-detail")

    monkeypatch.setattr(stock_analysis, "grounded_answer", broken)
    run = metrics.begin()
    run_graph(market)
    assert run.record("ok")["local_report_reason"] == "응답 처리 오류"


# --- Task 4: request_id and the record written by chat_events ---------------------------------------

def chat_frames(market, query, selected=None):
    from backend.main import chat_events
    from backend.portfolio_graph import build_graph
    from test_module6_langgraph import parse_frame

    async def read():
        return [parse_frame(frame) async for frame in chat_events(build_graph(market), query, selected)]
    return asyncio.run(read())


def answer_with(monkeypatch, text="지지선을 지키는지가 관건입니다."):
    async def invoke(role, instruction, context, schema, **kwargs):
        return stock_analysis.GroundedAnswer(conclusion=[
            stock_analysis.Claim(kind="judgement", text=text, basis=["P-1"])])

    monkeypatch.setattr(llm, "invoke", invoke)


def test_chat_writes_one_record_without_sensitive_text(monkeypatch, tmp_path):
    from test_module6_langgraph import position, setup_market

    market = setup_market(monkeypatch, [position()])
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test-secret-123")
    answer_with(monkeypatch)
    frames = chat_frames(market, "계좌 12345678-01로 삼성전자 5,000,000원 추매하면?", "000001")
    event, done = frames[-1]
    assert event == "done" and done["ok"] is True
    [line] = lines(tmp_path)
    record = json.loads(line)
    assert set(record) == set(metrics.SCHEMA_KEYS) == SCHEMA_KEYS
    for secret in ("12345678", "5,000,000", "5000000", "sk-test-secret", "삼성전자", "추매", "종목000001", "000001"):
        assert secret not in line
    assert record["request_id"] == done["request_id"] and len(record["request_id"]) == 12
    assert record["status"] == "ok" and record["kind"] == "chat"
    assert record["intent_type"] == done["intent_type"] and record["target_count"] == len(done["verified_stock_results"])
    assert record["warnings"] == len(done["guardrail_warnings"])
    assert "chat.answer" in record["stages"] and "chat.total" not in record["stages"]


def test_failed_chat_record_and_error_event_carry_request_id(monkeypatch, tmp_path):
    from test_module6_langgraph import setup_market

    market = setup_market(monkeypatch, [])
    market.broker.get_balance.side_effect = RuntimeError("private-provider-detail")
    frames = chat_frames(market, "잔고 조회")
    (error_event, error), (done_event, done) = frames[-2:]
    assert (error_event, done_event) == ("error", "done") and done["ok"] is False
    [line] = lines(tmp_path)
    record = json.loads(line)
    assert error["request_id"] == done["request_id"] == record["request_id"] and record["status"] == "failed"
    assert "private-provider-detail" not in line


def test_cancelled_stream_writes_cancelled_record(monkeypatch, tmp_path):
    from backend.main import chat_events
    from backend.portfolio_graph import build_graph
    from test_module6_langgraph import position, setup_market

    market = setup_market(monkeypatch, [position()])
    answer_with(monkeypatch)

    async def read_one():
        events = chat_events(build_graph(market), "왜 올라?", "000001")
        await events.__anext__()
        await events.aclose()

    asyncio.run(read_one())
    [line] = lines(tmp_path)
    assert json.loads(line)["status"] == "cancelled"


def test_cancelled_after_midstream_frame_writes_one_cancelled_record(monkeypatch, tmp_path):
    from backend.main import chat_events
    from backend.portfolio_graph import build_graph
    from test_module6_langgraph import position, setup_market

    market = setup_market(monkeypatch, [position()])
    answer_with(monkeypatch)

    async def read_some():
        events = chat_events(build_graph(market), "왜 올라?", "000001")
        for _ in range(4):
            await events.__anext__()
        await events.aclose()

    asyncio.run(read_some())
    [line] = lines(tmp_path)
    assert json.loads(line)["status"] == "cancelled"


def test_chat_stream_sets_request_id_header(monkeypatch, tmp_path):
    import httpx
    from backend.main import app
    from backend.portfolio_graph import build_graph
    from test_module6_langgraph import parse_frame, position, setup_market

    market = setup_market(monkeypatch, [position()])
    monkeypatch.setattr(app.state, "graph", build_graph(market), raising=False)
    answer_with(monkeypatch)

    async def post(payload):
        from internal_headers import INTERNAL_HEADERS
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                                     headers=INTERNAL_HEADERS) as client:
            return await client.post("/api/v1/chat/stream", json=payload)

    response = asyncio.run(post({"user_query": "왜 올라?", "selected_stock_code": "000001"}))
    header = response.headers["X-Request-ID"]
    assert re.fullmatch(r"[0-9a-f]{12}", header)
    frames = [parse_frame(frame) for frame in response.text.split("\n\n") if frame.strip()]
    assert frames[-1][0] == "done" and frames[-1][1]["request_id"] == header
    [line] = lines(tmp_path)
    assert json.loads(line)["request_id"] == header
