"""Module 3. Pure calculations on a single portfolio snapshot, with no external I/O."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Context, Decimal, ROUND_DOWN, ROUND_HALF_UP, localcontext
import re

from backend.broker import Balance, DailyBar, FiveDayFlow, Holding
from backend.sync_stock_master import Stock


ZERO = Decimal(0)
HUNDRED = Decimal(100)
# Preserve intermediate digits (including products of two BIGINT-sized inputs).
CALC_CONTEXT = Context(prec=64, rounding=ROUND_HALF_UP)


def _decimal(value: Decimal | int | str) -> Decimal:
    if isinstance(value, str):
        value = value.strip().replace(",", "")
    elif type(value) not in (Decimal, int):
        raise TypeError("Expected Decimal, an integer or a decimal string")
    result = Decimal(value)
    if not result.is_finite():
        raise ValueError("Expected a finite number")
    return result


def _nonnegative(value: Decimal | int) -> Decimal:
    result = _decimal(value)
    if result < ZERO:
        raise ValueError("Expected a nonnegative amount")
    return result


def trailing_multiples(current_price: Decimal, listed_shares: Decimal | int,
                       quarterly_net_income: Sequence[Decimal], total_equity: Decimal
                       ) -> tuple[Decimal | None, Decimal | None]:
    """Return PER and PBR. Supply four consecutive, non-cumulative quarterly profits."""
    with localcontext(CALC_CONTEXT):
        shares = _nonnegative(listed_shares)
        cap = _nonnegative(current_price) * shares
        equity = _decimal(total_equity)
        ttm = (sum(map(_decimal, quarterly_net_income), ZERO)
               if len(quarterly_net_income) == 4 else ZERO)
        return (cap / ttm if shares and ttm > ZERO else None,
                cap / equity if shares and equity > ZERO else None)


# One issuer's fnlttSinglAcntAll responses keyed by the original request
# (business year, report code, fs_div). fs_div need not be repeated in the rows.
DartReports = Mapping[tuple[int, str, str], Mapping]
ANNUAL, THIRD = "11011", "11014"


@dataclass(frozen=True)
class Account:
    name: str
    ids: tuple[str, ...]
    korean: re.Pattern


OPERATING = Account("operating_profit", ("ifrs-full_ProfitLossFromOperatingActivities",
                    "dart_OperatingIncomeLoss"), re.compile(r"영업(?:이익|손실|손익)(?:\((?:이익|손실)\))?"))
REVENUE = Account("operating_revenue", ("ifrs-full_Revenue", "dart_OperatingRevenue"),
                  re.compile(r"영업수익(?:\(매출액\))?"))
NET = Account("net_income", ("ifrs-full_ProfitLoss",), re.compile(
    r"(?:당기|분기)순(?:이익|손실|손익)(?:\((?:순)?(?:이익|손실)\))?"))


def _statement_rows(reports, year, report_code, fs_div, corp_code):
    response = reports.get((year, report_code, fs_div))
    if response is None or response["status"] == "013":
        return ()
    if response["status"] != "000":
        raise ValueError(f"DART report unavailable (status {response['status']})")
    for row in response["list"]:
        if (str(row.get("bsns_year", year)) != str(year)
                or row.get("reprt_code", report_code) != report_code
                or row.get("fs_div", fs_div) != fs_div
                or row.get("corp_code", corp_code) != corp_code):
            raise ValueError("DART row does not match its issuer or reporting period")
    return response["list"]


def _account_amount(rows, account, field):
    """Choose an identified line first. Conflicting equally ranked lines are ambiguous."""
    matches = {}
    for row in rows:
        if row.get("sj_div") not in ("IS", "CIS") or row.get(field) in (None, "", "-"):
            continue
        if row.get("account_id") in account.ids:
            rank = 0
        elif account.korean.fullmatch("".join(row.get("account_nm", "").split())):
            rank = 1
        else:
            continue
        matches.setdefault(rank, set()).add(_decimal(row[field]))
    if matches:
        values = matches[min(matches)]
        if len(values) == 1:
            return next(iter(values))
    return None


@dataclass(frozen=True)
class QuarterComparison:
    """Q4 of fiscal_year against Q4 of the prior year (YoY). Standalone Q3 is reference only."""
    fiscal_year: int
    fs_div: str
    account: str | None
    q4: Decimal | None
    prior_q4: Decimal | None
    q3: Decimal | None = None


def _financial_sector(stock: Stock) -> bool:
    return (stock.induty_code or "").strip().removeprefix("K").startswith(("64", "65", "66"))


def _q4(annual, third, account):
    """Q4 = annual - Q3 cumulative, both from the same fs_div."""
    full = _account_amount(annual, account, "thstrm_amount")
    ytd = _account_amount(third, account, "thstrm_add_amount")
    return None if full is None or ytd is None else full - ytd


def fourth_quarter(stock: Stock, reports: DartReports, as_of: date) -> QuarterComparison | None:
    """Compare Q4 to the prior year's Q4 (same fs_div), falling back one fiscal year only on Q1 annual 013.

    Korean issuers often book one-off costs (bonuses, inventory write-downs) in Q4, so a
    sequential comparison with Q3 would penalise seasonality rather than a weaker business.
    """
    year = as_of.year - 1
    annual_statuses = {reports[year, ANNUAL, div]["status"] for div in ("CFS", "OFS")
                       if (year, ANNUAL, div) in reports}
    if as_of.month <= 3 and annual_statuses == {"013"}:
        year -= 1

    with localcontext(CALC_CONTEXT):
        for div in ("CFS", "OFS"):
            annual = _statement_rows(reports, year, ANNUAL, div, stock.corp_code)
            third = _statement_rows(reports, year, THIRD, div, stock.corp_code)
            if not annual or not third:
                continue
            prior_annual = _statement_rows(reports, year - 1, ANNUAL, div, stock.corp_code)
            prior_third = _statement_rows(reports, year - 1, THIRD, div, stock.corp_code)
            partial = QuarterComparison(year, div, None, None, None)
            for account in ((REVENUE, NET) if _financial_sector(stock) else (OPERATING,)):
                q4 = _q4(annual, third, account)
                if q4 is not None:
                    prior = _q4(prior_annual, prior_third, account)
                    q3 = _account_amount(third, account, "thstrm_amount")
                    comparison = QuarterComparison(year, div, account.name, q4, prior, q3)
                    if prior is not None:
                        return comparison
                    if partial.q4 is None:
                        partial = comparison
            return partial
    return None


def earnings_score(stock: Stock, comparison: QuarterComparison | None) -> int | None:
    if comparison is None or comparison.q4 is None or comparison.prior_q4 is None:
        return 15 if _financial_sector(stock) and comparison is not None else None
    current, previous = comparison.q4, comparison.prior_q4
    if current > ZERO and previous <= ZERO:
        return 20
    if current > previous:
        return 25 if current > ZERO else 10
    return 0


@dataclass(frozen=True)
class LockupRelease:
    isin_cd: str
    release_date: date
    shares: Decimal


# A convertible whose current price sits below 80% of its conversion price is unlikely to be
# converted soon, so it is left out of the overhang.
DEEP_OUT_OF_MONEY_RATIO = Decimal("0.8")
OVERHANG_DAYS = 30


def _positive(value) -> Decimal | None:
    if value is None:
        return None
    value = _nonnegative(value)
    return value or None


def effective_conversion(event: Mapping) -> tuple[Decimal, Decimal | None, str]:
    """(shares, price that decides exclusion, basis) for one CB/BW/EB row after refixing.

    The price is, in order: the latest adjustment filing's price ("adjusted"), the refixing floor
    the price may still fall to ("floor"), the published price ("original"). An adjustment filing
    that could not be read or matched ("uncertain") gives no price, so the bond is never excluded.
    A lower price buys more shares from the same bonds: the filing's adjusted share count, else
    floor(published shares x published price / adjusted price).
    """
    with localcontext(CALC_CONTEXT):
        shares = _nonnegative(event["convertible_shares"])
        original = _positive(event.get("conversion_price"))
        adjusted = _positive(event.get("adjusted_price"))
        if adjusted is not None:
            if event.get("adjusted_shares") is not None:
                shares = _nonnegative(event["adjusted_shares"])
            elif original is not None:
                shares = (shares * original / adjusted).to_integral_value(rounding=ROUND_DOWN)
        if event.get("adjustment_uncertain"):
            return shares, None, "uncertain"
        if adjusted is not None:
            return shares, adjusted, "adjusted"
        floor = _positive(event.get("refixing_floor_price"))
        if floor is not None and (original is None or floor < original):
            return shares, floor, "floor"
        return shares, original, "original"


def deep_out_of_money(event: Mapping, current_price: Decimal | None) -> bool:
    """True only when both prices are known and current < effective conversion price x 0.8."""
    _, price, _ = effective_conversion(event)
    if current_price is None or price is None:
        return False
    with localcontext(CALC_CONTEXT):
        return _nonnegative(current_price) < price * DEEP_OUT_OF_MONEY_RATIO


def in_overhang_window(event: Mapping, as_of: date) -> bool:
    """Decided by as_of, convertible within the next 30 days and not yet expired."""
    return (event["board_resolution_date"] <= as_of
            and (event.get("exercise_start_date") or date.min) <= as_of + timedelta(days=OVERHANG_DAYS)
            and (event.get("exercise_end_date") or date.max) >= as_of)


# Plain-language notes for report and evidence, one per overhang_basis value.
OVERHANG_BASIS_NOTES = {
    "adjusted": "오버행 산정 기준: 전환가액 조정 반영(조정 공시의 낮아진 전환가액과 늘어난 전환 주식 수로 계산)",
    "floor": "오버행 산정 기준: 리픽싱 하한 기준으로 보수 산정(주가가 더 내려가면 전환가액도 이 하한까지 "
             "낮아질 수 있어 하한으로 판단)",
    "uncertain": "오버행 산정 기준: 전환가액 조정 공시가 있으나 조정 정보가 불확실해 해당 전환 물량을 "
                 "제외하지 않고 포함",
}


def overhang_basis(stock: Stock, as_of: date, overhang_events: Sequence[Mapping]) -> tuple[str, ...]:
    """How the window's conversion prices were set: any of adjusted, floor, uncertain."""
    bases = {effective_conversion(row)[2] for row in overhang_events
             if row["corp_code"] == stock.corp_code and in_overhang_window(row, as_of)}
    return tuple(sorted(bases - {"original"}))


