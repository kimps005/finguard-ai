"""Third-party adjudication of the retrieval benchmark labels (data/eval/adjudication.json).

The adjudicator made neither the existing labels (retrieval_benchmark.json at ea0f50e) nor the
blind labels (blind_labels.json). Every verdict below was decided by reading the chunk text in the
evaluation database; this script only stores the verdicts with a quote taken from that text.
Each verdict carries an evidence regex: the quote is the window around its first match in the
chunk (table cells collapsed as in adjudication_input.md), and a regex that does not match stops
the run, so a quote always comes from the chunk it judges.

Verdicts
  answer             the chunk alone (with its filing title and date) identifies the question's
                     target and contains the answer
  not_answer         the chunk does not answer the (possibly rewritten) question
  ignore_superseded  value from before a correction filing; neither answer nor wrong
  ignore_partial     answer-related but the target cannot be identified from the chunk alone

Usage (Windows; Linux/macOS: ./.venv/bin/python):
  .venv\\Scripts\\python.exe scripts\\adjudicate_retrieval_benchmark.py --write
  .venv\\Scripts\\python.exe scripts\\adjudicate_retrieval_benchmark.py --check
"""

import argparse
from collections import Counter
import json
from pathlib import Path
import random
import re
import subprocess
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.blind_label_eval import BLIND, EVAL, SAMPLE_SEED, SAMPLE_SIZE, compact, conn, load

OUT = EVAL / "adjudication.json"
BASE_COMMIT = "ea0f50e4e2ca54b665f012da0387d2cf37d19431"  # existing labels that blind_labels.json compared
VERDICTS = ("answer", "not_answer", "ignore_superseded", "ignore_partial")

SBL2_ANSWER = (r"자금조달의 목적.{0,200}타법인 ?증권 ?취득자금|자금의 사용목적.{0,80}타법인 ?증권 ?취득자금|"
               r"타법인 ?증권 ?취득자금 \| 시설자금 \| 합계 \| 자금 사용 계획|"
               r"시설자금 \| 영업양수자금 \| 운영자금 \| 채무상환자금 \| 타법인증권취득자금|유상증자를 통(해|한) PolyPeptide|"
               r"운영자금 \(원\) \| - \| 채무상환자금 \(원\) \| - \| 타법인 증권취득자금 \(원\) \| [\d,]+")


def J(qid, ids, verdict, reason, evidence):
    """ids: list of chunk ids, or ("diff", regex) = this question's mismatch chunks whose text matches."""
    return {"qid": qid, "ids": ids, "verdict": verdict, "reason": reason, "evidence": evidence}


