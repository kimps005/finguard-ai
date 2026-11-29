"""일치 라벨 표본(1차)과 전체 평가셋 표본(2차)의 청크별 판정.

판정 기준 (2차 표본을 뽑기 전에 커밋했고, 결과를 본 뒤 바꾸지 않는다)
  청크(공시 제목·날짜 포함)만으로 질문의 대상과 시점이 식별되고 값이 맞으면 정답.

경계 사례
  1. 질문이 여러 부분이면 그중 하나에 답하는 청크도 정답. 단 그 부분의 대상과 시점이 식별돼야 한다.
  2. 이름이 없어도 같은 기업 범위 안에 그 종류의 대상이 하나뿐이면(예: 범위 안 전환사채가 한 건) 식별된 것으로 본다.
     공시 제목이 사채 종류를 구별하면 그것도 식별로 본다.
  3. 시점은 접수일로 식별돼도 된다. 정정 전 공시에 값이 하나뿐이면 그 값은 접수일로 식별된다
     (sbl-1의 10/1 이전 공시). '예정'·'1차'처럼 칸 이름이 시점을 구별해도 식별된다.
  4. 같은 공시 안에 모양이 같고 값이 다른 표(정정 전·후, 당기·전기)가 있는데 청크에 구별할 표시가 없으면 식별되지 않는다
     -> ignore_partial. 우연히 맞는 값이어도 정답이 아니다.
  5. 같은 기업의 다른 대상(다른 증자·회차·상대방·자회사) 공시에 모양이 같은 청크가 있고 이 청크에 대상을 구별할 표시가 없으면
     식별되지 않는다 -> ignore_partial. 구별되는 값(주식 수 등)이 있어도 질문에 없는 값이면 구별 표시로 치지 않는다.
     질문이 공시일을 지정했고 그 날 낸 공시면 구별된다.
  6. 질문의 값이 정정으로 바뀌지 않았으면 정정 공시의 청크도 1~5를 만족하는 한 정답이다.
  7. 같은 뜻의 다른 표기(억원/원, 반올림)와 한 청크 안의 숫자로 바로 계산되는 값은 값이 맞는 것으로 본다.
  8. 예·아니오나 이유를 묻는 질문은 그 판단의 근거가 청크에 적혀 있어야 정답. 주제만 같으면 ignore_partial.
  9. ignore 라벨은 답과 관련 있으나 1~8로 정답이 아니면 맞다. 1~8로 정답이면 answer, 답과 관련이 없거나
     (다른 대상의 값, 숫자만 우연히 같음) 질문에 틀린 답을 주는 청크면 not_answer이고 둘 다 라벨 오류다.
     정정 전 값은 ignore_superseded로 맞다.
 10. 글이 같은 청크는 공시 제목·날짜가 결론을 바꾸지 않는 한 같은 판정을 한다.

오류율은 청크별 판정 행에서 계산하고, 정답 라벨과 ignore 라벨을 따로 낸다. 머지 조건은 정답 라벨의 오류율(청크 단위)이다.

1차 표본: 두 라벨이 완전히 일치했고 남아 있는 질문에서 뽑음(draw). 2차 표본: 남은 질문에서 1차 10문항을 빼고,
ignore 청크가 있는 층과 없는 층으로 나눠 비례 배분하되 ignore 층을 최소 3문항으로 뽑음(draw2). 층은 추출 전에 저장한
data/eval/snapshots/sample2_labels.json의 라벨로 정한다.

adjudicate_retrieval_benchmark.py가 이 행들을 data/eval/adjudication.json에 쓴다.
"""

from collections import Counter
import random

SEED = 20261129
SIZE = 10


def draw(comparison, deleted):
    """(population, sample): agreed questions still in the benchmark, and the drawn ones."""
    population = sorted(r["id"] for r in comparison if r["exact"] and r["id"] not in deleted)
    return population, random.Random(SEED).sample(population, SIZE)


SEED2 = 20261130
MIN_IGNORE_QUESTIONS = 3


def draw2(labels, first):
    """(strata, sample): stratified by whether the question has ignore chunks; one Random, ignore stratum first."""
    rest = sorted(q for q in labels if q not in first)
    strata = {"with_ignore": [q for q in rest if labels[q]["ignore"]],
              "without_ignore": [q for q in rest if not labels[q]["ignore"]]}
    k = max(MIN_IGNORE_QUESTIONS, round(SIZE * len(strata["with_ignore"]) / len(rest)))
    rng = random.Random(SEED2)
    return strata, rng.sample(strata["with_ignore"], k) + rng.sample(strata["without_ignore"], SIZE - k)


