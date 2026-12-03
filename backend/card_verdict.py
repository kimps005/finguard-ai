"""The price card's one-word call (매수·관망·매도): the analyst's verdict checked against the account, or a local one.

The verdict weighs the current price against the card's buy price (low) and sell price (high) and the account:
whether the stock is held, its weight and return, and the cash available to buy one share. It never reads the
ceiling level. All arithmetic is Decimal.
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
import hashlib
import re

from backend.citations import TAG, grounded_order

BUY, HOLD, SELL = "매수", "관망", "매도"
VERDICTS = (BUY, HOLD, SELL)
MAX_VERDICT_REASON = 200
MAX_OTHER_HOLDINGS = 10
# Certainty words that disqualify a buy or sell call wherever they appear in its reason.
CERTAINTY = re.compile(r"반드시|무조건|당장|꼭|지금\s*바로")
VERDICT_WARNING = "AI 종합 판정 검증 실패로 기본 계산 판정을 사용했습니다."

VERDICT_PROMPT = (
    "- verdict는 '매수'·'관망'·'매도' 중 하나인 종합 판정이다. low를 매수가, high를 매도가로 보고 "
    "현재가와 두 가격의 거리, account(보유 수량 quantity·매수 가능 금액 cash_available·총평가액 total_value), "
    "holding(평단가·비중 weight_pct·수익률 profit_loss_pct), other_holdings의 비중, 수급과 공시를 종합하라.\n"
    "- 현재가가 매수가 근처나 아래이고 매수 가능 금액이 현재가 이상이면 매수를, 보유 중이고 현재가가 매도가 "
    "근처나 위이면 매도를 검토하라. 보유하지 않은 종목(quantity 0)은 매도라고 하지 마라. 현재가가 매도가 이상이면 "
    "매수라고 하지 마라. 매수 가능 금액이 현재가보다 적으면 매수라고 하지 마라. 이 종목 비중이 이미 크면 추가 매수는 "
    "신중히 판단하라. 근거가 엇갈리거나 부족하면 관망이다.\n"
    "- verdict_reason은 근거 번호를 넣은 1~2문장이다. 매수·매도 판정이면 [P-n]이나 [DOC-n]을 인용해야 하고, "
    "뉴스만 근거로 들지 마라. 계좌번호는 쓰지 마라."
)


@dataclass(frozen=True)
class Account:
    """What the verdict may know about the account. `known` is False when the balance could not be read."""
    known: bool
    holding: object | None = None  # backend.broker.Holding of this stock
    cash: Decimal | None = None  # 예수금, the cash available to buy
    total_value: Decimal | None = None
    others: tuple[tuple[str, Decimal], ...] = ()  # (name, weight %) of the other holdings

    @property
    def quantity(self) -> Decimal:
        return self.holding.quantity if self.holding is not None else Decimal(0)

    @property
    def held(self) -> bool:
        return self.known and self.quantity > 0


UNKNOWN = Account(known=False)


def _pct(weight) -> Decimal:
    return (weight * 100).quantize(Decimal("0.01"), ROUND_HALF_UP)


def account_of(balance, stock_code: str) -> Account:
    """The account as the verdict sees it; an unreadable balance is UNKNOWN, never an empty account."""
    try:
        holdings = tuple(balance.holdings)
        holding = next((h for h in holdings if h.stock_code == stock_code), None)
        cash = getattr(balance, "cash_deposit", None)
        total = getattr(balance, "total_value", None)
        others = tuple((h.name, _pct(h.weight)) for h in sorted(
            (h for h in holdings if h.stock_code != stock_code), key=lambda h: -h.weight)[:MAX_OTHER_HOLDINGS])
    except Exception:
        return UNKNOWN
    return Account(True, holding, cash if isinstance(cash, Decimal) else None,
                   total if isinstance(total, Decimal) else None, others)


def fingerprint(account: Account) -> str:
    """Cache-key part that changes when this stock's quantity or average price changes.

    Cash and the other holdings' weights move every tick and are left out, so a price move does not rebuild
    the card. The figures are hashed so a Redis key never shows a position.
    """
    if not account.known:
        return "unknown"
    if account.holding is None or account.quantity <= 0:
        return "none"
    raw = f"{account.quantity.normalize()}|{account.holding.average_price.normalize()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _won(value: Decimal) -> Decimal:
    return value.quantize(Decimal(1), ROUND_HALF_UP)


def account_context(account: Account) -> dict | None:
    """The analyst's account view: no account number, only cash, total value, this quantity and other weights."""
    if not account.known:
        return None
    return {"quantity": account.quantity,
            "cash_available": None if account.cash is None else _won(account.cash),
            "total_value": None if account.total_value is None else _won(account.total_value),
            "other_holdings": [{"name": name, "weight_pct": weight} for name, weight in account.others]}


