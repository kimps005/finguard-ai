from decimal import Decimal as D

import pytest

from backend.card_validation import (
    LEVEL_NAMES, CardAnalysis, LevelProposal, Materials, Risk, parse_price, price_limits, validate_card,
)
from backend.chart_levels import Fact

FACTS = [
    Fact("P-1", "현재가", D(3100)),
    Fact("P-2", "스윙 저점", D(2980)),
    Fact("P-3", "20일선", D("3168.4")),
    Fact("P-4", "매물대", D(3250), D(3300)),
]
NEWS = {"NEWS-1": {"alias": "NEWS-1", "title": "악재 기사", "link": "https://example.com/n1"}}
DOCS = {"DOC-1": {"alias": "DOC-1", "title": "분기보고서", "receipt": "20260101000001"}}
M = Materials(facts=FACTS, news=NEWS, docs=DOCS, current=D(3100), atr=D(60), asset_type="STOCK",
              extra_numbers={D(3200)})
LOCAL = {
    "low": {"price": D(2950), "reason": "최근 저점 기준 기본 계산"},
    "high": {"price": D(3200), "reason": "20일선 기준 기본 계산"},
}
BASE = {
    "low": ("2982", ["P-2"], "지지 후보"),
    "high": ("3170", ["P-3"], "저항 후보"),
}


def proposal(summary="", risks=None, **levels):
    merged = {}
    for name, default in BASE.items():
        spec = levels.get(name, default)
        if len(spec) == 2:
            spec = (*spec, default[2])
        merged[name] = LevelProposal(price=spec[0], basis=spec[1], reason=spec[2])
    return CardAnalysis(**merged, summary=summary, risks=risks or [], citations=[])


def sources(card):
    return {k: v["source"] for k, v in card["levels"].items()}


def test_valid_proposal_is_accepted_and_tick_rounded():
    card = validate_card(proposal(low=("2982", ["P-2"]), high=("3170", ["P-3"])), M, LOCAL)
    assert {k: (v["price"], v["source"]) for k, v in card["levels"].items()} == {
        "low": (D(2980), "ai"), "high": (D(3170), "ai")}
    assert card["warnings"] == []


@pytest.mark.parametrize("raw,ok", [("2,980원", True), ("2980.5", False), ("-2980", False), ("약 3천원", False)])
def test_price_formats(raw, ok):
    card = validate_card(proposal(low=(raw, ["P-2"])), M, LOCAL)
    assert (card["levels"]["low"]["source"] == "ai") is ok
    if ok:
        assert card["levels"]["low"]["price"] == D(2980)


def test_low_equal_to_current_breaks_the_order():
    # low < current < high: a buy price at the current price is not a buy level.
    card = validate_card(proposal(low=("3100", ["P-1"])), M, LOCAL)
    assert set(sources(card).values()) == {"local"}


def test_parse_price():
    assert parse_price("3,100원") == D(3100)
    assert parse_price(" 3100 ") == D(3100)
    assert parse_price("0") is None
    assert parse_price("3100.5") is None


def test_far_from_anchor_needs_news_or_doc():
    assert sources(validate_card(proposal(low=("2880", ["P-2"], "지지 후보")), M, LOCAL))["low"] == "local"
    assert sources(validate_card(proposal(low=("2880", ["P-2"], "[NEWS-1] 악재 반영")), M, LOCAL))["low"] == "ai"
    assert sources(validate_card(proposal(low=("2880", ["P-2"], "DOC-1 공시 반영")), M, LOCAL))["low"] == "ai"


def test_deviation_over_two_atr_is_rejected_even_with_news():
    card = validate_card(proposal(high=("3300", ["P-3"], "[NEWS-1] 호재")), M, LOCAL)
    assert card["levels"]["high"]["source"] == "local"
    assert card["levels"]["high"]["price"] == D(3200)


def test_unknown_basis_only_is_rejected():
    assert sources(validate_card(proposal(low=("2982", ["P-9"])), M, LOCAL))["low"] == "local"
    assert sources(validate_card(proposal(low=("2982", ["NEWS-1"])), M, LOCAL))["low"] == "local"


