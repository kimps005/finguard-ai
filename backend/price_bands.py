"""Local price bands: the single-stock stream delegates to the analyst price card."""

import asyncio
from datetime import timedelta
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
import logging
import re

from backend import fundamentals
from backend.broker.models import BrokerError
from backend.chart_levels import average_true_range, moving_average, swing_points, volume_profile
from backend.market_time import KST, confirmed_day


logger = logging.getLogger(__name__)
DISCLOSURE_QUERY = "향후 2주(10거래일) 주가에 영향을 주는 실적, 주요 계약, 증자, 전환사채, 보호예수 공시"
LEVELS = ("buy", "sell")
TARGET_LEVELS = dict(zip(LEVELS, ("buy_zone", "sell_zone"), strict=True))


class StockPriceUnavailable(RuntimeError):
    pass


# Why the 20-session range exists or not: "unavailable" means the daily-bar lookup itself failed (timeout, or a
# KIS error whose PyKRX fallback also failed); "insufficient" means it answered with fewer than two usable bars.
RANGE_OK, RANGE_INSUFFICIENT, RANGE_UNAVAILABLE = "ok", "insufficient", "unavailable"
BARS_UNAVAILABLE_REASON = "시세(일봉) 조회에 실패해 현재가에 가정 변동폭을 적용한 하방 참고선입니다."
BARS_INSUFFICIENT_REASON = "변동폭 자료가 부족해 현재가에 가정 변동폭을 적용한 하방 참고선입니다."
BARS_UNAVAILABLE_SELL_REASON = "시세(일봉) 조회에 실패해 현재가에 가정 변동폭을 적용한 차익 실현 참고선입니다."
BAR_TIMEOUT = 10


async def optional_data(operation, timeout, *, default=None, label=None):
    """The operation's result, or `default` on any error or timeout. With a `label` the warning says why."""
    try:
        async with asyncio.timeout(timeout):
            return await operation
    except Exception as exc:
        if label is None:
            logger.warning("Short-term analysis input unavailable (%s)", type(exc).__name__)
        else:
            logger.warning("%s unavailable [%s]: %s", label, failure_kind(exc), failure_chain(exc, timeout))
        return default


# Account numbers (8+2 digits or a 10+ digit run) and anything shaped like a credential never reach the log.
# KIS error text carries rt_cd, msg_cd and msg1 only; keys and tokens travel in headers, not in messages.
SECRET = re.compile(r"\d{10,}|\d{8}-\d{2}|(?i:bearer\s+\S+|(?:appkey|appsecret|token|authorization)\S*)")
MAX_DETAIL = 300


def failure_kind(exc) -> str:
    """timeout: the call (often queued on the broker's Semaphore(2)) ran out of time.
    pykrx_fallback: KIS failed and the PyKRX fallback failed too. kis: a KIS error with no fallback attempt."""
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, BrokerError) and str(exc).startswith("PyKRX"):
        return "pykrx_fallback"
    if isinstance(exc, BrokerError):
        return "kis"
    return "other"


def failure_chain(exc, timeout) -> str:
    """The exception, its cause and the error it was raised while handling: for a PyKRX fallback failure
    that is the PyKRX error and then the KIS error (msg_cd, msg1) that triggered the fallback."""
    parts, seen = [], set()
    while exc is not None and id(exc) not in seen and len(parts) < 4:
        seen.add(id(exc))
        if isinstance(exc, TimeoutError):
            parts.append(f"no answer within {timeout}s")
            break  # its context is only the CancelledError of the abandoned call
        text = SECRET.sub("***", str(exc))[:MAX_DETAIL] if isinstance(exc, BrokerError) else ""
        parts.append(f"{type(exc).__name__}: {text}" if text else type(exc).__name__)
        exc = exc.__cause__ or exc.__context__
    return " <- ".join(parts)


async def daily_bars(broker, stock_code, start, end, *, asset_type=None):
    """Daily bars, or None when the lookup failed; an empty tuple means the source had no bars."""
    return await optional_data(broker.get_daily_bars(stock_code, start, end, asset_type=asset_type), BAR_TIMEOUT,
                               label=f"Daily bars {stock_code}")


