"""One card per stock for the bot screen: what to do, why, and when it will be sold (Decimal, no I/O).

Bot B can hold one stock twice, so a card belongs to a stock and a part: "long" (Y's rules) or "quick" (bought by a
one-day limit order and sold at the open five trading days later).

It only merges what the engine already stored. A reason that was not stored is never made up; the selling rules in
the texts are the engine's fixed ones (rule W), and percentages the user can change come from the stored settings.
"""

from datetime import date, datetime
from decimal import Decimal

from backend import bot_schedule
from backend.bot_ledger import KODEX


ORDER = ("sell", "buy", "hold", "skip")
QUICK_DAYS = 5
LONG_HOLD = 19  # From this day's close on, only stocks the engine chose to keep past day 20 are still held.


def state_of(enabled: bool, day: date | None, moment: datetime) -> str:
    """Whether the last result may be shown as today's signal: none, off, old or now."""
    if day is None:
        return "none"
    if not enabled:
        return "off"
    return "old" if moment >= bot_schedule.session_end(bot_schedule.next_session(day)) else "now"


def settings_changed(used, settings) -> bool:
    """Whether the settings were edited after the last result was made with `used` (the worker's engine_settings)."""
    if not used:
        return False
    return (Decimal(str(used["per"])), 1 - Decimal(str(used["stop"])), used["mult"], used["kodex"], sorted(used["excluded"])) != (
        settings["per_stock"], settings["stop_loss"], settings["cash_level"], settings["use_kodex"],
        sorted(item["code"] for item in settings["excluded"]))


def cards(day, stop_loss, holdings, actions, kodex, fills=None) -> list[dict]:
    """fills is given only for the manual account: what the user already typed in is taken off the to-do."""
    held = {_key(h): h for h in holdings}
    if kodex and kodex["quantity"]:
        held[KODEX, "long"] = {"stock_code": KODEX, "name": "KODEX 200", "quantity": kodex["quantity"], "value": kodex["value"],
                       "weight_pct": kodex["weight_pct"]}
    todo = {}
    for action in actions:
        todo.setdefault(_key(action), []).append(action)
    out = []
    for key in dict.fromkeys([*todo, *held]):
        card = _card(*key, day, stop_loss, held.get(key), todo.get(key, []), fills)
        if card:
            out.append(card)
    return sorted(out, key=lambda card: ORDER.index(card["signal"]))


def _key(row):
    return row["stock_code"], row.get("part", "long")


def _card(code, part, day, stop_loss, held, actions, fills):
    on = _date(bot_schedule.next_session(day)) if day else ""
    act = next((a for a in actions if a["side"] != "skip"), None)
    blocked = [_sentence(a["reason"]) for a in actions if a["side"] == "skip"]
    signal, left, why = "hold", None, []
    if act:
        done = sum(f["quantity"] for f in fills or () if f["stock_code"] == code and f["side"] == act["side"]
                   and f["trade_date"] > day)
        left = act["quantity"] - done
        if fills is not None and act["side"] == "sell":
            left = min(left, held["quantity"] if held else 0)
        # The engine never adds to a stock it holds, so a purchase typed in for an earlier day settles this one.
        already = act["side"] == "buy" and code != KODEX and held and held.get("bought_on") and held["bought_on"] <= day
        if left > 0 and not already:
            signal = act["side"]
            why = [_sentence(act["reason"]), *_how(on, signal, left, part, act.get("limit_price"), held)]
        if done:
            why.append(f"할 일 {act['quantity']}주 가운데 {done}주를 적었습니다.")
    elif held and held.get("sell_reason"):
        signal, left = "sell", held["quantity"]
        why = [_sentence(held["sell_reason"]), *(blocked or [f"{on} 시가에 {left}주를 팝니다."])]
    if signal == "hold":
        if not held:
            if act or not blocked:
                return None            # Everything on the list was done and nothing is left to watch.
            signal, why = "skip", blocked
        else:
            left = None
            why = _why_hold(day, held, part) + why + [f"더 사지 않는 이유: {text}" for text in blocked]
    first = held or actions[0]
    return {
        "signal": signal, "stock_code": code, "part": part, "name": first["name"], "quantity": left,
        "price": act["price"] if act else actions[0]["price"] if actions else None,
        "limit_price": act.get("limit_price") if act and signal == "buy" else None,
        "why": why, "exit": _exit(signal, held, code, part, day, stop_loss), "can_log_buy": bool(act and act["side"] == "buy"),
        "holding": held and _facts(held),
    }


