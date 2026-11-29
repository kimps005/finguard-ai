"""Label the issuer-scoped retrieval benchmark against the evaluation database.

Run `scripts/build_retrieval_eval.py ingest` first. Every question below names the filing(s) it was
written from (`parts[].rcept`) and the patterns an answer chunk must contain. Labelling searches the
whole issuer scope, so the same fact repeated in a correction, a registration statement, a
prospectus or a periodic report is labelled too (source = repeated), and a part with no match in its
own filing stops the build.

The labels then take the third-party adjudication (data/eval/adjudication.json, written by
scripts/adjudicate_retrieval_benchmark.py): `answer` adds a chunk, `not_answer` removes it and
`ignore_*` moves it to `ignore_chunks`. The blind relabelling's partial_chunk_ids and
superseded_chunk_ids (data/eval/blind_labels.json) also go to `ignore_chunks`. The user_style
questions come from blind_labels.json with their blind answer_chunk_ids.

Outputs data/eval/retrieval_benchmark.json and data/eval/review.md.
"""

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg

from scripts.build_retrieval_eval import EVAL, EVAL_DB, ROOT, load_receipts, pg_env

OUT = EVAL / "retrieval_benchmark.json"
REVIEW = EVAL / "review.md"
BLIND = EVAL / "blind_labels.json"
ADJUDICATION = EVAL / "adjudication.json"
MAX_CHARS = 1800  # backend.dart_chunks.chunk_document default, used by dart_etl._document_chunks
OVERLAP_WARN = 0.6
MANY_ANSWERS = 10


def num(value: str) -> str:
    """A number that is not part of a longer number (78,937 must not match 178,937 or 78,937,000)."""
    return r"(?<![\d,.])" + re.escape(value) + r"(?![\d,]|\.\d)"


def round_no(n: int) -> str:
    return rf"회차 \| {n} \|"


def P(rcept, *patterns):
    return {"rcept": rcept, "patterns": list(patterns)}


