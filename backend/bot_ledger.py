"""Cash and holdings of the manual bot account, derived only from the fills the user typed in (Decimal, no I/O)."""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal


KODEX = "069500"


class LedgerError(ValueError):
    """The fills do not add up; the message is shown to the user."""


@dataclass
class Position:
    code: str
    name: str
    quantity: int
    paid: Decimal  # Price times quantity of the shares still held, without fees.
    since: date

    @property
    def average(self) -> Decimal:
        return self.paid / self.quantity


@dataclass
class Ledger:
    cash: Decimal
    positions: dict[str, Position] = field(default_factory=dict)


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
                ledger.positions[code] = Position(code, fill["name"], quantity, amount, last)
            continue
        if held is None:
            raise LedgerError(f"{last:%m월 %d일}에 {fill['name']}을(를) 들고 있지 않아 팔 수 없습니다.")
        if quantity > held.quantity:
            raise LedgerError(f"{last:%m월 %d일}에 {fill['name']}은(는) {held.quantity}주뿐이라 {quantity}주를 팔 수 없습니다.")
        ledger.cash += amount - fill["fee"]
        held.paid -= held.average * quantity
        held.quantity -= quantity
        if not held.quantity:
            del ledger.positions[code]
    if last is not None:
        _check_cash(ledger, last)
    return ledger


def _check_cash(ledger: Ledger, day: date) -> None:
    # Checked once a day, so a sale and the purchase it pays for on the same day may come in any order.
    if ledger.cash < 0:
        raise LedgerError(f"{day:%m월 %d일}에 현금이 {-ledger.cash:,.0f}원 모자랍니다. 그날 판 기록이 있으면 먼저 적어 주세요.")
