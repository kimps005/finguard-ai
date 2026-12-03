"""매수·관망·매도 verdict: local rule, analyst checks, account guards and the cache fingerprint."""

from decimal import Decimal as D
from types import SimpleNamespace

import pytest

from backend.broker import Balance, Holding
from backend.card_validation import CardAnalysis, LevelProposal, Materials, text_checker
from backend.card_verdict import (
    UNKNOWN, VERDICT_WARNING, Account, account_context, account_numbers, account_of, fingerprint, guard,
    local_verdict, validate_verdict,
)
from backend.chart_levels import Fact


CURRENT, LOW, HIGH = D(10000), D(9800), D(10300)
LEVELS = {"low": {"price": LOW}, "high": {"price": HIGH}, "ceiling": {"price": D(10500)}}


def holding(code="005930", quantity="10", average="9500", weight="0.30"):
    return Holding(code, "삼성전자" if code == "005930" else "SK하이닉스", "STOCK", None, None, D(quantity), D(average),
                   CURRENT, D(95000), D(100000), D(5000), D("5.26"), D(weight))


def account(held=True, cash="500000", total="1500000"):
    holdings = (holding(),) if held else ()
    return account_of(Balance(D(cash) if cash is not None else None, D(total), None,
                              holdings + (holding("000660", weight="0.25"),)), "005930")


def materials(extra=frozenset()):
    facts = [Fact("P-1", "현재가", CURRENT, None, None), Fact("P-2", "20일선", D(9800), None, None)]
    news = {"NEWS-1": {"title": "기사", "summary": "", "link": "https://news.example/1"}}
    docs = {"DOC-1": {"title": "분기보고서", "receipt": "20261101000001", "text": "매출 증가"}}
    return Materials(facts=facts, news=news, docs=docs, current=CURRENT, atr=D(150), extra_numbers=set(extra))


def analysis(verdict, reason):
    level = LevelProposal(price="10000", basis=["P-1"], reason="[P-1]")
    return CardAnalysis(low=level, high=level, ceiling=level, summary="", risks=[], citations=[],
                        verdict=verdict, verdict_reason=reason)


def verdict_of(result, current=CURRENT, acct=None, m=None):
    m = m or materials(account_numbers(acct or account()))
    tags, check = text_checker(m, LEVELS)
    return validate_verdict(result, LEVELS, current, acct or account(), tags, check)


# --- local rule -----------------------------------------------------------------------------------

def test_local_buy_needs_price_at_or_below_low_and_cash_for_one_share():
    assert local_verdict(D(9800), LOW, HIGH, account())["verdict"] == "매수"
    assert local_verdict(D(9700), LOW, HIGH, account(held=False))["verdict"] == "매수"
    short = local_verdict(D(9800), LOW, HIGH, account(cash="9000"))
    assert short["verdict"] == "관망" and "1주 가격보다 적습니다" in short["reason"]
    unknown = local_verdict(D(9800), LOW, HIGH, account(cash=None))
    assert unknown["verdict"] == "관망" and "확인하지 못했습니다" in unknown["reason"]
    assert local_verdict(D(9800), LOW, HIGH, UNKNOWN)["verdict"] == "관망"


def test_local_sell_only_when_held_at_or_above_high():
    sell = local_verdict(D(10300), LOW, HIGH, account())
    assert sell == {"verdict": "매도", "reason": "보유 중이고 현재가 10,300원이 매도가 10,300원 이상입니다.",
                    "source": "local"}
    assert local_verdict(D(10400), LOW, HIGH, account(held=False))["verdict"] == "관망"
    assert local_verdict(D(10400), LOW, HIGH, UNKNOWN)["verdict"] == "관망"


def test_local_hold_between_levels():
    hold = local_verdict(CURRENT, LOW, HIGH, account())
    assert hold == {"verdict": "관망", "reason": "현재가 10,000원이 매수가 9,800원과 매도가 10,300원 사이입니다.",
                    "source": "local"}


# --- analyst verdict --------------------------------------------------------------------------------