def overhang_safety(stock: Stock, as_of: date, releases: Sequence[LockupRelease],
                    overhang_events: Sequence[Mapping], current_price: Decimal | None = None
                    ) -> tuple[Decimal | None, int | None, Decimal | None]:
    """Use FSC releases through day 30 inclusive and outstanding issuer-level DB rows.

    Return (dilution %, points, excluded %). Only bonds convertible within the 30 days count, with
    refixed prices and share counts (effective_conversion). Those deep out of the money at
    current_price are excluded and reported separately; lockup releases always count.
    """
    with localcontext(CALC_CONTEXT):
        shares = _nonnegative(stock.listed_shares)
        if not shares:
            return None, None, None
        end = as_of + timedelta(days=OVERHANG_DAYS)
        locked = sum((_nonnegative(row.shares) for row in releases
                      if row.isin_cd == stock.isin_cd and as_of <= row.release_date <= end), ZERO)
        outstanding = [row for row in overhang_events
                       if row["corp_code"] == stock.corp_code and in_overhang_window(row, as_of)]
        convertible = excluded = ZERO
        for row in outstanding:
            if deep_out_of_money(row, current_price):
                excluded += effective_conversion(row)[0]
            else:
                convertible += effective_conversion(row)[0]
        pct = (locked + convertible) * HUNDRED / shares
        excluded_pct = excluded * HUNDRED / shares
        if pct == ZERO:
            return pct, 25, excluded_pct
        if pct < 3:
            return pct, 15, excluded_pct
        return pct, 5 if pct < 5 else 0, excluded_pct