def pct(amount, base):
    if base <= 0:
        return None
    return ((amount - base) * 100 / base).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# Sell price: the nearest resistance reachable within 10 sessions, i.e. between 1 and 3 ATR14 above the price.
REACH_ATR = (Decimal(1), Decimal(3))
# No resistance inside the reach: 5-day foreign+institution net buying sets how many ATR14 to aim above the price.
FLOW_ATR = {1: Decimal("2.5"), 0: Decimal(2), -1: Decimal("1.5")}
FLOW_SELL_REASONS = {
    1: "도달 범위 안에 뚜렷한 저항이 없어 외국인·기관 합산 순매수를 반영해 변동폭 위쪽에서 차익 실현을 검토합니다.",
    0: "도달 범위 안에 뚜렷한 저항이 없어 평균 변동폭만큼 오른 가격에서 차익 실현을 검토합니다.",
    -1: "도달 범위 안에 뚜렷한 저항이 없고 외국인·기관 합산 순매도 부담이 있어 변동폭 안쪽에서 차익 실현을 검토합니다.",
}
# No ATR14 (fewer than 15 sessions): the old assumed-range rule, a fraction of two 5% steps above the price.
ASSUMED_FRACTION = {1: Decimal("0.75"), 0: Decimal("0.67"), -1: Decimal("0.5")}
ASSUMED_SELL_REASON = "변동폭 자료가 부족해 현재가에 가정 변동폭을 적용한 차익 실현 참고선입니다."


def resistances(bars, current) -> list[tuple[Decimal, str]]:
    """Resistance candidates above the price: swing highs, volume-zone lower edges, 20/60-day averages."""
    _, highs = swing_points(bars)
    # Most recent first, so the latest of equal swing highs names the resistance.
    found = [(price, f"{day.month}/{day.day} 스윙 고점 매물") for day, price in reversed(highs) if price > current]
    found += [(low, "매물대 하단") for low, _, _ in volume_profile(bars) if low > current]
    for window, label in ((20, "20일선"), (60, "60일선")):
        average = moving_average(bars, window)
        if average is not None and average > current:
            found.append((average, label))
    return found


def sell_target(bars, current, atr, pressure) -> tuple[Decimal, str]:
    """The nearest resistance within [current + 1 ATR14, current + 3 ATR14], else a flow-scaled ATR step."""
    direction = int(pressure.compare(0))
    if atr is None:
        step = max(Decimal(1), current * Decimal("0.05"))
        return current + 2 * step * ASSUMED_FRACTION[direction], ASSUMED_SELL_REASON
    low, high = (current + atr * k for k in REACH_ATR)
    reachable = [(price, label) for price, label in resistances(bars, current) if low <= price <= high]
    if reachable:
        price, label = min(reachable, key=lambda row: row[0])
        return price, f"10거래일 도달 범위 안에서 가장 가까운 저항인 {label}에서 차익 실현을 검토합니다."
    return current + atr * FLOW_ATR[direction], FLOW_SELL_REASONS[direction]


