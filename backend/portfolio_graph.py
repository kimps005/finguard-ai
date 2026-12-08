"""Request-scoped LangGraph portfolio diagnosis."""

import asyncio
from dataclasses import asdict
from datetime import date
from decimal import Decimal
import logging
import operator
import re
from typing import Annotated, Literal, NotRequired, TypedDict

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, Send

from backend import evidence, fundamentals, llm, metrics, stock_analysis
from backend.broker import Balance
from backend.citations import AliasBook, mask_receipts
from backend.conversation import BUDGET, Turn, resolve
from backend.evidence import EvidenceBundle, StockEvidence, account_numbers
from backend.finance_calc import calculate_scorecard, simulate_purchase
from backend.news_body import BodyReader
from backend.portfolio_market import MarketData, ScoreInputs
from backend.report import account_view, diagnosis_report, grounded_report, quote_parts
from backend.stock_master import match_labels, mentioned_stocks
from backend.timing import timed


logger = logging.getLogger(__name__)
MAX_TARGETS = 3
# A slow stock_master lookup falls back to the held names instead of delaying the answer.
MENTION_TIMEOUT = 3


class Query(TypedDict):
    user_query: str
    # The stock whose price card is on screen; it is answered about even when not held.
    selected_stock_code: NotRequired[str | None]
    # The last turns of the same conversation (backend.conversation); empty for a fresh one.
    history: NotRequired[list[Turn]]


class PortfolioState(Query, total=False):
    # Public: streamed to the client in the final "done" event (main.PUBLIC_FIELDS).
    intent_type: Literal["fast_lookup", "deep_diagnosis", "simulation"]
    account_summary: dict
    holdings: list[dict]
    quant_scorecards: dict[str, dict]
    macro_context: dict | None
    verified_stock_results: list[dict]  # No reducer: the guardrail writes it once, so it never accumulates.
    guardrail_warnings: list[str]
    simulation_result: dict | None
    final_report: str
    followup: bool  # The question continued the previous turns instead of starting a new topic.
    # Internal: typed inputs shared between nodes, never serialized to the client.
    stock_analysis_results: Annotated[list[dict], operator.add]  # Fan-out buffer, one entry per worker.
    balance: Balance
    as_of: date
    score_inputs: dict[str, ScoreInputs]
    mentioned_codes: list[str]
    carried_codes: list[str]  # Stocks of the previous turn, when this question is a follow-up
    carried_budget: str | None  # The previous simulation's budget as typed, e.g. "20%"
    history_questions: list[str]  # Previous questions, oldest first, for the answer model
    collect_deadline: float  # event-loop time by which the market phase and the workers end together
    stock_evidence: Annotated[list[StockEvidence], operator.add]  # Fan-out buffer, one entry per worker.
    evidence: EvidenceBundle


async def router_node(state):
    found = resolve(state["user_query"], state.get("history") or [])
    return {"intent_type": found.intent, "followup": found.followup, "carried_codes": found.carried_codes,
            "carried_budget": found.carried_budget, "history_questions": found.history_questions,
            "verified_stock_results": [], "guardrail_warnings": [],
            "quant_scorecards": {}, "macro_context": None, "simulation_result": None}


def target_codes(state) -> list[str]:
    """The stocks the question names; else the previous turn's; else the selected one; else the heaviest STOCK holdings, at most three.

    A question about the whole account uses the heaviest holdings even when a stock is selected.
    Score inputs are not required: a stock the account does not hold has none, and price_card
    decides held or not on its own.
    """
    query = re.sub(r"\s+", "", state["user_query"])
    selected = state.get("selected_stock_code")
    if mentioned := state.get("mentioned_codes", []):
        codes = mentioned
    elif carried := state.get("carried_codes"):
        codes = carried
    elif selected and not re.search(r"내계좌|포트폴리오|보유종목", query):
        codes = [selected]
    else:
        stocks = [h for h in state["holdings"] if h["asset_type"] == "STOCK"]
        codes = [h["stock_code"] for h in sorted(stocks, key=lambda h: (-h["weight"], h["stock_code"]))]
    return list(dict.fromkeys(codes))[:MAX_TARGETS]


async def find_mentions(query, holdings, deadline=None) -> list[str]:
    """Codes the question names, from stock_master and the account's own labels."""
    try:
        limit = MENTION_TIMEOUT if deadline is None else min(MENTION_TIMEOUT, evidence.remaining(deadline) / 2)
        async with asyncio.timeout(limit):
            stocks = await mentioned_stocks(query)
    except Exception as exc:  # The account's own labels still find held stocks.
        logger.warning("Mentioned stock lookup failed (%s)", type(exc).__name__)
        stocks = []
    labels = [(label, h["stock_code"]) for h in holdings for label in (h["stock_code"], h["name"])]
    labels += [(label, s.stock_code) for s in stocks for label in (s.stock_code, s.corp_name)]
    return match_labels(query, labels)