def R(qid, ids, verdict, reason, evidence, cause=None, twin=None):
    """twin: (chunk id, regex) of a chunk that shows why this one cannot identify its target."""
    return {"qid": qid, "ids": ids, "verdict": verdict, "reason": reason, "evidence": evidence,
            "cause": cause, "twin": twin}


def C(rcept, *numbers):
    return [f"{rcept}#{n}" for n in numbers]


SEC, PRO = "20261001000477", "20261001000485"  # 10/1 [발행조건확정]증권신고서, [기재정정]투자설명서
CAUSES = {
    "before_after_unmarked": "같은 공시 안에 정정 전·후(또는 당분기·전분기) 표가 같은 모양으로 있는데, 어느 쪽인지 알려 주는 "
                             "머리글이 다른 청크로 잘려 이 청크에는 없다.",
    "target_unnamed": "질문이 지정한 상대방·자회사·증자·보고자가 이 청크에 없고, 같은 틀로 쓴 다른 대상의 청크가 범위 안에 있다.",
}
SALE_TABLE, STOCK_TABLE = r"보통주 \| 2,270,000 \| 2,500 \| [\d,]+", r"기명식 보통주 \| 2,270,000 \| 2,500 \| [\d,]+"
TERMS = r"주당 모집가액 또는 매출가액 \| 예정가액 \| [\d,]+"
BEFORE_OCT = "1차 발행가 확정(10/1) 전에 낸 공시이고 공시 안의 모집가액이 이 값 하나라 접수일로 처음 값임을 알 수 있다."
SAMPLE = [
    R("dfc-3", C("20261013000355", 10) + C("20261111000269", 28), "answer",
      "전환사채 공시의 '전환에 따라 발행할 주식' 칸에 주식수와 총수 대비 비율이 있다.", r"주식수 \| 6,864,360.{0,120}7\.74"),
    R("dfc-3", C("20261013000355", 26) + C("20261111000269", 44), "answer",
      "범위 안 전환사채는 이 한 건이고, 전환에 따라 발행할 주식수가 적혀 있다.", r"금번 발행한 전환에 따라 발행할 주식수 6,864,360주"),
    R("dfc-3", C("20261013000355", 35) + C("20261111000269", 57), "answer",
      "3,000억원 신규 발행분의 전환가능주식수.", r"신규 발행 사채권 \| 300,000,000,000 \| 43,704 \| \(B\) \| 6,864,360"),
    R("lnf-4", C("20260917800658", 2), "ignore_partial",
      "달러 금액은 있으나 상대방 SK온이 없다. LG에너지솔루션 계약 공시(11/3)에 같은 문장의 청크가 있다.",
      r"총 3년간 LFP 양극재 공급에 대한 USD 118,200,000 규모의 계약", "target_unnamed",
      ("20261103800128#2", r"총 4년간 LFP 양극재 공급에 대한 USD 774,000,000 규모의 계약")),
    R("ksoe-3", C("20261020800226", 2), "answer", "HMM 컨테이너선 6척 금액과 자회사명 현대삼호(질문의 절반).",
      r"컨테이너선 6척 \| 2\. 계약내역 \| 계약금액\(원\) \| 1,439,700,000,000"),
    R("ksoe-3", C("20261020800229", 2), "ignore_partial",
      "HMM 2척 금액은 있으나 자회사명(현대중공업)이 없다. 자회사명은 앞 청크(#1)에만 있어 '현대중공업에 맡긴' 쪽인지 알 수 없다.",
      r"컨테이너선 2척 \| 2\. 계약내역 \| 계약금액\(원\) \| 479,900,000,000", "target_unnamed",
      ("20261020800226#2", r"컨테이너선 6척 \| 2\. 계약내역 \| 계약금액\(원\) \| 1,439,700,000,000")),
    R("dwc-4", C("20261027800048", 2), "answer", "2026.3Q 실적표의 신규수주(누적).", r"신규수주\(누적\) \| 124,782"),
    R("sol-4", C("20261102800404", 2), "answer", "3Q'26 영업이익 당해실적.", r"영업이익 \| 당해실적 \| 1,406,653"),
    R("sol-4", C("20261116000262", 104), "answer", "제52기 3분기 3개월 영업이익.", r"영업이익\(손실\) \| 1,406,653"),
    R("ksoe-2", C("20261028800202", 3), "answer",
      "자회사명은 없으나 범위 안 자회사 잠정실적 공시는 현대삼호 것뿐이고, '26.3Q 분기 실적은 이 공시 하나다.",
      r"영업이익 \| 당해실적 \| 4,790"),
    R("sbl-1", C("20260828000001", 6), "answer", "8/28 최초 결정 공시의 예정발행가.", r"예정발행가 \| 보통주식 \(원\) \| 1,322,000"),
    R("sbl-1", C("20260828001676", 23) + C("20260911000480", 187) + C("20260914000001", 22), "answer", BEFORE_OCT,
      SALE_TABLE),
    R("sbl-1", C("20260828001676", 36) + C("20260911000480", 200) + C("20260914000001", 35), "answer", BEFORE_OCT,
      STOCK_TABLE),
    R("sbl-1", C("20260828001676", 39) + C("20260911000480", 203) + C("20260914000001", 38), "answer",
      "모집예정가액 산식.", r"모집예정가액 \(1,322,000원\)"),
    R("sbl-1", C("20260828001676", 42) + C("20260911000480", 206) + C("20260914000001", 41), "answer",
      "예정발행가액 산정표.", r"예정발행가액 \| 1,322,000"),
    R("sbl-1", C("20260828001676", 63) + C("20260911000480", 227) + C("20260914000001", 62), "answer",
      "1차 발행가 확정(10/1) 전 공시의 예정가액.", TERMS),
    R("sbl-1", C("20260828001676", 647) + C("20260911000480", 817) + C("20260914000001", 652), "answer",
      "예정발행가액 칸.", r"예정발행가액 \| 1,322,000원"),
    R("sbl-1", C("20260914000001", 1), "answer", "투자설명서 표지의 예정 모집가액.", r"모집가액 : \| 1,322,000원 \(예정\)"),
    R("sbl-1", C(SEC, 38) + C(PRO, 39), "answer",
      "산식 이름이 '모집예정가액'이라 같은 공시의 '1차 발행가액' 산식과 구별된다.", r"모집예정가액 \(1,322,000원\)"),
    R("sbl-1", C(SEC, 41) + C(PRO, 42), "answer",
      "칸 이름이 '예정발행가액'이라 같은 공시의 '1차 발행가액' 칸과 구별된다.", r"예정발행가액 \| 1,322,000"),
    R("sbl-1", C(SEC, 69) + C(PRO, 70), "answer",
      "칸 이름이 '예정발행가액'이고 기산일이 8/27이라 같은 공시의 '1차 발행가액' 표와 구별된다.", r"예정발행가액 \| 1,322,000원"),
    R("sbl-1", C(PRO, 7), "answer", "정정표에 정정 전 1,322,000원(예정)과 정정 후 1,174,000원이 함께 있다.",
      r"모집가액 : 1,322,000원 \(예정\)"),
    R("sbl-1", C("20261116001659", 1800), "answer", "유상증자 경과에 예정발행가액과 이후 1차·확정 발행가액이 함께 있다.",
      r"예정발행가액: 1,322,000원"),
    R("sbl-1", C("20261001000449", 8), "ignore_partial",
      "정정 전 표지만 정정 전이라는 표시가 없다. 바로 다음 청크가 같은 표·같은 '예정발행가' 칸에 1,174,000원이다.",
      r"예정발행가 \| 보통주식 \(원\) \| 1,322,000", "before_after_unmarked",
      ("20261001000449#9", r"예정발행가 \| 보통주식 \(원\) \| 1,174,000")),
    *(R("sbl-1", C(f, n), "ignore_partial",
        "10/1 정정 공시의 정정 전 표인데 그 표시가 없다. 같은 공시에 같은 표가 1,174,000원으로 또 있어 처음 예정가인지 알 수 없다.",
        rx, "before_after_unmarked", (f"{f}#{t}", rx))
      for f, n, t, rx in ((SEC, 9, 22, SALE_TABLE), (SEC, 35, 44, STOCK_TABLE), (SEC, 53, 59, TERMS),
                          (PRO, 10, 23, SALE_TABLE), (PRO, 36, 45, STOCK_TABLE), (PRO, 54, 60, TERMS))),
    R("dfc-5", C("20261127800155", 1), "answer", "내포그린에너지 LTSA의 계약기간 종료일.", r"종료일 \| 2036-11-30"),
    R("sbl-3", C("20260910800388", 1), "answer", "9월 계약금액(비교 질문의 절반).", r"계약금액\(원\) \| 350,773,297,800"),
    R("sbl-3", C("20261103800043", 1), "answer", "11월 계약금액(비교 질문의 절반).", r"계약금액\(원\) \| 434,322,560,000"),
    R("ksoe-5", C("20261020800226", 2) + C("20261028800202", 5, 6) + C("20260827800388", 5, 6)
      + C("20260914800395", 5, 6) + C("20261019800441", 5, 6) + C("20261123800187", 2) + C("20261124800666", 5, 6),
      "answer", "자회사명 현대삼호와 자산총액비중이 함께 있다.",
      r"자회사명 : 에이치디현대삼호\(주\) - 자산총액비중 : 12\.66%"),
]