def calculate_market_band(stock_code, name, current, bars, flow):
    """`bars` None means the daily-bar lookup failed; the band then says so instead of "not enough data"."""
    failed = bars is None
    bars = bars or ()
    result = {"stock_code": stock_code, "name": name, "current_price": current,
              "levels": None, "disclosures": []}
    if current <= 0:
        return result, None

    valid = [bar for bar in bars if 0 < bar.low <= bar.close <= bar.high]
    window = valid[-20:]
    count = len(window)
    ma20 = sum((bar.close for bar in window), Decimal(0)) / 20 if count == 20 else None
    low = min((bar.low for bar in window), default=current)
    high = max((bar.high for bar in window), default=current)
    thin = count < 2 or high == low
    if thin:
        step = max(Decimal(1), current * Decimal("0.05"))
        support = current - step
        buy_reason = BARS_UNAVAILABLE_REASON if failed else BARS_INSUFFICIENT_REASON
    else:
        step = max(Decimal(1), sum((bar.high - bar.low for bar in window), Decimal(0)) / count)
        use_ma = ma20 is not None and low <= ma20 <= current - step
        support = min(current - step, ma20 if use_ma else low)
        buy_reason = ("20일 이동평균선이 최근 저가 범위 안의 지지 후보입니다." if use_ma else
                      "최근 저가와 평균 일중 변동폭을 반영한 하방 지지 후보입니다.")

    atr = average_true_range(valid)
    atr = atr if atr is not None and atr > 0 else None
    pressure = flow.foreign_net_buy + flow.institution_net_buy if flow is not None else Decimal(0)
    target, sell_reason = sell_target(valid, current, atr, pressure)
    if failed:
        sell_reason = BARS_UNAVAILABLE_SELL_REASON
    buy = max(Decimal(1), support.to_integral_value(rounding=ROUND_HALF_UP))
    above = current.to_integral_value(rounding=ROUND_FLOOR) + 1  # the smallest whole won above the price
    sell = max(buy + 1, above, target.to_integral_value(rounding=ROUND_HALF_UP))
    position = max(Decimal(0), min(Decimal(100), (current - buy) * 100 / (sell - buy)))
    result.update(
        levels={"buy": {"price": buy, "reason": buy_reason, "current_pct": pct(buy, current)},
                "sell": {"price": sell, "reason": sell_reason, "current_pct": pct(sell, current)}},
        position_pct=position.quantize(Decimal("0.01")),
        indicative=thin or atr is None,
        range_status=RANGE_UNAVAILABLE if failed else RANGE_INSUFFICIENT if thin else RANGE_OK,
        ma20=ma20.quantize(Decimal(1), rounding=ROUND_HALF_UP) if ma20 is not None else None,
        recent_range={"sessions": count, "low": low, "high": high} if count else None,
        flow={"foreign": flow.foreign_net_buy, "institution": flow.institution_net_buy} if flow is not None else None,
    )
    signals = {"name": name, "scores": {"ma20": int(current.compare(ma20)) if ma20 is not None else None,
                          "foreign": int(flow.foreign_net_buy.compare(0)) if flow is not None else None,
                          "institution": int(flow.institution_net_buy.compare(0)) if flow is not None else None}}
    return result, signals


FUNDAMENTAL_LABELS = (("earnings", "실적"), ("overhang", "오버행"))
# Chat's scorecard for a holding whose flow or stock_master mapping failed: its fundamentals are unknown.
UNKNOWN_SCORECARDS = ("unavailable", "unmapped")


def fundamental_warning(scorecard) -> str | None:
    """A warning when the earnings or overhang score is zero; numbers come only from the scorecard."""
    scores = (scorecard or {}).get("scores") or {}
    reasons = []
    if scores.get("earnings") == 0:
        reasons.append("실적 점수 0점")
    if scores.get("overhang") == 0:
        dilution = scorecard.get("dilution_pct")
        reasons.append(f"오버행 희석률 {dilution:f}%" if dilution is not None else "오버행 점수 0점")
    if not reasons:
        return None
    return f"펀더멘털 위험({', '.join(reasons)})이 큰 종목이라 매수가는 기술적 참고선일 뿐입니다."


def fundamental_status(scorecard) -> dict:
    """What the buy level says about fundamentals: risk, unknown, clear, or not_applicable (ETF, ETN).

    A missing scorecard or score is "unknown", never "clear": failing to check is not the same as no risk.
    """
    if (warning := fundamental_warning(scorecard)) is not None:
        return {"status": "risk", "message": warning}
    if scorecard is not None and "scores" not in scorecard and scorecard.get("status") not in UNKNOWN_SCORECARDS:
        return {"status": "not_applicable", "message": None}
    scores = (scorecard or {}).get("scores") or {}
    missing = [label for key, label in FUNDAMENTAL_LABELS if scores.get(key) is None]
    if not missing:
        return {"status": "clear", "message": None}
    return {"status": "unknown", "message": f"{'·'.join(missing)} 점수를 확인하지 못했습니다. 매수가는 "
                                             "가격 흐름만 반영했으며 펀더멘털 위험이 없다는 뜻은 아닙니다."}


