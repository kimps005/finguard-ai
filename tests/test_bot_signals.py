"""Merging the engine's stored to-do and holdings into one signal per stock: pure rules, no database."""

from datetime import date, datetime
from decimal import Decimal as D

import pytest

from backend import bot_signals
from backend.market_time import KST

DAY = date(2026, 12, 23)          # A Wednesday; the 24th trades, the 25th does not.


def action(side, code="000010", quantity=2, price="5000", reason="점수가 상위 5위 안입니다"):
    return dict(id=1, side=side, stock_code=code, name="가나", quantity=None if side == "skip" else quantity,
                price=price and D(price), reason=reason)


def holding(code="000010", days=7, sell=None, price="5000", stop="4250", bought=date(2026, 12, 14), quantity=2, note=None):
    return dict(stock_code=code, name="가나", quantity=quantity, bought_on=bought, buy_price=D(5000), price=price and D(price),
                value=D(10000), return_pct=D(0), weight_pct=D(10), stop_price=D(stop), top_pct=D("3.2"), held_days=days,
                sell_reason=sell, note=note)


def fill(side, quantity, day=24, code="000010"):
    return dict(stock_code=code, side=side, quantity=quantity, trade_date=date(2026, 12, day))


def cards(holdings=(), actions=(), kodex=None, fills=None, stop_loss=D("0.15")):
    return bot_signals.cards(DAY, stop_loss, list(holdings), list(actions), kodex, fills)


def test_each_stock_appears_once_and_what_to_sell_comes_first():
    out = cards([holding("000010"), holding("000020", sell="손절 가격까지 떨어졌습니다")],
                [action("sell", "000020", reason="손절 가격까지 떨어졌습니다"), action("buy", "000030"),
                 action("skip", "000040", reason="1주 값이 한 종목에 쓸 돈보다 큽니다"), action("skip", "000010", reason="이미 들고 있거나 그날 판 종목입니다")],
                dict(quantity=3, value=D(30000), weight_pct=D(30)))
    assert [(c["signal"], c["stock_code"]) for c in out] == [
        ("sell", "000020"), ("buy", "000030"), ("hold", "000010"), ("hold", "069500"), ("skip", "000040")]
    assert out[0]["why"] == ["손절 가격까지 떨어졌습니다.", "12월 24일 시가에 2주를 팝니다."] and out[0]["exit"] is None
    assert out[1]["why"][-1] == "12월 24일 시가에 2주를 삽니다." and out[1]["holding"] is None
    assert "이미 들고 있거나 그날 판 종목입니다" in out[2]["why"][-1]
    assert out[4]["why"] == ["1주 값이 한 종목에 쓸 돈보다 큽니다."]


def test_a_held_stock_says_how_far_the_stop_is_and_when_it_will_be_sold():
    (card,) = cards([holding()])
    assert (card["holding"]["to_stop"], card["holding"]["to_stop_pct"]) == (D(750), D("15.00"))
    assert "12월 23일 종가로 보면 팔 조건에 걸리지 않아" in card["why"][0]
    assert "4,250원(산 값보다 15% 아래)" in card["exit"] and "5일째부터" in card["exit"]
    (late,) = cards([holding(days=19)])
    assert "60일째" in late["exit"] and "20일째" not in late["exit"]


def test_the_texts_follow_the_saved_stop_not_a_fixed_number():
    assert "산 값보다 12.5% 내리면" in cards(actions=[action("buy")], stop_loss=D("0.1250"))[0]["exit"]
    assert "산 값보다 20% 아래" in cards([holding(stop="4000")])[0]["exit"]


def test_a_stock_that_must_be_sold_but_is_halted_stays_a_sale():
    (card,) = cards([holding(sell="산 지 60일이 됐습니다")], [action("skip", price=None, reason="팔아야 하지만 거래가 멈춰 있습니다")])
    assert card["signal"] == "sell" and card["why"] == ["산 지 60일이 됐습니다.", "팔아야 하지만 거래가 멈춰 있습니다."]


def test_typed_fills_are_taken_off_the_to_do():
    buy = [action("buy", quantity=3)]
    bought = holding(days=None, price=None, bought=date(2026, 12, 24), quantity=1)
    (part,) = cards([bought], buy, fills=[fill("buy", 1)])
    assert (part["signal"], part["quantity"]) == ("buy", 2) and "3주 가운데 1주를 적었습니다" in part["why"][-1]
    (done,) = cards([bought | dict(quantity=3)], buy, fills=[fill("buy", 3)])
    assert (done["signal"], done["quantity"], done["can_log_buy"]) == ("hold", None, True)
    assert done["holding"]["to_stop"] is None

    sell = [action("sell", quantity=2, reason="산 지 60일이 됐습니다")]
    (half,) = cards([holding(sell="산 지 60일이 됐습니다", quantity=1)], sell, fills=[fill("sell", 1)])
    assert (half["signal"], half["quantity"]) == ("sell", 1)
    assert cards([], sell, fills=[fill("sell", 2)]) == []


def test_a_purchase_typed_for_the_computed_day_is_not_advised_twice():
    (card,) = cards([holding(bought=DAY, days=None)], [action("buy")], fills=[fill("buy", 2, day=23)])
    assert card["signal"] == "hold"


def test_kodex_has_one_card_and_no_stop():
    kodex = dict(quantity=6, value=D(60000), weight_pct=D(60))
    (more,) = cards(actions=[action("buy", "069500", 2, reason="남는 투자금을 넣습니다")], kodex=kodex)
    assert more["signal"] == "buy" and "2주를 더 삽니다" in more["why"][1] and more["holding"]["quantity"] == 6
    (less,) = cards(actions=[action("sell", "069500", 2, reason="총투자 한도에 맞춰 줄입니다")], kodex=kodex)
    assert (less["signal"], less["quantity"]) == ("sell", 2)
    assert "손절 가격은 따로 없습니다" in cards(kodex=kodex)[0]["exit"]


@pytest.mark.parametrize("enabled, day, moment, state", [
    (True, None, "2026-12-24T09:00", "none"), (False, None, "2026-12-24T09:00", "none"),
    (False, DAY, "2026-12-24T09:00", "off"),
    (True, DAY, "2026-12-23T21:00", "now"), (True, DAY, "2026-12-24T15:29", "now"),
    (True, DAY, "2026-12-24T15:30", "old"), (True, DAY, "2026-12-27T12:00", "old"),
    (True, date(2026, 12, 24), "2026-12-27T12:00", "now"),     # Nothing traded since: the 28th is the next session
])
def test_a_signal_is_current_only_until_its_trading_day_ends(enabled, day, moment, state):
    assert bot_signals.state_of(enabled, day, datetime.fromisoformat(moment).replace(tzinfo=KST)) == state


def test_edited_settings_are_noticed():
    saved = dict(per_stock=D("0.1000"), stop_loss=D("0.1500"), cash_level=4, use_kodex=True, excluded=[])
    used = dict(per=.1, stop=.85, mult=4, kodex=True, excluded=[])
    assert bot_signals.settings_changed(used, saved) is False and bot_signals.settings_changed(None, saved) is False
    assert bot_signals.settings_changed(used, saved | dict(stop_loss=D("0.2")))
    assert bot_signals.settings_changed(used, saved | dict(excluded=[dict(code="000010", name="가나")]))