def route_to_stock_workers(state: PortfolioState) -> str | list[Send]:
    codes = target_codes(state)
    if not codes:
        return "synthesizer_node"
    names = {h["stock_code"]: h["name"] for h in state["holdings"]}
    bodies = BodyReader(len(codes))  # one question's article reads, shared by its workers
    return [Send("stock_worker", {"stock_code": code, "name": names.get(code), "state": state, "bodies": bodies})
            for code in codes]


def worker_row(part: StockEvidence) -> dict:
    """A worker row: the card, plus the filings the local report links. A finished card keeps its own numbering."""
    band = part.card and part.card["band"]
    warnings = [] if band else [f"{part.name} 가격 카드를 만들 수 없어 카드 없이 답변합니다."]
    if band and band["disclosures"]:
        docs = [(doc["alias"], doc["title"], doc["receipt"]) for doc in band["disclosures"]]
    else:
        book = AliasBook()
        docs = [(book.alias(row["rcept_no"]), mask_receipts(row["report_nm"]), row["rcept_no"]) for row in part.chunks]
    row = {"stock_code": part.code, "card": band, "doc_map": {alias: receipt for alias, _, receipt in docs},
           "disclosures": [{"source": alias, "title": title, "text": ""}
                           for alias, title in {alias: title for alias, title, _ in docs}.items()],
           "news": [{key: article.get(key) for key in ("alias", "title", "link")}
                    for article in (band["news"] if band else [])]}
    return row | {"warnings": warnings} if warnings else row


async def simulation(query, balance, market, deadline, carried_codes=(), carried_budget=None):
    labels = {label: h.stock_code for h in balance.holdings for label in (h.stock_code, h.name) if label}
    pattern = "|".join(map(re.escape, sorted(labels, key=len, reverse=True)))
    codes = {labels[m[0]] for m in re.finditer(pattern, query)} if pattern else set()
    if not codes:
        # A follow-up that names no stock continues with the previous turn's, when exactly one is held.
        codes = {code for code in carried_codes if code in labels.values()}
    if len(codes) != 1:
        return {"message": "시뮬레이션할 보유 종목명 또는 종목코드 한 개를 지정해 주세요."}
    holding = next(h for h in balance.holdings if h.stock_code in codes)
    budgets = BUDGET.findall(query)
    if not budgets and carried_budget:
        budgets = BUDGET.findall(carried_budget)
    if len(budgets) != 1:
        return {"message": "사용할 주문 가능 현금의 비율(%) 또는 투자 금액(원)을 한 개 지정해 주세요."}
    value, unit = budgets[0]
    amount = Decimal(value.replace(",", ""))
    if unit in ("%", "퍼센트"):
        kwargs = {"ratio": amount / 100}
    else:
        kwargs = {"amount": amount * {"원": 1, "만원": 10000, "억원": 100000000}[unit]}
    try:
        # A third of what is left: the workers still need the rest.
        async with asyncio.timeout(evidence.remaining(deadline) / 3):
            cash = await market.orderable_cash(holding)
    except Exception as exc:  # a broker failure ends the simulation, never the whole answer
        if not isinstance(exc, TimeoutError):
            logger.warning("Orderable cash lookup failed (%s)", type(exc).__name__)
        return {"message": evidence.CASH_UNAVAILABLE}
    try:
        result = simulate_purchase(holding, balance, cash, **kwargs)
    except ValueError:
        return {"message": "투자 금액은 0원 이상이며 주문 가능 현금 이내여야 합니다."}
    return {"stock_code": holding.stock_code, "orderable_cash": cash, **asdict(result)}


