"""Blind re-labelling tools for the retrieval benchmark (data/eval/blind_labels.json).

The labels themselves were judged by reading chunks; this script collects the candidates,
compares the blind labels with retrieval_benchmark.json and writes the adjudication input.
It only reads the evaluation database (finguard_eval) and refuses the operating database.

Usage (Windows; Linux/macOS: ./.venv/bin/python):

  .venv\\Scripts\\python.exe scripts\\blind_label_eval.py candidates --check
      Recompute bge-m3 vector top 30 and tsvector keyword top 30 for every question and
      check they equal blind_labels.json candidates (needs a CUDA GPU).
      --write stores them instead of checking.
  .venv\\Scripts\\python.exe scripts\\blind_label_eval.py search lnf-1 --needle "72,496"
      Labelling helper: string-search the question's scope for each --needle regex and
      print the union with the stored vector/keyword candidates.
  .venv\\Scripts\\python.exe scripts\\blind_label_eval.py compare --check
      Compare blind answer_chunk_ids with retrieval_benchmark.json answer_chunks (as of
      blind_labels.json metadata.git_commit, read with git show) and check the result equals
      blind_labels.json "comparison". --write stores it instead.
  .venv\\Scripts\\python.exe scripts\\blind_label_eval.py adjudication --check
      Rebuild data/eval/adjudication_input.md from blind_labels.json and check it is
      byte-identical to the committed file. --write overwrites it instead.

Database connection comes from .env (PGHOST, PGPORT, POSTGRES_USER, POSTGRES_PASSWORD)
through build_retrieval_eval.pg_env, which rejects the operating database name.
"""

import argparse
import json
import os
from pathlib import Path
import random
import re
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "data" / "eval"
BLIND = EVAL / "blind_labels.json"
BENCHMARK = EVAL / "retrieval_benchmark.json"
RECEIPTS = EVAL / "retrieval_receipts.json"
ADJUDICATION = EVAL / "adjudication_input.md"
EVAL_DB = "finguard_eval"
TOP_K = 30
SAMPLE_SEED = 20261128
SAMPLE_SIZE = 10


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


_conn = None


def conn():
    global _conn
    if _conn is None:
        import psycopg
        from scripts.build_retrieval_eval import pg_env

        env = pg_env(EVAL_DB)
        os.environ.update({k: v for k, v in env.items() if not k.startswith("_")})
        _conn = psycopg.connect()
        if _conn.execute("SELECT current_database()").fetchone()[0] != EVAL_DB:
            raise SystemExit("평가 DB가 아닙니다.")
    return _conn


def compact(text):
    """Collapse the chunker's repeated header cells so a table row reads once."""
    out = []
    for line in text.split("\n"):
        if not line.startswith("|"):
            out.append(line)
            continue
        if set(line.replace("|", "").strip()) <= set("- "):
            continue
        cells = []
        for cell in (c.strip() for c in line.strip().strip("|").split("|")):
            if not cells or cells[-1] != cell:
                cells.append(cell)
        cells = [c for c in cells if c]
        if cells:
            out.append("| " + " | ".join(cells))
    return "\n".join(out)


# ---------- candidates ----------

VECTOR_SQL = """SELECT rcept_no, chunk_no FROM dart_chunks
WHERE corp_code = %(c)s AND rcept_dt BETWEEN %(f)s AND %(t)s
ORDER BY embedding <=> %(v)s::vector, rcept_no DESC, chunk_no LIMIT %(k)s"""
KEYWORD_SQL = """SELECT rcept_no, chunk_no FROM dart_chunks, websearch_to_tsquery('simple', %(q)s) query
WHERE corp_code = %(c)s AND rcept_dt BETWEEN %(f)s AND %(t)s AND search_tsv @@ query
ORDER BY ts_rank(search_tsv, query, 32) DESC, rcept_no DESC, chunk_no LIMIT %(k)s"""


def tokens(text):
    from backend.dart_rag import _tokens  # same Kiwi filter as the service's keyword branch
    return list(dict.fromkeys(_tokens(text)))


def collect_candidates(questions):
    import torch
    from sentence_transformers import SentenceTransformer

    encoder = SentenceTransformer("BAAI/bge-m3", device="cuda", model_kwargs={"torch_dtype": torch.float16})
    vectors = encoder.encode([q["question"] for q in questions], normalize_embeddings=True,
                             show_progress_bar=False).tolist()
    result = {}
    for q, vector in zip(questions, vectors, strict=True):
        toks = tokens(q["question"])
        p = {"c": q["corp_code"], "f": q["scope"]["rcept_dt_from"], "t": q["scope"]["rcept_dt_to"],
             "v": json.dumps(vector), "q": " OR ".join(toks), "k": TOP_K}
        result[q["id"]] = {
            "vector_top30": [f"{a}#{b}" for a, b in conn().execute(VECTOR_SQL, p).fetchall()],
            "keyword_top30": [f"{a}#{b}" for a, b in conn().execute(KEYWORD_SQL, p).fetchall()],
            "keyword_tokens": toks,
        }
    return result