# The same causes in other questions. Found by comparing every answer chunk of the benchmark with the chunks of
# the same issuer whose text is equal once numbers are masked, then reading the pairs.
REGION, PRODUCT = r"지역 합계 \| [\d,]+", r"제품과 용역 합계 \| [\d,]+"
ISSUE = r"보통주식 \(주\) \| [\d,]+"
SAME_CAUSE = [
    *(R("ksi-3", C("20260930000448", n), "ignore_partial",
        "정정 후 표인데 그 표시가 없다. 같은 공시에 같은 표가 정정 전 값 1,440원으로 또 있다.",
        r"신규 발행 사채권 \| 7,000,000,000 \| 1,623", "before_after_unmarked",
        ("20260930000448#29", r"신규 발행 사채권 \| 7,000,000,000 \| 1,440")) for n in (32, 71)),
    *(R("sbl-5", C("20261116001659", n), "ignore_partial",
        "당분기라는 표시가 앞 청크에만 있다. 같은 보고서에 같은 표가 전분기 값으로 또 있어 어느 해 3개월인지 알 수 없다.",
        rx, "before_after_unmarked", (f"20261116001659#{t}", rx))
      for n, t, rx in ((143, 146, REGION), (941, 944, REGION), (550, 553, PRODUCT), (1325, 1328, PRODUCT))),
    *(R("ksi-4", C(f, 9), "ignore_partial",
        "정정 공시인데 최초 결정일(10/15)이 없다. 10/2에 공시한 다른 증자의 정정 공시에 같은 표가 있어 어느 증자인지 알 수 없다.",
        ISSUE, "target_unnamed", ("20261030000683#15", ISSUE))
      for f in ("20261023000388", "20261102000212", "20261110000317", "20261118000231", "20261126000859")),
    R("nxd-5", C("20260824000324", 10), "ignore_partial",
      "1년 예탁 문구만 있고 시원이노텍·9/15·주식 수가 없다. 다른 증자 공시(9/9)에 같은 문장이 있다.",
      r"그 예탁일부터 1년간", "target_unnamed", ("20260909000002#10", r"그 예탁일부터 1년간")),
    R("hmx-6", C("20261105000443", 28), "ignore_partial",
      "비율 25.77만 있고 누구의 보유분인지 없다. 이전 보고서에 같은 표가 15.17로 있다.",
      r"7,524,831 \| - \| 25\.77", "target_unnamed", ("20261028000476#73", r"6,584,982 \| - \| 15\.17")),
    R("wjb-3", C("20261117000256", 6), "ignore_partial",
      "납입일은 있으나 60만 주라는 표시가 없다. 같은 날 낸 220만 주 증자 공시에 같은 표가 다른 납입일로 있다.",
      r"납입일 \| 2027년 01월 29일", "target_unnamed", ("20261117000231#6", r"납입일 \| 2026년 11월 25일")),
]