# question_type: number, date, reason, compare, name (종목명·회차·상대방이 핵심)
QUESTIONS = [
    # 엘앤에프 00398701
    dict(id="lnf-1", corp="00398701", types=["number", "name"], dtype=["CB"],
         q="엘앤에프 11회차 사채는 한 주에 얼마로 쳐서 주식으로 바꿔줘?",
         a="11회차 전환가액은 주당 72,496원이다.",
         parts=[P("20261126000724", num("72,496"), round_no(11))]),
    dict(id="lnf-2", corp="00398701", types=["number", "name"], dtype=["CB"],
         q="엘앤에프 10회차 전환사채, 11월 26일 정정 기준으로 만기까지 그냥 들고 있으면 원금의 몇 퍼센트를 돌려받아?",
         a="11/26 기재정정 후 만기일(2056-11-27)에 전자등록금액의 245.1357%를 상환한다(정정 전 242.7262%).",
         parts=[P("20261126000706", num("245.1357"))],
         orig="엘앤에프 10회차 전환사채를 만기까지 그냥 들고 있으면 원금의 몇 퍼센트를 돌려받아?",
         rev="시점: 만기상환율이 11/26 기재정정으로 242.7262%→245.1357%로 바뀜(정정 1회). 정정 기준을 질문에 넣음."),
    dict(id="lnf-3", corp="00398701", types=["reason"], dtype=["CB"],
         q="엘앤에프가 11월에 전환사채를 여러 번 찍었던데 그 돈 어디에 쓴대?",
         a="네 건 모두 운영자금이며 NCM·LFP 양극재 사업 확대에 따른 원재료 구매 등에 쓴다.",
         parts=[P(r, "양극재 사업 확대") for r in
                ("20261119000274", "20261119000285", "20261126000724", "20261126000731")]),
    dict(id="lnf-4", corp="00398701", types=["number", "name"], dtype=["SUPPLY"],
         q="엘앤에프가 9월 17일에 공시한 LFP 양극재 공급계약, 달러로 치면 얼마짜리야?",
         orig="엘앤에프가 SK온 쪽에 LFP 양극재 대는 계약, 달러로 치면 얼마짜리야?",
         rev="대상: 달러 금액이 있는 청크에 상대방 이름이 없고 LG에너지솔루션 계약(11/3)에 같은 문장이 있음. 공시일로 특정.",
         a="약 3년간 USD 118,200,000 규모(원화 약 1,617억원)다.",
         parts=[P("20260917800658", num("118,200,000"))]),
    dict(id="lnf-5", corp="00398701", types=["number"], dtype=["EARNINGS"],
         q="엘앤에프 7~9월에 본업에서 손해 봤어? 얼마나?",
         a="3분기 영업이익은 -26,500(백만원)으로 적자 전환했다.",
         parts=[P("20261105800489", num("-26,500"))]),
    dict(id="lnf-6", corp="00398701", types=["date", "compare", "name"], dtype=["CB"],
         q="엘앤에프 9회차랑 10회차 사채, 주식으로 바꿔달라고 할 수 있는 마지막 날이 각각 언제야?",
         a="9회차는 2031-10-27, 10회차는 2056-10-27까지다.",
         parts=[P("20261119000274", r"2031년 10월 27일", round_no(9)),
                P("20261119000285", r"2056년 10월 27일", round_no(10))]),

    # 두산퓨얼셀 01412725
    dict(id="dfc-1", corp="01412725", types=["number", "compare"], dtype=["CB", "BW"],
         q="두산퓨얼셀이 같은 날 낸 전환사채랑 신주인수권부사채, 각각 얼마어치 발행해?",
         a="전환사채 3,000억원, 신주인수권부사채 1,000억원이다.",
         parts=[P("20261013000355", num("300,000,000,000"), r"권면"),
                P("20261013000372", num("100,000,000,000"), r"권면")]),
    dict(id="dfc-2", corp="01412725", types=["reason"], dtype=["BW"],
         q="두산퓨얼셀 신주인수권부사채로 들어온 돈은 빚 갚는 데 쓰는 거야?",
         a="그렇다. 1,000억원 전액이 채무상환자금이다.",
         parts=[P("20261013000372", r"채무상환자금", num("100,000,000,000"))]),
    dict(id="dfc-3", corp="01412725", types=["number"], dtype=["CB"],
         q="두산퓨얼셀 3천억짜리 영구채가 몽땅 지분으로 바뀌면 물량이 얼마나 풀려?",
         a="6,864,360주(발행주식총수 대비 7.74%)다.",
         parts=[P("20261013000355", num("6,864,360"))]),
    dict(id="dfc-4", corp="01412725", types=["number", "date", "name"], dtype=["SUPPLY"],
         q="두산퓨얼셀이 9월 15일에 미국 계열사랑 맺은 연료전지 계약, 금액이랑 끝나는 날이 어떻게 돼?",
         a="HyAxiom, Inc.와 3,222억원, 계약기간은 2028-10-17까지다.",
         parts=[P("20260915800271", num("322,200,000,000"), r"2028-10-17")],
         orig="두산퓨얼셀이 미국 계열사에 연료전지 넘기는 계약, 금액이랑 끝나는 날이 어떻게 돼?",
         rev="대상: HyAxiom 공급계약이 9/1(5,014억)·9/15(3,222억) 두 건. 계약일을 넣어 9/15 건으로 특정."),
    dict(id="dfc-5", corp="01412725", types=["number", "name"], dtype=["SUPPLY"],
         q="두산퓨얼셀 충남 내포 쪽 사후관리 일감은 언제까지 가?",
         a="2036-11-30까지다(내포그린에너지와 10년간 LTSA(장기유지보수계약), 480억원).",
         parts=[P("20261127800155", r"내포그린에너지", r"10년")]),
    dict(id="dfc-6", corp="01412725", types=["number"], dtype=["EARNINGS"],
         q="두산퓨얼셀 3분기 영업손실이 얼마였어?",
         a="3분기 영업이익은 -17,047(백만원)이다.",
         parts=[P("20261028800429", num("-17,047"))]),

    # 심텍 01095722
    dict(id="smt-1", corp="01095722", types=["number", "name"], dtype=["CB"],
         q="심텍 11회차 전환사채는 주식으로 바꿀 때 한 주에 얼마야?",
         a="11회차 전환가액은 주당 106,390원이다(12회차 BW 행사가액도 같다).",
         parts=[P("20261126000689", num("106,390"), round_no(11))]),
    dict(id="smt-2", corp="01095722", types=["reason", "compare"], dtype=["CB", "BW"],
         q="심텍이 사채 두 개로 3천억 모은다는데 어디에 쓰려는 거야?",
         a="전환사채 1,500억원, 신주인수권부사채 1,500억원 모두 시설자금이다.",
         parts=[P("20261126000689", r"시설자금", num("150,000,000,000")),
                P("20261126000721", r"시설자금", num("150,000,000,000"))]),
    dict(id="smt-3", corp="01095722", types=["number", "compare"], dtype=["CB", "BW"],
         q="심텍 이번 영구채들 처음 이자는 1년에 몇 퍼센트 줘?",
         a="두 사채 모두 최초 표면이자율 3.0%, 만기이자율 3.0%다.",
         orig="심텍 이번 영구채들 이자는 1년에 몇 퍼센트 줘?",
         rev="시점: 이자지급방법에 '제10호에 따라 조정된 표면이자율'이 있어 이율이 나중에 바뀔 수 있음(2029-12-04부터 4.00%p 가산, 20261126000700#8). "
             "'처음'을 넣어 최초 이율로 한정.",
         parts=[P("20261126000689", r"표면이자율 \(%\) \| 3\.0", round_no(11)),
                P("20261126000721", r"표면이자율 \(%\) \| 3\.0", round_no(12))]),
    dict(id="smt-4", corp="01095722", types=["number"], dtype=["EARNINGS"],
         q="심텍 3분기 영업이익이 작년 같은 때보다 얼마나 늘었어?",
         a="전년동기 대비 721.6% 증가했다(101,787 vs 12,389, 백만원).",
         parts=[P("20261103900445", num("721.6"))]),
    dict(id="smt-5", corp="01095722", types=["date", "name"], dtype=["BW"],
         q="심텍 신주인수권은 언제부터 쓸 수 있어?",
         a="12회차 BW의 권리행사기간은 2027-12-04부터 2056-11-04까지다.",
         parts=[P("20261126000721", r"2027년 12월 04일", r"행사기간")]),

    # 삼성바이오로직스 00877059
    dict(id="sbl-1", corp="00877059", types=["number"], dtype=["RIGHTS"],
         q="삼성바이오로직스 유상증자 처음 예정발행가는 한 주에 얼마였어?",
         a="예정발행가는 1,322,000원이다(확정예정일 2026-11-04). 이후 1차 발행가·확정 발행가는 1,174,000원.",
         parts=[P("20260828000001", num("1,322,000"))],
         orig="삼성바이오로직스 유상증자 신주는 처음에 한 주에 얼마로 잡았어?",
         rev="시점: 발행가가 예정 1,322,000원→1차·확정 1,174,000원으로 바뀜. '예정발행가'를 넣어 처음 값임을 분명히 함."),
    dict(id="sbl-3", corp="00877059", types=["number", "compare"], dtype=["SUPPLY"],
         q="삼성바이오가 가을에 받은 CMO 수주 두 건(9월, 11월) 중 큰 쪽은?",
         a="11월 계약(4,343억원)이 9월 계약(3,508억원)보다 크다.",
         parts=[P("20260910800388", num("350,773,297,800")),
                P("20261103800043", num("434,322,560,000"))]),
    dict(id="sbl-4", corp="00877059", types=["number"], dtype=["SUPPLY"],
         q="삼성바이오 10월 초에 자율공시로 낸 위탁생산 계약은 달러로 얼마야?",
         a="USD 68,754,502(원화 934.8억원)다.",
         parts=[P("20261002800830", num("68,754,502"))]),
    dict(id="sbl-5", corp="00877059", types=["number"], dtype=["EARNINGS"],
         q="삼성바이오로직스 3분기 매출 얼마 나왔어?",
         a="3분기 연결 매출액은 14,903억원이다.",
         parts=[P("20261021800344", num("14,903"))]),

    # 대우건설 00124540
    dict(id="dwc-1", corp="00124540", types=["number", "name"], dtype=["SUPPLY"],
         q="대우건설 동대문 전농동 재개발 따낸 거 공사비가 얼마야?",
         a="전농도시환경정비사업 6,360.8억원(부가세 제외)이다.",
         parts=[P("20260917800057", num("636,077,441,000"))]),
    dict(id="dwc-2", corp="00124540", types=["number", "name"], dtype=["SUPPLY"],
         q="대우건설이 용인 반도체 산단 공사에서 맡은 몫이 몇 퍼센트야?",
         a="계약금액 4,130억원은 당사분 48%에 해당한다.",
         parts=[P("20261013800134", r"당사분 48%")]),
    dict(id="dwc-3", corp="00124540", types=["compare", "date", "name"], dtype=["SUPPLY"],
         q="대우건설 안산 고잔 재건축이랑 창원 복합행정타운 아파트 공사 중에 공사 기간이 더 긴 건 어디야?",
         a="창원 복합행정타운(착공 후 45개월)이 안산 고잔연립5구역(41개월)보다 길다.",
         parts=[P("20261123800132", r"고잔연립5구역", r"41개월"),
                P("20261030800384", r"창원 복합행정타운", r"45개월")],
         orig="대우건설 안산 고잔 재건축이랑 창원 아파트 공사 중에 공사 기간이 더 긴 건 어디야?",
         rev="대상: 10/30 창원 아파트 계약이 복합행정타운(45개월)·상남1구역(35개월) 두 건이라 비교 결과가 갈림. 복합행정타운으로 특정."),
    dict(id="dwc-4", corp="00124540", types=["number"], dtype=["EARNINGS"],
         q="대우건설 올해 3분기까지 새로 수주한 게 누적으로 얼마나 돼?",
         a="신규수주(누적)는 124,782억원이다.",
         parts=[P("20261027800048", num("124,782"))]),
    dict(id="dwc-5", corp="00124540", types=["name"], dtype=["SUPPLY"],
         q="대우건설 창원 복합행정타운 공사 발주한 회사가 대우건설 계열사야?",
         a="그렇다. 계약상대 창원디앤티(주)는 계열회사다.",
         parts=[P("20261030800384", r"창원디앤티", r"계열회사")],
         orig="대우건설 창원 공사 발주한 회사가 대우건설 계열사야?",
         rev="대상: 10/30 창원 공사가 두 건(복합행정타운 발주처 창원디앤티=계열회사, 상남1구역 조합=관계 없음). 복합행정타운으로 특정."),

    # KS인더스트리 00618410
    dict(id="ksi-2", corp="00618410", types=["name"], dtype=["MAJOR_HOLDER", "RIGHTS"],
         q="KS인더스트리 9월 증자 이후에 최대주주가 누구로 바뀌었어?",
         a="(주)이메디슨이 4,885,993주(49.3%)로 최대주주가 됐다.",
         parts=[P("20261001900530", r"이메디슨", num("4,885,993"), r"최대주주")]),
    dict(id="ksi-3", corp="00618410", types=["number", "name"], dtype=["CB"],
         q="KS인더스트리 19회차 전환사채, 9월 30일 정정 기준으로 주식 전환 가격이 얼마야?",
         a="9/30 기재정정 후 19회차 전환가액은 주당 1,623원이다(정정 전 1,440원).",
         parts=[P("20260930000448", num("1,623"))],
         orig="KS인더스트리 19회차 전환사채 주식 전환 가격이 얼마야?",
         rev="시점: 전환가액이 9/30 기재정정으로 1,440원→1,623원으로 바뀜(정정 1회). 정정 기준을 질문에 넣음."),
    dict(id="ksi-4", corp="00618410", types=["number", "reason"], dtype=["RIGHTS"],
         q="KS인더스트리 10월 15일에 결정한 증자에서 빚 갚는 데 쓰는 돈은 얼마야?",
         a="채무상환자금 2,600,000,000원(운영자금 2,399,999,059원)이다.",
         parts=[P("20261015000184", num("2,600,000,000"))]),
    dict(id="ksi-5", corp="00618410", types=["reason", "name"], dtype=["MAJOR_HOLDER"],
         q="이메디슨이 KS인더스트리 지분을 산 목적이 뭐래?",
         a="지분인수 목적은 경영참여다.",
         parts=[P("20261001900530", r"지분인수목적", r"경영참여")]),

    # 휴맥스 00787057
    dict(id="hmx-1", corp="00787057", types=["reason"], dtype=["MAJOR_HOLDER"],
         q="휴맥스 최대주주가 10월 1일에 왜 바뀐 거야?",
         a="휴맥스가 최대주주였던 휴맥스홀딩스를 흡수합병해서 최대주주가 변대규 외 7명으로 바뀌었다.",
         parts=[P("20261001900577", r"흡수합병으로 인한 최대주주 변경")]),
    dict(id="hmx-3", corp="00787057", types=["name"], dtype=["MAJOR_HOLDER", "RIGHTS"],
         q="휴맥스 증자 물량 받아간 제이투비, 대주주 쪽 회사야?",
         a="제이투비는 기존 최대주주 변대규의 특수관계인이며 증자 후 최대주주가 됐다.",
         parts=[P("20261028900680", r"제이투비", r"특수관계인", num("939,849"))]),
    dict(id="hmx-4", corp="00787057", types=["number", "name"], dtype=["CB"],
         q="휴맥스 27회차 전환사채 만기 때 이자는 몇 퍼센트야?",
         a="27회차 만기이자율은 3.5%(표면이자율 0.0%)다.",
         parts=[P("20261022000365", r"만기이자율 \(%\) \| 3\.5", round_no(27))]),
    dict(id="hmx-5", corp="00787057", types=["number", "compare"], dtype=["RIGHTS", "CB"],
         q="휴맥스 유상증자 신주 수랑 전환사채로 생길 주식 수가 같다던데, 몇 주야?",
         a="둘 다 939,849주다.",
         parts=[P("20261014000405", num("939,849"), r"신주의 종류와 수"),
                P("20261022000365", num("939,849"), round_no(27))]),
    dict(id="hmx-6", corp="00787057", types=["number"], dtype=["MAJOR_HOLDER"],
         q="휴맥스 두 번째로 최대주주 바뀐 뒤에 제이투비 지분이 특수관계인 포함 몇 퍼센트야?",
         a="제이투비 외 7명 1,938,924주, 25.77%다(제이투비 단독 13.82%).",
         parts=[P("20261028900680", num("25.77"))],
         orig="휴맥스 두 번째로 최대주주 바뀐 뒤에 제이투비 쪽 지분이 몇 퍼센트야?",
         rev="대상: '제이투비 쪽'이 특수관계인 합산(25.77%)인지 단독(13.82%)인지 불명확. '특수관계인 포함'으로 명시."),

    # 우진비앤지 00103547
    dict(id="wjb-1", corp="00103547", types=["name"], dtype=["MAJOR_HOLDER"],
         q="우진비앤지 이제 누가 회사 주인이야?",
         a="제이글로벌신기술투자조합 외 1인(3,562,328주, 39.01%)이다.",
         parts=[P("20261125900782", r"제이글로벌신기술투자조합", r"최대주주")]),
    dict(id="wjb-2", corp="00103547", types=["number", "name"], dtype=["CB"],
         q="우진비앤지 6회차 전환사채는 한 주에 얼마로 주식 바꿔줘?",
         a="6회차 전환가액은 주당 2,734원이다.",
         parts=[P("20261117000259", num("2,734"), round_no(6))]),
    dict(id="wjb-3", corp="00103547", types=["date"], dtype=["RIGHTS"],
         q="우진비앤지가 11월에 정한 유상증자 중에 내년에 납입하는 건 정확히 며칠에 돈이 들어와?",
         a="신주 600,000주 증자의 납입일은 2027-01-29다.",
         parts=[P("20261117000256", r"납입일", r"2027년 01월 29일", r"신주 발행가액")],
         orig="우진비앤지 유상증자 돈은 언제 들어와?",
         rev="대상: 11/17에 증자 두 건(2,200,000주 11/25 납입 완료, 600,000주 2027-01-29 예정). 납입일이 있는 청크에 "
             "주식 수가 없어 납입 연도로 특정(2027년 납입 유상증자는 하나)."),
    dict(id="wjb-4", corp="00103547", types=["number"], dtype=["MAJOR_HOLDER"],
         q="우진비앤지 새 최대주주 제이글로벌신기술투자조합의 조합 단독 지분율이 몇 퍼센트야?",
         a="제이글로벌신기술투자조합 단독 2,200,000주, 24.09%다(특수관계인 포함 최대주주등 39.01%).",
         parts=[P("20261125900782", num("24.09"))],
         orig="우진비앤지 최대주주 바뀌고 나서 그쪽 지분율이 몇 퍼센트야?",
         rev="대상: '그쪽'이 최대주주등 합산(39.01%)인지 조합 단독(24.09%)인지 불명확. '조합 단독'으로 명시."),
    dict(id="wjb-5", corp="00103547", types=["number", "name"], dtype=["CB"],
         q="우진비앤지 6회차 전환사채 규모가 얼마야?",
         a="권면총액 60억원이다.",
         parts=[P("20261117000259", num("6,000,000,000"), round_no(6))]),

    # 넥사다이내믹스 01440153
    dict(id="nxd-1", corp="01440153", types=["reason", "name"], dtype=["CB"],
         q="넥사다이내믹스 8회차 전환사채로 모은 돈은 어디에 써?",
         a="80억원 전액 채무상환자금이다.",
         parts=[P("20260824000329", r"채무상환자금", num("8,000,000,000"), round_no(8))]),
    dict(id="nxd-2", corp="01440153", types=["number", "name"], dtype=["CB"],
         q="넥사다이내믹스 8회 CB는 이자를 얼마나 줘?",
         a="표면이자율 3.0%, 만기이자율 5.0%다.",
         parts=[P("20260824000329", r"표면이자율 \(%\) \| 3\.0", r"만기이자율 \(%\) \| 5\.0")]),
    dict(id="nxd-3", corp="01440153", types=["reason", "number"], dtype=["MAJOR_HOLDER"],
         q="시원이노텍이 넥사다이내믹스 경영권 사들인 돈, 자기 돈이야 빌린 돈이야?",
         a="차입금 13,000,000,713원으로, 시원이노텍이 발행한 전환사채(1CB, 2CB)로 조달했다.",
         parts=[P("20260915900649", num("13,000,000,713"))]),
    dict(id="nxd-4", corp="01440153", types=["number", "name"], dtype=["SUPPLY"],
         q="넥사다이내믹스가 일본 업체랑 맺은 공급계약, 달러로 얼마야?",
         a="USD 1,150,000(원화 15.9억원), 상대방은 일본 AI 부속품 업체다.",
         parts=[P("20260918900615", r"USD ?1,150,000")]),
    dict(id="nxd-5", corp="01440153", types=["date"], dtype=["MAJOR_HOLDER"],
         q="시원이노텍이 9월 15일 증자로 받은 넥사다이내믹스 주식은 언제까지 못 팔아?",
         a="12,487,993주는 상장예정일(2026-10-08)로부터 1년간 보호예수된다.",
         parts=[P("20260915900649", num("12,487,993"), r"보호예수")],
         orig="시원이노텍이 증자로 받은 넥사다이내믹스 주식은 언제까지 못 팔아?",
         rev="대상: 시원이노텍 대상 증자가 두 건(9/15 납입 12,487,993주, 9/9 결정·11/10 정정 8,264,463주). 납입일로 특정."),

    # S-Oil 00138279
    dict(id="sol-1", corp="00138279", types=["reason"], dtype=["MAJOR_HOLDER"],
         q="에쓰오일 최대주주가 바뀌었다는데 지분율도 달라진 거야?",
         a="아니다. 아람코 계열사 간 이전이라 최대주주등의 주식 수와 지분율(63.43%)은 그대로다.",
         parts=[P("20261001800285", r"지분율에는 변동이 없습니다")]),
    dict(id="sol-3", corp="00138279", types=["number", "name"], dtype=["SUPPLY"],
         q="에쓰오일이 10월에 이수화학이랑 새로 맺은 등유 계약 금액은 얼마야?",
         a="2026-10~2027-09 Sour Heavy Kerosene 매매계약 1조 1,600억원(공급 예상물량 기준)이다.",
         parts=[P("20261020800241", num("1,160,000,000,000"))],
         orig="에쓰오일이 이수화학에 등유 파는 계약 금액은 얼마야?",
         rev="대상·시점: 이수화학 등유 계약이 10/20 신규 건과 10/19 실적 확정 정정한 직전 건(1조 7,408억) 두 건. 신규 건으로 특정."),
    dict(id="sol-4", corp="00138279", types=["number"], dtype=["EARNINGS"],
         q="에쓰오일 3분기 영업이익 얼마야?",
         a="3분기 영업이익은 1,406,653백만원이다.",
         parts=[P("20261102800404", num("1,406,653"))]),

    # HD한국조선해양 00164830
    dict(id="ksoe-1", corp="00164830", types=["number"], dtype=["EARNINGS"],
         q="HD한국조선해양 3분기 연결 영업이익 얼마야?",
         a="3분기 연결 영업이익은 14,472억원이다.",
         parts=[P("20261028800208", num("14,472"))]),
    dict(id="ksoe-2", corp="00164830", types=["number", "name"], dtype=["EARNINGS"],
         q="HD현대삼호는 3분기에 영업이익 얼마 냈어?",
         a="에이치디현대삼호 3분기 영업이익은 4,790억원이다.",
         parts=[P("20261028800202", num("4,790"))]),
    dict(id="ksoe-3", corp="00164830", types=["number", "name"], dtype=["SUPPLY"],
         q="HMM이 현대삼호에 맡긴 컨테이너선, 몇 척에 얼마야?",
         a="6척 1조 4,397억원이다.",
         parts=[P("20261020800226", num("1,439,700,000,000"))],
         orig="HMM이 현대삼호랑 현대중공업에 맡긴 컨테이너선, 각각 몇 척에 얼마야?",
         rev="대상: 현대중공업 계약 청크에 자회사명이 없어 어느 자회사인지 알 수 없음. 현대삼호로 특정."),
    dict(id="ksoe-5", corp="00164830", types=["number", "name"], dtype=["SUPPLY", "EARNINGS"],
         q="HD현대삼호는 HD한국조선해양 자산에서 몇 퍼센트 차지하는 자회사야?",
         a="자산총액비중 12.66%(2025년말 재무상태표 기준)다.",
         parts=[P("20261028800202", num("12.66")), P("20261020800226", num("12.66"))],
         orig="HD한국조선해양 입장에서 현대삼호는 자산으로 치면 얼마나 큰 자회사야?",
         rev="대상: '자산으로 치면 얼마나 큰'이 자산총액비중(12.66%)인지 자산 금액인지 불명확. 비중을 묻게 함."),
]