PENDING = {"status": "pending", "message": "실적·오버행 점수를 확인하고 있습니다."}


def with_fundamental_warning(band, scorecard):
    """A copy of the band with its `fundamental` status; a zero score also puts the warning on the buy level
    and in `warnings`. Prices are untouched and the input (possibly a cached or shared card) is never mutated."""
    levels = band.get("levels")
    if not levels:
        return band
    status = fundamental_status(scorecard)
    warned = {**band, "fundamental": status}
    if status["status"] == "risk":
        buy = "buy_zone" if "buy_zone" in levels else "buy"
        warned.update(levels={**levels, buy: {**levels[buy], "warning": status["message"]}},
                      warnings=[*band.get("warnings", []), status["message"]])
    return warned


def with_pending_fundamentals(band):
    """The first frame: scores are still being checked, so no level says anything yet."""
    return {**band, "fundamental": PENDING} if band.get("levels") else band


def calculate_band(holding, bars, flow):
    result, signals = calculate_market_band(
        holding.stock_code, holding.name, holding.current_price, bars, flow)
    result["average_price"] = holding.average_price
    if signals is not None:
        result["levels"]["sell"]["average_pct"] = pct(result["levels"]["sell"]["price"], holding.average_price)
        signals.update(weight_pct=holding.weight * 100, profit_loss_pct=pct(holding.current_price, holding.average_price))
    return result, signals


async def stock_price_band_updates(market, stock_code):
    """Selected-stock card: a local snapshot first, then the validated analyst card.

    The fundamental scores are looked up beside the card build. The first frame never waits for them;
    the final frame carries the warning, or marks the scores unknown when the lookup failed.
    """
    from backend.price_card import resolve_stock, stock_card_updates  # price_card builds on this module

    stock = await resolve_stock(stock_code)
    now = market.broker.clock().astimezone(KST)
    scores = asyncio.create_task(fundamentals.screen_lookup(market, stock, now), name=f"fundamentals:{stock_code}")
    try:
        updates = stock_card_updates(market, stock)
        last = await anext(updates)
        band = last["band"]
        yield {**last, "band": with_fundamental_warning(band, scores.result()) if scores.done()
               else with_pending_fundamentals(band)}
        # A cache hit yields only the final card; main.py still needs a second frame for `done`.
        async for snapshot in updates:
            last = snapshot
        yield {**last, "band": with_fundamental_warning(last["band"], await scores)}
    finally:
        scores.cancel()


async def price_band_updates(market):
    """Every holding's band from local calculation only; no LLM is called in this mode.

    The local bands go out first; the final frame adds each holding's fundamental warning or status.
    """
    balance = await market.broker.get_balance()
    now = market.broker.clock().astimezone(KST)
    end = confirmed_day(now)
    holdings = sorted(balance.holdings, key=lambda holding: (-holding.weight, holding.stock_code))
    scores = asyncio.create_task(fundamentals.screen_lookups(market, [h.stock_code for h in holdings], now))

    async def collect(holding):
        bars, flow = await asyncio.gather(
            daily_bars(market.broker, holding.stock_code, end - timedelta(days=60), end,
                       asset_type=holding.asset_type),
            optional_data(market.broker.get_five_day_flow(holding.stock_code, as_of=now,
                                                         asset_type=holding.asset_type), 10),
        )
        return calculate_band(holding, bars, flow)

    try:
        rows = await asyncio.gather(*(collect(holding) for holding in holdings))
        bands = [band for band, _ in rows]
        as_of = now.isoformat(timespec="seconds")
        if scores.done():
            yield {"as_of": as_of, "bands": [with_fundamental_warning(b, scores.result()[b["stock_code"]])
                                             for b in bands]}
        else:
            yield {"as_of": as_of, "bands": [with_pending_fundamentals(band) for band in bands]}
        found = await scores
        yield {"as_of": as_of, "bands": [with_fundamental_warning(band, found[band["stock_code"]]) for band in bands]}
    finally:
        scores.cancel()
