"""The manual account's ledger and the run schedule: pure rules, no database."""

from datetime import date, datetime
from decimal import Decimal as D

import pytest

from backend import bot_schedule
from backend.bot_ledger import LedgerError, replay
from backend.market_time import KST

_ids = iter(range(1, 1000))


def fill(day, side, quantity, price, code="005930", fee="0"):
    return dict(id=next(_ids), trade_date=date(2026, 12, day), side=side, stock_code=code, name="삼성전자",
                quantity=quantity, price=D(price), fee=D(fee))


def test_partial_fills_average_the_price_and_keep_the_first_buy_day():
    ledger = replay(D(100000), [fill(1, "buy", 2, "10000", fee="3"), fill(2, "buy", 1, "13000"), fill(3, "sell", 1, "12000", fee="25")])
    held = ledger.positions["005930"]
    assert (held.quantity, held.average, held.since) == (2, D(11000), date(2026, 12, 1))
    assert ledger.cash == D(100000) - 20003 - 13000 + 11975
    assert isinstance(ledger.cash, D)


def test_selling_everything_and_buying_again_starts_a_new_holding():
    ledger = replay(D(100000), [fill(1, "buy", 1, "10000"), fill(2, "sell", 1, "10000"), fill(4, "buy", 1, "9000")])
    assert (ledger.positions["005930"].since, ledger.positions["005930"].average) == (date(2026, 12, 4), D(9000))


@pytest.mark.parametrize("fills, message", [
    ([("sell", 1, "100")], "들고 있지 않아"),
    ([("buy", 1, "100"), ("sell", 2, "100")], "1주뿐"),
    ([("buy", 11, "10000")], "모자랍니다"),
])
def test_impossible_fills_are_refused(fills, message):
    with pytest.raises(LedgerError, match=message):
        replay(D(100000), [fill(1, *f) for f in fills])


def test_a_sale_pays_for_a_purchase_on_the_same_day_in_any_order_but_not_the_day_after():
    first = fill(1, "buy", 10, "10000")
    replay(D(100000), [first, fill(2, "buy", 5, "10000", "000660"), fill(2, "sell", 10, "10000")])
    with pytest.raises(LedgerError):
        replay(D(100000), [first, fill(2, "buy", 5, "10000", "000660"), fill(3, "sell", 10, "10000")])


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=KST)


@pytest.mark.parametrize("moment, allowed, target", [
    ("2026-12-23T20:35", True, 23), ("2026-12-23T20:34", False, 22), ("2026-12-24T07:50", True, 23),
    ("2026-12-24T07:51", False, 23), ("2026-12-24T12:00", False, 23),
    ("2026-12-26T12:00", True, 24),   # Saturday after the Christmas holiday
])
def test_runs_only_between_the_evening_and_the_next_morning(moment, allowed, target):
    assert bot_schedule.can_run(at(moment)) is allowed
    assert bot_schedule.target_day(at(moment)) == date(2026, 12, target)


def test_next_run_skips_holidays_and_is_now_when_one_is_owed():
    assert bot_schedule.next_run(at("2026-12-24T21:30"), date(2026, 12, 24)) == at("2026-12-28T20:35")
    assert bot_schedule.next_run(at("2026-12-23T12:00"), None) == at("2026-12-23T20:35")
    assert bot_schedule.next_run(at("2026-12-23T22:00"), date(2026, 12, 22)) == at("2026-12-23T22:00")