# Mismatch questions (blind_labels.json comparison, exact == false). Rules for one question are
# applied in order; a chunk takes the first rule that names it.
MISMATCH = [
    J("lnf-1", ["20261126000724#42"], "ignore_partial",
      "신규 발행분 전환가 72,496원은 있으나 회차가 없다. 같은 날 낸 12회차 공시(731#36)도 같은 표·같은 전환가라 "
      "청크만으로 11회차를 특정할 수 없다.", r"신규 발행 사채권 \| 16,000,000,000 \| 72,496"),
    J("lnf-2", ["20261119000285#5", "20261119000285#6", "20261119000288#9", "20261119000288#10"], "ignore_superseded",
      "11/26 기재정정 전 만기상환율 242.7262%. 질문을 11/26 정정 기준으로 고쳐 구버전 값이 됐다.", r"만기상환율 242\.7262%"),
    J("lnf-2", ["20261126000706#13", "20261126000706#14", "20261126000713#19", "20261126000713#20"], "answer",
      "10회차 머리글과 정정 후 만기상환율 245.1357%가 함께 있다.", r"만기상환율 245\.1357%"),
    J("lnf-3", ["20261119000274#3", "20261119000285#3", "20261119000288#3", "20261126000706#11", "20261126000713#13",
                "20261126000724#3", "20261126000731#3", "20261126000749#3"], "answer",
      "회차 머리글과 자금조달 목적 표에 권면총액 전액이 운영자금으로 적혀 있다.", r"운영자금 \(원\) \| [\d,]+"),
    J("lnf-3", ["20261119800586#1"], "answer",
      "11/19 전환사채·영구전환사채를 운영자금 조달 목적으로 발행했다는 해명 공시 문장.", r"운영자금 조달을 목적으로.{0,60}"),
    J("lnf-5", ["20261116001696#194"], "answer", "분기보고서 손익계산서 3분기 3개월 영업이익(손실).",
      r"영업이익\(손실\) \| \(26,500,179,507\)"),
    J("lnf-6", ["20261119000274#63", "20261119000285#57", "20261126000706#65"], "ignore_partial",
      "신규 발행분 전환청구기간만 있고 회차가 없다. 9·10회차가 같은 날(11/19) 결정돼 청크만으로 어느 회차인지 특정할 수 없다.",
      r"신규 발행 사채권 \| [\d,]+ \| 78,937 \| \(B\) \| [\d,]+ \| 2027년 11월 27일 ~ 20\d\d년 10월 27일"),
    J("lnf-6", ["20261126000724#42", "20261126000731#36"], "answer",
      "기발행 미상환사채 표에 제9회(~2031-10-27)와 제10회(~2056-10-27)가 회차와 함께 적혀 있다.",
      r"제9회 무기명식 무이권부 무보증 사모 전환사채 \| 121,200,000,000 \| 78,937 \| 1,535,401 \| 2027년 11월 27일 ~ 2031년 10월 27일"),
    J("dfc-1", ["20261013000355#35", "20261111000269#57"], "answer",
      "전환사채 공시의 신규 발행 사채권 300,000,000,000원(범위 안 전환사채는 이 한 건과 정정본).", r"신규 발행 사채권 \| 300,000,000,000"),
    J("dfc-1", ["20261013000372#37", "20261111000278#46"], "answer",
      "신주인수권부사채 공시의 신규 발행 사채권 100,000,000,000원.", r"신규 발행 사채권 \| 100,000,000,000"),
    J("dfc-1", ["20261112800990#1"], "answer", "제15회 전환사채 실제발행금액 3,000억원(최초 결의 10/13).",
      r"실제발행금액\(원\) \| 300,000,000,000"),
    J("dfc-1", ["20261112800996#1"], "answer", "제16회 신주인수권부사채 실제발행금액 1,000억원(최초 결의 10/13).",
      r"실제발행금액\(원\) \| 100,000,000,000"),
    J("dfc-1", ["20261113000446#1466"], "answer", "분기보고서: 10/13 결정한 전환사채권 3,000억·신주인수권부사채권 1,000억.",
      r"2026년 10월 13일에 총 4,000억\(전환사채권 3,000억 및 신주인수권부사채권 1,000억\)"),
    J("dfc-2", ["20261013000372#33", "20261111000278#42"], "answer",
      "신주인수권부사채 공시의 채무상환자금 세부: 차입금 2,300억원 중 1,000억원 상환 예정.", r".{0,40}이 중 1,000억원 상환 예정"),
    J("dfc-2", ["20261013000386#30", "20261111000292#38"], "answer",
      "신주인수권부사채의 자본으로 인정되는 채무증권 공시: 채무상환 목적.", r"본 건은 채무상환 목적으로 사용 예정입니다"),
    J("dfc-4", ["20260902800020#1"], "not_answer",
      "9/1 계약한 다른 HyAxiom 공급계약(5,014억원, 종료 2028-04-20). 질문을 9월 15일 계약으로 특정했다.",
      r"계약금액\(원\) \| 501,400,000,000"),
    J("dfc-6", ["20261113000446#116"], "answer", "분기보고서 손익계산서 3분기 3개월 영업이익(손실).",
      r"영업이익\(손실\) \| \(17,047,228,531\)"),
    J("smt-1", ["20261126000689#50"], "answer",
      "범위 안 심텍 전환사채는 11회차 하나이고, 그 공시의 신규 발행분 전환가가 106,390원이다.",
      r"신규 발행 사채권 \| 150,000,000,000 \| 106,390"),
    J("smt-2", ["20261126000689#48", "20261126000721#73"], "answer", "시설자금 세부내역(투자기간·투자금액 포함).",
      r"AI향 SOCAMM 모듈 기판 및 고다층 MSAP 기판 생산능력 확대 \| 2026\.12~2027\.12 \| 150,000"),
    J("smt-2", ["20261126000700#23", "20261126000735#23"], "answer",
      "자본으로 인정되는 채무증권 공시의 자금 사용처 칸(두 사채 모두 같은 사용처).",
      r"AI향 SOCAMM 모듈 기판 및 고다층 MSAP 기판 생산능력 확대"),
    J("smt-3", ["20261126000689#23", "20261126000721#24"], "answer",
      "콜옵션 조항 안에 본 사채의 표면이자율이 연 3.0%라고 적혀 있다.", r"본 사채의 표면이자율이 연 3\.0%.{0,30}"),
    J("smt-4", ["20261113000938#224"], "answer",
      "분기보고서 3분기 3개월 영업이익 101,786,520,090원과 전년 동기 12,388,778,971원(증가폭 계산 가능).",
      r"영업이익 \| 101,786,520,090 \| 178,387,078,735 \| 12,388,778,971"),
    J("smt-5", ["20261126000721#77"], "answer",
      "범위 안 신주인수권부사채는 12회차 하나이고, 신규 발행분 행사가능기간이 2027.12.04부터다.", r"2027\.12\.04 ~ 2056\.11\.04"),
    J("sbl-2", ("diff", SBL2_ANSWER), "answer",
      "이번 유상증자의 자금 사용 목적 표이거나 '유상증자를 통해 PolyPeptide 그룹을 인수'한다는 문장.", SBL2_ANSWER),
    J("sbl-2", ("diff", r"양수금액\(원\)\(A\) \| 2,706,163,546,103|취득금액\(원\) \| 2,706,163,546,103"), "not_answer",
      "PolyPeptide 지분 양수·취득 결정 표. 금액은 같지만 유상증자 자금과 연결하는 서술이 없다.",
      r"(양수|취득)금액\(원\)(\(A\))? \| 2,706,163,546,103"),
    J("sbl-2", ("diff", r"타법인증권 예상 취득자금 총액"), "ignore_partial",
      "자금 사용목적 각주의 취득자금 산정 근거(공개매수가격·환율). 유상증자 자금 대부분의 용도를 직접 말하지 않는다.",
      r"타법인증권 예상 취득자금 총액은 2,706,163,546,103원"),
    J("sbl-5", ["20261116001659#1325", "20261116001659#143", "20261116001659#550", "20261116001659#909",
                "20261116001659#92", "20261116001659#941"], "answer",
      "분기보고서(2026.09)의 3개월 매출 합계 1,490,325,390,188원(약 14,903억원).", r".{0,40}1,490,325,390,188"),
    J("dwc-1", ["20261113001461#2688"], "answer", "분기보고서 수주 현황: 전농도시환경정비사업 기본도급액 636,077(백만원).",
      r"전농도시환경정비사업 \| 2028년 10월 \| 2033년 12월 \| 636,077"),
    J("dwc-2", ["20260928800723#1", "20261113001461#2602"], "answer", "공사금액은 입찰금액 8,686억원 중 당사분(48%).",
      r"입찰금액 총 8,686억원\(VAT 별도\) 중 당사분\(48%\)"),
    J("dwc-3", ["20261030800255#1"], "not_answer",
      "창원 상남1구역 재건축(조합 발주) 계약. 질문을 창원 복합행정타운으로 특정했다.", r"체결계약명 \| 창원 상남1구역 재건축정비사업"),
    J("dwc-5", ["20260814002161#1080", "20261113001461#1075", "20261113001461#2233"], "ignore_partial",
      "반기·분기보고서 특수관계자 목록에 창원디앤티(주)가 있으나 창원 복합행정타운 공사 발주처라는 연결이 없다.",
      r".{0,40}창원디앤티\(주\)"),
    J("ksi-2", ["20260922000240#22", "20260922000240#54"], "ignore_partial",
      "제3자배정 대상자 (주)이메디슨 배정주식수만 있고 최대주주가 된다는 서술이 없다.",
      r"\(주\)이메디슨 \| 해당사항 없음 .{0,120}4,885,993"),
    J("ksi-2", ["20260922000240#23", "20260922000240#55"], "answer", "증자 납입 시 최대주주가 (주)이메디슨으로 변경될 예정이라는 문장.",
      r"최대주주는 케이에스아이1호성장투자에서 \(주\)이메디슨으로 변경될 예정"),
    J("ksi-2", ["20261116001452#391", "20261116001452#619"], "answer",
      "분기보고서 보고기간 후 사건: 9/11 결의 증자 납입으로 최대주주가 이메디슨으로 변경.",
      r"최대주주가 (KSI 1호 성장투자조합|케이에스아이1호 성장투자조합)에서 주식회사 이메디슨으로 변경"),
    J("ksi-3", ["20260911000607#5"], "ignore_superseded", "9/30 정정 전 전환가액 1,440원.", r"전환가액 \(원/주\) \| 1,440"),
    J("ksi-3", ["20260930000448#38"], "answer", "19회차 머리글과 정정 후 전환가액 1,623원.", r"전환가액 \(원/주\) \| 1,623"),
    J("ksi-3", ["20260930000448#5"], "answer", "정정표: 전환가액 1,440원 → 1,623원.",
      r"전환가액\(원/주\) \| 납입일및납입대상자 변경에따른 정정 \| 1,440 \| 1,623"),
    J("ksi-3", ["20260930000448#32", "20260930000448#71"], "answer",
      "범위 안 KS인더스트리 신규 전환사채는 19회차 하나이고, 정정 공시의 신규 발행분 전환가가 1,623원이다.",
      r"신규 발행 사채권 \| 7,000,000,000 \| 1,623"),
    J("ksi-4", ["20260914900331#1"], "not_answer", "부동산가압류 결정금액. 증자의 채무상환자금과 무관하고 숫자만 같다.",
      r"판결ㆍ결정금액\(원\) \| 2,600,000,000"),
    J("ksi-5", ["20261117000216#1"], "answer", "(주)이메디슨 대량보유보고서가 '경영권에 영향을 주기 위한 목적' 서식이다.",
      r"경영권에 영향을 주기 위한 목적"),
    J("ksi-5", ["20261117000216#23"], "answer", "보유목적 세부 내용.",
      r"유상증자를 통한 최대주주 지위 확보 - 신규 이사 선임을 통한 경영권 확보"),
    J("ksi-5", ["20261117000216#25"], "answer", "변동사유: 경영참여.", r"변동방법 \| 유상 신주 취득 \| 변동사유 \| 경영참여"),
    J("hmx-1", ["20260805000241#514", "20260811000487#611", "20260814002637#2334", "20260827000438#497"], "answer",
      "합병 증권신고서·투자설명서: 합병으로 홀딩스가 소멸하고 신주가 배정돼 최대주주가 홀딩스에서 변대규로 변경될 예정.",
      r"최대주주는 \(주\)휴맥스홀딩스에서 변대규로 변경될 예정"),
    J("hmx-1", ["20261001900577#2", "20261001900577#3"], "answer", "10/1 합병기일에 기존 최대주주 휴맥스홀딩스를 흡수합병.",
      r"기존 최대주주인 주식회사 휴맥스홀딩스를 흡수합병"),
    J("hmx-1", ["20261001900577#5"], "answer", "변경 전후 표: 휴맥스홀딩스 '소멸회사', 변대규 '휴맥스홀딩스 보유주식 합병신주 전환'.",
      r"주식회사 휴맥스홀딩스 \| 변경전 최대주주 .{0,120}휴맥스홀딩스 보유주식 합병신주"),
    J("hmx-1", ["20261113001167#950"], "answer", "분기보고서: 휴맥스홀딩스 흡수합병(10/1)에 따라 최대주주 변경.",
      r"㈜휴맥스홀딩스 흡수합병\(2026년 10월 01일\)"),
    J("hmx-2", ("diff", r"1 ?: ?0\.96467|합병비율 \| 1 \| 0\.96467"), "answer",
      "합병비율 1 : 0.96467(자본시장법 준용·기준시가 기준).", r"1 ?: ?0\.96467\d*|합병비율 \| 1 \| 0\.96467\d*"),
    J("hmx-3", ["20261028000476#55", "20261105000373#11"], "answer", "대량보유보고서 특별관계자 표: ㈜제이투비, 보고자와의 관계 '계열회사'.",
      r"㈜제이투비 \| 국내법인 \| 계열회사"),
    J("hmx-3", ["20261028900680#5"], "answer", "주식회사 제이투비 = 변경후 최대주주이자 변경전 최대주주(변대규)의 특수관계인.",
      r"주식회사 제이투비 \| 변경후 최대주주 \| 100,410 \| 1\.52 \| 1,040,259 \| 13\.82 \| 변경전 최대주주의 특수관계인"),
    J("hmx-4", ["20261022000365#4", "20261028000399#10"], "answer", "27회차 머리글과 만기보장수익률 연복리 3.50%.",
      r"만기보장수익률은 3개월 단위 연복리 3\.50%"),
    J("hmx-5", ["20261102000310#2", "20261102000310#19", "20261102000310#23", "20261102000310#24", "20261102000310#28"],
      "ignore_partial", "(주)쏠리드 보유 939,849주(11.10%)만 있고 전환사채라는 표시가 이 청크에 없다.", r".{0,40}939,849 \| 11\.10"),
    J("hmx-5", ("diff", r"939,849"), "answer",
      "유상증자 신주 939,849주 또는 27회차 전환사채 전환 시 발행주식 939,849주가 대상(증자·CB)과 함께 적혀 있다.",
      r".{0,60}939,849.{0,40}"),
    J("hmx-6", ["20261028900680#5", "20261105000443#27", "20261105000443#30", "20261105000443#41", "20261105000464#9",
                "20261105000464#11", "20261105000464#12"], "not_answer",
      "제이투비 단독 지분 13.82%. 질문을 '제이투비랑 특수관계인 합친 지분'(25.77%)으로 특정했다.", r".{0,30}13\.82"),
    J("wjb-1", ["20261117000231#20", "20261117000256#20", "20261117000263#26"], "ignore_partial",
      "제3자배정 대상자(제이글로벌신기술투자조합) 배정주식수만 있고 최대주주라는 서술이 없다.",
      r"제이글로벌신기술투자조합 \| - \| 회사의 경영상 목적"),
    J("wjb-1", ["20261117000231#23", "20261117000256#23", "20261117000263#29"], "not_answer",
      "배정 대상 조합의 출자자 구성 표. 우진비앤지의 최대주주가 누구인지 말하지 않는다.",
      r"최대주주\(최대출자자\) / 성명 .{0,40}"),
    J("wjb-1", ["20261125900782#3"], "ignore_partial",
      "최대주주변경 공시 각주에 조합의 결성 시기만 있고, 변경후 최대주주 칸은 이 청크에 없다.",
      r"제이글로벌신기술투자조합은 2026년 11월에 결성"),
    J("wjb-2", ["20261117000259#37", "20261117000265#48"], "answer",
      "범위 안 우진비앤지 전환사채는 6회차 하나이고, 신규 발행분 전환가가 2,734원이다.", r"신규 발행 사채권 \| 6,000,000,000 \| 2,734"),
    J("wjb-3", ["20261117000231#6", "20261117000263#12", "20261125900774#1"], "not_answer",
      "220만 주 증자(11/25 납입 완료). 질문을 60만 주 증자로 특정했다.", r"납입일 \| (2026년 11월 25일|2026-11-25)"),
    J("wjb-4", ["20261125900782#5"], "answer", "제이글로벌신기술투자조합 단독 변경후 지분율 24.09%.",
      r"제이글로벌신기술투자조합 \| 변경후 최대주주 \| - \| 2,200,000 \| 24\.09"),
    J("wjb-5", ["20261117000259#24", "20261117000259#37", "20261117000265#35", "20261117000265#48"], "answer",
      "범위 안 우진비앤지 전환사채는 6회차 하나이고, 권면총액이 6,000,000,000원이다.", r".{0,40}6,000,000,000"),
    J("nxd-1", ["20260824000329#36"], "answer", "8회차 공시의 채무상환자금 세부: 제3회 전환사채 만기전 취득(상상인저축은행 등).",
      r"제3회 전환사채\(만기전 사채취득\) \| \(주\)상상인저축은행 \| 4,000,000,000"),
    J("nxd-1", ["20261116000087#854"], "answer", "분기보고서 자금 사용 내역: 전환사채 8회차 채무상환자금 80억.",
      r"전환사채 \| 8 \| 2026\.09\.22 \| 채무상환자금\(8,000\)"),
    J("nxd-2", ["20261116000087#304", "20261116000087#663"], "answer", "제8회 전환사채 표면이자율 3%·만기보장수익률 5%.",
      r"표면이자율: 3% / 만기보장수익률: 5%"),
    J("nxd-2", ["20261116000087#836"], "ignore_partial",
      "회차 없이 발행일(2026.09.22)·금액(8,000백만원) 행으로만 8회차를 알 수 있다.", r"2026\.09\.22 \| 8,000 \| 포면 3\.0만기 5\.0"),
    J("nxd-3", ["20260824000324#3", "20260915900350#1"], "not_answer",
      "넥사다이내믹스 증자의 자금조달 목적·발행금액. 시원이노텍이 인수자금을 어떻게 마련했는지(차입금)는 없다.", r".{0,40}13,000,000,713"),
    J("nxd-5", ["20260824000324#10"], "answer", "9/15 납입 증자(8/24 결정) 신주의 보호예수: 예탁일부터 1년간 매각 제한.",
      r"예탁일부터 1년간\(매매의 예약 등을 포함\) 해당 증권을 인출하거나 매각을 제한"),
    J("nxd-5", ["20260824900709#2"], "answer", "같은 증자(경영권 변경 계약)로 발행될 주식은 전량 1년간 보호예수.",
      r"유상증자로 발행될 주식은 한국예탁결제원에 전량 1년간 보호예수"),
    J("sol-1", ["20261001800285#1"], "answer", "변경 전후 최대주주등 소유비율 63.43%로 같다.", r"변경후 \| 소유비율\(%\) \| 63\.43"),
    J("sol-1", ["20261001800285#4"], "answer", "AOCBV 63.41% → ADA 63.41%로 그대로 이전.",
      r"ADA \| 변경후 최대주주 \| 0 \| 0\.00 \| 71,387,560 \| 63\.41"),
    J("sol-1", ["20261116000262#10", "20261116000262#1180", "20261116000262#1190"], "answer",
      "분기보고서: 변경 전후 최대주주의 소유주식수와 지분율이 같다.", r"변경 전후 최대주주의 소유주식수 및 지분율은 동일"),
    J("sol-3", ["20261019800117#2", "20261019800117#5"], "not_answer",
      "직전 계약(2025-10-01~2026-09-30)의 실적 확정 정정. 질문을 10월에 새로 맺은 계약으로 특정했다.",
      r"공급 실적 확정에 따른 계약금액 변경|시작일 \| 2025-10-01"),
    J("sol-5", ["20261001800285#1"], "answer", "인수자금 조달방법: 채권 양도(Promissory Note).",
      r"인수자금 조달방법 \| 채권 양도 \(Promissory Note\)"),
    J("ksoe-1", ["20261116000939#179"], "answer", "분기보고서 연결 손익계산서 3분기 3개월 영업이익 1,447,216(백만원).",
      r"영업이익 \(주34\) \| 1,447,216"),
]

