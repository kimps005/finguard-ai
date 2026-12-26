"""Cash and holdings of the manual bot account, derived only from the fills the user typed in (Decimal, no I/O)."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal


KODEX = "069500"
ENOUGH_TRADES = 20  # Below this the screen says the record is too short to trust.


class LedgerError(ValueError):
    """The fills do not add up; the message is shown to the user."""


@dataclass
class Position:
    code: str
    name: str
    quantity: int
    paid: Decimal  # Price times quantity of the shares still held, without fees.
    since: date
    # Totals of the whole holding so far, including shares already sold.
    bought: int = 0
    buys: Decimal = Decimal(0)
    sales: Decimal = Decimal(0)
    buy_fees: Decimal = Decimal(0)
    sale_fees: Decimal = Decimal(0)

    @property
    def average(self) -> Decimal:
        return self.paid / self.quantity


@dataclass
class Closed:
    """One finished trade: from the first purchase until the last share is sold, however many fills that took."""
    code: str
    name: str
    bought_on: date | None
    sold_on: date
    quantity: int
    buy_price: Decimal | None  # Average prices, without fees.
    sell_price: Decimal
    return_pct: Decimal        # After fees and taxes.
    profit: Decimal | None = None
    reason: str | None = None
    part: str = "long"         # Bot B can hold one stock twice: "long" and "quick" are separate trades.


@dataclass
class Ledger:
    cash: Decimal
    positions: dict[str, Position] = field(default_factory=dict)
    closed: list[Closed] = field(default_factory=list)


def replay(start_cash: Decimal, fills) -> Ledger:
    """fills: mappings with trade_date, id, side, stock_code, name, quantity, price, fee."""
    ledger, last = Ledger(Decimal(start_cash)), None
    for fill in sorted(fills, key=lambda row: (row["trade_date"], row["id"])):
        if last is not None and fill["trade_date"] != last:
            _check_cash(ledger, last)
        last = fill["trade_date"]
        code, quantity = fill["stock_code"], fill["quantity"]
        amount, held = fill["price"] * quantity, ledger.positions.get(code)
        if fill["side"] == "buy":
            ledger.cash -= amount + fill["fee"]
            if held:
                held.quantity += quantity
                held.paid += amount
            else:
                held = ledger.positions[code] = Position(code, fill["name"], quantity, amount, last)
            held.bought += quantity
            held.buys += amount
            held.buy_fees += fill["fee"]
            continue
        if held is None:
            raise LedgerError(f"{last:%m월 %d일}에 {fill['name']}을(를) 들고 있지 않아 팔 수 없습니다.")
        if quantity > held.quantity:
            raise LedgerError(f"{last:%m월 %d일}에 {fill['name']}은(는) {held.quantity}주뿐이라 {quantity}주를 팔 수 없습니다.")
        ledger.cash += amount - fill["fee"]
        held.paid -= held.average * quantity
        held.quantity -= quantity
        held.sales += amount
        held.sale_fees += fill["fee"]
        if not held.quantity:
            del ledger.positions[code]
            ledger.closed.append(_close(held, last))
    if last is not None:
        _check_cash(ledger, last)
    return ledger


def _close(held: Position, day: date) -> Closed:
    spent = held.buys + held.buy_fees
    profit = held.sales - held.sale_fees - spent
    return Closed(held.code, held.name, held.since, day, held.bought, held.buys / held.bought, held.sales / held.bought,
                  profit / spent * 100, profit)


def simulated_trades(trades) -> list[Closed]:
    """Finished trades of the virtual account. The engine always sells a stock whole and stores its return after costs."""
    bought, closed = {}, []
    for trade in sorted(trades, key=lambda row: (row["day"], row["seq"])):
        code, part = trade["stock_code"], trade.get("part", "long")
        if trade["side"] == "buy":
            bought[code, part] = trade
        elif trade["return_pct"] is not None:
            start = bought.pop((code, part), None)
            closed.append(Closed(code, trade["name"], start and start["day"], trade["day"], trade["quantity"],
                                 start and start["price"], trade["price"], trade["return_pct"], reason=trade["reason"], part=part))
    return closed


def record(closed: list[Closed]) -> dict:
    """How the finished stock trades went. KODEX 200 only parks spare money, so it is not counted as a trade."""
    closed = [c for c in closed if c.code != KODEX]
    stocks: dict[tuple[str, str], list[Closed]] = {}
    for trade in reversed(closed):               # Newest first, both the stocks and the trades inside each.
        stocks.setdefault((trade.code, trade.part), []).append(trade)
    best, worst = (pick(closed, key=lambda c: c.return_pct, default=None) for pick in (max, min))
    return _sum(closed) | {
        "enough": len(closed) >= ENOUGH_TRADES, "needed": ENOUGH_TRADES,
        "best": _extreme(best) if best and best.return_pct > 0 else None,
        "worst": _extreme(worst) if worst and worst.return_pct < 0 else None,
        "stocks": [{"stock_code": code, "part": part, "name": trades[0].name, **_sum(trades),
                    "trades": [_shown(c) for c in trades]} for (code, part), trades in stocks.items()],
    }


def _cents(value):
    return None if value is None else value.quantize(Decimal("0.01"))


def _sum(trades) -> dict:
    count, wins = len(trades), sum(c.return_pct > 0 for c in trades)
    return {"count": count, "wins": wins, "win_pct": _cents(Decimal(wins * 100) / count) if count else None,
            "average_pct": _cents(sum((c.return_pct for c in trades), Decimal(0)) / count) if count else None}


def _extreme(trade: Closed) -> dict:
    return {"name": trade.name, "return_pct": _cents(trade.return_pct), "sold_on": trade.sold_on}


def _shown(c: Closed) -> dict:
    return {"bought_on": c.bought_on, "sold_on": c.sold_on, "quantity": c.quantity, "buy_price": _cents(c.buy_price),
            "sell_price": _cents(c.sell_price), "return_pct": _cents(c.return_pct), "profit": _cents(c.profit), "reason": c.reason}


def _check_cash(ledger: Ledger, day: date) -> None:
    # Checked once a day, so a sale and the purchase it pays for on the same day may come in any order.
    if ledger.cash < 0:
        raise LedgerError(f"{day:%m월 %d일}에 현금이 {-ledger.cash:,.0f}원 모자랍니다. 그날 판 기록이 있으면 먼저 적어 주세요.")