def test_unknown_tag_or_unlisted_number_in_reason_rejects_level():
    for reason in ("[NEWS-9] 호재", "[P-9] 근거", "공시 20260101000001 참고", "지지선 2,500원 근처",
                   "수익률 7% 기대"):
        card = validate_card(proposal(low=("2982", ["P-2"], reason)), M, LOCAL)
        assert card["levels"]["low"]["source"] == "local", reason
    ok = validate_card(proposal(low=("2982", ["P-2"], "스윙 저점 2,980원과 [P-1] 3100원 사이")), M, LOCAL)
    assert ok["levels"]["low"]["source"] == "ai"
    # rounded integer of an unquantized fact value is allowed
    ok = validate_card(proposal(high=("3170", ["P-3"], "20일선 3168원 부근")), M, LOCAL)
    assert ok["levels"]["high"]["source"] == "ai"
    # extra_numbers allowed
    ok = validate_card(proposal(high=("3170", ["P-3"], "평단 3,200원 위")), M, LOCAL)
    assert ok["levels"]["high"]["source"] == "ai"


def test_missing_atr_uses_local_for_all_levels():
    m = Materials(facts=FACTS, news=NEWS, docs=DOCS, current=D(3100), atr=None, asset_type="STOCK",
                  extra_numbers=set())
    card = validate_card(proposal(), m, LOCAL)
    assert set(sources(card).values()) == {"local"}
    assert card["warnings"].count("변동성 자료 부족으로 기본 계산을 사용했습니다.") == 1
    assert len(card["warnings"]) == 1


def test_mixed_ai_and_local_order_break_falls_back_entirely():
    # low rejected (unknown tag) -> local 2950; the accepted AI sell 3090 sits under the current 3100.
    card = validate_card(proposal(low=("2982", ["P-2"], "[NEWS-9] 호재"),
                                  high=("3090", ["P-3"], "[NEWS-1] 악재로 낮춘 매도가")), M, LOCAL)
    assert set(sources(card).values()) == {"local"}
    assert {k: v["price"] for k, v in card["levels"].items()} == {"low": D(2950), "high": D(3200)}
    assert any("순서" in w for w in card["warnings"])


def test_ai_levels_breaking_order_fall_back_entirely():
    card = validate_card(proposal(low=("3170", ["P-3"])), M, LOCAL)  # low above current
    assert set(sources(card).values()) == {"local"}


def test_rejected_level_adds_named_warning():
    card = validate_card(proposal(low=("2982", ["P-2"], "[NEWS-9] 호재")), M, LOCAL)
    assert card["levels"]["low"]["source"] == "local"
    assert card["warnings"] == ["AI 매수가 검증 실패로 기본 계산을 사용했습니다."]


def test_llm_failure_returns_local():
    card = validate_card(None, M, LOCAL)
    assert set(sources(card).values()) == {"local"}
    assert card["summary"] == "" and card["risks"] == [] and len(card["warnings"]) == 1


def test_summary_drops_only_bad_sentences_and_collects_cited_sources():
    summary = ("단기 지지선이 유효합니다 [NEWS-1]. 목표가는 9,999원입니다. "
               "공시에서 변동은 제한적입니다 [DOC-1]. 근거 없는 [NEWS-7] 주장입니다.")
    risks = [
        Risk(text="실적 부진 우려 [DOC-1]", basis=["DOC-1"]),
        Risk(text="가짜 호재 [NEWS-5]", basis=["NEWS-5"]),
        Risk(text="기본 위험", basis=["NEWS-8"]),
    ]
    card = validate_card(proposal(summary=summary, risks=risks), M, LOCAL)
    assert "9,999" not in card["summary"] and "NEWS-7" not in card["summary"]
    assert "[NEWS-1]" in card["summary"] and "[DOC-1]" in card["summary"]
    assert [r["text"] for r in card["risks"]] == ["실적 부진 우려 [DOC-1]"]
    assert [n["alias"] for n in card["news"]] == ["NEWS-1"]
    assert card["news"][0] == {"alias": "NEWS-1", "title": "악재 기사", "link": "https://example.com/n1"}
    assert card["docs"] == [{"alias": "DOC-1", "title": "분기보고서", "receipt": "20260101000001"}]


