from datetime import datetime
import json
import logging
from zoneinfo import ZoneInfo

import pytest

from backend import metrics, timing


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