def account_numbers(account: Account) -> set[Decimal]:
    """Account figures the analyst may quote back."""
    context = account_context(account)
    if context is None:
        return set()
    values = {context["quantity"], context["cash_available"], context["total_value"],
              *(row["weight_pct"] for row in context["other_holdings"])}
    return {value for value in values if value is not None}


def can_buy(account: Account, current: Decimal) -> bool:
    """True only when the cash is known and covers one share at the current price."""
    return account.known and account.cash is not None and account.cash >= current


def _fmt(value: Decimal) -> str:
    return f"{_won(value):,}원"


def local_verdict(current: Decimal, low: Decimal, high: Decimal, account: Account) -> dict:
    """현재가 ≤ 매수가이고 살 수 있으면 매수, 보유 중이고 현재가 ≥ 매도가면 매도, 그 외 관망."""
    now, buy, sell = _fmt(current), _fmt(low), _fmt(high)
    if account.held and current >= high:
        verdict, reason = SELL, f"보유 중이고 현재가 {now}이 매도가 {sell} 이상입니다."
    elif current <= low and can_buy(account, current):
        verdict, reason = BUY, f"현재가 {now}이 매수가 {buy} 이하이고 매수 가능 금액이 1주 가격 이상입니다."
    elif current <= low:
        verdict = HOLD
        reason = (f"현재가 {now}이 매수가 {buy} 이하지만 매수 가능 금액을 확인하지 못했습니다."
                  if not account.known or account.cash is None
                  else f"현재가 {now}이 매수가 {buy} 이하지만 매수 가능 금액이 1주 가격보다 적습니다.")
    elif current >= high:
        verdict = HOLD
        reason = (f"현재가 {now}이 매도가 {sell} 이상이지만 보유 여부를 확인하지 못했습니다." if not account.known
                  else f"현재가 {now}이 매도가 {sell} 이상이지만 보유하지 않은 종목입니다.")
    else:
        verdict, reason = HOLD, f"현재가 {now}이 매수가 {buy}과 매도가 {sell} 사이입니다."
    return {"verdict": verdict, "reason": reason, "source": "local"}


def guard(verdict: str, current: Decimal, high: Decimal, account: Account) -> str | None:
    """Why a valid AI verdict contradicts the account or the prices; None when it stands."""
    if verdict == SELL and not account.held:
        return ("보유 여부를 확인하지 못해 매도 대신 관망으로 표시합니다." if not account.known
                else "보유하지 않은 종목이라 매도 대신 관망으로 표시합니다.")
    if verdict == BUY and current >= high:
        return "현재가가 매도가 이상이라 매수 대신 관망으로 표시합니다."
    if verdict == BUY and not can_buy(account, current):
        return ("매수 가능 금액을 확인하지 못해 매수 대신 관망으로 표시합니다."
                if not account.known or account.cash is None
                else "매수 가능 금액이 1주 가격보다 적어 매수 대신 관망으로 표시합니다.")
    return None


def reason_ok(verdict: str, reason: str, known_tags: set[str], text_ok) -> bool:
    """The reason cites a known tag and passes the card's sentence rules; buy and sell also need [P-n] or [DOC-n]
    and no certainty word."""
    tags = TAG.findall(reason)
    if not reason.strip() or len(reason) > MAX_VERDICT_REASON or not tags or any(t not in known_tags for t in tags):
        return False
    if verdict in (BUY, SELL) and (CERTAINTY.search(reason) or not grounded_order(reason, tags)):
        return False
    return text_ok(reason)


def validate_verdict(analysis, levels: dict, current: Decimal, account: Account, known_tags: set[str],
                     text_ok) -> tuple[dict, list[str]]:
    """(verdict, warnings): the analyst's verdict when it passes, guarded against the account, else the local one.

    `levels` are the card's validated levels; `text_ok(text)` applies the card's number and tag rules.
    """
    low, high = levels["low"]["price"], levels["high"]["price"]
    local = local_verdict(current, low, high, account)
    if analysis is None:
        return local, []
    verdict, reason = (getattr(analysis, "verdict", "") or "").strip(), getattr(analysis, "verdict_reason", "") or ""
    if verdict not in VERDICTS or not reason_ok(verdict, reason, known_tags, text_ok):
        return local, [VERDICT_WARNING]
    if (correction := guard(verdict, current, high, account)) is not None:
        return {"verdict": HOLD, "reason": correction, "source": "local"}, []
    return {"verdict": verdict, "reason": reason.strip(), "source": "ai"}, []