# Removed after adjudication. Kept here so the record of what was asked stays with the code.
DELETED = [
    dict(id="sbl-2", q="삼성바이오 유상증자로 3조 모아서 대부분 어디에 쓰는 거야?",
         reason="정답 50개 초과·시점: '3조'는 예정가 기준이고 1차 발행가 확정 뒤 2.66조·시설자금 0으로 바뀜(정정 여러 번). "
                "전제를 빼도 자금 사용 목적 표와 'PolyPeptide 인수' 문장이 증권신고서·투자설명서 정정본마다 반복돼 "
                "정규식으로 센 정답 후보가 {sbl2_regex_candidates}청크(블라인드 라벨로는 {sbl2_blind_answers}청크). 질문을 좁혀도 같은 서술이 남아 줄지 않음."),
    dict(id="ksi-1", q="KS인더스트리 10월에 결정한 유상증자 두 건, 돈 들어오는 날이 각각 언제야?",
         reason="시점(지시에 따른 삭제): 두 증자 납입일이 정정 {ksi1_payment_corrections}회로 계속 바뀌어(10/12→10/20→10/28, "
                "10/23→11/2→11/10→11/18→11/26→2027-01-15) 하나의 정답이 없음."),
    dict(id="hmx-2", q="휴맥스가 휴맥스홀딩스 합칠 때 홀딩스 주식 1주에 휴맥스 주식 몇 주 줬어?",
         reason="정답 50개 초과: 합병비율이 합병 증권신고서·정정본·투자설명서에 반복돼 블라인드 라벨 기준 정답 {hmx2_blind_answers}청크. "
                "비율은 바뀌지 않아 질문을 좁혀도 정답 수가 줄지 않음."),
    dict(id="sol-2", q="에쓰오일 지분 넘겨받은 아람코 계열사는 생긴 지 얼마나 됐어?",
         reason="실제 투자자가 하지 않을 질문(지시에 따른 삭제): 최대주주 계열사의 설립 시기."),
    dict(id="ksoe-4", q="현대삼호 컨테이너선 계약금액은 환율 얼마로 계산한 거야?",
         reason="실제 투자자가 하지 않을 질문(지시에 따른 삭제): 계약금액 환산 환율."),
    dict(id="sol-5", q="에쓰오일 지분 넘겨받으면서 ADA는 대금을 뭘로 치렀어?",
         reason="정답이 하나가 아님: 최대주주변경 공시는 채권 양도(Promissory Note), 대량보유보고서는 자기자금으로 적음."),
    dict(id="usr-3", q="삼바 유증한다던데 주식 몇 주나 새로 찍는 거야?", user_style=True,
         reason="정답 50개 초과: 신주 2,270,000주가 결정 공시·증권신고서·투자설명서·정정본·청약/발행 결과에 반복돼 블라인드 라벨 기준 정답 {usr3_blind_answers}청크. "
                "주식 수가 끝까지 바뀌지 않아 질문을 좁혀도 정답 수가 줄지 않음."),
]