def build_graph(market: MarketData):
    async def fast_quote_node(state):
        return account_view(await market.broker.get_balance())

    async def market_data_node(state):
        # collect() stops its optional sources early; only a balance that never arrives reaches this limit.
        deadline = evidence.loop_time() + evidence.COLLECT_SECONDS
        with timed("chat.market_data"):
            async with asyncio.timeout_at(deadline):
                balance, on, macro, inputs, warnings = await market.collect()
        view = account_view(balance)
        # Public rows carry the mapping the score inputs were collected with. A holding without
        # inputs keeps the broker's mapping; fan-out skips it because it has no score_inputs.
        for row in view["holdings"]:
            if entry := inputs.get(row["stock_code"]):
                row.update(asset_type=entry.stock.asset_type, corp_code=entry.stock.corp_code)
        mentioned = await find_mentions(state["user_query"], view["holdings"], deadline)
        return {**view, "collect_deadline": deadline, "mentioned_codes": mentioned, "balance": balance, "as_of": on,
                "macro_context": macro, "score_inputs": inputs,
                "guardrail_warnings": state["guardrail_warnings"] + warnings}

    async def quant_scorecard_node(state):
        cards = {}
        for holding in state["balance"].holdings:
            inputs = state["score_inputs"].get(holding.stock_code)
            if inputs is None:
                # Mapped in stock_master but a required input (five-day flow) failed.
                cards[holding.stock_code] = {"status": "unavailable" if holding.asset_type else "unmapped"}
                continue
            cards[holding.stock_code] = calculate_scorecard(
                inputs.stock, holding, inputs.flow, as_of=state["as_of"], reports=inputs.reports,
                bars=inputs.bars, releases=inputs.releases, overhang_events=inputs.events)
        # The price card screens show the same earnings and overhang scores (backend.fundamentals).
        await fundamentals.remember(market.broker, state["as_of"], cards)
        result = None
        if state["intent_type"] == "simulation":
            result = await simulation(
                state["user_query"], state["balance"], market, state["collect_deadline"],
                state.get("carried_codes", ()), state.get("carried_budget"))
        return {"quant_scorecards": cards, "simulation_result": result}

    def fan_out_node(state) -> Command[Literal["stock_worker", "synthesizer_node"]]:
        return Command(goto=route_to_stock_workers(state))

    async def stock_worker(job):
        state = job["state"]
        with timed("chat.worker", code=job["stock_code"]):
            # Only the card's first update is read: chat never waits for, or starts, the analyst.
            part = await evidence.collect_stock(
                market, state, job["stock_code"], state["user_query"], state["collect_deadline"], job["bodies"])
        return {"stock_analysis_results": [worker_row(part)], "stock_evidence": [part]}

    async def guardrail_node(state):
        # Cards were validated when built; record them once and surface their warnings.
        rows = state["stock_analysis_results"]
        warnings = list(state["guardrail_warnings"])
        for row in rows:
            warnings += row.get("warnings", [])
            if band := row.get("card"):
                warnings += [f"{band['name']} 가격 카드: {warning}" for warning in band["warnings"]]
        return {"verified_stock_results": rows, "guardrail_warnings": list(dict.fromkeys(warnings))}

    async def synthesizer_node(state):
        write = get_stream_writer()
        warnings = list(state["guardrail_warnings"])
        collected = {}
        if state["intent_type"] == "fast_lookup":
            parts = list(quote_parts(state))
        else:
            collected = {"evidence": evidence.bundle(market, state, state.get("stock_evidence", []))}
            report = None
            if state["holdings"] or state["verified_stock_results"]:
                try:
                    with timed("chat.answer"):
                        checked = await stock_analysis.grounded_answer(
                            state | collected, account_numbers(market.broker))
                    warnings.extend(checked.warnings)
                    metrics.answer(kept=sum(len(getattr(checked.answer, section)) for section in stock_analysis.SECTIONS),
                                   dropped=checked.dropped)
                    if not checked.answer.conclusion:
                        raise llm.LLMUnavailable("No conclusion passed the checks", reason="응답 검증 실패")
                    report = grounded_report(state | collected, checked)
                except llm.LLMUnavailable as exc:
                    metrics.answer(local_reason=exc.reason)
                    warnings.append(f"답변 모델을 사용할 수 없어 로컬 정량 리포트를 제공합니다. [{exc.reason}]")
                except Exception as exc:  # any other answer failure still ends with the local report
                    logger.warning("Answer failed, using local report (%s)", type(exc).__name__)
                    metrics.answer(local_reason="응답 처리 오류")
                    warnings.append("답변 모델을 사용할 수 없어 로컬 정량 리포트를 제공합니다. [응답 처리 오류]")
            parts = [report or diagnosis_report(state | collected)]
        for part in parts:
            write({"text": part})
        return {"final_report": "".join(parts), "guardrail_warnings": warnings, **collected}

    # Only the query and the selected code cross the request boundary. No checkpointer retains reducer channels.
    graph = StateGraph(PortfolioState, input_schema=Query)
    for node in (router_node, fast_quote_node, market_data_node, quant_scorecard_node,
                 fan_out_node, stock_worker, guardrail_node, synthesizer_node):
        graph.add_node(node.__name__, node)
    graph.add_edge(START, "router_node")
    graph.add_conditional_edges("router_node", lambda s: s["intent_type"], {
        "fast_lookup": "fast_quote_node", "deep_diagnosis": "market_data_node",
        "simulation": "market_data_node"})
    graph.add_edge("fast_quote_node", "synthesizer_node")
    graph.add_edge("market_data_node", "quant_scorecard_node")
    graph.add_edge("quant_scorecard_node", "fan_out_node")
    graph.add_edge("stock_worker", "guardrail_node")
    graph.add_edge("guardrail_node", "synthesizer_node")
    graph.add_edge("synthesizer_node", END)
    return graph.compile()
