"""Deterministic report text and account views built only from local, verified data.

These outputs must stay correct when every LLM is down: the synthesizer streams
diagnosis_report() with or without a cloud summary.
"""

from dataclasses import asdict
from decimal import Decimal, ROUND_HALF_UP
import re
from urllib.parse import quote, urlsplit

from backend.citations import TAG, AliasBook, mask_receipts
from backend.finance_calc import OVERHANG_BASIS_NOTES, deep_out_of_money, in_overhang_window
from backend.stock_analysis import ANSWER_HEADING, EVIDENCE_HEADING, WEB_LINK, plain_text


def account_view(balance):
    return {"account_summary": {"total_value": balance.total_value,
                                "cash_deposit": balance.cash_deposit,
                                "cash_weight": balance.cash_weight},
            "holdings": [asdict(h) for h in balance.holdings]}


def quote_parts(state):
    summary = state["account_summary"]
    if summary["cash_deposit"] is None:
        yield f"국내 주식 평가액 {summary['total_value']:,}원 · 예수금 조회 불가\n"
    else:
        yield (f"총 평가액 {summary['total_value']:,}원 · 예수금 {summary['cash_deposit']:,}원 "
               f"({summary['cash_weight']:.2%})\n")
    for h in state["holdings"]:
        yield (f"\n- {h['name']} ({h['stock_code']}) · {h['quantity']:,}주 · "
               f"현재가 {h['current_price']:,}원 · 평단가 {h['average_price']:,}원 · "
               f"수익률 {h['profit_loss_pct']}% · 비중 {h['weight']:.2%}")


def won(amount):
    return "자료 없음" if amount is None else f"{amount.to_integral_value(rounding=ROUND_HALF_UP):,}원"


def disclosure_link(alias, title, receipt):
    return f"[{alias}](https://dart.fss.or.kr/dsaf001/main.do?rcpNo={receipt}) · {' '.join(title.split())}"


def card_basis(band) -> str:
    """How the card's prices were made; a failed daily-bar lookup is named, not passed off as thin data."""
    if band.get("range_status") == "unavailable":
        return "기본 계산·시세(일봉) 조회 실패"
    return {"local": "기본 계산", "partial": "AI·기본 계산 혼합"}.get(band.get("ai_status"), "AI")


def card_line(band):
    levels = band["levels"]
    basis = card_basis(band)
    source = "" if basis == "AI" else f" ({basis})"
    return (f"{band['name']} 2주 가격 카드{source} · 현재가 {won(band['current_price'])}, "
            f"매수가 {won(levels['buy_zone']['price'])}, 매도가 {won(levels['sell_zone']['price'])}")


VERDICT_SOURCES = {"ai": "AI", "local": "기본 계산"}


def verdict_phrase(band):
    """The card's 매수·관망·매도 call as "종합 판정 관망(AI)"; empty for a card cached before verdicts existed.

    Only the word and its source: the reason stays on the card, like the level reasons.
    """
    verdict = band.get("verdict")
    if not verdict:
        return ""
    return f"종합 판정 {verdict['verdict']}({VERDICT_SOURCES.get(verdict.get('source'), '기본 계산')})"


def simulation_line(simulation, name=None):
    """The simulation evidence; `name` attributes it when the answer text may not name the stock."""
    stock = f"{name} · " if name else ""
    return (f"매수 시뮬레이션 · {stock}투자 금액 {won(simulation['invested_amount'])}, "
            f"매수 수량 {simulation['buy_quantity']:,}주, 예상 평단가 {won(simulation['average_price'])}")


def moving_average_20(inputs):
    if inputs is None or len(inputs.bars) < 20:
        return None
    return sum((bar.close for bar in inputs.bars[-20:]), Decimal(0)) / 20


def price_line(holding, ma20):
    line = f"{holding['name']} · 현재가 {won(holding['current_price'])}, 평단가 {won(holding['average_price'])}"
    return line if ma20 is None else f"{line}, 20일선 {won(ma20)}"


def dilution_line(name, dilution):
    return f"{name} · 오버행 희석률 {dilution:f}%"