# user_style questions: text and answer_chunk_ids from blind_labels.json. Only the words that pick
# the target were added (orig keeps the blind text); tags and reference answers are set here.
USER_STYLE = {
    "usr-1": dict(types=["number"], dtype=["CB"],
                  q="엘앤에프 11월 26일에 전환사채 또 냈던데 전환가 얼마로 잡혔음?",
                  a="11/26 결정한 11회차·12회차 전환사채 모두 전환가액 72,496원이다.",
                  rev="대상: '11월 말'에 11/19 발행분(9·10회차 78,937원)까지 들어가면 답이 갈림. 날짜를 넣어 11/26 두 건으로 특정."),
    "usr-2": dict(types=["number"], dtype=["BW"],
                  a="신주인수권 행사가액은 43,704원이다(11/11 정정 후에도 같다)."),
    "usr-4": dict(types=["number"], dtype=["SUPPLY"],
                  a="11/23 고잔연립5구역 재건축정비사업 4,863.76억원, 매출액대비 6.04%다."),
    "usr-5": dict(types=["name"], dtype=["MAJOR_HOLDER", "RIGHTS"],
                  a="10/1 케이에스아이1호성장투자에서 (주)이메디슨(4,885,993주, 49.3%)으로 바뀌었다."),
    "usr-6": dict(types=["name"], dtype=["RIGHTS"],
                  a="제3자배정 유상증자이고 대상은 계열회사 (주)제이투비(939,849주)다."),
    "usr-7": dict(types=["number", "reason"], dtype=["CB"],
                  a="6회차 전환가는 2,734원이고, 시가가 떨어지면 정해진 조정일마다 전환가를 낮추는 조항이 있다"
                    "(최저 조정가액 2,500원)."),
    "usr-8": dict(types=["name", "date"], dtype=["SUPPLY"],
                  q="넥사다이내믹스 9월 공급계약 상대방 어디야? 계약기간은 언제까지고",
                  a="상대방은 일본 AI 부속품 업체(실명 비공개), 계약기간은 2026-09-18부터 2027-09-18까지다.",
                  rev="대상: 범위 안 공급계약이 9/18 일본, 10/14·11/26 국내로 여러 건. 달을 넣어 9/18 건으로 특정."),
    "usr-9": dict(types=["reason", "number"], dtype=["MAJOR_HOLDER"],
                  a="아람코 계열사 간 지분 이전(AOCBV→ADA)으로 최대주주만 바뀌었고, 최대주주등 지분 63.43%"
                    "(ADA 단독 63.41%)는 그대로다."),
    "usr-10": dict(types=["number", "compare"], dtype=["SUPPLY"],
                   q="HD한국조선해양 자회사 HMM한테 배 수주한 거 몇 척이고 얼마짜리야",
                   a="10/20 HMM 컨테이너선: HD현대삼호 6척 1조 4,397억원, HD현대중공업 2척 4,799억원이다.",
                   rev="대상: 자회사 선박 수주 공시가 범위 안에 {usr10_ship_filings}건. 발주처를 넣어 10/20 HMM 두 건으로 특정."),
}


