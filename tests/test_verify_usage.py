"""The tokens the provider reported are kept in the result, per model, so the free allowance can be tracked."""

from langchain_core.language_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from tests.test_verify_answers import Model, offline, results, reviewed, truth  # noqa: F401
from scripts import verify_answers as verify


def test_token_usage_is_recorded_per_model(reviewed, tmp_path, monkeypatch, capsys):
    judge = Model(verdict=truth)

    async def invoke(*args, **kwargs):
        reply = AIMessage(content="{}", response_metadata={"model_name": "qwen3.8-max"}, usage_metadata={
            "input_tokens": 100, "output_tokens": 30, "total_tokens": 130, "output_token_details": {"reasoning": 20}})
        await GenericFakeChatModel(messages=iter([reply])).ainvoke("판정")
        return await judge(*args, **kwargs)
    monkeypatch.setattr(verify.llm, "invoke", invoke)
    assert verify.main(["--calibrate", "--yes", "--limit", "5"]) == 3
    (data,) = results(tmp_path, "calibration")
    calls = len(judge.judged())
    assert data["token_usage"] == {"qwen3.8-max": {"input": 100 * calls, "output": 30 * calls,
                                                   "reasoning": 20 * calls, "total": 130 * calls}}
    assert f"합계 {130 * calls:,}" in capsys.readouterr().out


def test_no_reported_usage_is_an_empty_record(reviewed, tmp_path, monkeypatch):
    monkeypatch.setattr(verify.llm, "invoke", Model(verdict=truth))
    assert verify.main(["--calibrate", "--yes", "--limit", "1"]) == 3
    (data,) = results(tmp_path, "calibration")
    assert data["token_usage"] == {}


def test_usage_without_details_counts_no_reasoning():
    assert verify.token_usage({"m": {"input_tokens": 1, "output_tokens": 2, "total_tokens": 3}}) == {
        "m": {"input": 1, "output": 2, "reasoning": 0, "total": 3}}
