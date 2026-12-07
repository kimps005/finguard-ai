"""Local follow-up resolution: which intent, stocks and budget a short question inherits. No LLM call."""

from dataclasses import dataclass
import re
from typing import Literal, TypedDict


MAX_TURNS = 3
# A purchase budget in a question: a ratio of the orderable cash or an amount.
BUDGET = re.compile(r"([+-]?\d[\d,]*(?:\.\d+)?)\s*(%|퍼센트|만원|억원|원)")
RESET = re.compile(r"새질문|새로운질문|다른얘기|다른질문|그건그렇고|그나저나|주제를?바꿔|처음부터")
# Whole-account and macro questions start a new topic unless they open with a follow-up word.
ACCOUNT_WIDE = re.compile(r"내계좌|포트폴리오|보유종목|전체종목|환율|금리|매크로")
FOLLOWUP = re.compile(r"^(그럼|그러면|그렇다면|그거|그건|그걸|그게|이거|이건|저거|저건|아까|방금|그종목|거기)")
SIMULATION = re.compile(
    r"물타|추매|추가매수|시뮬|리밸런|매수하면|매수한다면|사면|산다면|사들이면|구매하면|담으면|담는다면|"
    r"평단(을|가)?낮추|simulation")
LOOKUP = re.compile(r"잔고|잔액|현금|예수금|현재가|주가|시세|평단|평가액|수익률|보유|비중|평가손익|fast_lookup")
DIAGNOSIS = re.compile(
    r"분석|위험|리스크|진단|공시|환율|금리|수급|뉴스|전망|영향|이유|왜|악재|어때|유리|불리|"
    r"보호예수|오버행|실적|추천|전환사채|신주인수권|증자|희석|채권|모멘텀|스코어|금융|cb|bw")
# Questions that ask for a judgment are never a plain lookup, whatever figure they mention.
JUDGMENT = re.compile(
    r"언제|[할팔살갈오를릴질될]까|오르|올라|올랐|내리|내려|내릴|떨어|팔아|팔지|매도|사야|살지|"
    r"보유할|보유해|홀드|줄여|줄일|늘려|늘릴|회복|본전|손절|익절|급등|급락|"
    r"어떡|어떻게|어쩌|대응|전략|괜찮|좋을|나을|나아|낫|적정|적절|해야|할지")


class Turn(TypedDict):
    user_query: str
    intent_type: Literal["fast_lookup", "deep_diagnosis", "simulation"]
    target_codes: list[str]


@dataclass(frozen=True)
class Resolution:
    followup: bool
    intent: str
    carried_codes: list[str]
    carried_budget: str | None
    history_questions: list[str]


def squash(query: str) -> str:
    return re.sub(r"\s+", "", query.lower())


def intent_signal(query: str) -> str | None:
    """The intent the question itself asks for, or None when it carries no intent word."""
    q = squash(query)
    if SIMULATION.search(q):
        return "simulation"
    lookup = LOOKUP.search(q)
    judged = DIAGNOSIS.search(q) or JUDGMENT.search(q)
    if lookup and not judged:
        return "fast_lookup"
    return "deep_diagnosis" if lookup or judged else None


def carried_budget(history: list[Turn]) -> str | None:
    """The latest simulation turn's single budget, written as the user typed it (e.g. "20%")."""
    for turn in reversed(history):
        if turn["intent_type"] == "simulation":
            found = BUDGET.findall(turn["user_query"])
            if len(found) == 1:
                return "".join(found[0])
    return None


def resolve(query: str, history: list[Turn]) -> Resolution:
    q = squash(query)
    signal = intent_signal(query)
    # Deep diagnosis is the default intent, so a bare "전망은?" still continues the conversation;
    # a lookup or purchase question of its own starts fresh unless it opens with a follow-up word.
    followup = bool(history) and not RESET.search(q) and (bool(FOLLOWUP.match(q)) or (
        signal in (None, "deep_diagnosis") and not ACCOUNT_WIDE.search(q)))
    if not followup:
        return Resolution(False, signal or "deep_diagnosis", [], None, [])
    intent = signal or history[-1]["intent_type"]
    return Resolution(True, intent, list(history[-1]["target_codes"]),
                      carried_budget(history) if intent == "simulation" else None,
                      [turn["user_query"] for turn in history])