def normalize(text: str) -> str:
    return " ".join(text.split())


def source_kind(report_nm: str) -> str:
    for key, label in (("투자설명서", "투자설명서"), ("증권신고서", "증권신고서"), ("분기보고서", "정기보고서"),
                       ("반기보고서", "정기보고서"), ("사업보고서", "정기보고서"), ("정정", "정정공시")):
        if key in report_nm:
            return label
    return "기타 공시"


def git(*args, strip=True) -> str:
    out = subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return out.strip() if strip else out


def load_scope(conn, corp):
    return conn.execute("SELECT rcept_no, chunk_no, report_nm, rcept_dt, chunk_text FROM dart_chunks "
                        "WHERE corp_code = %s ORDER BY rcept_no, chunk_no", (corp,)).fetchall()


def entry(row, targets, **extra):
    rcept, no, report_nm, rcept_dt, text = row
    primary = rcept in targets
    return {"rcept_no": rcept, "chunk_no": no, "report_nm": report_nm.strip(), "rcept_dt": rcept_dt.isoformat(),
            **extra, **({} if extra else {"source": "primary" if primary else "repeated",
                                          "source_kind": "정답 공시" if primary else source_kind(report_nm)}),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "preview": normalize(text)[:100], "text": text}


IGNORE_KIND = {"ignore_superseded": "superseded", "ignore_partial": "partial"}


def finalize(question, scope, verdicts, blind_q):
    """Pattern (or blind) answers, then the adjudication, then the blind ignore lists.

    Returns (answers, ignores, log). A chunk in an ignore list is never an answer.
    """
    index = {f"{r[0]}#{r[1]}": r for r in scope}
    targets = {p["rcept"] for p in question["parts"]}
    if question.get("user_style"):
        keys = list(dict.fromkeys(blind_q["answer_chunk_ids"]))
    else:
        keys = [f"{a['rcept_no']}#{a['chunk_no']}" for a in label(question, scope)]
    answers = dict.fromkeys(keys)
    # The adjudicated verdict wins over the blind lists when it says a chunk is wrong, and for the
    # user_style questions also when it says a chunk answers.
    settled = {v["chunk_id"] for v in verdicts if v["verdict"] == "not_answer"
               or (question.get("user_style") and v["verdict"] == "answer")}
    ignores, log = {}, Counter()
    for v in verdicts:
        k = v["chunk_id"]
        if k not in index:
            raise SystemExit(f"{question['id']}: 판정 청크 {k}가 범위에 없습니다")
        if v["verdict"] == "answer":
            log["adjudication_added" if k not in answers else "adjudication_kept"] += 1
            answers[k] = None
        else:
            log["adjudication_removed"] += k in answers
            answers.pop(k, None)
            if v["verdict"] in IGNORE_KIND:
                ignores.setdefault(k, {"kind": IGNORE_KIND[v["verdict"]], "from": [], "reason": v["reason"]})
                ignores[k]["from"].append(v.get("source", "adjudication"))
    for field, kind in (("superseded_chunk_ids", "superseded"), ("partial_chunk_ids", "partial")):
        for k in (blind_q or {}).get(field, []):
            if k in settled:
                continue
            ignores.setdefault(k, {"kind": kind, "from": [], "reason": f"블라인드 라벨 {field}"})["from"].append(
                f"blind_{kind}")
    for k in ignores:
        if k in answers:
            log["ignore_overrode_answer"] += 1
            answers.pop(k)
    answer_rows = sorted((entry(index[k], targets) for k in answers),
                         key=lambda a: (a["source"] != "primary", a["rcept_no"], a["chunk_no"]))
    if not any(a["source"] == "primary" for a in answer_rows):
        raise SystemExit(f"{question['id']}: 대상 공시의 정답 청크가 없습니다")
    ignore_rows = sorted((entry(index[k], targets, kind=v["kind"], ignore_from=v["from"], reason=v["reason"])
                          for k, v in ignores.items()), key=lambda a: (a["rcept_no"], a["chunk_no"]))
    return answer_rows, ignore_rows, log