# The only answer chunk of these questions was wrong for the old wording. The developer chose to reword the
# question so that the chunk identifies its target; the verdict above still counts as an error.
REASON = "정답 청크가 하나뿐이라 ignore로 옮기는 대신 그 청크가 대상을 특정하도록 질문 문구를 고쳤다."
REWORDED = {"lnf-4": REASON, "wjb-3": REASON}


def rows(rules, label_of, chunk, quote, text_group):
    out = []
    for rule in rules:
        for k in rule["ids"]:
            nm, dt, _ = chunk(k)
            row = {"qid": rule["qid"], "chunk_id": k, "label": label_of(rule["qid"], k), "verdict": rule["verdict"],
                   "reason": rule["reason"], "report_nm": nm, "rcept_dt": dt, "quote": quote(k, rule["evidence"]),
                   "text_group": text_group(k)}
            if rule["cause"]:
                row |= {"cause": rule["cause"], "applied": rule["qid"] not in REWORDED}
                if rule["twin"]:
                    t, rx = rule["twin"]
                    row["twin"] = {"chunk_id": t, "quote": quote(t, rx)}
            out.append(row)
    if len({(r["qid"], r["chunk_id"]) for r in out}) != len(out):
        raise SystemExit("표본 판정 중복")
    return out


def wrong(row):
    return row["verdict"].split("_")[0] != row["label"]  # answer / ignore; not_answer is always wrong