def test_valid_ai_verdict_is_kept():
    verdict, warnings = verdict_of(analysis("관망", "현재가가 [P-1] 매수가와 매도가 사이입니다."))
    assert verdict == {"verdict": "관망", "reason": "현재가가 [P-1] 매수가와 매도가 사이입니다.", "source": "ai"}
    assert warnings == []
    # A buy call citing a price fact and an account figure the analyst was given.
    reason = "현재가가 20일선 [P-2] 부근이고 매수 가능 금액 500,000원이 충분합니다."
    verdict, _ = verdict_of(analysis("매수", reason), current=D(9800))
    assert verdict == {"verdict": "매수", "reason": reason, "source": "ai"}


@pytest.mark.parametrize("verdict, reason", [
    ("강력 매수", "[P-1] 기준입니다."),                         # not one of the three
    ("관망", ""),                                               # no reason
    ("관망", "현재가가 매수가와 매도가 사이입니다."),             # no citation
    ("관망", "[P-9] 기준 관망입니다."),                          # unknown tag
    ("매수", "[NEWS-1] 호재로 매수 구간입니다."),                # buy on news alone
    ("매도", "[P-1] 위라 반드시 매도 구간입니다."),               # certainty word
    ("매수", "[P-2] 부근이라 꼭 담을 구간입니다."),               # certainty word without an order verb
    ("관망", "[P-1] 기준 목표가 12,345원까지 관망입니다."),       # number not in the materials
    ("관망", "[P-1] 기준 관망입니다. " + "가" * 200),             # too long
])
def test_invalid_ai_verdict_falls_back_to_local_with_warning(verdict, reason):
    result, warnings = verdict_of(analysis(verdict, reason))
    assert result == local_verdict(CURRENT, LOW, HIGH, account())
    assert warnings == [VERDICT_WARNING]


def test_outage_uses_local_verdict_without_extra_warning():
    assert verdict_of(None) == (local_verdict(CURRENT, LOW, HIGH, account()), [])


def test_buy_or_sell_with_a_filing_is_grounded():
    verdict, _ = verdict_of(analysis("매도", "[DOC-1] 실적 둔화 공시로 매도 검토 구간입니다."), current=D(10300))
    assert verdict["verdict"] == "매도" and verdict["source"] == "ai"


# --- account guards ---------------------------------------------------------------------------------

def test_sell_on_unheld_stock_becomes_hold():
    verdict, warnings = verdict_of(analysis("매도", "[P-1] 위라 매도 검토 구간입니다."), acct=account(held=False))
    assert verdict == {"verdict": "관망", "reason": "보유하지 않은 종목이라 매도 대신 관망으로 표시합니다.",
                       "source": "local"}
    assert warnings == []
    assert guard("매도", CURRENT, HIGH, UNKNOWN) == "보유 여부를 확인하지 못해 매도 대신 관망으로 표시합니다."


def test_buy_at_or_above_sell_price_becomes_hold():
    verdict, _ = verdict_of(analysis("매수", "[P-1] 기준 매수 검토 구간입니다."), current=HIGH)
    assert verdict["verdict"] == "관망" and "매도가 이상" in verdict["reason"]


def test_buy_without_cash_for_one_share_becomes_hold():
    acct = account(cash="9000")
    verdict, _ = verdict_of(analysis("매수", "[P-2] 부근이라 매수 검토 구간입니다."), acct=acct, current=D(9800))
    assert verdict == {"verdict": "관망", "reason": "매수 가능 금액이 1주 가격보다 적어 매수 대신 관망으로 표시합니다.",
                       "source": "local"}
    assert guard("매수", D(9800), HIGH, account(cash=None)) == "매수 가능 금액을 확인하지 못해 매수 대신 관망으로 표시합니다."


# --- account view and fingerprint ----------------------------------------------------------------------

def test_account_view_has_no_account_number_and_lists_other_weights():
    view = account_context(account())
    assert view == {"quantity": D(10), "cash_available": D(500000), "total_value": D(1500000),
                    "other_holdings": [{"name": "SK하이닉스", "weight_pct": D("25.00")}]}
    assert account_numbers(account()) == {D(10), D(500000), D(1500000), D("25.00")}
    assert account_context(UNKNOWN) is None and account_numbers(UNKNOWN) == set()