def reviewed_verdicts(adjudication, qid):
    """Adjudicated verdicts of one question; a sample_review correction replaces the verdict on its chunk."""
    review = adjudication["sample_review"]
    fixes = {r["chunk_id"]: {**r, "source": "sample_review"} for r in review["sample"] + review["same_cause"]
             if r["qid"] == qid and r.get("applied")}
    chunks = adjudication["questions"].get(qid, {}).get("chunks", [])
    return [v for v in chunks if v["chunk_id"] not in fixes] + list(fixes.values())


def label(question, scope):
    answers = {}
    for part in question["parts"]:
        patterns = [re.compile(p) for p in part["patterns"]]
        primary = 0
        for rcept, no, report_nm, rcept_dt, text in scope:
            flat = normalize(text)
            if all(p.search(flat) for p in patterns):
                is_primary = rcept == part["rcept"]
                primary += is_primary
                entry = answers.setdefault((rcept, no), {
                    "rcept_no": rcept, "chunk_no": no, "report_nm": report_nm.strip(),
                    "rcept_dt": rcept_dt.isoformat(), "source": "primary" if is_primary else "repeated",
                    "source_kind": "정답 공시" if is_primary else source_kind(report_nm),
                    "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                    "preview": flat[:100], "text": text})
                if is_primary:
                    entry["source"], entry["source_kind"] = "primary", "정답 공시"
        if not primary:
            raise SystemExit(f"{question['id']}: {part['rcept']}에서 정답 청크를 찾지 못했습니다 {part['patterns']}")
    return sorted(answers.values(), key=lambda a: (a["source"] != "primary", a["rcept_no"], a["chunk_no"]))


async def neighbours(conn_info, items):
    """Top non-answer chunks by bge-m3 cosine similarity within the issuer scope."""
    from backend import dart_rag

    vectors = await dart_rag.embed([q["question"] for q in items])
    out = {}
    with psycopg.connect(**conn_info) as conn:
        for q, vector in zip(items, vectors, strict=True):
            exclude = [f"{a['rcept_no']}#{a['chunk_no']}" for a in q["answer_chunks"] + q["ignore_chunks"]]
            rows = conn.execute(
                "SELECT rcept_no, chunk_no, report_nm, chunk_text, 1 - (embedding <=> %s::vector) AS sim "
                "FROM dart_chunks WHERE corp_code = %s AND NOT (rcept_no || '#' || chunk_no = ANY(%s)) "
                "ORDER BY embedding <=> %s::vector LIMIT 20",
                (json.dumps(vector), q["corp_code"], exclude, json.dumps(vector))).fetchall()
            # Filings repeat whole sections (a correction, the same note twice): show two different texts.
            picked, texts = [], set()
            for r in rows:
                if normalize(r[3]) not in texts and len(picked) < 2:
                    texts.add(normalize(r[3]))
                    picked.append({"rcept_no": r[0], "chunk_no": r[1], "report_nm": r[2].strip(), "text": r[3],
                                   "similarity": round(float(r[4]), 4)})
            out[q["id"]] = picked
    return out


ISSUER_ALIASES = {"00138279": ["에쓰오일"], "00164830": ["HD", "한국조선해양"], "01412725": ["두산", "퓨얼셀"],
                  "00877059": ["삼성바이오", "삼성", "바이오"]}


def lexical_overlap(question: str, chunks: list[str], corp_code: str, corp_name: str,
                    idf: dict[str, float], default_idf: float) -> tuple[float, float]:
    """(plain, idf-weighted) share of the question's Kiwi nouns/numbers found in the best answer chunk.

    Tokens are the service's own lexical tokens (dart_rag._tokens). The issuer's name is left out:
    retrieval is already scoped to that issuer, so it says nothing about copying. The weighted share
    discounts words that most chunks of the issuer contain (주식, 사채, 회사 ...).
    """
    from backend.dart_rag import _tokens

    names = {t.lower() for t in _tokens(" ".join([corp_name, *ISSUER_ALIASES.get(corp_code, [])]))}
    q = {t.lower() for t in _tokens(question)} - names
    if not q:
        return 0.0, 0.0
    weight = {t: idf.get(t, default_idf) for t in q}
    best_plain = best_weighted = 0.0
    for chunk in chunks:
        shared = q & {t.lower() for t in _tokens(chunk)}
        best_plain = max(best_plain, len(shared) / len(q))
        best_weighted = max(best_weighted, sum(weight[t] for t in shared) / sum(weight.values()))
    return best_plain, best_weighted


def scope_idf(conn, corp, size):
    """ln((N+1)/(df+1)) from the stored search_tsv, i.e. the same tokens the lexical search uses."""
    rows = conn.execute("SELECT word, ndoc FROM ts_stat(%s)",
                        (f"SELECT search_tsv FROM dart_chunks WHERE corp_code = '{corp}'",)).fetchall()
    return {w: math.log((size + 1) / (n + 1)) for w, n in rows}, math.log(size + 1)


def build(args):
    import warnings
    warnings.filterwarnings("ignore")
    env = {k: v for k, v in pg_env(args.database).items() if not k.startswith("_")}
    conn_info = {"host": env["PGHOST"], "port": env["PGPORT"], "user": env["PGUSER"],
                 "password": env["PGPASSWORD"], "dbname": env["PGDATABASE"]}
    receipts = load_receipts()
    issuers = receipts["issuers"]
    blind = json.loads(BLIND.read_text(encoding="utf-8"))
    adjudication = json.loads(ADJUDICATION.read_text(encoding="utf-8"))
    blind_q = {q["id"]: q for q in blind["questions"]}
    deleted = {d["id"] for d in DELETED}
    questions = list(QUESTIONS)
    for qid, meta in USER_STYLE.items():
        b = blind_q[qid]
        if not b["user_style"]:
            raise SystemExit(f"{qid}는 user_style 질문이 아닙니다")
        questions.append(dict(id=qid, corp=b["corp_code"], types=meta["types"], dtype=meta["dtype"],
                              q=meta.get("q", b["question"]), a=meta["a"], user_style=True,
                              parts=[P(r) for r in b["target_rcept_nos"]],
                              **({"orig": b["question"], "rev": meta["rev"]} if "q" in meta else {})))
    ids = [q["id"] for q in questions]
    if len(ids) != len(set(ids)) or deleted & set(ids):
        raise SystemExit("질문 id가 중복되거나 삭제한 질문이 남아 있습니다.")
    if set(blind_q) != set(ids) | deleted:
        raise SystemExit(f"blind_labels.json 질문과 맞지 않습니다: {sorted(set(blind_q) ^ (set(ids) | deleted))}")

    items, scope_sizes = [], {}
    with psycopg.connect(**conn_info) as conn:
        total = conn.execute("SELECT count(*) FROM dart_chunks").fetchone()[0]
        for corp in dict.fromkeys(q["corp"] for q in questions):
            scope = load_scope(conn, corp)
            scope_sizes[corp] = len(scope)
            if not re.fullmatch(r"\d{8}", corp):
                raise SystemExit(f"잘못된 corp_code {corp}")
            idf, default_idf = scope_idf(conn, corp, len(scope))
            for q in (q for q in questions if q["corp"] == corp):
                verdicts = reviewed_verdicts(adjudication, q["id"])
                answers, ignores, _ = finalize(q, scope, verdicts, blind_q.get(q["id"]))
                primary_texts = [a["text"] for a in answers if a["source"] == "primary"]
                overlap, weighted = lexical_overlap(q["q"], primary_texts, corp, issuers[corp]["corp_name"],
                                                    idf, default_idf)
                low = q.get("low")
                if not low and len(answers) > 30:
                    low = f"정답 청크가 {len(answers)}개로 많아 표시 범위를 검수해야 한다."
                items.append({
                    "id": q["id"], "question": q["q"], "reference_answer": q["a"],
                    "user_style": bool(q.get("user_style")),
                    **({"revision": {"original_question": q["orig"],
                                     "reason": q["rev"].format(**adjudication["summary"]["derived"])}} if "orig" in q else {}),
                    "corp_code": corp, "corp_name": issuers[corp]["corp_name"],
                    "scope": {"corp_code": corp, "rcept_dt_from": receipts["period"][0],
                              "rcept_dt_to": receipts["period"][1]},
                    "tags": {"disclosure_type": q["dtype"], "question_type": q["types"]},
                    "target_rcept_nos": [p["rcept"] for p in q["parts"]],
                    "answer_patterns": None if q.get("user_style") else [p["patterns"] for p in q["parts"]],
                    "label_source": ("blind_labels.json answer_chunk_ids + adjudication" if q.get("user_style")
                                     else "answer_patterns + adjudication"),
                    "candidate_count": len(scope),
                    "answer_chunk_count": len(answers),
                    "primary_chunk_count": sum(a["source"] == "primary" for a in answers),
                    "repeated_chunk_count": sum(a["source"] == "repeated" for a in answers),
                    "ignore_chunk_count": len(ignores),
                    "confidence": "low" if low else "high",
                    **({"confidence_reason": low} if low else {}),
                    "lexical_overlap": round(overlap, 3),
                    "lexical_overlap_idf": round(weighted, 3),
                    "answer_chunks": answers,
                    "ignore_chunks": ignores,
                })

    near = asyncio.run(neighbours(conn_info, items)) if not args.skip_neighbours else {}
    dart_chunks_py = ROOT / "backend" / "dart_chunks.py"
    meta = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git_commit": git("rev-parse", "HEAD"),
        "git_dirty_paths": [line[3:] for line in git("status", "--porcelain", strip=False).splitlines()],
        "corpus": {"source": receipts["source"], "period": receipts["period"],
                   "receipts_file": "data/eval/retrieval_receipts.json", "eval_database": args.database,
                   "issuers": len(issuers), "filings_ingested": sum(f["ingestable"] for i in issuers.values()
                                                                    for f in i["filings"]),
                   "total_chunks": total, "scope_chunks": scope_sizes},
        "chunking": {"function": "backend.dart_chunks.chunk_document via backend.dart_etl._document_chunks",
                     "max_chars": MAX_CHARS, "parser": "bs4 html.parser",
                     "table_rows": "header repeated in every split chunk",
                     "dart_chunks_py_git_blob": git("hash-object", str(dart_chunks_py)),
                     "dart_etl_py_git_blob": git("hash-object", str(ROOT / "backend" / "dart_etl.py"))},
        "embedding": {"model": "BAAI/bge-m3", "dtype": "float16", "normalize": True},
        "labelling": "parts[].patterns를 모두 포함하는 청크를 corp_code 범위 전체에서 찾아 정답으로 표시"
                     "(user_style 질문은 blind_labels.json의 answer_chunk_ids). 그다음 data/eval/adjudication.json의 "
                     "제3자 판정을 적용(answer 추가, not_answer 제거, ignore_* 는 ignore_chunks로 이동)하고, "
                     "sample_review의 정정(applied)이 같은 청크의 앞선 판정을 대신하며, "
                     "blind_labels.json의 partial_chunk_ids·superseded_chunk_ids를 ignore_chunks로 보냄. "
                     "rcept_no가 질문의 대상 공시와 같으면 primary, 다르면 repeated.",
        "chunk_id": "rcept_no#chunk_no; sha256은 chunk_text(UTF-8)의 해시",
        "fields": {
            "answer_chunks": "정답 청크. 순위 지표(recall@k, MRR 등)의 정답 집합.",
            "ignore_chunks": "정답도 오답도 아닌 청크. 평가할 때 검색 결과에서 먼저 빼고 남은 결과로 순위를 다시 매긴다"
                             "(정답 수에도, 오답에도 넣지 않음). kind=superseded: 정정 공시로 바뀌기 전 값을 담은 청크. "
                             "kind=partial: 답과 관련 있으나 청크만으로 질문 대상을 특정할 수 없는 청크. "
                             "ignore_from: blind_superseded·blind_partial(blind_labels.json), adjudication(제3자 판정), "
                             "sample_review(무작위 표본 검사와 같은 원인 정정).",
            "user_style": "true면 기존 질문·청크를 보기 전에 공시 기업명·제목·날짜만 보고 투자자 말투로 쓴 질문(blind_labels.json).",
            "revision": "판정 단계에서 문구를 고친 질문의 원래 문구와 이유.",
        },
        "review": review_meta(blind, adjudication, items),
    }
    for item in items:
        for a in item["answer_chunks"] + item["ignore_chunks"]:
            a.pop("text")
    OUT.write_text(json.dumps({"metadata": meta, "questions": items}, ensure_ascii=False, indent=1) + "\n",
                   encoding="utf-8")
    write_review(items, near, conn_info)
    report(items)


def review_meta(blind, adjudication, items):
    cmp, adj = blind["comparison"], adjudication["summary"]
    rewritten = [{"id": i["id"], "before": i["revision"]["original_question"], "after": i["question"],
                  "reason": i["revision"]["reason"]} for i in items if "revision" in i]
    return {
        "method": "LLM 교차검증(독립 재라벨링 + 제3자 판정), 사람 검수 없음",
        "blind_relabelling": {
            "file": "data/eval/blind_labels.json",
            "compared_against": f"data/eval/retrieval_benchmark.json @ {blind['metadata']['git_commit'][:7]}",
            "questions": cmp["questions"],
            "chunk_agreement_jaccard_micro": round(cmp["chunk_jaccard_micro"], 3),
            "chunk_agreement_detail": f"{cmp['intersection']}/{cmp['union']} (교집합/합집합, 전체 합산)",
            "question_exact_match": f"{cmp['exact_match_questions']}/{cmp['questions']}",
            "mismatch_questions": cmp["mismatch_questions"],
        },
        "adjudication": {
            "file": "data/eval/adjudication.json",
            "judge": adjudication["metadata"]["judge"],
            "mismatch_questions": adj["mismatch_questions"],
            "judged_questions": adj["judged_questions"],
            "not_judged": adj["not_judged"],
            "mismatch_chunks_judged": adj["mismatch_chunks_judged"],
            "existing_only_verdicts": adj["existing_only"],
            "blind_only_verdicts": adj["blind_only"],
            "extra_chunks_judged": adj["extra_chunks"],
            "note": "판정 수에는 이후 삭제한 질문의 청크도 들어 있다.",
        },
        "random_sample": {k: adj["random_sample"][k] for k in
                          ("seed", "size", "draw", "questions", "chunks_checked", "value_present_chunks",
                           "note", "missing_search")},
        "sample_review": adj["sample_review"],
        "derived_counts": adj["derived"],
        "matched_search": adj["matched_search"],
        "user_style_adjudication": adj["user_style"],
        "limitations": adjudication["metadata"]["limitations"],
        "question_changes": {
            "before": cmp["questions"] + blind["metadata"]["user_style_questions"],
            "after": len(items),
            "deleted_count": len(DELETED),
            "rewritten_count": len(rewritten),
            "deleted": [{"id": d["id"], "question": d["q"], "user_style": bool(d.get("user_style")),
                         "reason": d["reason"].format(**adj["derived"])} for d in DELETED],
            "rewritten": rewritten,
            "criteria": "정답이 하나로 정해지고 시점에 따라 바뀌지 않을 것. 실제 투자자가 할 질문일 것. 정답 50청크 이하. "
                        "user_style 질문은 말투를 유지하고 대상을 특정하는 단어만 넣음.",
        },
    }


def write_review(items, near, conn_info):
    with psycopg.connect(**conn_info) as conn:
        def text(rcept, no):
            return conn.execute("SELECT chunk_text FROM dart_chunks WHERE rcept_no=%s AND chunk_no=%s",
                                (rcept, no)).fetchone()[0]

        lines = ["# 검색 평가셋 검수 (retrieval_benchmark.json)", "",
                 "질문마다 정답 청크 원문과, 같은 기업 범위에서 bge-m3 임베딩으로 질문과 가장 가깝지만 정답이 아닌 "
                 "청크 2개를 나란히 둡니다. 정답 청크가 여러 개면 정답 공시 원본(primary) 1개를 전문으로 보이고 "
                 "나머지는 ID와 앞부분만 적습니다.", "",
                 "검수할 때 볼 점: 정답 청크에 실제로 답이 있는지, 빠진 정답 청크가 없는지, "
                 "헷갈리는 청크가 사실은 정답인지.", ""]
        for item in items:
            answers = item["answer_chunks"]
            lines += [f"## {item['id']} · {item['corp_name']} ({item['corp_code']})", "",
                      f"**질문** {item['question']}", "",
                      f"**참고 답** {item['reference_answer']}", "",
                      f"- 유형: {', '.join(item['tags']['disclosure_type'])} / {', '.join(item['tags']['question_type'])}",
                      f"- 후보 청크 {item['candidate_count']:,}개 · 정답 청크 {item['answer_chunk_count']}개 "
                      f"(primary {item['primary_chunk_count']}, repeated {item['repeated_chunk_count']}) · "
                      f"단어 겹침 {item['lexical_overlap']:.0%} (IDF 가중 {item['lexical_overlap_idf']:.0%}) · "
                      f"confidence {item['confidence']}"]
            if item.get("confidence_reason"):
                lines.append(f"- 확신 낮은 이유: {item['confidence_reason']}")
            if item["user_style"]:
                lines.append("- user_style 질문 (정답: 블라인드 라벨 + 제3자 판정)")
            if "revision" in item:
                lines.append(f"- 고친 질문. 원래 문구: {item['revision']['original_question']} / 이유: "
                             f"{item['revision']['reason']}")
            first = next(a for a in answers if a["source"] == "primary")
            lines += ["", f"### 정답 청크 `{first['rcept_no']}#{first['chunk_no']}` ({first['report_nm']})", "",
                      "```text", text(first["rcept_no"], first["chunk_no"]).strip(), "```", ""]
            others = [a for a in answers if a is not first]
            if others:
                lines.append(f"<details><summary>나머지 정답 청크 {len(others)}개</summary>\n")
                for a in others:
                    lines.append(f"- `{a['rcept_no']}#{a['chunk_no']}` {a['source']} · {a['source_kind']} · "
                                 f"{a['report_nm']} — {a['preview']}")
                lines += ["", "</details>", ""]
            if item["ignore_chunks"]:
                lines.append(f"<details><summary>ignore 청크 {len(item['ignore_chunks'])}개 (정답도 오답도 아님)</summary>\n")
                for a in item["ignore_chunks"]:
                    lines.append(f"- `{a['rcept_no']}#{a['chunk_no']}` {a['kind']} · {', '.join(a['ignore_from'])} · "
                                 f"{a['report_nm']} — {a['reason']}")
                lines += ["", "</details>", ""]
            for i, n in enumerate(near.get(item["id"], []), 1):
                lines += [f"### 헷갈릴 만한 청크 {i} `{n['rcept_no']}#{n['chunk_no']}` "
                          f"({n['report_nm']}, 코사인 {n['similarity']})", "",
                          "```text", n["text"].strip()[:1200], "```", ""]
            lines += ["---", ""]
    REVIEW.write_text("\n".join(lines), encoding="utf-8")


def report(items):
    print(f"질문 {len(items)}개 (user_style {sum(i['user_style'] for i in items)}개, "
          f"고친 질문 {sum('revision' in i for i in items)}개, 삭제 {len(DELETED)}개)")
    counts = sorted(i["answer_chunk_count"] for i in items)
    print(f"정답 청크 수: 합계 {sum(counts)} / 최소 {counts[0]} / 중앙 {counts[len(counts) // 2]} / 최대 {counts[-1]}")
    print("정답 청크 수 분포:", {b: sum(lo <= c <= hi for c in counts) for b, (lo, hi) in
                            {"1": (1, 1), "2-3": (2, 3), "4-10": (4, 10), "11-30": (11, 30), "31-50": (31, 50),
                             "51+": (51, 10 ** 9)}.items()})
    print(f"ignore 청크: 합계 {sum(i['ignore_chunk_count'] for i in items)} "
          f"(superseded {sum(a['kind'] == 'superseded' for i in items for a in i['ignore_chunks'])}, "
          f"partial {sum(a['kind'] == 'partial' for i in items for a in i['ignore_chunks'])}), "
          f"질문 {sum(i['ignore_chunk_count'] > 0 for i in items)}개")
    by_corp = Counter(i["corp_name"] for i in items)
    print("기업별 질문 수:", dict(by_corp))
    cands = sorted(i["candidate_count"] for i in items)
    print(f"질문당 후보 청크: 최소 {cands[0]:,} / 중앙 {cands[len(cands) // 2]:,} / 최대 {cands[-1]:,}")
    print("공시 유형 태그:", dict(Counter(t for i in items for t in i["tags"]["disclosure_type"])))
    print("질문 유형 태그:", dict(Counter(t for i in items for t in i["tags"]["question_type"])))
    for key, label_ in (("lexical_overlap", "단어 겹침"), ("lexical_overlap_idf", "IDF 가중 단어 겹침")):
        ov = sorted(i[key] for i in items)
        print(f"{label_}: 평균 {sum(ov) / len(ov):.2f} / 중앙 {ov[len(ov) // 2]:.2f} / 최대 {ov[-1]:.2f}")
    for i in items:
        if i["lexical_overlap_idf"] > OVERLAP_WARN:
            print(f"  경고: IDF 가중 겹침 {i['lexical_overlap_idf']:.0%} (단순 {i['lexical_overlap']:.0%}) "
                  f"{i['id']} {i['question']}")
    print(f"정답 청크 {MANY_ANSWERS}개 초과:")
    for i in items:
        if i["answer_chunk_count"] > MANY_ANSWERS:
            kinds = Counter(a["source_kind"] for a in i["answer_chunks"])
            print(f"  {i['id']} {i['answer_chunk_count']}개 {dict(kinds)}")
    print("confidence low:", [i["id"] for i in items if i["confidence"] == "low"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database", default=EVAL_DB)
    parser.add_argument("--skip-neighbours", action="store_true", help="GPU 없이 헷갈리는 청크 검색 생략")
    build(parser.parse_args())


if __name__ == "__main__":
    main()
