"""The judge sees every claim of one answer, or every label of one case, in a single call."""

import asyncio
import json

from backend import llm
from backend.stock_analysis import Claim, GroundedAnswer
from tests.test_verify_answers import (CASE, CASES, JUDGE, LABELS, Model, calibrated, offline, one,  # noqa: F401
                                       results, reviewed)
from scripts import verify_answers as verify


def claims_of(case, count):
    tags = [row["id"] for row in case["evidence"]]
    return [Claim(kind="fact", text=f"{number}번째 사실입니다.", basis=[tags[number % len(tags)]]) for number in range(count)]


def test_calibration_judges_each_case_in_one_call(reviewed, tmp_path, monkeypatch):
    model = Model()
    calibrated(monkeypatch, model)
    sent = model.judged()
    expected = {}
    for row in LABELS["labels"]:
        expected.setdefault(row["case"], []).append(row["claim"]["text"])
    assert len(sent) == len(expected)
    by_question = {case["question"]: case["id"] for case in CASES}
    for data in sent:
        case = by_question[data["question"]]
        assert [claim["text"] for claim in data["claims"]] == expected[case]
        cited = {tag for claim in data["claims"] for tag in claim["basis"]}
        assert {row["id"] for row in data["evidence"]} == cited
    (saved,) = results(tmp_path, "calibration")
    assert [row["id"] for row in saved["labels"]] == [row["id"] for row in LABELS["labels"]]


def test_one_answer_costs_two_judge_calls(monkeypatch):
    def answer(context):
        tags = [row["id"] for row in context["evidence"]]
        return GroundedAnswer(conclusion=[Claim(kind="judgement", text=f"{n}번 판단입니다.", basis=[tags[0]]) for n in range(5)])
    model = Model(answer)
    run = one(model, monkeypatch)
    judged = [call for call in model.calls if call[0] == "judge"]
    assert len(judged) == 2 and len(model.claims()) == 5
    assert [row["verdict"] for row in run["shown"]] == ["supported"] * 5


def test_a_wrong_count_anywhere_in_the_batch_fails_every_claim_after_one_retry(monkeypatch):
    calls = []

    async def invoke(role, instruction, context, schema, **_):
        calls.append(role)
        llm.last_model.set(JUDGE)
        data = json.loads(context)
        good = {"verdict": "supported", "issue": "none", "reason": ""}
        replies = [{"sentences": [good] * len(claim["sentences"])} for claim in data["claims"]]
        replies[-1]["sentences"].append(good)  # one extra sentence verdict on the last claim
        return schema(claims=replies)
    monkeypatch.setattr(llm, "invoke", invoke)
    result = asyncio.run(verify.Judge().claims(claims_of(CASE, 3), verify.case_context(CASE)))
    assert len(calls) == 2 and [row["verdict"] for row in result] == ["error"] * 3
    assert all(row["error"] == "판정 개수가 다름" for row in result)


def test_a_missing_claim_in_the_reply_is_a_wrong_count(monkeypatch):
    async def invoke(role, instruction, context, schema, **_):
        llm.last_model.set(JUDGE)
        data = json.loads(context)
        return schema(claims=[{"sentences": [{"verdict": "supported", "issue": "none", "reason": ""}]}
                              for _ in data["claims"][1:]])
    monkeypatch.setattr(llm, "invoke", invoke)
    result = asyncio.run(verify.Judge().claims(claims_of(CASE, 2), verify.case_context(CASE)))
    assert [row["verdict"] for row in result] == ["error", "error"]


def test_an_unknown_tag_stays_out_of_the_batch_and_keeps_its_place(monkeypatch):
    model = Model(verdict="contradicted")
    monkeypatch.setattr(llm, "invoke", model)
    claims = claims_of(CASE, 2)
    claims.insert(1, Claim(kind="fact", text="올랐습니다.", basis=["NEWS-99"]))
    result = asyncio.run(verify.Judge().claims(claims, verify.case_context(CASE)))
    assert [row["verdict"] for row in result] == ["contradicted", "unsupported", "contradicted"]
    assert result[1]["issues"] == ["tag"] and len(model.claims()) == 2


def test_only_unknown_tags_make_no_call(monkeypatch):
    model = Model()
    monkeypatch.setattr(llm, "invoke", model)
    result = asyncio.run(verify.Judge().claims([Claim(kind="fact", text="올랐습니다.", basis=["NEWS-99"])],
                                               verify.case_context(CASE)))
    assert result[0]["verdict"] == "unsupported" and not model.calls


def test_the_judge_is_told_to_judge_each_claim_on_its_own_basis():
    for phrase in ("claims와 같은 개수", "basis", "다른 주장을 근거로 쓰지 마라"):
        assert phrase in verify.CLAIM_PROMPT
