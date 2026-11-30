from datetime import date

import pytest

from scripts import build_retrieval_benchmark as bench


def row(rcept, no, text, nm="주요사항보고서(전환사채권발행결정)"):
    return (rcept, no, nm, date(2026, 11, 1), text)


SCOPE = [row("20261101000001", 1, "회차 | 10 | 전환가액 (원/주) | 1,623"),
         row("20261101000001", 2, "전환가액 (원/주) | 1,440"),
         row("20261102000002", 3, "정정 후 전환가액 1,623", "[기재정정]주요사항보고서(전환사채권발행결정)"),
         row("20261103000003", 4, "가압류 1,623")]
Q = dict(id="t-1", parts=[bench.P("20261101000001", bench.num("1,623"))])


def ids(rows):
    return [f"{r['rcept_no']}#{r['chunk_no']}" for r in rows]


def test_adjudication_adds_removes_and_moves_to_ignore():
    verdicts = [{"chunk_id": "20261103000003#4", "verdict": "not_answer", "reason": "숫자 우연 일치"},
                {"chunk_id": "20261101000001#2", "verdict": "ignore_superseded", "reason": "정정 전"},
                {"chunk_id": "20261102000002#3", "verdict": "answer", "reason": "정정 후"}]
    answers, ignores, log = bench.finalize(Q, SCOPE, verdicts, None)
    assert ids(answers) == ["20261101000001#1", "20261102000002#3"]
    assert answers[0]["source"] == "primary" and answers[1]["source"] == "repeated"
    assert ids(ignores) == ["20261101000001#2"] and ignores[0]["kind"] == "superseded"
    # 1,623 also matches the correction chunk (#3), so the answer verdict keeps it rather than adds it.
    assert log["adjudication_removed"] == 1 and log["adjudication_kept"] == 1 and log["adjudication_added"] == 0


def test_unjudged_blind_partial_and_superseded_are_ignored():
    blind = {"answer_chunk_ids": [], "partial_chunk_ids": ["20261103000003#4"],
             "superseded_chunk_ids": ["20261102000002#3"]}
    answers, ignores, log = bench.finalize(Q, SCOPE, [], blind)
    assert ids(answers) == ["20261101000001#1"]
    assert {i["kind"] for i in ignores} == {"partial", "superseded"}
    assert log["ignore_overrode_answer"] == 2  # #3 and #4 both matched the 1,623 pattern


def test_user_style_uses_blind_answer_ids_and_needs_a_target_chunk():
    q = dict(id="usr-x", user_style=True, parts=[bench.P("20261101000001")])
    blind = {"answer_chunk_ids": ["20261101000001#2"], "partial_chunk_ids": [], "superseded_chunk_ids": []}
    answers, _, _ = bench.finalize(q, SCOPE, [], blind)
    assert ids(answers) == ["20261101000001#2"]
    with pytest.raises(SystemExit):
        bench.finalize(dict(q, parts=[bench.P("20261199999999")]), SCOPE, [], blind)


def test_adjudicated_not_answer_beats_blind_ignore():
    blind = {"answer_chunk_ids": [], "partial_chunk_ids": ["20261103000003#4"], "superseded_chunk_ids": []}
    verdicts = [{"chunk_id": "20261103000003#4", "verdict": "not_answer", "reason": "다른 대상"}]
    answers, ignores, _ = bench.finalize(Q, SCOPE, verdicts, blind)
    assert "20261103000003#4" not in ids(answers) and not ignores
