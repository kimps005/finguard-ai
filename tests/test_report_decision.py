from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from backend.report import diagnosis_report
from backend.stock_analysis import EVIDENCE_HEADING


QUESTION = "한온시스템 추가매수할까? 홀드할까? 더 오를 것 같은데 어떻게 해?"


def state(query, *, current="3100", ma20="3168", foreign="750879", institution="1325060", simulation=None,
          card=None):
    holding = {"stock_code": "018880", "name": "한온시스템", "current_price": D(current),
               "average_price": D("3557.727272"), "weight": D("0.5")}
    bars = tuple(SimpleNamespace(close=D(ma20)) for _ in range(20))
    flow = SimpleNamespace(foreign_net_buy=D(foreign), institution_net_buy=D(institution))
    return {"user_query": query, "simulation_result": simulation, "holdings": [holding],
            "stock_analysis_results": [], "quant_scorecards": {"018880": card} if card else {},
            "score_inputs": {"018880": SimpleNamespace(bars=bars, flow=flow, events=[])},
            "as_of": date(2026, 11, 20)}


def first_paragraph(report):
    return report.split("\n\n")[1]


@pytest.mark.parametrize("kwargs,expected", [
    ({}, ("추가매수 조건은 아직 충족되지 않았습니다", "보유", "20일선 3,168원 회복")),
    ({"current": "3300"}, ("추가매수를 검토할 조건이 충족됐습니다", "3,168원을 다시 밑돌면")),
    ({"foreign": "-10", "institution": "-20"}, ("함께 순매도", "하방 위험을 재평가")),
    ({"current": "3300", "foreign": "-10"}, ("일부만 충족", "보유")),
])
def test_decision_question_is_answered_first(kwargs, expected):
    answer = first_paragraph(diagnosis_report(state(QUESTION, **kwargs)))
    assert answer.startswith("**한온시스템** 추가매수·보유 판단: ")
    assert all(term in answer for term in expected)
    # The local figures that back the verdict still follow it.
    assert "현재가 3," in answer and "최근 5거래일 순매수" in answer


def test_decision_answer_precedes_a_simulation_prompt():
    report = diagnosis_report(state(QUESTION, simulation={
        "message": "사용할 주문 가능 현금의 비율(%) 또는 투자 금액(원)을 한 개 지정해 주세요."}))
    assert first_paragraph(report).startswith("**한온시스템** 추가매수·보유 판단: ")
    assert "투자 금액(원)을 한 개 지정해 주세요" in report


def test_excluded_out_of_the_money_shares_are_reported_but_not_credited_to_a_filing():
    s = state("한온시스템 공시 위험을 진단해 줘")
    event = {"rcept_no": "20261101000001", "convertible_shares": 400, "conversion_price": D("5000"),
             "corp_code": "00123456", "board_resolution_date": date(2026, 11, 1), "exercise_end_date": None}
    s["score_inputs"]["018880"] = SimpleNamespace(bars=s["score_inputs"]["018880"].bars,
                                                  flow=s["score_inputs"]["018880"].flow, events=[event],
                                                  stock=SimpleNamespace(corp_code="00123456"))
    s["quant_scorecards"]["018880"] = {"dilution_pct": D("1"), "excluded_dilution_pct": D("4")}
    s["stock_analysis_results"] = [{"stock_code": "018880", "doc_map": {"DOC-1": event["rcept_no"]},
                                    "disclosures": [{"source": "DOC-1", "title": "전환사채권발행결정"}]}]
    report = diagnosis_report(s)
    assert "오버행 희석률은 1%입니다." in report
    assert "전환가액의 80% 미만이어서 오버행에서 제외한 전환 물량은 4%입니다." in report
    # 3,100 < 5,000 x 0.8, so the filing did not feed the overhang figure.
    assert "전환가능 물량이 반영됐습니다" not in report