def test_unused_sources_are_not_listed():
    card = validate_card(proposal(summary="지지선 부근입니다."), M, LOCAL)
    assert card["news"] == [] and card["docs"] == []


def test_zone_fact_distance_is_zero_inside_interval():
    card = validate_card(proposal(high=("3260", ["P-4"], "매물대 안")), M, LOCAL)
    assert card["levels"]["high"]["source"] == "ai"


def test_unbracketed_tag_before_hangul_is_detected():
    bad = validate_card(proposal(low=("2982", ["P-2"], "NEWS-9에 따르면 지지")), M, LOCAL)
    assert bad["levels"]["low"]["source"] == "local"
    good = validate_card(proposal(low=("2982", ["P-2"], "NEWS-1에 따르면 지지")), M, LOCAL)
    assert good["levels"]["low"]["source"] == "ai"
    assert [n["alias"] for n in good["news"]] == ["NEWS-1"]
    zero = validate_card(proposal(low=("2982", ["P-2"], "NEWS-0 따르면 지지")), M, LOCAL)
    assert zero["levels"]["low"]["source"] == "local"


def test_level_basis_must_be_all_existing_tags():
    card = validate_card(proposal(low=("2982", ["P-2", "P-99", "목표 5,000원"])), M, LOCAL)
    assert card["levels"]["low"]["source"] == "local"
    assert validate_card(proposal(low=("2982", ["P-2", "NEWS-1"])), M, LOCAL)["levels"]["low"]["source"] == "ai"


def test_number_guard_covers_multipliers_and_unitless_prices():
    card = validate_card(proposal(summary="NEWS-1에 따르면 저점은 2,850선입니다. 2026년 실적은 양호합니다. 저항은 3,168선입니다."), M, LOCAL)
    assert "2,850" not in card["summary"]
    assert "2026년" in card["summary"] and "3,168선" in card["summary"]
    for text in ("목표 3천원입니다.", "목표 1.5만원입니다.", "목표 3500입니다."):
        assert validate_card(proposal(summary=text), M, LOCAL)["summary"] == "", text
    m = Materials(facts=FACTS, news=NEWS, docs=DOCS, current=D(3100), atr=D(60), extra_numbers={D(3000)})
    assert validate_card(proposal(summary="기준 3천원입니다."), m, LOCAL)["summary"] == "기준 3천원입니다."


def test_negative_and_hyphenated_figures_are_checked():
    for text in ("하락폭은 -3,900원입니다.", "95-3,900원 구간입니다.", "현재가 대비 -12.5% 하락입니다."):
        assert validate_card(proposal(summary=text), M, LOCAL)["summary"] == "", text
        assert validate_card(proposal(low=("2982", ["P-2"], text)), M, LOCAL)["levels"]["low"]["source"] == "local"
    # A listed negative (a held stock's return) is compared by absolute value and kept.
    m = Materials(facts=FACTS, news=NEWS, docs=DOCS, current=D(3100), atr=D(60), extra_numbers={D("-16.67")})
    for text in ("수익률 -16.67% 구간입니다.", "손실률 16.67%입니다."):
        assert validate_card(proposal(summary=text), m, LOCAL)["summary"] == text, text
    # Letter-hyphen tags are not negative numbers.
    text = "근거는 [P-2]와 DOC-1, NEWS-1입니다."
    assert validate_card(proposal(summary=text), M, LOCAL)["summary"] == text


def test_period_words_after_ju_are_not_share_counts():
    for text in ("향후 2주간 박스권입니다.", "3주차 흐름입니다.", "10주선 위에 있습니다.",
                 "5주봉 기준입니다.", "4주일 동안 횡보했습니다.", "2주째 상승입니다."):
        assert validate_card(proposal(summary=text), M, LOCAL)["summary"] == text, text
    for text in ("100주를 매수합니다.", "3주 보유 중입니다."):
        assert validate_card(proposal(summary=text), M, LOCAL)["summary"] == "", text