def _how(on, signal, quantity, part, limit, held):
    """How to carry out the to-do, in the words a person placing the order needs."""
    if signal == "buy" and limit is not None:
        order = f"{on}에 지정가 {limit:,.0f}원으로 {quantity}주 매수를 겁니다."
        if part == "quick":
            return [order, "그날만 유효합니다. 안 사지면 사지 않고 넘어갑니다."]
        return [order, "장 끝까지 안 사지면 종가에 삽니다."]
    more = " 더" if signal == "buy" and held else ""
    return [f"{on} 시가에 {quantity}주를{more} {'삽니다' if signal == 'buy' else '팝니다'}."]


def _date(day):
    return f"{day.month}월 {day.day}일"


def _sentence(text):
    return text if text.endswith(".") else text + "."


def _facts(held):
    price, stop = held.get("price"), held.get("stop_price")
    gap = price - stop if price and stop else None
    keys = ("quantity", "bought_on", "buy_price", "price", "value", "return_pct", "weight_pct", "stop_price", "top_pct",
            "held_days", "note")
    return {k: held.get(k) for k in keys} | {
        "to_stop": gap, "to_stop_pct": None if gap is None else (gap / price * 100).quantize(Decimal("0.01"))}


def _why_hold(day, held, part):
    if part == "quick":
        return ["단타로 산 종목이라 팔 날까지 들고 있습니다."]
    if held["stock_code"] == KODEX:
        return ["종목을 사고 남은 투자금을 넣어 둔 ETF입니다."]
    if not held.get("held_days"):
        return ["적은 체결로 새로 들어온 종목입니다. 점수와 보유일은 다음 계산부터 나옵니다."]
    return [f"{_date(day)} 종가로 보면 팔 조건에 걸리지 않아 계속 들고 있습니다."]


def _percent(value):
    return f"{value.quantize(Decimal('0.1')).normalize():f}%"


def _quick_exit(day, held):
    if held:
        sell_on = held["bought_on"]
        for _ in range(QUICK_DAYS):
            sell_on = bot_schedule.next_session(sell_on)
        # A sale that was not possible that morning moves to the next one.
        when = f"산 날부터 5거래일 뒤인 {_date(max(sell_on, bot_schedule.next_session(day)))} 시가에 팝니다."
    else:
        when = "사지면 산 날부터 5거래일 뒤 시가에 팝니다."
    return f"{when} 투자 한도가 줄면 더 일찍 팔 수 있습니다. 손절 가격은 없습니다."


def _exit(signal, held, code, part, day, stop_loss):
    """When the stock will be sold. A stock already being sold or not bought has nothing to add."""
    if signal in ("sell", "skip"):
        return None
    if part == "quick":
        return _quick_exit(day, held)
    if code == KODEX:
        return "투자할 수 있는 한도가 줄거나 종목을 살 돈이 모자라면 팝니다. 손절 가격은 따로 없습니다."
    if held and held.get("stop_price"):
        below = _percent((1 - held["stop_price"] / held["buy_price"]) * 100)
        stop = f"{held['stop_price']:,.0f}원(산 값보다 {below} 아래)까지 내리면 손절합니다."
    else:
        stop = f"산 값보다 {_percent(stop_loss * 100)} 내리면 손절합니다."
    if held and (held.get("held_days") or 0) >= LONG_HOLD:
        return f"{stop} 점수가 상위 10% 밖으로 밀리면 팔고, 늦어도 60일째에는 팝니다."
    return (f"{stop} 5일째부터는 점수가 상위 10% 밖으로 밀리면 다음 거래일에 팝니다. "
            "20일째에는 팔되 점수가 상위 5% 안이면 길게는 60일째까지 더 들고 갑니다.")