def excluded_line(name, excluded):
    return f"{name} · 전환가액의 80% 미만이라 오버행에서 제외한 전환 물량 {excluded:f}%"


def score_line(name, card):
    scores = card["scores"]
    return (f"{name} · 수급 {scores['flow']}, 모멘텀 {scores['momentum']}, "
            f"실적 {scores['earnings']}, 오버행 {scores['overhang']}점 (합계 {card['total']}/100)")


SECTION_LABELS = {"facts": "확인된 사실", "other_views": "다른 가능성과 반대 근거",
                  "change_conditions": "판단이 바뀌는 조건"}
# The answer keeps what to read first; the rest sits under the evidence heading, folded on screen.
ANSWER_SECTIONS = ("change_conditions",)
EVIDENCE_SECTIONS = ("facts", "other_views")
SOURCES_LABEL = "**인용 자료**"
KIND_MARKS = {"fact": "", "judgement": " (판단)", "concept": " (일반 개념)"}
MAX_TITLE = 300
HOST = re.compile(r"(?=.{4,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?[.])+[A-Za-z][A-Za-z0-9-]+(?::[0-9]{1,5})?")
FILING_LINK = re.compile(r"https://dart\.fss\.or\.kr/dsaf001/main\.do\?rcpNo=[0-9]{14}")


def safe_link(item):
    """A filing's DART page or a plain http(s) article address; None for anything else."""
    link = item.link or ""
    if item.kind == "filing":
        return link if FILING_LINK.fullmatch(link) else None
    try:
        parts = urlsplit(link)
        if not WEB_LINK.fullmatch(link) or not link.isprintable() or not parts.hostname or parts.username or parts.password:
            return None
    except ValueError:
        return None
    # Parentheses and spaces would end a Markdown link destination early.
    return quote(link, safe=":/?#[]@!$&*+,;=%~")


def source_line(item):
    """A cited source: tag, title, where and when. The body never reaches the screen."""
    link, at = safe_link(item), item.published_at
    title, source = (mask_receipts(plain_text(text[:MAX_TITLE])) for text in (item.title, item.source))
    if HOST.fullmatch(item.source):  # plain_text reads "www.example.com" as a link and removes it
        source = mask_receipts(item.source)
    parts = [f"[{item.id}]({link})", title] if link else [f"[{item.id}] {title}"]
    parts += [source or "출처 미상", "시각 미상" if at is None else f"{at:%Y-%m-%d %H:%M}".removesuffix(" 00:00")]
    if item.partial:
        parts.append("제목만 확인" if item.kind == "filing" else "요약만 확인")
    return " · ".join(parts)


def claim_text(claim):
    written = TAG.findall(claim.text)
    return " ".join([claim.text + KIND_MARKS[claim.kind], *(f"[{tag}]" for tag in claim.basis if tag not in written)])


def missing_line(bundle):
    return f"확인하지 못한 자료: {', '.join(bundle.missing)}"


def grounded_report(state, checked):
    """The checked answer, with facts and judgements told apart, and only the sources it cites.

    The answer part holds the conclusion, the confidence and what would change it. The facts, the
    other views and the cited sources follow the evidence heading, which the dashboard folds.
    """
    answer, bundle = checked.answer, state["evidence"]

    def sections(names):
        blocks = []
        for section in names:
            if claims := getattr(answer, section):
                blocks += [f"**{SECTION_LABELS[section]}**", "\n".join(f"- {claim_text(claim)}" for claim in claims)]
        return blocks

    core = [claim_text(claim) for claim in answer.conclusion]
    if checked.confidence:
        core.append(f"확신 정도: **{checked.confidence}**")
    core += sections(ANSWER_SECTIONS)
    evidence, simulation = [], state["simulation_result"] or {}
    if simulation and "message" not in simulation:
        name = next((h["name"] for h in state["holdings"] if h["stock_code"] == simulation["stock_code"]), None)
        evidence.append(simulation_line(simulation, name))
    claims = [*answer.conclusion, *answer.facts, *answer.other_views, *answer.change_conditions]
    cited = {tag for claim in claims for tag in claim.basis}
    evidence += [source_line(item) for item in bundle.items if item.id in cited]
    if bundle.missing:
        evidence.append(missing_line(bundle))
    grounds = sections(EVIDENCE_SECTIONS)
    if grounds:  # a label keeps the source list from running on as part of the last claim list
        grounds.append(SOURCES_LABEL)
    grounds.append("\n".join(f"- {line}" for line in evidence) or "- 인용한 자료 없음")
    return "\n\n".join([ANSWER_HEADING, *core, EVIDENCE_HEADING, *grounds])


