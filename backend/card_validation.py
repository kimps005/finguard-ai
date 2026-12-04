"""Validate AI-proposed 2-week price levels against numbered materials; replace failures locally."""

import logging
import re
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal

from pydantic import BaseModel

from backend.chart_levels import Fact, round_to_tick, tick_size
from backend.citations import (
    RECEIPT, TAG, definitive_order, grounded_order, unlisted_number, with_rounded as _with_rounded,
)
from backend.stock_analysis import cited_sentences

logger = logging.getLogger(__name__)
# Which rule refused an AI level, one INFO line each. Uvicorn configures only its own loggers, so without
# this handler the lines would be dropped (the same arrangement as finguard.timing).
logger.setLevel(logging.INFO)
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s [card] %(message)s"))
    logger.addHandler(_handler)

LEVELS = ("low", "high")
LEVEL_NAMES = {"low": "매수가", "high": "매도가"}
# A sell price must cite one of these resistances above the current price.
RESISTANCE_LABELS = frozenset({"스윙 고점", "매물대", "5일선", "20일선", "60일선"})
# Reach of a sell price within 10 sessions, in ATR14 above the current price.
SELL_REACH = (Decimal(1), Decimal(3))
# Farthest a level may sit from the current price, and from the P-n it cites, in ATR14.
CURRENT_REACH, ANCHOR_REACH = Decimal(4), Decimal(2)
# A buy price this far from its P-n (the larger of ATR14 and this share of the current price) must cite news or a filing.
BUY_PLAIN_SHARE = Decimal("0.03")
ATR_WARNING = "변동성 자료 부족으로 기본 계산을 사용했습니다."
# The daily-bar lookup failed outright, as opposed to a listing too young for a range (ATR_WARNING).
BARS_FAILED_WARNING = "시세(일봉) 조회 실패로 기본 계산을 사용했습니다."
AI_UNAVAILABLE_WARNING = "AI 분석을 사용할 수 없어 기본 계산을 사용했습니다."
# Length limits live in the validator, not the schema: one overlong field must not discard the whole card.
MAX_REASON, MAX_SUMMARY, MAX_RISK, MAX_RISKS = 200, 400, 120, 3


class LevelProposal(BaseModel):
    price: str
    basis: list[str]
    reason: str


class Risk(BaseModel):
    text: str
    basis: list[str]


class CardAnalysis(BaseModel):
    low: LevelProposal
    high: LevelProposal
    summary: str
    risks: list[Risk]
    citations: list[str]
    # Defaults keep a card whose verdict is missing or malformed; card_verdict replaces it with the local call.
    verdict: str = ""
    verdict_reason: str = ""


@dataclass
class Materials:
    facts: list[Fact]
    news: dict[str, dict]
    docs: dict[str, dict]
    current: Decimal
    atr: Decimal | None
    asset_type: str = "STOCK"
    extra_numbers: set[Decimal] = field(default_factory=set)
    # The daily-bar lookup failed, so there is no range or ATR to check AI levels against.
    bars_failed: bool = False
    # Only for the rejection log: which stock a refused level belongs to.
    code: str = ""


def parse_price(text: str) -> Decimal | None:
    cleaned = re.sub(r"\s+", "", text.replace(",", ""))
    if cleaned.endswith("원"):
        cleaned = cleaned[:-1]
    return Decimal(cleaned) if re.fullmatch(r"[1-9][0-9]*", cleaned) else None


def _known_tags(m: Materials) -> set[str]:
    return {f.id for f in m.facts} | set(m.news) | set(m.docs)


def _text_ok(text: str, m: Materials, allowed: set[Decimal], basis=()) -> bool:
    tags = TAG.findall(text)
    if RECEIPT.search(text) or any(tag not in _known_tags(m) for tag in tags):
        return False
    if definitive_order(text) and not grounded_order(text, [*tags, *basis]):
        return False
    return unlisted_number(text, allowed, (m.current,)) is None