def flow_score(flow: FiveDayFlow) -> int:
    """Slowing sales: last two sessions' combined daily mean exceeds the first three's."""
    if len(flow.days) != 5 or any(a.session >= b.session for a, b in zip(flow.days, flow.days[1:])):
        raise ValueError("Expected five confirmed sessions in chronological order")
    with localcontext(CALC_CONTEXT):
        foreign, institution = _decimal(flow.foreign_net_buy), _decimal(flow.institution_net_buy)
        if foreign > ZERO and institution > ZERO:
            return 25
        if foreign > ZERO or institution > ZERO:
            return 15
        daily = [_decimal(d.foreign_net_buy) + _decimal(d.institution_net_buy) for d in flow.days]
        early, recent = sum(daily[:3], ZERO), sum(daily[3:], ZERO)
        return 5 if early < ZERO and recent * 3 > early * 2 else 0


def momentum_score(current_price: Decimal, bars: Sequence[DailyBar]) -> int | None:
    """Use adjacent completed MA20 windows. Two consecutive below-MA readings score zero."""
    if len(bars) < 21:
        return None
    window = bars[-21:]
    if any(a.session >= b.session for a, b in zip(window, window[1:])):
        raise ValueError("Expected distinct bars in chronological order")
    with localcontext(CALC_CONTEXT):
        closes = [_nonnegative(bar.close) for bar in window]
        previous = sum(closes[:-1], ZERO) / 20
        current = sum(closes[1:], ZERO) / 20
        if previous == ZERO:
            return None
        if _nonnegative(current_price) <= current:
            return 0 if current_price < current and closes[-2] < previous else 10
        slope_pct = (current - previous) * HUNDRED / previous
        if abs(slope_pct) <= Decimal("0.05"):
            return 15
        return 25 if slope_pct > ZERO else 10


