# RAGAS·SSE 지연시간 실측 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** README 7.1·7.2의 `[측정 수치 기입 필요]` 칸을 `scripts/eval_ragas.py`·`scripts/benchmark_latency.py`의 실제 결과 파일 값으로 채운다.

**Architecture:** eval_ragas의 Gemini Judge 호출에 호출 간격(분당 5회 이하)과 429 대기 재시도를 넣고, 결과를 UTF-8 JSON 파일과 실행 메타데이터(commit·시각·간격)로 남긴다. 측정은 버려도 되는 pgvector·Redis 컨테이너에서만 한다. README에는 결과 파일에 있는 값만 옮긴다.

**Tech Stack:** Python 3.11, ragas 0.3.9, langchain_core `InMemoryRateLimiter`, langchain-google-genai, psycopg, httpx, Docker `pgvector/pgvector:0.8.7-pg15`.

**Spec:** `docs/finguard_ai_prd_v3.8.md` 6절(목표: Faithfulness ≥0.90, Context Precision ≥0.85, 수치 오차 0%, TTFE ≤0.5s, Fast TTFT ≤1.0s, Warm ≤12s, Cold ≤25s), README 7.1·7.2.

## Global Constraints

- Python은 메인 체크아웃의 `C:\Users\kimps\Desktop\finguard-ai\.venv\Scripts\python.exe`만 쓴다(워크트리에는 `.venv`가 없다). `pip.exe`는 앱 제어로 막혀 있으므로 `python.exe -m pip`를 쓴다.
- 운영 DB `finguard`, 평가 DB `finguard_eval`, Compose DB(55432)에 접속하지 않는다. 측정용 컨테이너 `finguard-measure-pg`(포트 55441, dbname `finguard_measure`)와 `finguard-measure-redis`(포트 56381)만 쓴다.
- `.env`는 출력하거나 화면에 띄우지 않는다. 값은 프로세스 환경으로만 읽고 키 이름만 언급한다.
- 답변 모델은 `qwen4-35b-a3b`(운영 기본값), RAGAS Judge는 `gemini-3.5-flash-lite`.
- Gemini 키는 무료 티어로 분당 5회다. Judge 호출 간격 기본값은 13초.
- 측정에 실패한 칸은 그대로 둔다. 수치를 추정·반올림 이외 가공하지 않는다.
- 커밋 제목은 `docs(module-8): ...`, 본문은 [문제]/[해결]/[검증], 끝에 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## 필요 조건과 현재 상태 (2026-12-05 확인)

| 조건 | 상태 |
| --- | --- |
| CUDA GPU (bge-m3·reranker FP16) | **막힘.** 이 앱에서 실행한 `torch.cuda.is_available()`가 False, `nvidia-smi`는 "insufficient permissions". 사용자가 권한을 풀거나, 사용자 터미널에서 실행해야 한다. |
| Docker 데몬 (측정용 컨테이너) | **꺼져 있음.** Docker Desktop을 켜야 한다. |
| `GEMINI_API_KEY`, `DASHSCOPE_API_KEY` | 메인 체크아웃 `.env`에 있다고 가정(키 이름만 확인). |
| ragas·langchain-community | 메인 `.venv`에 설치됨. |
| 지연시간: 실제 계좌, `DART_API_KEY`·`FSC_SERVICE_KEY`(종목 마스터 동기화) | 사용자 확인 필요. |

## 비용·쿼터

| 측정 | 외부 호출 | 예상 시간 |
| --- | --- | --- |
| RAGAS 20건 | Gemini Judge 약 140회(Faithfulness 2회 + Context Precision 문서당 1회, 사례당 약 7회) · 무료 티어 · DashScope 답변 20회 | 13초 간격으로 약 30~40분 |
| 지연시간 (samples 3) | Fast 3회(LLM 없음), Deep 4회(Cold 1 + Warm 3) × 보유 종목 수만큼 DashScope 분석가·답변 호출, KIS/토스 조회, DART API | 종목 마스터 동기화 포함 약 20~40분 |

## Review Focus