def _distance(price: Decimal, fact: Fact) -> Decimal:
    ends = (fact.value, fact.upper if fact.upper is not None else fact.value)
    return max(min(ends) - price, price - max(ends), Decimal(0))


def _top(fact: Fact) -> Decimal:
    return fact.upper if fact.upper is not None else fact.value


def _cites_events(reason: str, m: Materials) -> bool:
    known = _known_tags(m)
    return any(t.startswith(("NEWS-", "DOC-")) and t in known for t in TAG.findall(reason))


def _tick_inward(bound: Decimal, asset_type: str, *, up: bool) -> Decimal:
    """round_to_tick, stepped one tick back when it crossed the bound, so the price stays inside."""
    price = round_to_tick(bound, asset_type)
    if up and price < bound:
        price += tick_size(price, asset_type)
    elif not up and price > bound:
        price -= tick_size(price, asset_type)
    return price


def price_limits(m: Materials) -> dict[str, Decimal] | None:
    """The distance rules of _level_check as tick-aligned prices and gaps, worked out from ATR14 and the
    current price, so the analyst reads its limits instead of computing them. Bounds round inward."""
    if m.atr is None:
        return None
    atr, current, kind = m.atr, m.current, m.asset_type
    tick = tick_size(current, kind)

    def gap(value):
        return (value / tick).to_integral_value(ROUND_FLOOR) * tick

    low_reach, high_reach = (current + atr * k for k in SELL_REACH)
    return {
        "price_min": max(_tick_inward(current - CURRENT_REACH * atr, kind, up=True), tick_size(Decimal(1), kind)),
        "price_max": _tick_inward(current + CURRENT_REACH * atr, kind, up=False),
        "sell_reach_min": _tick_inward(low_reach, kind, up=True),
        "sell_reach_max": _tick_inward(high_reach, kind, up=False),
        "anchor_gap_max": gap(ANCHOR_REACH * atr),
        "buy_plain_gap_max": gap(max(atr, current * BUY_PLAIN_SHARE)),
    }


def _level_check(name: str, p: LevelProposal, m: Materials, allowed: set[Decimal]) -> Decimal | str:
    """The tick-rounded price, or the name of the first rule it breaks."""
    parsed = parse_price(p.price)
    if parsed is None:
        return "price"
    if len(p.reason) > MAX_REASON:
        return "reason_length"
    price = round_to_tick(parsed, m.asset_type)
    atr = m.atr
    if abs(price - m.current) > CURRENT_REACH * atr:
        return "current_4atr"
    if any(t not in _known_tags(m) for t in p.basis):
        return "unknown_tag"
    facts = {f.id: f for f in m.facts}
    anchors = [facts[t] for t in p.basis if t.startswith("P-") and t in facts]
    if name == "high":  # the sell price stands on a resistance above the current price
        anchors = [f for f in anchors if f.label in RESISTANCE_LABELS and _top(f) > m.current]
    if not anchors:
        return "no_anchor"
    gap = min(_distance(price, f) for f in anchors)
    if gap > ANCHOR_REACH * atr:
        return "anchor_2atr"
    if name == "high":
        low, high = (m.current + atr * k for k in SELL_REACH)
        stretched = gap > atr or not low <= price <= high
    else:
        stretched = gap > max(atr, m.current * BUY_PLAIN_SHARE)
    if stretched and not _cites_events(p.reason, m):
        return "uncited_stretch"
    if not _text_ok(p.reason, m, allowed | _with_rounded({parsed, price}), p.basis):
        return "text"
    return price


def _level_ok(name: str, p: LevelProposal, m: Materials, allowed: set[Decimal]) -> Decimal | None:
    outcome = _level_check(name, p, m, allowed)
    if isinstance(outcome, str):
        # The rule only: the model's reason may quote news or filings and stays out of the log.
        logger.info("Card level rejected (%s %s: %s)", m.code, name, outcome)
        return None
    return outcome