def cmd_candidates(args):
    data = load(BLIND)
    fresh = collect_candidates(data["questions"])
    diffs = []
    for q in data["questions"]:
        for key in ("vector_top30", "keyword_top30", "keyword_tokens"):
            if args.write:
                q["candidates"][key] = fresh[q["id"]][key]
            elif q["candidates"][key] != fresh[q["id"]][key]:
                diffs.append((q["id"], key))
    if args.write:
        save(BLIND, data)
        print(f"후보 {len(fresh)}문항 저장")
    else:
        for d in diffs:
            print("다름:", *d)
        print(f"후보 비교: {len(data['questions'])}문항, 다른 항목 {len(diffs)}개")
        if diffs:
            raise SystemExit(1)


# ---------- search (labelling helper) ----------

def cmd_search(args):
    q = {x["id"]: x for x in load(BLIND)["questions"]}[args.qid]
    c = q["candidates"]
    hits = {}
    for needle in args.needle:
        rows = conn().execute("""SELECT rcept_no, chunk_no FROM dart_chunks WHERE corp_code = %s
            AND rcept_dt BETWEEN %s AND %s AND chunk_text ~ %s""",
                              (q["corp_code"], q["scope"]["rcept_dt_from"], q["scope"]["rcept_dt_to"], needle)).fetchall()
        for a, b in rows:
            hits.setdefault(f"{a}#{b}", []).append(needle)
    keys = list(dict.fromkeys(list(hits) + c["vector_top30"] + c["keyword_top30"]))
    print(q["id"], q["question"], f"union={len(keys)} string={len(hits)}")
    for k in sorted(keys, key=lambda k: (k not in hits, k)):
        a, b = k.split("#")
        nm, text = conn().execute("SELECT report_nm, chunk_text FROM dart_chunks WHERE rcept_no=%s AND chunk_no=%s",
                                  (a, int(b))).fetchone()
        tag = ",".join(([f"V{c['vector_top30'].index(k) + 1}"] if k in c["vector_top30"] else [])
                       + ([f"K{c['keyword_top30'].index(k) + 1}"] if k in c["keyword_top30"] else [])
                       + (["S"] if k in hits else []))
        mark = "*" if k in q["answer_chunk_ids"] else " "
        print(f"{mark} [{k}] {tag} {nm.strip()[:30]} :: {compact(text).replace(chr(10), ' ')[:args.width]}")


# ---------- compare ----------

def compare(benchmark_questions, blind_questions):
    blind = {q["id"]: set(q["answer_chunk_ids"]) for q in blind_questions}
    rows, inter, union, ex_total, bl_total, exact = [], 0, 0, 0, 0, 0
    for q in benchmark_questions:
        ex = {f"{c['rcept_no']}#{c['chunk_no']}" for c in q["answer_chunks"]}
        bl = blind[q["id"]]
        i, u = ex & bl, ex | bl
        inter, union, ex_total, bl_total, exact = inter + len(i), union + len(u), ex_total + len(ex), bl_total + len(bl), exact + (ex == bl)
        rows.append({"id": q["id"], "existing": len(ex), "blind": len(bl), "both": len(i),
                     "existing_only": sorted(ex - bl), "blind_only": sorted(bl - ex),
                     "jaccard": round(len(i) / len(u), 3) if u else 1.0, "exact": ex == bl})
    n = len(rows)
    return {"questions": n, "chunk_jaccard_micro": round(inter / union, 4),
            "chunk_jaccard_macro": round(sum(r["jaccard"] for r in rows) / n, 4),
            "blind_recall_of_existing": round(inter / ex_total, 4), "existing_recall_of_blind": round(inter / bl_total, 4),
            "intersection": inter, "union": union, "existing_total": ex_total, "blind_total": bl_total,
            "exact_match_questions": exact, "exact_match_rate": round(exact / n, 4),
            "mismatch_questions": n - exact, "per_question": rows}


def base_benchmark(data):
    """retrieval_benchmark.json as it was when the blind labels were compared (metadata.git_commit).

    The file was rebuilt after adjudication, so the comparison is checked against that snapshot.
    """
    import subprocess

    out = subprocess.run(["git", "show", f"{data['metadata']['git_commit']}:data/eval/retrieval_benchmark.json"],
                         cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=True).stdout
    return json.loads(out)


