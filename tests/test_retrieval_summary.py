"""Summary numbers in the retrieval benchmark must equal what the committed data gives.

Recomputed here from per-chunk rows, independently of the scripts that wrote the summaries, so a typed-in
number (as random_sample.wrong_chunks once was) fails. No database or GPU is needed.
"""

from collections import Counter
import json
from pathlib import Path
import random
import re

import pytest

from scripts import adjudicate_retrieval_benchmark as adjudicate
from scripts import build_retrieval_benchmark as build

EVAL = Path(__file__).resolve().parents[1] / "data" / "eval"
VERDICTS = ("answer", "not_answer", "ignore_superseded", "ignore_partial")


def load(name):
    return json.loads((EVAL / name).read_text(encoding="utf-8"))


BENCH, ADJ, BLIND = load("retrieval_benchmark.json"), load("adjudication.json"), load("blind_labels.json")
REVIEW, SUMMARY = BENCH["metadata"]["review"], ADJ["summary"]
ROWS = [dict(row, qid=qid) for qid, q in ADJ["questions"].items() for row in q["chunks"]]
PER = BLIND["comparison"]["per_question"]
LABELS = {q["id"]: q for q in BLIND["questions"]}


def tally(side):
    found = Counter(r["verdict"] for r in ROWS if r["label_side"] == side)
    return {v: found[v] for v in VERDICTS}


def ids(rows):
    return [f"{r['rcept_no']}#{r['chunk_no']}" for r in rows]


def test_blind_agreement():
    both = sum(r["both"] for r in PER)
    union = sum(r["existing"] + r["blind"] - r["both"] for r in PER)
    got = REVIEW["blind_relabelling"]
    assert all(len(r["existing_only"]) == r["existing"] - r["both"] for r in PER)
    assert all(r["blind"] == len(LABELS[r["id"]]["answer_chunk_ids"]) for r in PER)
    assert got["chunk_agreement_jaccard_micro"] == round(both / union, 3)
    assert got["chunk_agreement_detail"].startswith(f"{both}/{union} ")
    assert got["question_exact_match"] == f"{sum(r['exact'] for r in PER)}/{len(PER)}"
    assert got["questions"] == len(PER) and got["mismatch_questions"] == sum(not r["exact"] for r in PER)


def test_mismatch_verdicts():
    got = REVIEW["adjudication"]
    mismatch = [r for r in PER if not r["exact"]]
    judged = [r for r in mismatch if ADJ["questions"][r["id"]]["chunks"]]
    for side in ("existing_only", "blind_only"):
        assert got[f"{side}_verdicts"] == SUMMARY[side] == tally(side)
        for r in judged:
            assert sorted(x["chunk_id"] for x in ROWS if x["qid"] == r["id"] and x["label_side"] == side) == r[side]
    assert got["mismatch_questions"] == len(mismatch) and got["judged_questions"] == len(judged)
    assert got["mismatch_chunks_judged"] == sum(r["label_side"] in ("existing_only", "blind_only") for r in ROWS)
    assert got["extra_chunks_judged"] == sum(r["label_side"] in ("both", "neither") for r in ROWS)


def test_random_sample():
    got, rows = REVIEW["random_sample"], ADJ["random_sample"]
    exact = sorted(r["id"] for r in PER if r["exact"])
    drawn = random.Random(got["seed"]).sample(exact, got["size"])
    assert sorted(got["questions"]) == sorted(drawn)
    assert [(r["qid"], r["chunk_id"]) for r in rows] == [(q, k) for q in got["questions"]
                                                          for k in LABELS[q]["answer_chunk_ids"]]
    assert got["chunks_checked"] == len(rows)
    assert got["value_present_chunks"] == sum(r["value_present"] for r in rows)
    assert all(r["value_present"] == bool(r["quote"] and re.search(adjudicate.SAMPLE[r["qid"]][0], r["quote"]))
               for r in rows)
    # No per-chunk verdicts exist for the sample: an error rate here could only be typed in.
    assert not {"wrong_chunks", "wrong_rate", "missing_answer_chunks_found"} & set(got)
    assert not any("verdict" in r for r in rows)


