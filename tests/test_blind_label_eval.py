from scripts import blind_label_eval as blind


def bench(*answers):
    return [{"id": qid, "question": f"{qid}?", "target_rcept_nos": ["20261101000001"],
             "answer_chunks": [{"rcept_no": k.split("#")[0], "chunk_no": int(k.split("#")[1])} for k in ks]}
            for qid, ks in answers]


def labels(*answers):
    return [{"id": qid, "answer_chunk_ids": ks} for qid, ks in answers]


def test_compare_counts_chunk_overlap_and_exact_questions():
    result = blind.compare(
        bench(("a", ["20261101000001#1", "20261101000001#2"]), ("b", ["20261101000001#3"])),
        labels(("a", ["20261101000001#2", "20261101000001#4"]), ("b", ["20261101000001#3"])))
    assert (result["intersection"], result["union"]) == (2, 4)
    assert result["chunk_jaccard_micro"] == 0.5
    assert result["exact_match_questions"] == 1 and result["mismatch_questions"] == 1
    a = result["per_question"][0]
    assert a["existing_only"] == ["20261101000001#1"] and a["blind_only"] == ["20261101000001#4"]


def test_compact_collapses_repeated_cells_and_separator_rows():
    text = "| 회차 | 회차 | 11 |\n| --- | --- | --- |\n본문"
    assert blind.compact(text) == "| 회차 | 11\n본문"


def test_adjudication_lists_mismatch_chunks_and_marks_superseded():
    q = {"user_style": False, "partial_chunk_ids": [], "superseded_chunk_ids": ["20261101000001#1"]}
    data = {"metadata": {"created_at": "2026-11-28T00:00:00+00:00", "git_commit": "abcdef0123", "eval_database": "finguard_eval"},
            "questions": [{**q, "id": "a", "answer_chunk_ids": ["20261101000001#2"]},
                          {**q, "id": "b", "answer_chunk_ids": ["20261101000001#3"]}],
            "quality_issues": []}
    benchmark = {"questions": bench(("a", ["20261101000001#1"]), ("b", ["20261101000001#3"]))}
    data["comparison"] = blind.compare(benchmark["questions"], data["questions"])
    text = blind.render_adjudication(data, benchmark, {"issuers": {}}, lambda k: ("공시", "2026-11-01", f"청크 {k}"))
    assert "`20261101000001#1` (공시 · 2026-11-01 · 19자 · 블라인드 분류: superseded)" in text
    assert "### a — a?" in text and "질문 단위 완전 일치 | 1/2" in text
