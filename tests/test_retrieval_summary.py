"""Summary numbers in the retrieval benchmark must equal what the committed data gives.

Recomputed here from per-chunk rows, independently of the scripts that wrote the summaries, so a typed-in
number (as random_sample.wrong_chunks once was) fails. No database or GPU is needed.
"""

from collections import Counter
import hashlib
import json
from pathlib import Path
import random
import re

import pytest

from scripts import adjudicate_retrieval_benchmark as adjudicate
from scripts import build_retrieval_benchmark as build
from scripts import sample_review_retrieval as review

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


def test_base_snapshot_is_the_committed_blob():
    """The labels compared by blind_labels.json, kept as a file: the commit itself is not in main's history."""
    assert BLIND["metadata"]["git_commit"] == adjudicate.BASE_COMMIT
    data = (EVAL / "snapshots" / "retrieval_benchmark_ea0f50e.json").read_bytes().replace(b"\r\n", b"\n")
    blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
    assert blob == "1dcf761dbcfab0c941be833e2cf365c288b3219c"  # git rev-parse ea0f50e:data/eval/retrieval_benchmark.json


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


def test_sample_review():
    """The draw, every per-chunk verdict and the error rate, recomputed from the committed rows."""
    got, sample, same = REVIEW["sample_review"], ADJ["sample_review"]["sample"], ADJ["sample_review"]["same_cause"]
    assert got == SUMMARY["sample_review"]
    bench = {q["id"]: q for q in BENCH["questions"]}
    population = sorted(r["id"] for r in PER if r["exact"] and r["id"] in bench)
    drawn = random.Random(got["seed"]).sample(population, got["size"])
    assert got["population"] == population and got["questions"] == drawn
    assert got["seed"] != REVIEW["random_sample"]["seed"]
    # Every answer and ignore chunk of the drawn questions has exactly one verdict with a quote.
    assert sorted((r["qid"], r["chunk_id"]) for r in sample) == sorted(
        (q, k) for q in drawn for k in ids(bench[q]["answer_chunks"] + bench[q]["ignore_chunks"]))
    for r in sample:
        assert r["label"] == ("answer" if r["chunk_id"] in LABELS[r["qid"]]["answer_chunk_ids"] else "ignore")
    for r in sample + same:
        assert r["verdict"] in VERDICTS and r["reason"] and r["quote"]
    errors = [r for r in sample if (r["label"] == "answer") != (r["verdict"] == "answer")
              or r["verdict"] == "not_answer"]
    assert got["chunks_judged"] == len(sample) and got["wrong_chunks"] == len(errors)
    assert got["error_rate_percent"] == round(len(errors) / len(sample) * 100, 1)
    assert got["verdicts"] == Counter(r["verdict"] for r in sample)
    assert got["label_counts"] == {k: sum(r["label"] == k for r in sample) for k in ("answer", "ignore")}
    assert got["wrong_chunks_by_cause"] == Counter(r["cause"] for r in errors)
    assert got["questions_with_errors"] == sorted({r["qid"] for r in errors})
    assert got["distinct_texts"] == len({(r["qid"], r["text_group"]) for r in sample})
    assert got["distinct_texts_with_errors"] == len({(r["qid"], r["text_group"]) for r in errors})
    assert got["per_question"] == {q: {"chunks": sum(r["qid"] == q for r in sample),
                                       "wrong": sum(r["qid"] == q for r in errors)} for q in drawn}
    assert got["same_cause"] == {"found": len(same), "by_cause": Counter(r["cause"] for r in same),
                                 "per_question": Counter(r["qid"] for r in same)}
    # Each wrong label is moved to ignore_chunks or fixed by rewording; no other row changes a label.
    fixed = [r for r in errors + same if r["applied"]]
    pending = [r for r in errors + same if not r["applied"]]
    assert got["labels_fixed"] == len(fixed) and got["fixed_by_rewording"] == len(pending)
    assert set(got["reworded"]) == {r["qid"] for r in pending}
    assert not any("applied" in r for r in sample if r not in errors)
    moved = {(q, f"{c['rcept_no']}#{c['chunk_no']}") for q in bench for c in bench[q]["ignore_chunks"]
             if "sample_review" in c["ignore_from"]}
    assert moved == {(r["qid"], r["chunk_id"]) for r in fixed}
    for r in pending:
        assert ids(bench[r["qid"]]["answer_chunks"]) == [r["chunk_id"]]  # moving it would leave no answer
        assert bench[r["qid"]]["question"] != LABELS[r["qid"]]["question"]
    for r in errors + same:
        assert r["twin"]["chunk_id"] != r["chunk_id"] and r["twin"]["quote"] and r["cause"] in got["causes"]