# "추가매수할까? 홀드할까?" style questions ask for a decision, not a data readout.
DECISION_QUESTION = re.compile(
    r"물타|추매|추가\s*매수|홀드|보유할|계속\s*보유|들고\s*(?:갈|있)|버틸|살까|사도\s*될|더\s*오를|"
    r"어떻게\s*(?:해|할)|어떡")


# Scorecard thresholds the verdict must not contradict (scores are 0..25 each, total 0..100).
RISK_ITEM_SCORE = 0      # an earnings or overhang score at this level is a named risk
WEAK_TOTAL_SCORE = 50    # a total below this lowers a met technical condition
STRONG_TOTAL_SCORE = 70  # a total at or above this is called sound even when the price is not ready
RISK_ITEMS = {"earnings": "실적", "overhang": "오버행"}


def score_risks(card):
    """Why the scorecard weakens an add-on purchase, in words score_line() backs up."""
    reasons = [f"{label} 점수 {RISK_ITEM_SCORE}점" for item, label in RISK_ITEMS.items()
               if card["scores"][item] <= RISK_ITEM_SCORE]
    if card["total"] < WEAK_TOTAL_SCORE:
        reasons.append(f"합계 점수 {card['total']}/100")
    return reasons


def technical_verdict(current, ma20, flow):
    """(met, verdict) from price-vs-MA20 and five-day flow alone."""
    line = won(ma20)
    foreign, institution = flow.foreign_net_buy, flow.institution_net_buy
    buying, selling = foreign > 0 and institution > 0, foreign < 0 and institution < 0
    if current > ma20:
        if buying:
            return True, (f"20일선 위에서 외국인·기관 순매수가 이어져 추가매수를 검토할 조건이 충족됐습니다. "
                          f"20일선 {line}을 다시 밑돌면 이 조건은 깨집니다.")
        return False, ("현재가는 20일선 위지만 외국인·기관 순매수가 함께 이어지지 않아 추가매수 조건은 일부만 "
                       "충족됐습니다. 순매수가 확인될 때까지는 보유 기준으로 보는 조건입니다.")
    if buying:
        return False, ("외국인·기관 순매수는 상승 기대를 뒷받침하지만 현재가가 20일선 아래라 추가매수 조건은 아직 "
                       f"충족되지 않았습니다. 지금은 보유하며 20일선 {line} 회복과 순매수 지속을 확인한 뒤 "
                       "추가매수를 검토하는 조건입니다.")
    if selling:
        return False, ("20일선 아래에서 외국인·기관이 함께 순매도해 추가매수 조건이 충족되지 않았고, "
                       "보유 여부도 하방 위험을 재평가할 구간입니다.")
    return False, ("현재가가 20일선 아래이고 외국인·기관 수급이 엇갈려 추가매수 조건이 충족되지 않았습니다. "
                   f"20일선 {line} 회복 전까지는 보유 기준으로 보는 조건입니다.")