def test_refixed_bond_is_reported_and_credited_to_its_filing():
    s = state("한온시스템 공시 위험을 진단해 줘")
    # Published at 5,000 but adjusted to 3,500: 3,100 >= 3,500 x 0.8, so it now counts.
    event = {"rcept_no": "20261101000001", "convertible_shares": 400, "conversion_price": D("5000"),
             "adjusted_price": D("3500"), "corp_code": "00123456",
             "board_resolution_date": date(2026, 11, 1), "exercise_end_date": None}
    late = dict(event, rcept_no="20261101000002", adjusted_price=None,
                exercise_start_date=date(2027, 6, 1))
    s["score_inputs"]["018880"] = SimpleNamespace(bars=s["score_inputs"]["018880"].bars,
                                                  flow=s["score_inputs"]["018880"].flow, events=[event, late],
                                                  stock=SimpleNamespace(corp_code="00123456"))
    s["quant_scorecards"]["018880"] = {"dilution_pct": D("1"), "overhang_basis": ("adjusted", "floor")}
    s["stock_analysis_results"] = [{"stock_code": "018880",
                                    "doc_map": {"DOC-1": event["rcept_no"], "DOC-2": late["rcept_no"]},
                                    "disclosures": [{"source": "DOC-1", "title": "전환사채권발행결정"},
                                                    {"source": "DOC-2", "title": "전환사채권발행결정"}]}]
    report = diagnosis_report(s)
    assert "전환가액 조정 반영" in report and "리픽싱 하한 기준으로 보수 산정" in report
    assert report.count("전환가능 물량이 반영됐습니다") == 1  # the bond not convertible for months is not


def test_plain_diagnosis_has_no_decision_verdict():
    report = diagnosis_report(state("한온시스템 공시 위험을 진단해 줘"))
    assert "추가매수·보유 판단" not in report
    assert first_paragraph(report).startswith("**한온시스템** 현재가 3,100원")


def scorecard(earnings, overhang, flow, momentum):
    scores = {"earnings": earnings, "overhang": overhang, "flow": flow, "momentum": momentum}
    total = None if None in scores.values() else sum(scores.values())
    return {"scores": scores, "total": total, "dilution_pct": None}


def evidence_lines(report):
    return report.split(EVIDENCE_HEADING, 1)[1]


@pytest.mark.parametrize("card,reasons", [
    (scorecard(0, 25, 20, 20), ("실적 점수 0점",)),
    (scorecard(20, 0, 20, 20), ("오버행 점수 0점",)),
    (scorecard(10, 10, 15, 10), ("합계 점수 45/100",)),
    (scorecard(0, 0, 10, 5), ("실적 점수 0점", "오버행 점수 0점", "합계 점수 15/100")),
])
def test_met_technical_condition_is_lowered_by_weak_scores(card, reasons):
    report = diagnosis_report(state(QUESTION, current="3300", card=card))
    answer = first_paragraph(report)
    assert "기술적 조건은 충족했지만" in answer
    assert "추가매수는 보수적으로 검토할 조건" in answer
    assert "추가매수를 검토할 조건이 충족됐습니다" not in answer
    assert all(reason in answer for reason in reasons)
    # Every score the verdict names is in the score evidence line.
    grounds = evidence_lines(report)
    assert f"합계 {card['total']}/100" in grounds
    if "실적 점수 0점" in reasons:
        assert "실적 0," in grounds
    if "오버행 점수 0점" in reasons:
        assert "오버행 0점" in grounds


def test_met_technical_condition_with_sound_scores_stays_met():
    answer = first_paragraph(diagnosis_report(state(QUESTION, current="3300", card=scorecard(20, 25, 20, 15))))
    assert "추가매수를 검토할 조건이 충족됐습니다" in answer
    assert "보수적으로" not in answer


@pytest.mark.parametrize("kwargs", [
    {},
    {"current": "3300", "foreign": "-10"},
    {"foreign": "-10", "institution": "-20"},
])
def test_unmet_technical_condition_with_high_score_names_both(kwargs):
    report = diagnosis_report(state(QUESTION, card=scorecard(20, 25, 20, 15), **kwargs))
    answer = first_paragraph(report)
    assert "합계 점수 80/100으로 점수는 양호하지만" in answer
    assert "20일선·수급 조건이 아직 모두 갖춰지지 않았습니다" in answer
    assert "합계 80/100" in evidence_lines(report)


def test_unknown_score_keeps_the_technical_verdict():
    card = scorecard(None, 0, 20, 20)
    answer = first_paragraph(diagnosis_report(state(QUESTION, current="3300", card=card)))
    assert "추가매수를 검토할 조건이 충족됐습니다" in answer
    assert "점수" not in answer.split(" 평단가는")[0]