def calculate_scorecard(stock: Stock, holding: Holding, flow: FiveDayFlow, *, as_of: date,
                        reports: DartReports | None = None, bars: Sequence[DailyBar] = (),
                        releases: Sequence[LockupRelease] | None = None,
                        overhang_events: Sequence[Mapping] | None = None) -> dict:
    """Return the payload for quant_scorecards[stock_code]. Unknown inputs leave total unset."""
    if stock.stock_code != holding.stock_code:
        raise ValueError("Holding does not match stock_master")
    if stock.asset_type != "STOCK":
        return {"current_price": holding.current_price, "average_price": holding.average_price,
                "profit_loss_pct": holding.profit_loss_pct,
                "five_day_flow": {"as_of": flow.as_of, "foreign_net_buy": flow.foreign_net_buy,
                                  "institution_net_buy": flow.institution_net_buy}}

    fundamentals = fundamental_scores(stock, as_of=as_of, reports=reports, releases=releases,
                                      overhang_events=overhang_events, current_price=holding.current_price)
    scores = {"earnings": fundamentals["earnings"], "overhang": fundamentals["overhang"],
              "flow": flow_score(flow), "momentum": momentum_score(holding.current_price, bars)}
    return {"scores": scores, "total": sum(scores.values()) if None not in scores.values() else None,
            "earnings_comparison": fundamentals["earnings_comparison"], "dilution_pct": fundamentals["dilution_pct"],
            "excluded_dilution_pct": fundamentals["excluded_dilution_pct"],
            "overhang_basis": fundamentals["overhang_basis"]}


def fundamental_scores(stock: Stock, *, as_of: date, reports: DartReports | None = None,
                       releases: Sequence[LockupRelease] | None = None,
                       overhang_events: Sequence[Mapping] | None = None,
                       current_price: Decimal | None = None) -> dict:
    """The earnings and overhang part of the scorecard. The price card screen calls this too, so both
    paths score the same DART reports, lockup releases and overhang_events the same way."""
    quarter = fourth_quarter(stock, reports, as_of) if reports is not None else None
    known = releases is not None and overhang_events is not None
    dilution, safety, excluded = (
        overhang_safety(stock, as_of, releases, overhang_events, current_price)
        if known else (None, None, None))
    return {"earnings": earnings_score(stock, quarter), "overhang": safety,
            "earnings_comparison": quarter, "dilution_pct": dilution,
            "excluded_dilution_pct": excluded,
            "overhang_basis": overhang_basis(stock, as_of, overhang_events) if known else None}


@dataclass(frozen=True)
class PurchaseSimulation:
    buy_quantity: Decimal
    invested_amount: Decimal
    average_price: Decimal | None
    profit_loss_pct: Decimal | None
    profit_loss_change_pp: Decimal | None
    weight: Decimal | None
    weight_change: Decimal | None
    remaining_cash: Decimal


def simulate_purchase(holding: Holding, balance: Balance, orderable_cash: Decimal, *,
                      ratio: Decimal | None = None, amount: Decimal | None = None) -> PurchaseSimulation:
    """Fee-free purchase at the snapshot price. Ratio and portfolio weights are fractions.

    Supply orderable cash separately from balance.cash_deposit. Use broker book cost so
    a rounded average price cannot change the cost basis. Returns use percentage points.
    """
    with localcontext(CALC_CONTEXT):
        cash = _nonnegative(orderable_cash)
        if (ratio is None) == (amount is None):
            raise ValueError("Specify exactly one of ratio or amount")
        if ratio is not None:
            fraction = _nonnegative(ratio)
            if fraction > 1:
                raise ValueError("Investment ratio exceeds one")
            budget = cash * fraction
        else:
            budget = _nonnegative(amount)
        if budget > cash:
            raise ValueError("Investment amount exceeds orderable cash")
        price = _nonnegative(holding.current_price)
        if not price:
            raise ValueError("Purchase price must be positive")
        quantity, cost = _nonnegative(holding.quantity), _nonnegative(holding.purchase_amount)
        total = _nonnegative(balance.total_value) if balance.cash_deposit is not None else None
        buy = budget // price
        spent = buy * price
        new_quantity, new_cost = quantity + buy, cost + spent
        value = new_quantity * price
        profit = quantity * price - cost
        before_pct = profit * HUNDRED / cost if cost else None
        after_pct = profit * HUNDRED / new_cost if new_cost else None
        return PurchaseSimulation(
            buy, spent, new_cost / new_quantity if new_quantity else None, after_pct,
            after_pct - before_pct if before_pct is not None and after_pct is not None else None,
            value / total if total else None, spent / total if total else None, cash - spent,
        )