# Chunks outside the mismatch lists that a rewritten question or a changed pattern now reaches.
EXTRA = [
    J("lnf-2", ["20261126000706#5", "20261126000713#6"], "answer", "10회차 정정표: 만기상환율 242.7262% → 245.1357%.",
      r".{0,60}245\.1357%"),
    J("lnf-2", ["20261126000731#5", "20261126000731#6", "20261126000749#9", "20261126000749#10"], "not_answer",
      "같은 245.1357%지만 12회차(만기 2056-12-14) 조항이다.", r"만기일인 2056년 12월 14일"),
    J("wjb-4", ["20261125900782#1"], "not_answer",
      "변경후 최대주주등(조합 외 1인) 합산 39.01%. 질문을 조합 단독 지분율로 특정했다.", r"소유비율\(%\) \| 39\.01"),
    J("sol-5", ["20261002000244#49", "20261002000260#16", "20261002000274#52", "20261002000281#15"], "ignore_partial",
      "총 매매금액 USD 9,387,000,000만 있고 대금을 무엇으로 치렀는지(채권 양도)는 없다.", r".{0,40}USD 9,387,000,000"),
]

# Matched-question random sample (same seed and draw as adjudication_input.md section 3).
SAMPLE_EVIDENCE = {
    "lnf-4": r"USD 118,200,000", "dfc-3": r".{0,30}6,864,360", "dfc-5": r"종료일 \| 2036-11-30",
    "sbl-1": r".{0,40}1,322,000", "sbl-4": r"USD 68,754,502", "dwc-4": r"신규수주\(누적\) \| 124,782",
    "nxd-4": r"USD ?1,150,000", "sol-2": r"ADA는 2025년 12월 15일.{0,40}",
    "ksoe-3": r"컨테이너선 [62]척 \| 2\. 계약내역 \| 계약금액\(원\) \| [\d,]+", "ksoe-5": r"자산총액비중 : 12\.66%",
}