def cmd_compare(args):
    data = load(BLIND)
    result = compare(base_benchmark(data)["questions"], data["questions"])
    summary = {k: v for k, v in result.items() if k != "per_question"}
    print(json.dumps(summary, ensure_ascii=False))
    if args.write:
        data["comparison"] = result
        save(BLIND, data)
        print("비교 결과 저장")
    elif data.get("comparison") != result:
        raise SystemExit("blind_labels.json의 비교 결과와 다릅니다.")
    else:
        print("blind_labels.json의 비교 결과와 같습니다.")


# ---------- adjudication ----------

def render_adjudication(data, benchmark, receipts, chunk):
    meta, cmp, quality = data["metadata"], data["comparison"], data["quality_issues"]
    BQ = {q["id"]: q for q in benchmark["questions"]}
    L = {q["id"]: q for q in data["questions"]}
    order = [q["id"] for q in data["questions"]]
    users = [q for q in data["questions"] if q["user_style"]]
    corp_names = {c: i["corp_name"] for c, i in receipts["issuers"].items()}
    W = []
    w = W.append

    def ctext(k, n):
        nm, dt, raw = chunk(k)
        t = compact(raw).replace("\n", " ")
        return f"{nm.strip()} · {dt} · {len(raw)}자", (t if len(t) <= n else t[:n] + " …(생략)")

    mism = [r for r in cmp["per_question"] if not r["exact"]]
    exact_ids = sorted(r["id"] for r in cmp["per_question"] if r["exact"])
    sample = sorted(random.Random(SAMPLE_SEED).sample(exact_ids, min(SAMPLE_SIZE, len(exact_ids))), key=order.index)
    w("# 검색 평가셋 판정 입력 자료\n")
    w(f"- 생성: {meta['created_at']} · 기준 커밋 `{meta['git_commit'][:7]}` · 평가 DB `{meta['eval_database']}`")
    w("- 기존 라벨: `data/eval/retrieval_benchmark.json`의 `answer_chunks` / 블라인드 라벨: `data/eval/blind_labels.json`의 `answer_chunk_ids`")
    w("- 청크 원문 표기: 표의 같은 칸 반복은 하나로 줄이고 줄바꿈은 공백으로 바꿈. 한 청크 1,200자(차이 청크가 20개를 넘는 질문은 400자)에서 자름.")
    w("- 이 문서에는 어느 라벨이 맞는지에 대한 판정 의견을 적지 않음.\n")
    w("## 1. 요약\n")
    w("| 항목 | 값 |\n|---|---|")
    w(f"| 비교 질문 수 | {cmp['questions']} |")
    w(f"| 청크 단위 일치율 (교집합/합집합, 전체 합산) | {cmp['chunk_jaccard_micro']:.3f} ({cmp['intersection']}/{cmp['union']}) |")
    w(f"| 청크 단위 일치율 (질문별 Jaccard 평균) | {cmp['chunk_jaccard_macro']:.3f} |")
    w(f"| 기존 정답 중 블라인드에도 있는 비율 | {cmp['blind_recall_of_existing']:.3f} ({cmp['intersection']}/{cmp['existing_total']}) |")
    w(f"| 블라인드 정답 중 기존에도 있는 비율 | {cmp['existing_recall_of_blind']:.3f} ({cmp['intersection']}/{cmp['blind_total']}) |")
    w(f"| 질문 단위 완전 일치 | {cmp['exact_match_questions']}/{cmp['questions']} ({cmp['exact_match_rate']:.1%}) |")
    w(f"| 불일치 질문 | {cmp['mismatch_questions']} |")
    w(f"| 질문 품질 문제 | {len(quality)}건 (기존 질문 {sum(not L[q['id']]['user_style'] for q in quality)}, "
      f"새 질문 {sum(L[q['id']]['user_style'] for q in quality)}) |\n")
    w("## 2. 불일치 질문\n")
    w("| id | 기존 | 블라인드 | 공통 | 기존에만 | 블라인드에만 |\n|---|---|---|---|---|---|")
    for r in mism:
        w(f"| {r['id']} | {r['existing']} | {r['blind']} | {r['both']} | {len(r['existing_only'])} | {len(r['blind_only'])} |")
    w("")
    for r in mism:
        q, lb = BQ[r["id"]], L[r["id"]]
        n = 400 if len(r["existing_only"]) + len(r["blind_only"]) > 20 else 1200
        w(f"### {r['id']} — {q['question']}\n")
        w(f"- 대상 공시: {', '.join(q['target_rcept_nos'])} · 기존 {r['existing']}개 / 블라인드 {r['blind']}개 / 공통 {r['both']}개")
        for title, ks in (("기존에만 있음", r["existing_only"]), ("블라인드에만 있음", r["blind_only"])):
            w(f"\n**{title} ({len(ks)})**\n")
            if not ks:
                w("- 없음")
            for k in ks:
                h, t = ctext(k, n)
                tag = (" · 블라인드 분류: superseded" if k in lb["superseded_chunk_ids"]
                       else " · 블라인드 분류: partial" if k in lb["partial_chunk_ids"] else "")
                w(f"- `{k}` ({h}{tag})\n  > {t}")
        w("")
    w(f"## 3. 일치한 질문 무작위 {SAMPLE_SIZE}개\n")
    w(f"- 추출: 완전 일치 {len(exact_ids)}개 중 `random.Random({SAMPLE_SEED}).sample(sorted(ids), {SAMPLE_SIZE})`\n")
    for qid in sample:
        w(f"### {qid} — {BQ[qid]['question']}\n")
        for k in L[qid]["answer_chunk_ids"]:
            h, t = ctext(k, 1200)
            w(f"- `{k}` ({h})\n  > {t}")
        w("")
    w("## 4. 질문 품질 문제\n")
    w("점검 기준: (a) 정답이 하나로 정해지는가 (b) 시점에 따라 답이 바뀌지 않는가 (c) 실제 투자자가 할 법한 질문인가\n")
    w("| id | 기준 | 문제 | 수정안·삭제 제안 |\n|---|---|---|---|")
    for x in quality:
        w(f"| {x['id']} | {','.join(x['checks'])} | {x['problem']} | {x['proposal']} |")
    w("")
    w("## 5. 새 질문(투자자 말투)과 블라인드 라벨\n")
    w("공시 원문·청크·기존 질문을 보기 전에 `retrieval_receipts.json`의 대상 공시 기업명·제목·날짜만 보고 작성. `user_style: true`, 문구 수정 없음.\n")
    for l in users:
        ids = l["answer_chunk_ids"]
        w(f"### {l['id']} — {l['question']}\n")
        w(f"- 기업: {corp_names[l['corp_code']]} · 작성 시 의도한 공시: {', '.join(l['target_rcept_nos'])}")
        w(f"- 라벨 메모: {l['note']}")
        if l["ambiguous"]:
            w(f"- 애매한 점: {l['ambiguous']}")
        w(f"- answer_chunk_ids ({len(ids)}): " + ", ".join(f"`{k}`" for k in ids[:40]) + (" …" if len(ids) > 40 else ""))
        if l["partial_chunk_ids"]:
            w("- partial_chunk_ids: " + ", ".join(f"`{k}`" for k in l["partial_chunk_ids"]))
        for k in ids[:3]:
            h, t = ctext(k, 600)
            w(f"- `{k}` ({h})\n  > {t}")
        w("")
    return "\n".join(W) + "\n"