- Judge가 재시도 한도 안에서도 계속 429면 실행 전체가 끝나기 전에 실패한다 → 실패 이유가 `quota`로 구분돼 출력되고, 완료된 사례가 없으니 파일을 쓰지 않는다(종료 코드 2).
- 429가 아닌 오류(파싱 오류, 403)는 재시도하지 않고 바로 실패해야 한다 → 테스트로 고정.
- PowerShell 5.1 `>` 리디렉션은 UTF-16을 쓴다 → `--output`으로 UTF-8 파일을 직접 쓴다.
- 답변이 Gemini 대체로 나온 사례(`provider_fallbacks` > 0)는 qwen 결과가 아니다 → README에 그 건수를 함께 적고, 0이 아니면 실측 칸 옆에 표시한다.
- 백엔드 공유 토큰 세션이 머지되면 benchmark가 토큰 헤더 없이 401을 받을 수 있다 → Task 5 전에 main을 rebase하고 확인.

---

### Task 1: eval_ragas Judge 호출 간격·429 재시도·결과 파일

**Files:**
- Modify: `scripts/eval_ragas.py` (`evaluate`, `main`, 새 헬퍼)
- Test: `tests/test_module8_eval.py`

**Interfaces:**
- Produces:
  - `JUDGE_INTERVAL = 13.0`, `QUOTA_WAIT = 65.0`, `QUOTA_RETRIES = 3` (모듈 상수)
  - `paced_judge(client, interval: float) -> client`: `client.rate_limiter = InMemoryRateLimiter(requests_per_second=1/interval, check_every_n_seconds=0.1, max_bucket_size=1)`를 지정하고 같은 객체를 돌려준다.
  - `is_quota_error(exc: BaseException) -> bool`: `llm.http_status(exc) == 429` 또는 `"RESOURCE_EXHAUSTED"`가 `str(exc)`나 `__cause__` 사슬에 있으면 True.
  - `async with_quota_retry(call, *, retries=QUOTA_RETRIES, wait=QUOTA_WAIT, sleep=asyncio.sleep)`: `await call()`; 쿼터 오류면 `sleep(wait)` 후 다시, `retries`번 넘으면 마지막 예외를 그대로 올린다. 다른 예외는 즉시 올린다.
  - `evaluate(dataset, *, dry_run, judge_model, judge_interval=JUDGE_INTERVAL)`: live에서 `paced_judge(llm.gemini(judge_model), judge_interval)`로 Judge를 만들고 두 `single_turn_ascore` 호출을 `with_quota_retry(lambda: ...)`로 감싼다.
  - `run_metadata(judge_interval: float) -> dict`: `{"commit": git rev-parse HEAD(실패 시 None), "started_at": KST ISO 문자열, "judge_interval": judge_interval}`.
  - CLI: `--judge-interval`(float, 기본 13.0, 0 초과), `--output PATH`(UTF-8, `ensure_ascii=False`, indent 2로 JSON 저장; 지정해도 표준출력 출력은 유지). 보고서에 `report["run"] = run_metadata(...)`를 넣는다. 예외로 끝날 때 쿼터 오류면 메시지에 `(quota)`를 덧붙인다.

- [ ] **Step 1: 실패하는 테스트 작성** (`tests/test_module8_eval.py`)

```python
def test_paced_judge_allows_one_call_per_interval():
    client = SimpleNamespace(rate_limiter=None)
    assert eval_ragas.paced_judge(client, 13.0) is client
    assert client.rate_limiter.requests_per_second == pytest.approx(1 / 13)
    assert client.rate_limiter.max_bucket_size == 1

class Quota(Exception):
    status_code = 429

def test_quota_retry_waits_then_returns():
    calls, sleeps = iter([Quota(), Quota(), 0.75]), []
    async def call():
        value = next(calls)
        if isinstance(value, Exception): raise value
        return value
    async def sleep(seconds): sleeps.append(seconds)
    assert asyncio.run(eval_ragas.with_quota_retry(call, sleep=sleep)) == 0.75
    assert sleeps == [65.0, 65.0]

def test_quota_retry_gives_up_after_three_waits():   # 항상 Quota → pytest.raises(Quota), sleeps == [65.0]*3
def test_other_errors_are_not_retried():             # ValueError → 즉시 raise, sleeps == []
def test_resource_exhausted_text_counts_as_quota():  # RuntimeError("... RESOURCE_EXHAUSTED ...")의 __cause__ 포함 → True
def test_dry_run_writes_utf8_output_with_run_metadata(tmp_path):
    out = tmp_path / "r.json"
    eval_ragas.main(["--dry-run", "--output", str(out)])
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["mode"] == "dry-run" and re.fullmatch(r"[0-9a-f]{40}", report["run"]["commit"])
    assert report["run"]["judge_interval"] == 13.0
```

