"""Follow-up question resolution: what a short question inherits from the previous turns."""

import pytest

from backend.conversation import MAX_TURNS, Resolution, intent_signal, resolve


SIM = {"user_query": "한온시스템 주문 가능 현금의 20%로 추매하면?", "intent_type": "simulation", "target_codes": ["018880"]}
DIAG = {"user_query": "한온시스템 왜 올라?", "intent_type": "deep_diagnosis", "target_codes": ["018880"]}


def test_ratio_change_carries_stock_and_intent():
    r = resolve("그거 30%로 하면?", [SIM])
    assert (r.followup, r.intent, r.carried_codes, r.carried_budget) == (True, "simulation", ["018880"], "20%")
    assert r.history_questions == [SIM["user_query"]]


def test_stock_change_keeps_simulation_budget():
    r = resolve("그럼 삼성전자는?", [SIM])
    assert (r.followup, r.intent, r.carried_budget) == (True, "simulation", "20%")


def test_omitted_stock_carries_codes_for_diagnosis():
    r = resolve("전망은?", [DIAG])
    assert (r.followup, r.intent, r.carried_codes) == (True, "deep_diagnosis", ["018880"])


@pytest.mark.parametrize("query", ["그건 그렇고 환율 영향은?", "새 질문: 금리 영향은?", "다른 얘기인데 잔고 보여줘"])
def test_reset_words_drop_context(query):
    r = resolve(query, [SIM])
    assert (r.followup, r.carried_codes, r.carried_budget, r.history_questions) == (False, [], None, [])


def test_own_intent_without_marker_resets():
    r = resolve("잔고 보여줘", [SIM])
    assert (r.followup, r.intent) == (False, "fast_lookup")


def test_no_history_is_a_fresh_question():
    assert resolve("그거 30%로 하면?", []) == Resolution(False, "deep_diagnosis", [], None, [])


def test_budget_is_taken_from_the_latest_simulation_turn_with_one_figure():
    older = {**SIM, "user_query": "한온시스템 10%로 추매하면?"}
    ambiguous = {**SIM, "user_query": "한온시스템 10%나 20%로 추매하면?"}
    assert resolve("그럼 삼성전자는?", [older, DIAG, ambiguous]).carried_budget == "10%"


def test_intent_signal_matches_router_rules():
    assert intent_signal("삼성전자 40% 추매하면?") == "simulation"
    assert intent_signal("잔고 보여줘") == "fast_lookup"
    assert intent_signal("삼성전자 왜 올라?") == "deep_diagnosis"
    assert intent_signal("그거 30%로 하면?") is None


def test_max_turns():
    assert MAX_TURNS == 3


@pytest.mark.parametrize("query", ["최근 원/달러 환율과 금리 변화가 내 포트폴리오에 어떤 영향을 주는지 매크로 진단해 줘.",
                                   "내 계좌의 종합 리스크를 스캔해 줘.", "금리 영향은?"])
def test_account_wide_questions_start_fresh(query):
    r = resolve(query, [SIM])
    assert (r.followup, r.carried_codes, r.history_questions) == (False, [], [])


def test_marked_account_wide_question_still_follows():
    assert resolve("그럼 포트폴리오 전체로는?", [SIM]).followup is True
