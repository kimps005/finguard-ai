"""The manual account's ledger and the run schedule: pure rules, no database."""

from datetime import date, datetime
from decimal import Decimal as D

import pytest

from backend import bot_schedule
from backend.bot_ledger import KODEX, LedgerError, record, replay, simulated_trades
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


def test_a_finished_trade_counts_every_partial_fill_and_every_fee():
    ledger = replay(D(1000000), [
        fill(1, "buy", 2, "10000", fee="30"), fill(2, "buy", 2, "12000", fee="30"),
        fill(3, "sell", 1, "13000", fee="40"), fill(4, "sell", 3, "11000", fee="100"),
        fill(4, "buy", 1, "20000", code="000660")])                      # Still held, so not a finished trade
    (trade,) = ledger.closed
    assert (trade.bought_on, trade.sold_on, trade.quantity) == (date(2026, 12, 1), date(2026, 12, 4), 4)
    assert (trade.buy_price, trade.sell_price) == (D(11000), D(11500))
    assert trade.profit == D(46000 - 140 - 44060) and trade.return_pct == trade.profit / D(44060) * 100
    assert trade.profit == ledger.cash + 20000 - 1000000


def test_a_partly_sold_holding_is_not_a_finished_trade_and_buying_again_is_a_second_one():
    first = [fill(1, "buy", 2, "10000"), fill(2, "sell", 1, "9000")]
    assert replay(D(100000), first).closed == []
    again = replay(D(100000), [*first, fill(3, "sell", 1, "9000"), fill(4, "buy", 1, "9000"), fill(5, "sell", 1, "9900")]).closed
    assert [t.return_pct for t in again] == [D(-10), D(10)]


def test_fees_can_turn_a_gain_into_a_loss():
    done = record(replay(D(100000), [fill(1, "buy", 1, "10000", fee="50"), fill(2, "sell", 1, "10050", fee="30")]).closed)
    assert (done["wins"], done["win_pct"], done["best"]) == (0, D(0), None)
    assert done["worst"]["return_pct"] == D("-0.30")


def test_the_record_sums_up_finished_trades():
    fills = []
    for start, sold, code in ((1, "11000", "005930"), (3, "9500", "000660"), (5, "10200", "005930"), (7, "20000", KODEX)):
        fills += [fill(start, "buy", 1, "10000", code), fill(start + 1, "sell", 1, sold, code)]
    done = record(replay(D(100000), fills).closed)
    assert (done["count"], done["wins"], done["win_pct"], done["average_pct"]) == (3, 2, D("66.67"), D("2.33"))
    assert (done["best"]["return_pct"], done["worst"]["return_pct"], done["enough"]) == (D(10), D(-5), False)
    assert [(s["stock_code"], s["count"], s["average_pct"]) for s in done["stocks"]] == [("005930", 2, D(6)), ("000660", 1, D(-5))]
    assert [t["return_pct"] for t in done["stocks"][0]["trades"]] == [D(2), D(10)]
    many = [f for n in range(20) for f in (fill(1 + n, "buy", 1, "100"), fill(1 + n, "sell", 1, "101"))]
    assert record(replay(D(100000), many[:-2]).closed)["enough"] is False
    assert record(replay(D(100000), many).closed)["enough"] is True


def test_no_finished_trade_gives_no_numbers():
    empty = record([])
    assert (empty["count"], empty["win_pct"], empty["average_pct"], empty["best"], empty["worst"], empty["stocks"]) == (0, None, None, None, None, [])


def test_virtual_trades_use_the_engines_own_return_and_leave_kodex_out():
    row = lambda day, seq, side, price, pct=None, code="005930": dict(
        day=date(2026, 12, day), seq=seq, side=side, stock_code=code, name="삼성전자", quantity=1, price=D(price), return_pct=pct, reason="r")
    closed = simulated_trades([row(4, 1, "sell", "11000", D("9.7")), row(1, 1, "buy", "10000"), row(1, 2, "buy", "80000", code=KODEX),
                               row(4, 2, "sell", "90000", code=KODEX), row(4, 3, "buy", "11000")])
    (trade,) = closed
    assert (trade.bought_on, trade.buy_price, trade.return_pct, trade.profit) == (date(2026, 12, 1), D(10000), D("9.7"), None)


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


def test_a_quick_trade_and_a_long_holding_of_one_stock_are_counted_apart():
    row = lambda day, seq, side, price, part, pct=None: dict(
        day=date(2026, 12, day), seq=seq, side=side, stock_code="005930", name="삼성전자", quantity=1, price=D(price),
        return_pct=pct, reason="r", part=part)
    closed = simulated_trades([row(1, 1, "buy", "10000", "long"), row(2, 1, "buy", "9000", "quick"),
                               row(9, 1, "sell", "9900", "quick", D("9.5")), row(10, 1, "sell", "8000", "long", D("-20.3"))])
    assert [(c.part, c.bought_on.day, c.buy_price) for c in closed] == [("quick", 2, D(9000)), ("long", 1, D(10000))]
    done = record(closed)
    assert done["count"] == 2 and [(s["stock_code"], s["part"], s["count"]) for s in done["stocks"]] == [
        ("005930", "long", 1), ("005930", "quick", 1)]