def test_literal_two_week_horizon_is_allowed():
    text = "2주 안의 저항은 [P-4] 매물대입니다."
    assert validate_card(proposal(summary=text), M, LOCAL)["summary"] == text
    ok = validate_card(proposal(high=("3260", ["P-4"], "2주 안의 매물대 저항")), M, LOCAL)
    assert ok["levels"]["high"]["source"] == "ai"
    assert validate_card(proposal(summary="12주 보유 중입니다."), M, LOCAL)["summary"] == ""


@pytest.mark.parametrize("text", ["반드시 매수하세요.", "꼭 사세요.", "당장 매도하십시오."])
def test_orders_with_certainty_words_are_rejected_in_card_text(text):
    assert validate_card(proposal(summary=f"[P-2] {text}"), M, LOCAL)["summary"] == ""
    assert validate_card(proposal(low=("2982", ["P-2"], text)), M, LOCAL)["levels"]["low"]["source"] == "local"
    card = validate_card(proposal(risks=[Risk(text=text, basis=["P-2"])]), M, LOCAL)
    assert card["risks"] == []


@pytest.mark.parametrize("text", ["지금 매수하세요.", "삼성전자를 매수하세요.", "[NEWS-1] 악재라 매도하세요."])
def test_orders_without_a_price_or_filing_tag_are_rejected_in_card_text(text):
    assert validate_card(proposal(summary=text), M, LOCAL)["summary"] == ""
    card = validate_card(proposal(risks=[Risk(text=text, basis=["NEWS-1"])]), M, LOCAL)
    assert card["risks"] == []


def test_orders_citing_a_price_or_filing_tag_are_kept_in_card_text():
    text = "[P-2] 스윙 저점 부근이라 분할 매수하세요."
    assert validate_card(proposal(summary=text), M, LOCAL)["summary"] == text
    assert validate_card(proposal(low=("2982", ["P-2"], "지금 매수하세요.")), M, LOCAL)["levels"]["low"]["source"] == "ai"
    risk = Risk(text="실적 부진이 이어지면 매도하세요.", basis=["DOC-1"])
    assert validate_card(proposal(risks=[risk]), M, LOCAL)["risks"] == [{"text": risk.text, "basis": ["DOC-1"]}]


def test_review_condition_is_not_an_order_in_card_text():
    text = "반드시 확인 후 매수 검토 구간입니다."
    assert validate_card(proposal(summary=text), M, LOCAL)["summary"] == text
    assert validate_card(proposal(low=("2982", ["P-2"], text)), M, LOCAL)["levels"]["low"]["source"] == "ai"


def test_overlong_fields_are_trimmed_by_the_validator_not_the_schema():
    long_reason = "지지 후보 " * 50  # 300 chars
    long_risk = "위험 " * 50  # 150 chars
    sentence = "[P-2] 지지선 부근에서 거래가 이어지는 흐름입니다. "  # 31 chars
    analysis = proposal(
        low=("2982", ["P-2"], long_reason), summary=sentence * 20,
        risks=[Risk(text=long_risk, basis=["P-2"])] + [Risk(text=f"위험 {n}번", basis=["P-2"]) for n in "1234"])
    card = validate_card(analysis, M, LOCAL)
    # One overlong reason only sends that level to the local calculation.
    assert sources(card) == {"low": "local", "high": "ai"}
    # The summary keeps whole sentences up to 400 characters.
    assert 0 < len(card["summary"]) <= 400 and card["summary"].endswith("흐름입니다.")
    # The overlong risk is dropped and at most three valid risks are kept.
    assert [r["text"] for r in card["risks"]] == ["위험 1번", "위험 2번", "위험 3번"]