def decision_verdict(current, ma20, flow, card=None):
    """Conditional add/hold verdict from price-vs-MA20 and five-day flow, kept consistent with the
    scorecard the same report shows. `card` counts only with a total, as only then score_line()
    lists its figures. Never a firm order."""
    if ma20 is None or flow is None:
        return "20일선이나 수급 자료가 부족해 추가매수 조건을 판단할 수 없습니다."
    met, verdict = technical_verdict(current, ma20, flow)
    if card is None or card.get("total") is None:
        return verdict
    if met:
        if reasons := score_risks(card):
            return (f"20일선 위에서 외국인·기관 순매수가 이어져 기술적 조건은 충족했지만, {'·'.join(reasons)}"
                    "의 위험 때문에 추가매수는 보수적으로 검토할 조건입니다. "
                    f"20일선 {won(ma20)}을 다시 밑돌면 기술적 조건도 깨집니다.")
        return verdict
    if card["total"] >= STRONG_TOTAL_SCORE:
        verdict += (f" 합계 점수 {card['total']}/100으로 점수는 양호하지만 "
                    "20일선·수급 조건이 아직 모두 갖춰지지 않았습니다.")
    return verdict


def diagnosis_report(state, summary="", disclosures=()):
    query = state["user_query"]
    decision = bool(DECISION_QUESTION.search(query))
    simulation = state["simulation_result"] or {}
    holdings = state["holdings"]
    selected = [h for h in holdings if h["stock_code"] == simulation.get("stock_code")
                or h["stock_code"] in query or (h["name"] and h["name"] in query)]
    targets = {row["stock_code"] for row in state["stock_analysis_results"]}
    selected = (selected or [h for h in holdings if h["stock_code"] in targets]
                or sorted(holdings, key=lambda h: -h["weight"])[:3])
    answer, evidence = [], []
    if "message" in simulation:
        if not decision:
            answer.append(simulation["message"])
    elif simulation:
        average, weight = simulation["average_price"], simulation["weight"]
        simulated_name = next(h["name"] for h in holdings if h["stock_code"] == simulation["stock_code"])
        answer.append(f"**{simulated_name}** 현재가에 {simulation['buy_quantity']:,}주 체결을 가정하면 예상 평단가는 "
                      f"{won(average)}이고, 남는 주문 가능 현금은 {won(simulation['remaining_cash'])}입니다."
                      + (f" 예상 비중은 {weight:.2%}입니다." if weight is not None else ""))
        evidence.append(simulation_line(simulation))

    rows = {row["stock_code"]: row for row in state["stock_analysis_results"]}
    # Report links get their own namespace, numbered in the order the report cites them.
    report_book = AliasBook()
    for h in selected:
        code, name = h["stock_code"], h["name"]
        price, average = won(h["current_price"]), won(h["average_price"])
        card = state["quant_scorecards"].get(code, {})
        inputs = state["score_inputs"].get(code)
        ma20 = moving_average_20(inputs)
        has_ma20 = ma20 is not None
        if has_ma20:
            current = h["current_price"]
            relation = "위" if current > ma20 else "아래" if current < ma20 else "수준"
            scenario = (f"**{name}** 현재가 {price}는 20일선({won(ma20)}) {relation}입니다. "
                        "20일선 위에서 순매수가 이어지면 반등 여지가 있고, "
                        "20일선 아래에서 순매도가 이어지면 추가 하락 위험이 커집니다.")
        else:
            scenario = f"**{name}** 현재가 {price}이며 20일선 자료가 부족해 추세를 판단하기 어렵습니다."
        scenario += f" 평단가는 {average}입니다."
        if "손절" in query and has_ma20:
            scenario += " 20일선 아래에서 순매도가 지속되는 구간은 하방 위험을 재평가할 기준입니다."
        if re.search(r"목표|매도|익절", query):
            scenario += " 평단가 회복 여부는 손익을 비교할 기준이며, 목표 매도가 범위를 산정할 자료는 부족합니다."
        if re.search(r"물타|추매|추가\s*매수", query):
            scenario += " 현재가가 평단가보다 낮을 때 추가 체결은 평단가를 낮추고 보유 수량을 늘립니다."
        evidence.append(price_line(h, ma20))
        if inputs:
            flow = inputs.flow
            scenario += (f" 최근 5거래일 순매수는 외국인 {flow.foreign_net_buy:,}주, "
                         f"기관 {flow.institution_net_buy:,}주입니다.")
            evidence.append(f"{name} · 최근 5거래일 순매수 외국인 {flow.foreign_net_buy:,}주, "
                            f"기관 {flow.institution_net_buy:,}주")
        if decision:
            # Answer the question before the figures that back it.
            verdict = decision_verdict(h["current_price"], ma20, inputs.flow if inputs else None, card)
            scenario = scenario.replace(f"**{name}** ", f"**{name}** 추가매수·보유 판단: {verdict} ", 1)
        dilution, total = card.get("dilution_pct"), card.get("total")
        excluded = card.get("excluded_dilution_pct")
        if dilution is not None:
            scenario += f" 오버행 희석률은 {dilution:f}%입니다."
            evidence.append(dilution_line(name, dilution))
            if excluded:
                scenario += (" 현재가가 전환가액의 80% 미만이어서 오버행에서 제외한 전환 물량은 "
                             f"{excluded:f}%입니다.")
                evidence.append(excluded_line(name, excluded))
            for basis in card.get("overhang_basis") or ():
                scenario += f" {OVERHANG_BASIS_NOTES[basis]}."
                evidence.append(f"{name} · {OVERHANG_BASIS_NOTES[basis]}")
            if dilution > 0:
                scenario += " 해당 물량이 실제로 출회되면 매물 부담이 커질 수 있습니다."
            if dilution > 0 and not summary and inputs:
                on = state["as_of"]
                receipts = {event["rcept_no"] for event in inputs.events or []
                            if event["convertible_shares"] > 0
                            and event["corp_code"] == inputs.stock.corp_code
                            and in_overhang_window(event, on)
                            and not deep_out_of_money(event, h["current_price"])}
                row = rows.get(code, {})
                titles = {doc["source"]: doc["title"] for doc in row.get("disclosures", [])}
                for alias, receipt in row.get("doc_map", {}).items():
                    if receipt in receipts:
                        report_alias = report_book.alias(receipt)
                        scenario += f" 오버행 산정에는 [{report_alias}]의 전환가능 물량이 반영됐습니다."
                        evidence.append(f"{name} · " + disclosure_link(
                            report_alias, titles.get(alias, "오버행 공시"), receipt))
        if total is not None:
            scenario += f" 수급·모멘텀·실적·오버행을 합산한 점수는 {total}/100입니다."
            evidence.append(score_line(name, card))
        if simulation.get("stock_code") == code:
            answer[0] += " " + scenario
        else:
            answer.append(scenario)

    held = {h["stock_code"] for h in holdings}
    for row in state["stock_analysis_results"]:
        band = row.get("card")
        if band and row["stock_code"] in held and (phrase := verdict_phrase(band)):
            # A held stock's answer is the add/hold verdict above; the card's call is listed as evidence.
            evidence.append(f"{band['name']} 2주 가격 카드 · {phrase}")
        # A selected stock the account does not hold still gets its card's levels.
        if band and row["stock_code"] not in held:
            levels = band["levels"]
            answer.append(f"**{band['name']}**(미보유) 2주 가격 카드 기준 매수가는 "
                          f"{won(levels['buy_zone']['price'])}, 매도가는 {won(levels['sell_zone']['price'])}입니다.")
            if phrase := verdict_phrase(band):
                answer[-1] += f" 계좌 상황을 반영한 {phrase}입니다."
            evidence.append(card_line(band) + (f", {phrase}" if phrase else ""))
    if "message" in simulation and decision:
        answer.append(simulation["message"])
    if summary:
        answer.append(summary)
    evidence.extend(disclosure_link(alias, title, receipt) for alias, title, receipt in disclosures)
    if (bundle := state.get("evidence")) and bundle.missing:
        evidence.append(missing_line(bundle))
    core = "\n\n".join(answer) or "보유 종목이 없어 종목별 위험과 가격 시나리오를 산정할 수 없습니다."
    grounds = "\n".join(f"- {item}" for item in evidence) or "- 보유 종목 없음"
    return f"{ANSWER_HEADING}\n\n{core}\n\n{EVIDENCE_HEADING}\n\n{grounds}"