def summarize(sample, same_cause, population, questions):
    errors = [r for r in sample if wrong(r)]
    fixed = [r for r in errors + same_cause if r["applied"]]
    texts = {(r["qid"], r["text_group"]) for r in sample}
    bad_texts = {(r["qid"], r["text_group"]) for r in errors}
    return {
        "seed": SEED, "size": SIZE, "population": population, "questions": questions,
        "draw": f"random.Random({SEED}).sample(sorted(완전 일치이면서 남아 있는 질문 id), {SIZE}), "
                "scripts/sample_review_retrieval.py draw()",
        "chunks_judged": len(sample),
        "label_counts": {k: sum(r["label"] == k for r in sample) for k in ("answer", "ignore")},
        "verdicts": dict(sorted(Counter(r["verdict"] for r in sample).items())),
        "wrong_chunks": len(errors), "error_rate_percent": round(len(errors) * 100 / len(sample), 1),
        "wrong_chunks_by_cause": dict(sorted(Counter(r["cause"] for r in errors).items())),
        "questions_with_errors": sorted({r["qid"] for r in errors}),
        "distinct_texts": len(texts), "distinct_texts_with_errors": len(bad_texts),
        "per_question": {q: {"chunks": sum(r["qid"] == q for r in sample),
                             "wrong": sum(r["qid"] == q for r in errors)} for q in questions},
        "same_cause": {"found": len(same_cause),
                       "by_cause": dict(sorted(Counter(r["cause"] for r in same_cause).items())),
                       "per_question": dict(Counter(r["qid"] for r in same_cause))},
        "labels_fixed": len(fixed), "fixed_by_rewording": len(errors) + len(same_cause) - len(fixed),
        "reworded": REWORDED, "causes": CAUSES,
        "judge": "Claude Opus 5.5, 라벨·판정 작업에 참여하지 않은 세션(같은 모델 계열)",
        "note": "오류율은 표본 청크 단위. 모집단이 작아 이전 값 확인 표본과 겹치는 질문이 있다. 표본 문항에 ignore 청크가 "
                "없어 ignore 라벨의 오류율은 측정하지 못했다. 정답으로 표시되지 않은 청크(누락)는 이 검사 대상이 아니다. "
                "판정 때 현재 라벨이 '정답'이라는 것을 알고 있었다. 같은 원인 검사는 숫자를 가린 글이 같은 청크 짝에 한정되고, "
                "그 밖에는 공급계약·실적·전환 조건 질문 일부의 정답 청크만 읽었다.",
    }