def test_bare_number_near_a_small_current_price_is_price_like():
    facts = [Fact("P-1", "현재가", D(785)), Fact("P-2", "스윙 저점", D(760)), Fact("P-3", "20일선", D(800))]
    m = Materials(facts=facts, news=NEWS, docs=DOCS, current=D(785), atr=D(20))
    assert validate_card(proposal(summary="770 부근 지지입니다."), m, LOCAL)["summary"] == ""
    for text in ("760 부근 지지입니다.", "2026년 실적은 양호합니다.", "[P-2] 저점 근거입니다.", "10거래일 흐름입니다."):
        assert validate_card(proposal(summary=text), m, LOCAL)["summary"] == text, text


def test_compound_man_won_prices_above_one_million_pass_when_listed():
    # 000660 at 1,030,000원: the analyst writes "101만4000원" for its own 1,014,000 proposal.
    facts = [Fact("P-1", "현재가", D(1030000)), Fact("P-2", "스윙 저점", D(1014000)),
             Fact("P-3", "5일선", D(1113800)), Fact("P-4", "매물대", D(1150000), D(1186000))]
    m = Materials(facts=facts, news=NEWS, docs=DOCS, current=D(1030000), atr=D(40000))
    analysis = proposal(
        low=("1014000", ["P-2"], "코스피 급락과 함께 기록한 101만4000원의 단기 저점을 매수 검토 기준으로 설정하였다."),
        high=("1113800", ["P-3"], "5일 이동평균선이자 매물대 하단인 111만3800원을 매도가로 본다."))
    card = validate_card(analysis, m, LOCAL)
    assert sources(card) == {"low": "ai", "high": "ai"}, card["warnings"]
    zone = proposal(high=("1150000", ["P-4"], "매물대 상단인 118만 6,000원 아래 하단에서 차익 실현을 검토한다."))
    assert sources(validate_card(zone, m, LOCAL))["high"] == "ai"
    # A compound amount that is not in the input is still dropped.
    bad = proposal(low=("1014000", ["P-2"], "101만4000원과 100만5000원 사이 저점"))
    assert validate_card(bad, m, LOCAL)["levels"]["low"]["source"] == "local"


@pytest.mark.parametrize("basis", [["P-2"], ["P-1"], ["P-5"]])
def test_sell_must_cite_a_resistance_above_the_current_price(basis):
    # A swing low, the current price, or a volume zone wholly under the price is not a resistance.
    facts = [*FACTS, Fact("P-5", "매물대", D(3000), D(3050))]
    m = Materials(facts=facts, news=NEWS, docs=DOCS, current=D(3100), atr=D(60))
    card = validate_card(proposal(high=("3170", basis, "[NEWS-1] 저항 후보")), m, LOCAL)
    assert card["levels"]["high"]["source"] == "local"
    assert "AI 매도가 검증 실패로 기본 계산을 사용했습니다." in card["warnings"]


@pytest.mark.parametrize("price,basis", [
    ("3150", ["P-3"]),   # under the reach: 3100 + 1 x ATR 60 = 3160
    ("3240", ["P-3"]),   # in reach, but 71.6 from the 20-day average: more than one ATR
])
def test_sell_off_the_reach_or_resistance_needs_news_or_doc(price, basis):
    assert sources(validate_card(proposal(high=(price, basis, "저항 후보")), M, LOCAL))["high"] == "local"
    for reason in ("[NEWS-1] 수급 부담을 반영", "[DOC-1] 공시 일정 반영"):
        assert sources(validate_card(proposal(high=(price, basis, reason)), M, LOCAL))["high"] == "ai"


def test_sell_in_reach_on_a_resistance_needs_no_event():
    for price, basis in (("3170", ["P-3"]), ("3250", ["P-4"]), ("3280", ["P-4"])):
        assert sources(validate_card(proposal(high=(price, basis, "저항 후보")), M, LOCAL))["high"] == "ai", price


def test_failed_bar_lookup_names_the_failure_even_when_the_analyst_answered():
    m = Materials(facts=FACTS, news=NEWS, docs=DOCS, current=D(3100), atr=None, asset_type="STOCK",
                  extra_numbers=set(), bars_failed=True)
    for analysis in (proposal(), None):
        card = validate_card(analysis, m, LOCAL)
        assert set(sources(card).values()) == {"local"}
        assert card["warnings"] == ["시세(일봉) 조회 실패로 기본 계산을 사용했습니다."]