def test_sample_review_2():
    """Second sample: the stratified draw, the verdicts and both error rates, recomputed from the rows."""
    got, sample = REVIEW["sample_review_2"], ADJ["sample_review_2"]["sample"]
    labels = load("snapshots/sample2_labels.json")
    bench = {q["id"]: q for q in BENCH["questions"]}
    first = REVIEW["sample_review"]["questions"]
    assert got == SUMMARY["sample_review_2"] and set(labels) == set(bench)
    rest = sorted(set(labels) - set(first))
    a, b = [q for q in rest if labels[q]["ignore"]], [q for q in rest if not labels[q]["ignore"]]
    k = max(3, round(got["size"] * len(a) / len(rest)))
    rng = random.Random(got["seed"])
    drawn = rng.sample(a, k) + rng.sample(b, got["size"] - k)
    assert got["strata"] == {"with_ignore": a, "without_ignore": b} and got["questions"] == drawn
    assert got["questions_with_ignore"] == k and not set(drawn) & set(first)
    assert got["seed"] not in (REVIEW["random_sample"]["seed"], REVIEW["sample_review"]["seed"])
    # Every answer and ignore chunk of the drawn questions, as labelled before the draw, has one verdict.
    assert sorted((r["qid"], r["label"], r["chunk_id"]) for r in sample) == sorted(
        (q, side, c) for q in drawn for side in ("answer", "ignore") for c in labels[q][side])
    assert all(r["verdict"] in VERDICTS and r["reason"] and r["quote"] for r in sample)
    errors = [r for r in sample if (r["label"] == "answer") != (r["verdict"] == "answer")
              or r["verdict"] == "not_answer"]
    for side in ("answer", "ignore"):
        rows, bad = [r for r in sample if r["label"] == side], [r for r in errors if r["label"] == side]
        assert got["by_label"][side] == {
            "chunks": len(rows), "wrong": len(bad), "error_rate_percent": round(len(bad) / len(rows) * 100, 1),
            "distinct_texts": len({(r["qid"], r["text_group"]) for r in rows}),
            "distinct_texts_with_errors": len({(r["qid"], r["text_group"]) for r in bad})}
        for q in drawn:
            assert got["per_question"][q][f"{side}_chunks"] == sum(r["qid"] == q for r in rows)
            assert got["per_question"][q][f"{side}_wrong"] == sum(r["qid"] == q for r in bad)
    assert set(got["per_question"]) == set(drawn)
    assert got["chunks_judged"] == len(sample) and got["wrong_chunks"] == len(errors)
    assert got["verdicts"] == Counter(r["verdict"] for r in sample)
    assert got["wrong_chunks_by_cause"] == Counter(r["cause"] for r in errors)
    assert got["questions_with_errors"] == sorted({r["qid"] for r in errors})
    assert got["labels_fixed"] == sum(r["applied"] for r in errors) == len(errors)
    for q in drawn:  # the fixed labels are the final ones, and nothing else in the question moved
        answers = {r["chunk_id"] for r in sample if r["qid"] == q and r["verdict"] == "answer"}
        assert set(ids(bench[q]["answer_chunks"])) == answers
        assert set(ids(bench[q]["ignore_chunks"])) == {
            r["chunk_id"] for r in sample if r["qid"] == q and r["verdict"].startswith("ignore")}


@pytest.mark.parametrize("label,verdict,expected", [
    ("answer", "answer", False), ("answer", "ignore_partial", True), ("answer", "not_answer", True),
    ("ignore", "ignore_superseded", False), ("ignore", "answer", True), ("ignore", "not_answer", True)])
def test_sample_review_wrong_rule(label, verdict, expected):
    assert review.wrong({"label": label, "verdict": verdict}) is expected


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
    verdicts = {v["chunk_id"]: v["verdict"] for v in build.reviewed_verdicts(ADJ, item["id"])}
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