# Second sample (draw2), judged with the criteria at the top of this file.
CAUSES2 = {
    "direction_missing": "계약 상대방·주식 수·비율만 있고 산 것인지 판 것인지, 보유 비율인지가 없다(기준 8).",
    "identified_but_ignored": "공시 제목이나 보고사유로 대상이 특정되고 값도 맞는데 ignore에 들어 있었다(기준 2).",
}
H, U = "hmx-5", "usr-9"
HOLD, ADA = "20261102000310", "20261002000274"
SAMPLE2 = [
    R(H, C("20261014000405", 3) + C("20261028000375", 17), "answer",
      "범위 안 휴맥스 유상증자는 하나이고 신주 수가 있다(질문의 절반).", r"신주의 종류와 수 \| 보통주식 \(주\) \| 939,849"),
    R(H, C("20261014000405", 21) + C("20261028000375", 35), "answer", "유상증자 공시의 배정주식수.", r"제이투비.{0,160}939,849"),
    R(H, C("20261022000365", 6) + C("20261028000399", 12), "answer", "27회차 전환에 따라 발행할 주식수.",
      r"전환에 따라발행할 주식 \| 주식수 \| 939,849"),
    R(H, C("20261022000365", 30) + C("20261028000399", 6, 36), "answer", "병행하는 제3자배정 유상증자의 신주 수.",
      r"제3자배정 유상증자\(신주 939,849주"),
    R(H, C("20261022000365", 43) + C("20261028000399", 49), "answer", "전환사채 신규 발행분의 전환가능주식수.",
      r"신규 발행 사채권 \| 5,000,000,000 \| 5,320 \| \(B\) \| 939,849"),
    R(H, C("20261028900604", 1), "answer", "제3자배정 유상증자 발행 결과의 실제발행주식수.", r"실제발행주식수\(주\) \| 939,849"),
    R(H, C("20261028900680", 2, 3), "answer", "제3자배정 유상증자 신주 수.", r"신주 939,849주"),
    R(H, C("20261028900718", 1) + C("20261030901312", 1) + C("20261111900630", 1), "answer",
      "최대주주가 유상증자로 취득한 신주 수.", r"유상증자를 통해 취득한 신주\(939,849주"),
    R(H, C(HOLD, 31), "answer", "27회차 CB 인수로 늘어난 주식 수.", r"전환사채권 \| - \| 939,849 \| 5,320 \| \(-\) \| \(주\)휴맥스 27CB"),
    R(H, C("20261105000373", 25) + C("20261105000443", 2, 23), "answer", "제이투비가 유상증자로 취득한 신주 수.",
      r"신주 939,849주"),
    R(H, C("20261105000373", 44), "answer", "변동 내역의 제3자배정유상증자 취득 수.", r"제3자배정유상증자\(\+\) \| 의결권있는 주식 \| 100,410 \| 939,849"),
    R(H, C("20261105000443", 48), "answer", "유상증자 주금과 신주 수.", r"\(신주 939,849주\)"),
    R(H, C("20261105000464", 14), "answer", "제3자배정 유상증자 신주 취득 수.", r"제3자배정유상증자\(\+\) \| 2026년 10월 29일 \| 보통주 \| 100,410 \| 939,849"),
    R(H, C("20261113001167", 460, 840, 1002), "answer", "유상증자 결정의 신주 수.", r"신주 939,849주"),
    R(H, C(HOLD, 2), "answer", "보고사유에 제27회차 전환사채 인수라고 적혀 있고 보유주식등의 수가 있다(#31과 같은 내용).",
      r"939,849 \| 11\.10 .{0,200}제27회차 전환사채 인수계약에 따른 신규보고", "identified_but_ignored"),
    R(H, C(HOLD, 19), "ignore_partial", "보유 수만 있고 전환사채라는 말이 없다.", r"\(주\)쏠리드 \| - \| 939,849"),
    R(H, C(HOLD, 23, 28), "ignore_partial", "회차가 없다. 발행돼 있는 다른 전환사채와 구별되지 않는다.", r"\(주\)쏠리드 \| 215-81-72901 \| - \| 939,849"),
    R(H, C(HOLD, 24), "ignore_partial", "잠재주식 수만 있고 전환사채라는 말이 없다.", r"7,524,831 \| 939,849 \| 11\.10"),
    R(H, C("20261105000373", 20), "ignore_partial", "의결권 있는 주식총수의 증감일 뿐 증자라는 말이 없다.", r"증 감 .{0,60}939,849"),
    R(U, C("20261001800285", 1), "answer", "변경 전후 최대주주와 63.43%, 변경사유.", r"ADA\) 외 5인.{0,120}63\.43"),
    R(U, C("20261001800285", 2), "answer", "AOCBV 보유 주식을 ADA가 취득하는 거래라는 설명(질문의 절반).", r"ADA가 취득하는 거래"),
    R(U, C("20261001800285", 4), "answer", "변경후 최대주주 ADA 63.41%.", r"ADA \| 변경후 최대주주 .{0,40}63\.41"),
    R(U, C("20261001800642", 14), "answer", "최대주주변경시 신고서에서 본인이 ADA이고 63.41%, 합계 63.43%.", r"\(ADA\).{0,120}63\.41"),
    R(U, C(ADA, 2), "answer", "발행회사와의 관계 최대주주, 장외매수에 따른 신규보고, 63.43%. 매도 쪽 보고서(관계 기타·장외매도)와 구별된다.",
      r"최대주주 \| 보고구분 \| 신규 .{0,160}71,410,588 \| 63\.43"),
    R(U, C(ADA, 26), "answer", "이번보고서 ADA 63.43%.", r"ADA \| 4 \| 71,410,588 \| 63\.43"),
    R(U, C(ADA, 33, 36), "answer", "보고자 ADA의 보유 비율 63.41%.", r"보고자 \| ADA .{0,60}63\.41"),
    R(U, C(ADA, 41), "ignore_partial", "ADA·계약 상대방·63.41이 있으나 산 것인지 판 것인지와 보유 비율인지가 없다. 거울 청크 20261002000244#37은 ignore다.",
      r"ADA \| 본인 .{0,160}63\.41", "direction_missing", ("20261002000244#37", r"AOC \| 본인 .{0,160}63\.41")),
    R(U, C("20261116000262", 10, 1180, 1190), "answer", "10/1 AOC가 ADA에 전량 양도해 최대주주가 변경됐다는 설명.",
      r"2026년 10월 1일.{0,140}최대주주가 변경되었습니다"),
    R(U, C("20261116000262", 597, 1058), "answer", "최대주주가 ADA로 변경됐다는 설명.", r"최대주주가 Aramco Downstream Asia Pte\. Ltd\.로 변경"),
    R(U, C("20261001800642", 5, 9), "answer",
      "제목이 최대주주등소유주식변동신고서(최대주주변경시)라 최대주주등의 지분임이 특정되고 이번보고서 63.43%가 있다.",
      r"이번보고서제출일 \| 2026-10-01 \| 보통주식 \| 71,411,335 \| 63\.43", "identified_but_ignored"),
    R(U, C("20261001800642", 7), "ignore_superseded", "변경 전 최대주주 AOCBV의 명세.", r"A\.O\.C\.B\.V .{0,120}63\.41"),
    R(U, C("20261001800642", 12) + C(ADA, 51), "ignore_partial", "ADA의 장외매수 수량만 있고 상대방·비율이 없다.", r"장외매수\(\+\).{0,60}71,387,560"),
    R(U, C("20261002000244", 27, 38) + C(ADA, 42), "ignore_partial", "주식 매매만 있고 최대주주 변경·지분율이 없다.", r"71,387,560주"),
    R(U, C("20261002000244", 37), "ignore_partial", "AOC·계약 상대방·63.41만 있고 거래 방향과 보유 여부가 없다.", r"AOC \| 본인 .{0,160}63\.41"),
    R(U, C(ADA, 34), "ignore_partial", "비율만 있고 누구의 보유분인지 없다.", r"112,582,792 \| - \| 63\.43"),
    R(U, C(ADA, 48), "ignore_partial", "보유 비율이 아니라 증감 내역이다.", r"보고자 \| ADA .{0,60}63\.41"),
    R(U, C("20261116000262", 1177, 1179), "ignore_superseded", "작성기준일(변경 전)의 최대주주 AOC 지분.", r"71,387,560.{0,20}63\.41"),
    R("dwc-5", C("20261030800384", 1), "answer", "계약상대 창원디앤티의 관계가 계열회사.", r"창원디앤티\(주\) \| - 회사와의 관계 \| 계열회사"),
    R("dwc-5", C("20260814002161", 1080) + C("20261113001461", 1075, 2233), "ignore_partial",
      "창원디앤티가 관계기업이라는 것만 있고 창원 복합행정타운 발주와의 연결이 없다.", r"창원디앤티\(주\)"),
    R("lnf-6", C("20261119000274", 6), "answer", "9회차 전환청구기간 종료일.", r"종료일 \| 2031년 10월 27일"),
    R("lnf-6", C("20261119000285", 7) + C("20261126000706", 15), "answer", "10회차 전환청구기간 종료일.", r"종료일 \| 2056년 10월 27일"),
    R("lnf-6", C("20261126000724", 42) + C("20261126000731", 36), "answer", "기발행 표에 9·10회차 기간이 회차와 함께 있다.",
      r"제9회 .{0,90}2031년 10월 27일"),
    R("lnf-6", C("20261119000274", 63) + C("20261119000285", 57) + C("20261126000706", 65), "ignore_partial",
      "신규 발행분 기간만 있고 회차가 없다.", r"신규 발행 사채권 .{0,70}10월 27일"),
    R("wjb-3", C("20261117000256", 6), "answer", "11/17 결의, 2027년 납입인 증자의 납입일.", r"납입일 \| 2027년 01월 29일"),
    R("lnf-5", C("20261105800489", 2), "answer", "'26년 3Q 영업이익.", r"영업이익 \| 당해실적 \| -26,500"),
    R("lnf-5", C("20261116001696", 194), "answer", "제27기 3분기 3개월 영업손실.", r"영업이익\(손실\) \| \(26,500,179,507\)"),
    R("lnf-2", C("20261126000706", 5) + C("20261126000713", 6), "answer",
      "11/26 정정표. 그 날 낸 정정은 10회차 것뿐이고 정정 전후 값이 함께 있다.", r"만기상환율 245\.1357%"),
    R("lnf-2", C("20261126000706", 13, 14) + C("20261126000713", 19, 20), "answer", "10회차 머리글과 정정 후 만기상환율.",
      r"만기상환율 245\.1357%"),
    R("dfc-6", C("20261028800429", 2), "answer", "'26.3Q 영업손실.", r"영업이익 \| 당해실적 \| -17,047"),
    R("dfc-6", C("20261113000446", 116), "answer", "제8기 3분기 3개월 영업손실.", r"영업이익\(손실\) \| \(17,047,228,531\)"),
    R("usr-10", C("20261020800226", 2), "answer", "자회사의 HMM 수주 6척(질문의 절반).", r"컨테이너선 6척.{0,40}1,439,700,000,000"),
    R("usr-10", C("20261020800229", 2), "answer", "자회사의 HMM 수주 2척(질문의 절반). 질문이 자회사를 나누지 않는다.",
      r"컨테이너선 2척.{0,40}479,900,000,000"),
    R("sol-3", C("20261020800241", 1), "answer", "이수화학 등유 매매계약 금액.", r"계약금액\(원\) \| 1,160,000,000,000"),
]