- [ ] **Step 2: 실패 확인** — `C:\Users\kimps\Desktop\finguard-ai\.venv\Scripts\python.exe -m pytest tests/test_module8_eval.py -q -k "paced or quota or resource or output"` → AttributeError로 FAIL.
- [ ] **Step 3: 위 Interfaces대로 구현.**
- [ ] **Step 4: 통과 확인** — 같은 명령 PASS, 이어서 `... -m pytest -q -m "not gpu and not db"` 전부 PASS.
- [ ] **Step 5: 커밋** — `docs(module-8): RAGAS Judge 호출을 분당 5회 아래로 늦추고 429는 기다렸다 다시 부른다`

### Task 2: 측정 환경 준비 (코드 변경 없음)

- [ ] **Step 1:** GPU 확인 — `python.exe -c "import torch;print(torch.cuda.is_available())"`가 True. False면 중단하고 보고.
- [ ] **Step 2:** `docker run -d --name finguard-measure-pg -e POSTGRES_PASSWORD=<임의 생성> -e POSTGRES_DB=finguard_measure -p 127.0.0.1:55441:5432 pgvector/pgvector:0.8.7-pg15`, `docker run -d --name finguard-measure-redis -p 127.0.0.1:56381:6379 redis:7`. 비밀번호는 scratchpad 파일에만 둔다.
- [ ] **Step 3:** `CREATE EXTENSION vector`, 그리고 `backend/migrations`를 번호 순서로 적용. `SELECT current_database()`가 `finguard_measure`인지 확인.

### Task 3: RAGAS 실측

- [ ] **Step 1:** 메인 `.env`를 `dotenv_values`로 읽어 환경에 넣고(출력 금지) `PGHOST=127.0.0.1 PGPORT=55441 PGDATABASE=finguard_measure PGUSER=postgres PGPASSWORD=<생성값>`으로 덮어쓰는 scratchpad 런처로 실행:
  `eval_ragas.py --answer-model qwen4-35b-a3b --judge-model gemini-3.5-flash-lite --judge-interval 13 --output data/eval/results/ragas_live_2026-12-05.json` (백그라운드, 약 40분).
- [ ] **Step 2:** 종료 코드 0/1이면 결과 파일 보존, 2면 stderr 마지막 줄을 보고(파일 없음).

### Task 4: 지연시간 실측 (사용자가 환경을 정한 뒤)

- [ ] **Step 1:** 최신 main rebase 후 `backend/main.py`에 공유 토큰 헤더 요구가 생겼는지 확인. 생겼으면 benchmark에 헤더 옵션을 추가하는 테스트·구현을 Task 1 방식으로 먼저 커밋.
- [ ] **Step 2:** 측정 DB로 종목 마스터 동기화(`python -m backend.sync_stock_master`, 측정 DB 환경), Redis는 56381.
- [ ] **Step 3:** 백엔드를 `--no-reload`, workers=1, 측정 DB·Redis 환경으로 띄운다. Fast 질문 1회로 `done.holdings`의 STOCK `corp_code` 목록을 얻는다(값은 scratchpad에만).
- [ ] **Step 4:** `LATENCY_TEST_DSN=<측정 DB>`로 `benchmark_latency.py --corp-code ... --samples 3 | Out-File -Encoding utf8 data/eval/results/latency_live_2026-12-05.json`.
- [ ] **Step 5:** 백엔드 종료, 컨테이너 `docker rm -f finguard-measure-pg finguard-measure-redis`.

### Task 5: README 반영 (Opus 직접)

- [ ] **Step 1:** 결과 JSON을 직접 열어 `metrics` 값을 README 7.1(소수 4자리, 오차율은 `x.x% (실패/80)`)·7.2(초, 소수 3자리) 실측 칸에 옮긴다. 표 아래에 파일명, 실행 commit(`run.commit`), 답변·Judge 모델, 사례 수·표본 수, `answer_failures`·`provider_fallbacks`를 적는다.
- [ ] **Step 2:** 598행의 낡은 Judge 기본값 설명(`JUDGE_MODEL`(gemini-3.8-flash))을 `gemini-3.5-flash-lite`와 호출 간격 옵션으로 고친다.
- [ ] **Step 3:** 측정 못 한 칸(443·459행 포함)은 그대로 두고 이유를 보고에 적는다. 443·459행은 수정 전후 commit 비교 측정이 필요해 두 스크립트로는 잴 수 없다.
- [ ] **Step 4:** `pytest -q -m "not gpu and not db"` PASS 확인 후 커밋, main rebase, push, PR, ccd_pr 연결·Auto-fix.