NOT_JUDGED = {"ksi-1": "사용자 지시로 삭제. 두 증자 납입일이 정정 6회로 계속 바뀌어 하나의 정답이 없으므로 청크 판정을 하지 않았다."}


def chunk(k):
    a, b = k.split("#")
    row = conn().execute("SELECT report_nm, rcept_dt, chunk_text FROM dart_chunks WHERE rcept_no=%s AND chunk_no=%s",
                         (a, int(b))).fetchone()
    if row is None:
        raise SystemExit(f"청크 없음 {k}")
    return row[0].strip(), row[1].isoformat(), " ".join(compact(row[2]).split())


def quote(k, evidence):
    _, _, text = chunk(k)
    m = re.search(evidence, text)
    if not m:
        raise SystemExit(f"{k}: 근거 정규식이 원문에 없습니다 {evidence}")
    return m.group(0).strip(" |")


def git_show(path, commit):
    out = subprocess.run(["git", "show", f"{commit}:{path}"], capture_output=True, text=True, encoding="utf-8",
                         check=True).stdout
    return json.loads(out)


def build():
    blind = load(BLIND)
    cmp = {r["id"]: r for r in blind["comparison"]["per_question"]}
    base = {q["id"]: q for q in git_show("data/eval/retrieval_benchmark.json", BASE_COMMIT)["questions"]}
    questions = {}

    def put(qid, k, verdict, reason, evidence, side):
        assert verdict in VERDICTS, verdict
        nm, dt, _ = chunk(k)
        questions.setdefault(qid, {"chunks": []})["chunks"].append(
            {"chunk_id": k, "label_side": side, "verdict": verdict, "reason": reason,
             "report_nm": nm, "rcept_dt": dt, "quote": quote(k, evidence)})

    def side(qid, k):
        r = cmp.get(qid)
        if r and k in r["existing_only"]:
            return "existing_only"
        if r and k in r["blind_only"]:
            return "blind_only"
        return "both" if r and k in {f"{c['rcept_no']}#{c['chunk_no']}" for c in base[qid]["answer_chunks"]} else "neither"

    mismatch = [r for r in blind["comparison"]["per_question"] if not r["exact"]]
    for r in mismatch:
        qid = r["id"]
        diff = r["existing_only"] + r["blind_only"]
        if qid in NOT_JUDGED:
            questions[qid] = {"not_judged": NOT_JUDGED[qid], "chunks": []}
            continue
        taken = {}
        for rule in (x for x in MISMATCH if x["qid"] == qid):
            if isinstance(rule["ids"], tuple):
                ids = [k for k in diff if k not in taken and re.search(rule["ids"][1], chunk(k)[2])]
            else:
                ids = rule["ids"]
            for k in ids:
                if k not in diff:
                    raise SystemExit(f"{qid}: {k}는 불일치 청크가 아닙니다")
                if k in taken:
                    raise SystemExit(f"{qid}: {k} 판정 중복")
                taken[k] = rule
        missing = [k for k in diff if k not in taken]
        if missing:
            raise SystemExit(f"{qid}: 판정 없는 불일치 청크 {missing}")
        for k in diff:
            t = taken[k]
            put(qid, k, t["verdict"], t["reason"], t["evidence"], side(qid, k))
    for rule in EXTRA:
        for k in rule["ids"]:
            put(rule["qid"], k, rule["verdict"], rule["reason"], rule["evidence"], side(rule["qid"], k))

    order = [q["id"] for q in blind["questions"]]
    exact_ids = sorted(r["id"] for r in blind["comparison"]["per_question"] if r["exact"])
    sample = sorted(random.Random(SAMPLE_SEED).sample(exact_ids, min(SAMPLE_SIZE, len(exact_ids))), key=order.index)
    if set(sample) != set(SAMPLE_EVIDENCE):
        raise SystemExit(f"표본이 다릅니다 {sample}")
    L = {q["id"]: q for q in blind["questions"]}
    sample_rows = []
    for qid in sample:
        for k in L[qid]["answer_chunk_ids"]:
            nm, dt, _ = chunk(k)
            sample_rows.append({"qid": qid, "chunk_id": k, "verdict": "answer", "report_nm": nm, "rcept_dt": dt,
                                "quote": quote(k, SAMPLE_EVIDENCE[qid])})

    def tally(side_name):
        c = Counter(x["verdict"] for q in questions.values() for x in q["chunks"] if x["label_side"] == side_name)
        return {v: c.get(v, 0) for v in VERDICTS}

    judged = [r for r in mismatch if r["id"] not in NOT_JUDGED]
    summary = {
        "mismatch_questions": len(mismatch),
        "judged_questions": len(judged),
        "not_judged": NOT_JUDGED,
        "mismatch_chunks_judged": sum(len(r["existing_only"]) + len(r["blind_only"]) for r in judged),
        "existing_only": tally("existing_only"),
        "blind_only": tally("blind_only"),
        "extra_chunks": sum(len(x["ids"]) for x in EXTRA),
        "random_sample": {"seed": SAMPLE_SEED, "size": SAMPLE_SIZE,
                          "draw": f"random.Random({SAMPLE_SEED}).sample(sorted(완전 일치 질문 id), {SAMPLE_SIZE})",
                          "questions": sample, "chunks_checked": len(sample_rows),
                          "wrong_chunks": sum(x["verdict"] != "answer" for x in sample_rows),
                          "missing_answer_chunks_found": 0,
                          "missing_check": "질문마다 정답 값 정규식으로 범위 전체 chunk_text를 검색해 라벨에 없는 청크를 확인. "
                                           "nxd-4에서 1,150,000이 든 분기보고서 차입거래 표(20261116000087#773) 1개가 나왔으나 "
                                           "USD 공급계약 금액이 아니라 정답 아님."},
    }
    summary["random_sample"]["wrong_rate"] = round(summary["random_sample"]["wrong_chunks"] / len(sample_rows), 4)
    return {
        "metadata": {
            "method": "LLM 교차검증(독립 재라벨링 + 제3자 판정), 사람 검수 없음",
            "judge": "Claude Opus 5.5, 기존 라벨·블라인드 라벨을 만들지 않은 세션",
            "eval_database": "finguard_eval",
            "existing_labels": f"data/eval/retrieval_benchmark.json @ {BASE_COMMIT[:7]}",
            "blind_labels": "data/eval/blind_labels.json",
            "rule": "청크 원문(공시 제목·접수일 포함)만 읽고 판정. 어느 라벨 쪽이 맞는지가 아니라 원문 기준. "
                    "질문을 고친 경우 고친 질문 기준으로 판정.",
            "verdicts": {"answer": "청크만으로 질문의 대상(회사·회차·계약)이 식별되고 답이 들어 있음",
                         "not_answer": "질문에 답하지 않음(다른 대상·숫자 우연 일치 등)",
                         "ignore_superseded": "정정 공시로 바뀌기 전 값. 정답도 오답도 아님",
                         "ignore_partial": "답과 관련 있으나 청크만으로 대상을 특정할 수 없음. 정답도 오답도 아님"},
            "quote": "판정마다 둔 근거 정규식이 청크 원문(표의 같은 칸 반복은 하나로, 공백은 하나로)에서 처음 맞은 부분",
        },
        "summary": summary,
        "questions": questions,
        "random_sample": sample_rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = parser.add_mutually_exclusive_group(required=True)
    g.add_argument("--write", action="store_true")
    g.add_argument("--check", action="store_true")
    args = parser.parse_args()
    data = build()
    text = json.dumps(data, ensure_ascii=False, indent=1) + "\n"
    print(json.dumps(data["summary"], ensure_ascii=False, indent=1))
    if args.write:
        OUT.write_text(text, encoding="utf-8")
        print(f"{OUT.name} 저장")
    elif OUT.read_text(encoding="utf-8") != text:
        raise SystemExit(f"{OUT.name}와 다릅니다.")
    else:
        print(f"{OUT.name}와 같습니다.")


if __name__ == "__main__":
    main()