def summarize2(sample, strata, questions):
    errors = [r for r in sample if wrong(r)]
    side = {}
    for label in ("answer", "ignore"):
        rows_, bad = [r for r in sample if r["label"] == label], [r for r in errors if r["label"] == label]
        side[label] = {"chunks": len(rows_), "wrong": len(bad),
                       "error_rate_percent": round(len(bad) * 100 / len(rows_), 1),
                       "distinct_texts": len({(r["qid"], r["text_group"]) for r in rows_}),
                       "distinct_texts_with_errors": len({(r["qid"], r["text_group"]) for r in bad})}
    return {
        "seed": SEED2, "size": SIZE, "strata": strata, "questions": questions,
        "questions_with_ignore": sum(q in strata["with_ignore"] for q in questions),
        "draw": f"1차 10문항을 뺀 질문을 ignore 청크 유무로 나누고 max({MIN_IGNORE_QUESTIONS}, 비례 배분)으로 "
                f"random.Random({SEED2}).sample, ignore 층 먼저. scripts/sample_review_retrieval.py draw2(), "
                "층 기준 라벨은 data/eval/snapshots/sample2_labels.json",
        "chunks_judged": len(sample), "by_label": side,
        "verdicts": dict(sorted(Counter(r["verdict"] for r in sample).items())),
        "wrong_chunks": len(errors), "wrong_chunks_by_cause": dict(sorted(Counter(r["cause"] for r in errors).items())),
        "questions_with_errors": sorted({r["qid"] for r in errors}),
        "per_question": {q: {f"{label}_{k}": sum(r["qid"] == q and r["label"] == label and (k == "chunks" or wrong(r))
                                                 for r in sample) for label in side for k in ("chunks", "wrong")}
                         for q in questions},
        "labels_fixed": sum(r["applied"] for r in errors), "causes": CAUSES2,
        "judge": "Claude Opus 5.5, 1차 표본을 판정하고 고친 세션(같은 모델 계열)",
        "note": "판정 기준과 추출 코드를 뽑기 전에 커밋했다. 1차 표본에서 같은 원인을 찾으려고 일부 질문의 정답 청크를 "
                "이미 읽은 상태였으므로 완전히 새로운 판정은 아니다. 현재 라벨을 알고 판정했다. 누락된 정답은 검사 대상이 아니다.",
    }