def db_chunk(k):
    a, b = k.split("#")
    return conn().execute("SELECT report_nm, rcept_dt, chunk_text FROM dart_chunks WHERE rcept_no=%s AND chunk_no=%s",
                          (a, int(b))).fetchone()


def cmd_adjudication(args):
    data = load(BLIND)
    text = render_adjudication(data, base_benchmark(data), load(RECEIPTS), db_chunk)
    if args.write:
        ADJUDICATION.write_text(text, encoding="utf-8")
        print(f"{ADJUDICATION.name} 저장")
    elif ADJUDICATION.read_text(encoding="utf-8") != text:
        raise SystemExit(f"{ADJUDICATION.name}와 다릅니다.")
    else:
        print(f"{ADJUDICATION.name}와 같습니다.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("candidates", "compare", "adjudication"):
        p = sub.add_parser(name)
        g = p.add_mutually_exclusive_group(required=True)
        g.add_argument("--check", action="store_true", help="저장된 결과와 같은지 확인")
        g.add_argument("--write", action="store_true", help="결과를 저장")
    p = sub.add_parser("search")
    p.add_argument("qid")
    p.add_argument("--needle", action="append", default=[], help="범위 안 chunk_text 정규식 (여러 번 가능)")
    p.add_argument("--width", type=int, default=160)
    args = parser.parse_args()
    {"candidates": cmd_candidates, "compare": cmd_compare, "adjudication": cmd_adjudication,
     "search": cmd_search}[args.command](args)


if __name__ == "__main__":
    main()
