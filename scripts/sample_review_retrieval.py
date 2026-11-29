"""Independent review of a random sample of the questions on which both labels agreed.

The sample is drawn from the questions whose existing and blind labels were identical and that are
still in the benchmark. Every answer and ignore chunk of the drawn questions was read in full and
judged with the rule already written in adjudication.json: the chunk alone, with its filing title and
date, must identify the question's target and contain the answer. A chunk that is the only one of its
kind in the issuer's scope counts as identified (the earlier adjudication used the same reading).

Used by adjudicate_retrieval_benchmark.py, which writes the rows to data/eval/adjudication.json.
"""

from collections import Counter
import random

SEED = 20261129
SIZE = 10


def draw(comparison, deleted):
    """(population, sample): agreed questions still in the benchmark, and the drawn ones."""
    population = sorted(r["id"] for r in comparison if r["exact"] and r["id"] not in deleted)
    return population, random.Random(SEED).sample(population, SIZE)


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

# Applying the verdict would leave no answer chunk in the target filing, so the question has to be reworded or
# deleted. That is the developer's decision: the verdict counts as an error but the label is not changed yet.
PENDING_REASON = "정답 청크가 하나뿐이라 ignore로 옮기면 정답이 없어진다. 질문 문구 수정 또는 삭제 결정이 필요하다."
PENDING = {"lnf-4": PENDING_REASON, "wjb-3": PENDING_REASON}


def rows(rules, label_of, chunk, quote, text_group):
    out = []
    for rule in rules:
        for k in rule["ids"]:
            nm, dt, _ = chunk(k)
            row = {"qid": rule["qid"], "chunk_id": k, "label": label_of(rule["qid"], k), "verdict": rule["verdict"],
                   "reason": rule["reason"], "report_nm": nm, "rcept_dt": dt, "quote": quote(k, rule["evidence"]),
                   "text_group": text_group(k)}
            if rule["cause"]:
                t, rx = rule["twin"]
                row |= {"cause": rule["cause"], "twin": {"chunk_id": t, "quote": quote(t, rx)},
                        "applied": rule["qid"] not in PENDING}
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
        "labels_fixed": len(fixed), "labels_pending": len(errors) + len(same_cause) - len(fixed),
        "pending": PENDING, "causes": CAUSES,
        "judge": "Claude Opus 5.5, 라벨·판정 작업에 참여하지 않은 세션(같은 모델 계열)",
        "note": "오류율은 표본 청크 단위. 모집단이 작아 이전 값 확인 표본과 겹치는 질문이 있다. 표본 문항에 ignore 청크가 "
                "없어 ignore 라벨의 오류율은 측정하지 못했다. 정답으로 표시되지 않은 청크(누락)는 이 검사 대상이 아니다. "
                "판정 때 현재 라벨이 '정답'이라는 것을 알고 있었다. 같은 원인 검사는 숫자를 가린 글이 같은 청크 짝에 한정되고, "
                "그 밖에는 공급계약·실적·전환 조건 질문 일부의 정답 청크만 읽었다.",
    }