def test_unreadable_balance_is_unknown_not_empty():
    assert account_of(None, "005930") is UNKNOWN
    assert account_of(SimpleNamespace(holdings=None), "005930") is UNKNOWN
    empty = account_of(SimpleNamespace(holdings=()), "005930")
    assert empty.known and not empty.held and empty.cash is None


def test_fingerprint_follows_quantity_and_average_price_only():
    base = fingerprint(account())
    assert base not in ("none", "unknown") and len(base) == 16
    assert fingerprint(account(cash="1")) == base                     # cash alone does not rebuild
    assert fingerprint(account(total="1")) == base
    assert fingerprint(Account(True, holding(quantity="11"))) != base
    assert fingerprint(Account(True, holding(average="9600"))) != base
    assert fingerprint(Account(True, holding(quantity="10.0"))) == base  # same position, other spelling
    assert fingerprint(account(held=False)) == "none"
    assert fingerprint(UNKNOWN) == "unknown"


# --- chat materials -------------------------------------------------------------------------------------

def chat_band(verdict=None):
    level = {"price": D(95), "reason": "[P-2] 20일선 지지", "current_pct": D("-5.00"), "source": "ai", "basis": ["P-2"]}
    band = {"stock_code": "005930", "name": "삼성전자", "current_price": D(100), "ai_status": "ai", "facts": [],
            "levels": {"buy_zone": level, "sell_zone": {**level, "price": D(105)},
                       "peak_limit": {**level, "price": D(110)}}, "warnings": []}
    if verdict:
        band["verdict"] = verdict
    return band


def test_chat_card_evidence_names_the_verdict_but_not_its_reason():
    from datetime import datetime

    from backend.evidence import card_items
    from backend.market_time import KST

    now = datetime(2026, 11, 20, 16, tzinfo=KST)
    stock = SimpleNamespace(stock_code="005930", corp_name="삼성전자")
    verdict = {"verdict": "관망", "reason": "[P-2] 매수가와 매도가 사이라 기다립니다.", "source": "ai"}
    card, = card_items(stock, {"as_of": now.isoformat(), "band": chat_band(verdict)}, now)
    assert card.text.endswith(", 종합 판정 관망(AI)") and "기다립니다" not in card.text
    # A card cached before verdicts existed still makes evidence.
    old, = card_items(stock, {"as_of": now.isoformat(), "band": chat_band()}, now)
    assert "종합 판정" not in old.text and "95원" in old.text


def test_local_report_shows_the_verdict_for_held_and_unheld_cards():
    from backend.report import diagnosis_report

    local = {"verdict": "매도", "reason": "보유 중이고 현재가가 매도가 이상입니다.", "source": "local"}
    state = {"user_query": "어때?", "simulation_result": None, "holdings": [], "quant_scorecards": {},
             "score_inputs": {}, "stock_analysis_results": [{"stock_code": "005930", "card": chat_band(local)}]}
    report = diagnosis_report(state)
    assert "단기 고점은 105원, 2주 상단은 110원입니다. 계좌 상황을 반영한 종합 판정 매도(기본 계산)입니다." in report
    assert "2주 상단 110원, 종합 판정 매도(기본 계산)" in report
    assert "보유 중이고" not in report
    # No verdict on an older card: the line is unchanged.
    state["stock_analysis_results"][0]["card"] = chat_band()
    assert "종합 판정" not in diagnosis_report(state)


def test_held_stock_lists_the_card_verdict_as_evidence_only():
    from backend.report import diagnosis_report

    held = {"stock_code": "005930", "name": "삼성전자", "current_price": D(100), "average_price": D(90),
            "weight": D("0.3"), "profit_loss_pct": D("11.11"), "quantity": D(10)}
    verdict = {"verdict": "관망", "reason": "[P-2] 사이입니다.", "source": "ai"}
    state = {"user_query": "삼성전자 어때?", "simulation_result": None, "holdings": [held], "quant_scorecards": {},
             "score_inputs": {}, "stock_analysis_results": [{"stock_code": "005930", "card": chat_band(verdict)}]}
    answer, evidence = diagnosis_report(state).split("### ", 2)[1:]
    assert "종합 판정" not in answer
    assert "- 삼성전자 2주 가격 카드 · 종합 판정 관망(AI)" in evidence