def test_missing_answer_searches():
    got = REVIEW["matched_search"]
    assert got["found"] == tally("search") and got["method"] and "다른 표현" in got["limitation"]
    assert got["questions"] == len(got["per_question"])
    per = got["per_question"]
    for qid, entry in per.items():
        assert entry["missing_answers_found"] == sorted(r["chunk_id"] for r in ROWS if r["qid"] == qid
                                                         and r["label_side"] == "search" and r["verdict"] == "answer")
        assert not set(entry["hits_not_labelled"]) & {r["chunk_id"] for r in ROWS if r["qid"] == qid}
    assert got["hits_not_labelled"] == sum(len(e["hits_not_labelled"]) for e in per.values())
    expected = {q["id"] for q in BLIND["questions"] if not q["user_style"]} - set(REVIEW["random_sample"]["questions"])
    deleted = {d["id"] for d in build.DELETED}
    assert set(per) == (expected - deleted) | {"sol-5"}  # sol-5 was searched before it was deleted


def test_user_style():
    got = REVIEW["user_style_adjudication"]
    for key, side in (("blind_answer", "user_blind_answer"), ("blind_partial", "user_blind_partial"),
                      ("found_by_search", "user_search")):
        assert got[key] == tally(side)
    assert got["questions"] == len(got["search"]) == sum(q["user_style"] for q in BENCH["questions"])
    for qid, entry in got["search"].items():
        assert entry["missing_answers_found"] == sorted(r["chunk_id"] for r in ROWS if r["qid"] == qid
                                                         and r["label_side"] == "user_search" and r["verdict"] == "answer")


def test_question_changes_and_derived_counts():
    got, counts = REVIEW["question_changes"], REVIEW["derived_counts"]
    assert got["after"] == len(BENCH["questions"]) and got["before"] == len(BLIND["questions"])
    assert got["deleted_count"] == len(got["deleted"]) == got["before"] - got["after"]
    assert {d["id"] for d in got["deleted"]} == set(LABELS) - {q["id"] for q in BENCH["questions"]}
    changed = [q["id"] for q in BENCH["questions"] if q["question"] != LABELS[q["id"]]["question"]]
    assert got["rewritten_count"] == len(changed) and sorted(r["id"] for r in got["rewritten"]) == sorted(changed)
    for qid in ("sbl-2", "hmx-2", "usr-3"):
        n = len(LABELS[qid]["answer_chunk_ids"])
        assert counts[f"{qid.replace('-', '')}_blind_answers"] == n
        assert f"{n}청크" in next(d["reason"] for d in got["deleted"] if d["id"] == qid)
    assert counts["usr10_ship_filings"] == sum(r["qid"] == "usr-10" for r in ROWS)  # 2 HMM + 5 other owners
    ksi1 = next(d["reason"] for d in got["deleted"] if d["id"] == "ksi-1")
    assert counts["ksi1_payment_corrections"] == ksi1.count("→")  # one arrow per corrected date
    for d in got["deleted"]:
        assert "{" not in d["reason"]
        template = next(x["reason"] for x in build.DELETED if x["id"] == d["id"])
        assert d["reason"] == template.format(**counts)
        assert not re.search(r"\d+청크|정정 \d+회", template), "개수는 derived_counts에서 채워야 한다"
    assert all("{" not in r["reason"] for r in got["rewritten"])


@pytest.mark.parametrize("item", BENCH["questions"], ids=lambda i: i["id"])
def test_question_counts(item):
    answers, ignores = ids(item["answer_chunks"]), ids(item["ignore_chunks"])
    assert item["answer_chunk_count"] == len(answers) == len(set(answers))
    assert item["ignore_chunk_count"] == len(ignores) == len(set(ignores))
    assert not set(answers) & set(ignores)
    sources = Counter(a["source"] for a in item["answer_chunks"])
    assert (item["primary_chunk_count"], item["repeated_chunk_count"]) == (sources["primary"], sources["repeated"])
    verdicts = {r["chunk_id"]: r["verdict"] for r in ROWS if r["qid"] == item["id"]}
    assert {k for k, v in verdicts.items() if v == "answer"} <= set(answers)
    assert {k for k, v in verdicts.items() if v.startswith("ignore")} <= set(ignores)
    assert not {k for k, v in verdicts.items() if v == "not_answer"} & set(answers + ignores)


def test_review_md_shows_the_same_counts():
    text = (EVAL / "review.md").read_text(encoding="utf-8")
    assert len(re.findall(r"^## ", text, re.M)) == len(BENCH["questions"])
    for q in BENCH["questions"]:
        part = text.split(f"## {q['id']} ·")[1].split("\n## ")[0]
        assert f"**질문** {q['question']}\n" in part and f"정답 청크 {q['answer_chunk_count']}개" in part


def test_required_wording():
    q = {x["id"]: x["question"] for x in BENCH["questions"]}
    assert "특수관계인 포함" in q["hmx-6"] and "조합 단독" in q["wjb-4"]
