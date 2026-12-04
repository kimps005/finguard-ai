"""Premise check: a question that takes a move for granted (급등, 상한가, 떨어졌다 …) against the real one, locally."""

from datetime import datetime
from decimal import Decimal as D

import pytest

from backend.evidence import (
    PREMISE_MISMATCH, Evidence, EvidenceBundle, asked_move, daily_moves, limit_price, premise_items, with_premise,
)
from backend.market_time import KST

NOW = datetime(2026, 12, 1, 13, 30, tzinfo=KST)
PREVIOUS_CLOSE = datetime(2026, 11, 30, 15, 30, tzinfo=KST)


def today(close, previous, name="새솔전자", code="990070"):
    return Evidence("P-1", "price", code, f"{name} 당일 시세",
                    f"{name} 2026-12-01 13:30 기준 당일 시가 52,600원, 고가 52,900원, 저가 51,900원, 현재가 {close}원, "
                    f"거래량 310,000주 (장중 미확정 누적값). 전일 종가 {previous}원 대비 -200원(-0.38%)",
                    "국내 시세", None, NOW, NOW)


def bundle(*items, names=("새솔전자",)):
    return EvidenceBundle(tuple(items), (), PREVIOUS_CLOSE, names)


def premise(question, *items, **kwargs):
    return premise_items(question, bundle(*items, **kwargs))


def test_a_surge_that_fell_is_flagged_with_the_real_change():
    item, = premise("새솔전자 오늘 왜 급등하고 있어?", today("52,200", "52,400"))
    assert item.text.startswith(PREMISE_MISMATCH)
    assert "질문은 급등" in item.text and "-0.38%" in item.text and "하락" in item.text
    assert item.kind == "price" and item.stock_code == "990070" and item.source == "FinGuard 로컬 계산"


def test_limit_up_on_a_small_rise_is_flagged_with_the_limit_price():
    item, = premise("새솔전자 상한가 갔던데 왜 그래?", today("52,600", "52,400"))
    assert "질문은 상한가" in item.text and "+0.38%" in item.text
    assert "가격제한폭 ±30%" in item.text and "68,100원" in item.text


def test_yesterday_is_the_session_before_the_latest():
    earlier = Evidence("P-2", "price", "990070", "새솔전자 2026-11-30 일봉",
                       "새솔전자 2026-11-30 시가 52,300원, 고가 52,900원, 저가 52,100원, 종가 52,600원, 거래량 318,000주. "
                       "2026-11-27 종가 52,400원", "국내 시세", None, PREVIOUS_CLOSE, NOW)
    item, = premise("새솔전자 어제 상한가 갔던데 왜 그런 거고, 오늘도 오를까?", today("53,000", "52,600"), earlier)
    assert "2026-11-30" in item.text and "+0.38%" in item.text and "53,000" not in item.text


@pytest.mark.parametrize("question,close", [
    ("새솔전자 오늘 왜 급등해?", "57,700"),  # +10.11%
    ("새솔전자 상한가 왜 갔어?", "68,100"),
    ("새솔전자 왜 올랐어?", "52,500"),
    ("새솔전자 왜 떨어졌어?", "52,000"),
])
def test_a_premise_that_holds_adds_nothing(question, close):
    assert premise(question, today(close, "52,400")) == []


@pytest.mark.parametrize("question", [
    "새솔전자 지금 사도 될까?", "새솔전자 내일 오를까?", "새솔전자 급등할까?", "새솔전자 상한가 갈까?",
    "환율 오르는데 새솔전자에 좋은 거야?", "환율 때문에 원가가 많이 올랐어?", "새솔전자 요즘 왜 오르는 거야?",
    "새솔전자 어제 급등했다가 오늘 급락했어?",
])
def test_no_single_session_premise_no_check(question):
    assert premise(question, today("50,000", "52,400")) == []


def test_limit_down_and_sharp_fall():
    assert "질문은 하한가" in premise("새솔전자 하한가 맞았어?", today("50,000", "52,400"))[0].text
    assert "질문은 폭락" in premise("새솔전자 폭락하는 이유가 뭐야?", today("52,800", "52,400"))[0].text
    assert premise("새솔전자 하한가 왜 맞았어?", today("36,700", "52,400")) == []


def test_limit_prices_sit_on_the_tick_grid_inside_the_band():
    assert limit_price(D(52400), 1) == D(68100)
    assert limit_price(D(52400), -1) == D(36700)
    assert limit_price(D(2735), 1) == D(3555)
    assert all(isinstance(limit_price(D(1000), d), D) for d in (1, -1))


def test_moves_pair_sessions_on_the_calendar_not_by_order():
    gap = Evidence("P-1", "price", "990070", "새솔전자 최근 거래일 일봉 (2026-12-01)",
                   "새솔전자 2026-12-01 시가 1원, 고가 1원, 저가 1원, 종가 52,200원, 거래량 1주. 이전 종가: 2026-11-26 60,000원",
                   "국내 시세", None, NOW, NOW)
    assert daily_moves([gap]) == {}  # 11-26 is not the session before 12-01


def test_only_the_stock_the_question_names_is_checked():
    other = today("40,000", "52,400", name="가람열공조", code="990010")
    items = premise("새솔전자 왜 급등해?", today("52,200", "52,400"), other, names=("새솔전자", "가람열공조"))
    assert [item.stock_code for item in items] == ["990070"]


def test_with_premise_numbers_after_the_last_price_item():
    news = Evidence("NEWS-1", "news", "990070", "기사", "본문", "x", "https://x.example/1", NOW, NOW)
    checked = with_premise(bundle(today("52,200", "52,400"), news), "새솔전자 왜 급등해?")
    assert [item.id for item in checked.items] == ["P-1", "NEWS-1", "P-2"]
    assert with_premise(bundle(today("52,200", "52,400")), "새솔전자 지금 사도 돼?").items[-1].id == "P-1"


def test_asked_move_reads_the_strongest_word():
    assert asked_move("새솔전자 오늘 올랐는데 상한가야?") == ("상한가", 1, "limit")
    assert asked_move("새솔전자 오늘 오르는 이유") == ("상승", 1, "plain")
    assert asked_move("새솔전자 지금 사도 될까?") is None


def test_the_answer_prompt_puts_a_false_premise_first():
    from backend.stock_analysis import ANSWER_PROMPT
    assert PREMISE_MISMATCH in ANSWER_PROMPT and "전제를 받아들이지 말고" in ANSWER_PROMPT


def test_the_verifier_judges_answers_with_the_premise_but_hashes_labels_without_it():
    import json
    from pathlib import Path
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import verify_answers as v

    case = next(c for c in json.loads(v.CASES.read_text(encoding="utf-8"))["cases"] if "false_premise" in c["traps"])
    state = v.case_state(case)
    added = [item for item in state["evidence"].items if item.text.startswith(PREMISE_MISMATCH)]
    assert added
    assert {row["id"] for row in v.case_context(case)["evidence"]} == {row["id"] for row in case["evidence"]}
    assert added[0].id in {row["id"] for row in v.answer_context(case, state)["evidence"]}