@pytest.mark.parametrize("name,spec,cause", [
    ("low", ("약 3천원", ["P-2"], "지지 후보"), "price"),
    ("low", ("2982", ["P-2"], "가" * 201), "reason_length"),
    ("low", ("2800", ["P-2"], "[NEWS-1] 악재 반영"), "current_4atr"),
    ("low", ("2982", ["P-9"], "지지 후보"), "unknown_tag"),
    ("low", ("2982", ["NEWS-1"], "지지 후보"), "no_anchor"),
    ("high", ("3170", ["P-2"], "저항 후보"), "no_anchor"),
    ("high", ("3300", ["P-3"], "[NEWS-1] 호재"), "anchor_2atr"),
    ("low", ("2880", ["P-2"], "지지 후보"), "uncited_stretch"),
    ("low", ("2982", ["P-2"], "[NEWS-9] 비밀 사유"), "text"),
])
def test_rejected_level_logs_its_cause_without_the_reason_text(caplog, name, spec, cause):
    m = Materials(facts=FACTS, news=NEWS, docs=DOCS, current=D(3100), atr=D(60), code="005930",
                  extra_numbers={D(3200)})
    with caplog.at_level("INFO", logger="backend.card_validation"):
        card = validate_card(proposal(**{name: spec}), m, LOCAL)
    assert card["levels"][name]["source"] == "local"
    assert card["warnings"][0] == f"AI {LEVEL_NAMES[name]} 검증 실패로 기본 계산을 사용했습니다."
    rejected = [r.getMessage() for r in caplog.records if r.levelname == "INFO"]
    assert rejected == [f"Card level rejected (005930 {name}: {cause})"]
    assert spec[2] not in caplog.text


def test_accepted_levels_log_nothing(caplog):
    with caplog.at_level("INFO", logger="backend.card_validation"):
        validate_card(proposal(), M, LOCAL)
    assert caplog.records == []


def test_rejection_log_is_emitted_at_the_default_uvicorn_log_level():
    import logging
    from backend import card_validation
    assert card_validation.logger.getEffectiveLevel() == logging.INFO and card_validation.logger.handlers


def test_price_limits_match_the_validator_rules_and_sit_on_ticks():
    assert price_limits(M) == {
        "price_min": D(2860), "price_max": D(3340),            # 3100 ± 4×60
        "sell_reach_min": D(3160), "sell_reach_max": D(3280),  # 3100 + 1~3×60
        "anchor_gap_max": D(120),                              # 2×60
        "buy_plain_gap_max": D(90),                            # max(60, 93) floored to the 5-won tick
    }
    # Bounds round inward: 3100 ± 244 is 2856~3344, and the nearest 5-won ticks inside are 2860~3340.
    m = Materials(facts=FACTS, news=NEWS, docs=DOCS, current=D(3100), atr=D(61))
    limits = price_limits(m)
    assert (limits["price_min"], limits["price_max"]) == (D(2860), D(3340))
    assert (limits["sell_reach_min"], limits["sell_reach_max"]) == (D(3165), D(3280))
    assert price_limits(Materials(facts=FACTS, news=NEWS, docs=DOCS, current=D(3100), atr=None)) is None


def test_prices_at_the_limits_pass_the_distance_rules():
    limits = price_limits(M)
    # 3340 is 4×ATR above the current price and within 2×ATR of the 3250~3300 zone.
    card = validate_card(proposal(high=(str(limits["price_max"]), ["P-4"], "[NEWS-1] 매물대 상단 돌파 가정")),
                         M, LOCAL)
    assert card["levels"]["high"]["source"] == "ai"
    over = limits["price_max"] + 10
    card = validate_card(proposal(high=(str(over), ["P-4"], "[NEWS-1] 매물대 상단 돌파 가정")), M, LOCAL)
    assert card["levels"]["high"]["source"] == "local"