def _order_ok(prices: dict[str, Decimal], current: Decimal) -> bool:
    return prices["low"] < current < prices["high"]


def validate_card(analysis: CardAnalysis | None, materials: Materials, local: dict[str, dict]) -> dict:
    m = materials
    result = {"levels": {}, "summary": "", "risks": [], "news": [], "docs": [], "warnings": []}

    def use_local(name):
        result["levels"][name] = {"price": local[name]["price"], "reason": local[name]["reason"],
                                  "basis": [], "source": "local"}

    if m.bars_failed:  # the cause the user can act on, whether or not the analyst answered
        for name in LEVELS:
            use_local(name)
        result["warnings"].append(BARS_FAILED_WARNING)
        return result
    if analysis is None:
        for name in LEVELS:
            use_local(name)
        result["warnings"].append(AI_UNAVAILABLE_WARNING)
        return result
    if m.atr is None:
        for name in LEVELS:
            use_local(name)
        result["warnings"].append(ATR_WARNING)
        return result

    base_allowed = _with_rounded([v for f in m.facts for v in (f.value, f.upper) if v is not None])
    base_allowed |= _with_rounded(m.extra_numbers)
    known = _known_tags(m)
    cited: set[str] = set()
    for name in LEVELS:
        p = getattr(analysis, name)
        price = _level_ok(name, p, m, base_allowed)
        if price is None:
            use_local(name)
            result["warnings"].append(f"AI {LEVEL_NAMES[name]} 검증 실패로 기본 계산을 사용했습니다.")
        else:
            result["levels"][name] = {"price": price, "reason": p.reason, "basis": list(p.basis), "source": "ai"}
            cited |= set(TAG.findall(p.reason)) | {t for t in p.basis if t in known}

    if not _order_ok({n: result["levels"][n]["price"] for n in LEVELS}, m.current):
        for name in LEVELS:
            use_local(name)
        result["warnings"].append("AI 가격 순서 검증 실패로 기본 계산을 사용했습니다.")
        cited = set()

    allowed = base_allowed | _with_rounded({v["price"] for v in result["levels"].values()})
    kept = []
    for sentence in cited_sentences(analysis.summary):
        if not _text_ok(sentence, m, allowed):
            continue
        if len(" ".join([*kept, sentence])) > MAX_SUMMARY:
            break  # cut at the last whole sentence that fits
        kept.append(sentence)
    result["summary"] = " ".join(kept)
    cited |= set(TAG.findall(result["summary"]))
    for risk in analysis.risks:
        if len(result["risks"]) == MAX_RISKS:
            break
        if (len(risk.text) <= MAX_RISK and _text_ok(risk.text, m, allowed, risk.basis)
                and all(t in known for t in risk.basis)):
            result["risks"].append({"text": risk.text, "basis": list(risk.basis)})
            cited |= set(TAG.findall(risk.text)) | set(risk.basis)

    def order(alias):
        return int(alias.rsplit("-", 1)[1])

    result["news"] = [{"alias": a, "title": row["title"], "link": row["link"]}
                      for a, row in sorted(m.news.items(), key=lambda kv: order(kv[0])) if a in cited]
    result["docs"] = [{"alias": a, "title": row["title"], "receipt": row["receipt"]}
                      for a, row in sorted(m.docs.items(), key=lambda kv: order(kv[0])) if a in cited]
    return result


def text_checker(materials: Materials, levels: dict[str, dict]):
    """(known tags, check) for card text outside the levels, such as the verdict reason: the summary's rules."""
    m = materials
    allowed = (_with_rounded([v for f in m.facts for v in (f.value, f.upper) if v is not None])
               | _with_rounded(m.extra_numbers) | _with_rounded({level["price"] for level in levels.values()}))
    return _known_tags(m), lambda text: _text_ok(text, m, allowed)
