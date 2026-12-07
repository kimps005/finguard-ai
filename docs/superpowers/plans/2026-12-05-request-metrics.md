# 요청 지표(request metrics) 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 채팅 요청마다 `request_id`를 발급하고, 질문 원문·계좌번호·금액·키 없이 품질·비용 지표 한 줄을 JSONL로 남기며, 기간별 집계 스크립트를 제공한다.

**Architecture:** `backend/metrics.py`가 요청 하나의 지표 객체를 `ContextVar`에 둔다. LangGraph 노드·`asyncio.to_thread`는 컨텍스트를 복사하므로 같은(가변) 객체에 기록된다. 기존 `timing.log`가 지표 객체에 단계 시간·LLM 호출을 넘기고, `llm.invoke`가 토큰과 대체 사유를, `synthesizer_node`가 Drop 수와 로컬 리포트 전환을 기록한다. `chat_events`가 끝날 때(성공·실패·연결 끊김 모두) 허용 키만 골라 `data/metrics/requests-YYYY-MM-DD.jsonl`(KST 날짜)에 한 줄을 덧붙인다.

**Tech Stack:** Python 3, FastAPI SSE, LangGraph, langchain-core 1.8 `get_usage_metadata_callback`, pytest, Next.js(프론트 오류 문구).

**Spec:** 이 문서의 "요구사항" 절(세션 브리프에서 옮김)과 `CLAUDE.md`.

## 요구사항 (브리프 요약)

- 요청마다 `request_id`. 요청당 지표 한 줄: 의도, 대상 종목 수, 단계별·전체 소요 시간, 모델별 LLM 호출 수·입력/출력 토큰, Gemini 전환 여부와 사유 종류, Drop된 문장·주장 수, 경고 수, 로컬 리포트 대체 여부, 성공/실패.
- 질문 원문, 계좌번호, 금액, 키·토큰은 남기지 않는다.
- 저장: **JSONL 파일**, 보존: **무기한**(자동 삭제 없음) — 2026-12-05 사용자 결정.
- 응답 헤더와 SSE `done`·`error`에 `request_id`를 넣고 프론트 오류 메시지에 보인다.
- `scripts/report_metrics.py`: 기간별 대체 비율, Drop 비율, p50/p95 지연, 토큰 합계.
- 완료 기준: 지표 생성·민감정보 제외 pytest 추가, `.venv\Scripts\python.exe -m pytest -q -m "not gpu and not db"` 통과.

## Global Constraints

- Windows Python은 `.venv\Scripts\python.exe`만. 이 worktree에는 `.venv`가 없으므로 `C:\Users\kimps\Desktop\finguard-ai\.venv\Scripts\python.exe`를 쓴다.
- 비율·백분위 계산은 `decimal.Decimal`(CLAUDE.md 3항). 초 단위 시간은 `round(x, 3)` float로 저장한다.
- 지표 레코드의 키는 아래 스키마로 고정한다. 자유 텍스트(질문, 경고 문구, 예외 메시지, 종목명·코드)는 넣지 않는다.
- 사용자에게 보이는 문구·커밋은 한국어. 커밋은 문제 하나당 하나, 본문 [문제]/[해결]/[검증], 끝에 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- `chat_events`와 `ChatRequest`는 "이어지는 대화" 세션도 고친다. `chat_events`의 변경은 시작·종료의 지표 수집 지점으로 좁히고, `ChatRequest`는 건드리지 않는다.
- 지표 기록 실패가 채팅 답변을 실패시키면 안 된다(쓰기 예외는 `logger.warning("... (%s)", type(exc).__name__)`만).

### 레코드 스키마 (한 줄 = JSON 객체 하나, `ensure_ascii=False`)

```json
{"request_id": "3f9c0a1b2d4e", "started_at": "2026-12-05T14:03:11+09:00", "kind": "chat",
 "status": "ok", "intent_type": "deep_diagnosis", "target_count": 2, "total_seconds": 7.412,
 "stages": {"chat.market_data": 1.203, "chat.worker": 3.981, "chat.answer": 4.55},
 "llm": {"qwen4-35b-a3b": {"calls": 1, "failures": 1, "seconds": 30.001, "input_tokens": 0, "output_tokens": 0},
         "gemini-3.8-flash": {"calls": 1, "failures": 0, "seconds": 3.2, "input_tokens": 5120, "output_tokens": 640}},
 "fallback": true, "fallback_reasons": ["timeout"],
 "local_report": false, "local_report_reason": null,
 "kept_claims": 6, "dropped_claims": 2, "dropped_sentences": 1,
 "dropped_by_reason": {"number": 1, "order": 1}, "warnings": 3}
```

- `status`: `ok` | `failed` | `cancelled`(클라이언트가 끊어 생성기가 닫힘).
- `stages`: `chat.`으로 시작하는 단계만, `chat.total` 제외. 같은 단계가 여러 번(워커)이면 최댓값.
- `fallback_reasons` 값: `quota` | `timeout` | `server_error` | `no_dashscope_key`.
- `local_report_reason`: `LLMUnavailable.reason`(고정 어휘) 또는 `"응답 처리 오류"`.
- `request_id`: `secrets.token_hex(6)`(12자리 16진수).

## Review Focus

1. 클라이언트가 스트림 중간에 끊음 → 레코드가 `status="cancelled"`로 한 번만 써진다. (Task 4 테스트)
2. 지표 디렉터리 쓰기 불가(권한·경로 오류) → 채팅은 정상 `done`, 경고 로그에 예외 종류만. (Task 1 테스트)
3. 계좌번호·금액·API 키가 든 질문 → JSONL 줄에 그 문자열이 없다. (Task 4 테스트)
4. 요청 종료 뒤에도 도는 가격 카드 백그라운드 작업이 늦게 LLM을 호출 → 이미 쓴 레코드에 섞이지 않는다(닫힌 객체는 기록 무시). (Task 1 테스트)
5. 집계 대상 JSONL에 깨진 줄 → 집계 스크립트가 건너뛰고 건너뛴 줄 수를 알린다. (Task 5 테스트)

---

### Task 1: 지표 모듈과 timing 연결

**Files:**
- Create: `backend/metrics.py`
- Modify: `backend/timing.py` (`log`가 `metrics.stage` 호출)
- Modify: `tests/conftest.py` (autouse 픽스처: `METRICS_DIR`를 `tmp_path`로)
- Test: `tests/test_request_metrics.py`

**Interfaces:**
- Produces (`backend/metrics.py`):
  - `class RequestMetrics` (dataclass): `request_id: str`, `started_at: datetime`(KST aware), `closed: bool=False`, 그리고 스키마의 각 값을 담는 필드. `def record(self, status: str) -> dict` — 스키마 키만 담은 dict.
  - `def new_request_id() -> str`
  - `def begin(request_id: str | None = None) -> RequestMetrics` — 새 객체를 만들어 `ContextVar`에 넣고 돌려준다.
  - `def current() -> RequestMetrics | None` — 닫힌 객체면 `None`.
  - `def stage(name: str, seconds: float, status: str, fields: dict) -> None` — `name == "llm"`이면 `fields["model"]`의 `calls`+1, `failed`면 `failures`+1, `seconds` 누적. `chat.`으로 시작하고 `chat.total`이 아니면 `stages[name] = max(...)`. 그 밖은 무시.
  - `def tokens(model: str, usage: dict[str, dict]) -> None` — langchain `usage_metadata`(모델명→{input_tokens, output_tokens, ...})의 합을 `model` 항목에 더한다.
  - `def fallback(kind: str) -> None`, `def answer(*, intent: str | None = None, targets: int | None = None, kept: int | None = None, dropped: dict[str, int] | None = None, local_reason: str | None = None, warnings: int | None = None) -> None` — 주어진 값만 갱신. `dropped`의 `sentence`·`foreign`은 `dropped_sentences`로, 나머지 합은 `dropped_claims`로, 0이 아닌 항목 전체는 `dropped_by_reason`으로. `local_reason`이 있으면 `local_report=True`.
  - `def finish(metrics: RequestMetrics, status: str) -> dict | None` — 이미 닫혔으면 `None`. 아니면 닫고 `total_seconds` 확정, `write(record)` 후 레코드 반환.
  - `def write(record: dict) -> None` — `METRICS_DIR`(기본 `<repo>/data/metrics`)에 `requests-{started_at KST 날짜}.jsonl` 한 줄 추가. `threading.Lock`으로 줄 단위 원자성. 디렉터리 생성. 예외는 경고 로그(예외 종류만)로 삼킨다.
- 모든 기록 함수는 `current()`가 `None`이면 아무것도 안 한다.

- [ ] **Step 1: 실패하는 테스트 작성** (`tests/test_request_metrics.py`)
  - `test_stage_records_chat_stages_and_llm_calls`: `begin()` 후 `timing.timed("chat.worker")` 두 번(두 번째가 더 김을 위해 `metrics.stage` 직접 호출로 0.5, 1.5)과 `metrics.stage("llm", 2.0, "failed", {"role": "answer", "model": "q"})`, `stage("chat.total", 9, "ok", {})`, `stage("card.news", 1, "ok", {})` → `record("ok")["stages"] == {"chat.worker": 1.5}`, `llm == {"q": {"calls": 1, "failures": 1, "seconds": 2.0, "input_tokens": 0, "output_tokens": 0}}`.
  - `test_timed_feeds_current_metrics`: `begin()` 후 `with timing.timed("chat.answer"): pass` → `"chat.answer" in record["stages"]`.
  - `test_tokens_sum_usage_entries`: `tokens("q", {"q-2026": {"input_tokens": 10, "output_tokens": 3, "total_tokens": 13}, "x": {"input_tokens": 1, "output_tokens": 1}})` → `llm["q"]`의 토큰 11/4.
  - `test_answer_splits_claims_and_sentences`: `answer(kept=4, dropped={"number": 2, "order": 1, "sentence": 3, "foreign": 1, "basis": 0}, local_reason="429 한도초과")` → `dropped_claims == 3`, `dropped_sentences == 4`, `dropped_by_reason == {"number": 2, "order": 1, "sentence": 3, "foreign": 1}`, `local_report is True`.
  - `test_finish_writes_one_line_once(tmp_path)`: `finish` 두 번 → 두 번째 `None`, 파일 `requests-<KST 날짜>.jsonl`에 줄 1개, 키 집합이 스키마 키 집합과 같다.
  - `test_closed_metrics_ignore_late_records`: `finish` 뒤 같은 컨텍스트에서 `stage("llm", ...)`·`fallback("quota")` → 반환된 레코드와 파일 내용 불변, `current() is None`.
  - `test_write_failure_is_logged_not_raised(monkeypatch, caplog)`: `METRICS_DIR`를 파일 경로로 설정 → `finish`가 예외 없이 레코드 반환, 경고 로그에 예외 종류 이름만.
- [ ] **Step 2: 실행해 실패 확인** — `C:\Users\kimps\Desktop\finguard-ai\.venv\Scripts\python.exe -m pytest tests/test_request_metrics.py -q` → ImportError/FAIL.
- [ ] **Step 3: `backend/metrics.py` 구현, `timing.log` 끝에 `metrics.stage(stage, seconds, status, fields)` 호출 추가**(순환 import 없음: metrics는 timing을 import하지 않는다). `tests/conftest.py`에 `@pytest.fixture(autouse=True) def metrics_dir(tmp_path, monkeypatch): monkeypatch.setenv("METRICS_DIR", str(tmp_path / "metrics"))` 추가 — 기존 채팅 테스트가 저장소 `data/metrics`에 쓰지 않게 한다.
- [ ] **Step 4: 통과 확인** — 위 명령 PASS, `tests/test_timing.py`도 PASS.
- [ ] **Step 5: 커밋** — `feat(metrics): 요청 하나의 지표를 모아 JSONL 한 줄로 쓰는 모듈을 추가한다`

### Task 2: LLM 호출의 토큰과 대체 사유 기록

**Files:**
- Modify: `backend/llm.py` (`invoke`)
- Test: `tests/test_request_metrics.py`

**Interfaces:**
- Consumes: `metrics.tokens`, `metrics.fallback` (Task 1).
- Produces: `llm.fallback_kind(exc) -> Literal["quota", "timeout", "server_error"]` — `quota_error` → `quota`, `timed_out` → `timeout`, 그 밖 → `server_error`.

- [ ] **Step 1: 실패하는 테스트 작성**
  - `test_invoke_records_tokens_from_usage_callback(monkeypatch)`: `DASHSCOPE_API_KEY` 설정, `llm.invoke_dashscope`를 `GenericFakeChatModel(messages=iter([AIMessage(content="ok", usage_metadata={"input_tokens": 120, "output_tokens": 30, "total_tokens": 150})])).ainvoke("x")`를 기다린 뒤 스키마 객체를 돌려주는 가짜로 바꾼다 → `begin()` 후 `invoke("answer", ...)` → `llm[model_name("answer")]`가 calls 1, input 120, output 30.
  - `test_invoke_records_fallback_kind(monkeypatch)`: 가짜 `invoke_dashscope`가 `TimeoutError` 발생, 가짜 `invoke_gemini`가 성공 → `fallback is True`, `fallback_reasons == ["timeout"]`, 두 모델 모두 `calls == 1`, DashScope 쪽 `failures == 1`.
  - `test_invoke_without_dashscope_key_records_no_key`: 키 없음 → `fallback_reasons == ["no_dashscope_key"]`.
  - `test_fallback_kind`: 429 상태 예외 → `quota`, `APITimeoutError` → `timeout`, 503 → `server_error`.
- [ ] **Step 2: 실패 확인** (같은 명령).
- [ ] **Step 3: 구현** — `invoke`에서 두 공급자 호출을 각각 `with get_usage_metadata_callback() as usage:`로 감싸고, 성공·실패와 관계없이(`finally`) `metrics.tokens(model, usage.usage_metadata)`. 대체로 넘어가기 직전에 `metrics.fallback(fallback_kind(exc))`, 키가 없어 Gemini로 가는 분기에서 `metrics.fallback("no_dashscope_key")`. `fallback_kind`를 `fallback_error` 옆에 둔다. 기존 동작·타임아웃은 그대로.
- [ ] **Step 4: 통과 확인** — `tests/test_request_metrics.py tests/test_llm.py` PASS.
- [ ] **Step 5: 커밋** — `feat(metrics): LLM 호출의 모델별 토큰과 Gemini 대체 사유를 지표에 남긴다`

### Task 3: Drop 수와 로컬 리포트 대체 기록

**Files:**
- Modify: `backend/stock_analysis.py` (`CheckedAnswer`에 `dropped: dict[str, int] = field(default_factory=dict)`, `check_answer`가 0이 아닌 `dropped` 항목을 담아 반환)
- Modify: `backend/portfolio_graph.py` (`synthesizer_node`)
- Test: `tests/test_request_metrics.py`

**Interfaces:**
- Consumes: `metrics.answer` (Task 1).
- Produces: `CheckedAnswer.dropped` — 키는 `check_answer`의 `Counter` 키(`malformed`, `receipt`, `unknown`, `language`, `order`, `concept`, `basis`, `number`, `sentence`, `foreign`), 값 0 제외.

- [ ] **Step 1: 실패하는 테스트 작성**
  - `test_check_answer_reports_dropped_counts`: 기존 `tests/test_grounded_answer.py`의 픽스처 방식대로, 근거 없는 매수 지시 주장 하나와 정상 주장 하나 → `checked.dropped == {"order": 1}`(정확한 사유는 픽스처에 맞춘다).
  - `test_synthesizer_records_drops_and_local_report(monkeypatch)`: `test_module6_langgraph`의 `setup_market`·`grounded` 헬퍼로 `chat_events` 실행, `llm.invoke`가 `LLMUnavailable("x", reason="429 한도초과")` 발생 → 써진 레코드의 `local_report is True`, `local_report_reason == "429 한도초과"`. 정상 답변 경우 → `kept_claims >= 1`, `local_report is False`.
  (두 번째 테스트는 Task 4의 `chat_events` 기록이 있어야 통과하므로 Task 4에서 함께 확인해도 된다. 이 Task에서는 `metrics.begin()` 후 그래프를 직접 `ainvoke`해 `current().record("ok")`를 본다.)
- [ ] **Step 2: 실패 확인.**
- [ ] **Step 3: 구현** — `synthesizer_node`: 답변 검사 뒤 `metrics.answer(kept=<결론·근거 등 SECTIONS 주장 수 합>, dropped=checked.dropped)`, `LLMUnavailable` 분기에서 `metrics.answer(local_reason=exc.reason)`, 일반 예외 분기에서 `metrics.answer(local_reason="응답 처리 오류")`. 남은 주장 수는 `stock_analysis.SECTIONS`로 `checked.answer`에서 센다.
- [ ] **Step 4: 통과 확인** — `tests/test_request_metrics.py tests/test_grounded_answer.py tests/test_chat_answer.py` PASS.
- [ ] **Step 5: 커밋** — `feat(metrics): 답변 검사에서 Drop된 주장·문장 수와 로컬 리포트 전환을 남긴다`

### Task 4: 채팅 요청의 request_id와 레코드 쓰기

**Files:**
- Modify: `backend/main.py` (`chat_events`, `chat_stream`)
- Test: `tests/test_request_metrics.py`

**Interfaces:**
- Consumes: `metrics.begin`, `metrics.answer`, `metrics.finish`, `metrics.new_request_id`.
- Produces: `chat_events(graph, query, selected_stock_code=None, request_id=None)` — 기존 위치 인자 호환. SSE `done`(성공·실패)과 `error` 데이터에 `"request_id"`. `chat_stream` 응답 헤더 `X-Request-ID`(두 모드 모두; 가격 카드 모드는 지표 레코드 없이 헤더만).

- [ ] **Step 1: 실패하는 테스트 작성**
  - `test_chat_writes_one_record_without_sensitive_text(monkeypatch, tmp_path)`: `DASHSCOPE_API_KEY="sk-test-secret-123"`, 질문 `"계좌 12345678-01로 삼성전자 5,000,000원 추매하면?"` 같은 계좌번호·금액이 든 질문으로 `chat_events` 실행(`test_chat_answer.stream` 방식). JSONL 줄이 정확히 1개, 키 집합이 스키마와 같고, 줄 문자열에 `"12345678"`, `"5,000,000"`, `"5000000"`, `"sk-test-secret"`, `"삼성전자"`, `"추매"`가 없다. `done` 데이터의 `request_id`가 레코드의 `request_id`와 같다. `intent_type`, `target_count`, `warnings`(=`len(guardrail_warnings)`), `status == "ok"`.
  - `test_failed_chat_record_and_error_event_carry_request_id`: 그래프가 예외 → `error`와 `done`에 같은 `request_id`, 레코드 `status == "failed"`.
  - `test_cancelled_stream_writes_cancelled_record`: 첫 프레임만 읽고 `aclose()` → 레코드 1개, `status == "cancelled"`.
  - `test_chat_stream_sets_request_id_header`: `httpx.ASGITransport`로 POST → 헤더 `X-Request-ID`가 12자리 16진수이고 마지막 `done`의 `request_id`와 같다.
- [ ] **Step 2: 실패 확인.**
- [ ] **Step 3: 구현** — `chat_stream`에서 `request_id = metrics.new_request_id()`를 만들어 `chat_events`에 넘기고 헤더에 넣는다. `chat_events`는 시작에 `run = metrics.begin(request_id)`, `values` 모드마다 `final`을 갱신하던 자리는 그대로 두고, 끝에서 `metrics.answer(intent=final.get("intent_type"), targets=len(final.get("verified_stock_results") or []), warnings=len(final.get("guardrail_warnings") or []))` 후 `finish`. 상태: 성공 `ok`, `except Exception` `failed`, `GeneratorExit`/`CancelledError`로 닫힘 `cancelled` — `try/finally`에서 `status` 변수로 판정해 `finish`를 정확히 한 번(쓰기는 동기 `write`라 `finally`에서 await 없음). `request_id`가 `None`이면 `begin`이 새로 만든다.
- [ ] **Step 4: 통과 확인** — `tests/test_request_metrics.py tests/test_chat_answer.py tests/test_module6_langgraph.py tests/test_synthesizer_report.py` PASS.
- [ ] **Step 5: 커밋** — `feat(metrics): 채팅 요청마다 request_id를 발급해 헤더·SSE에 싣고 지표 한 줄을 쓴다`

### Task 5: 프론트 오류 메시지에 요청 ID 표시

**Files:**
- Modify: `frontend/lib/chat-stream.ts` (이벤트 타입: `error`·`done(ok:false)`에 `request_id?: string`)
- Modify: `frontend/app/dashboard.tsx` (오류 메시지 끝에 ` (요청 ID: <id>)`)
- Test: `frontend/tests/stream-chat.test.ts` 또는 새 순수 함수 테스트

**Interfaces:**
- Produces: `withRequestId(message: string, requestId?: string): string` in `frontend/lib/chat-stream.ts` — id가 있으면 `${message} (요청 ID: ${requestId})`, 없으면 원문.

- [ ] **Step 1: 실패하는 테스트** — `withRequestId("계좌 분석을 완료할 수 없습니다.", "3f9c0a1b2d4e") === "계좌 분석을 완료할 수 없습니다. (요청 ID: 3f9c0a1b2d4e)"`, id 없으면 원문.
- [ ] **Step 2: `cd frontend; npm test`로 실패 확인.**
- [ ] **Step 3: 구현** — `dashboard.tsx`의 `error` 분기와 `!result.ok` 분기에서 `withRequestId` 사용(`error` 이벤트의 id를 기억해 뒤따르는 `done`과 같은 id).
- [ ] **Step 4: `npm test` PASS, `npm run build` 타입 검사 통과**(빌드가 환경 문제로 안 되면 `npx tsc --noEmit`).
- [ ] **Step 5: 커밋** — `feat(frontend): 채팅 오류 문구에 요청 ID를 붙여 서버 지표와 연결한다`

### Task 6: 집계 스크립트와 문서

**Files:**
- Create: `scripts/report_metrics.py`
- Modify: `docker-compose.yml` (backend `volumes`에 `- ./data/metrics:/app/data/metrics`)
- Modify: `README.md` (지표 기록과 집계 사용법 짧은 절, `METRICS_DIR`)
- Test: `tests/test_report_metrics.py`

**Interfaces:**
- Produces:
  - `load(directory: Path, since: date | None, until: date | None) -> tuple[list[dict], int]` — 파일명 날짜로 범위를 거르고(양끝 포함) `(레코드, 깨진 줄 수)`.
  - `percentile(values: list[Decimal], q: int) -> Decimal | None` — nearest-rank(`ceil(q/100*n)`번째, 1부터), 빈 목록이면 `None`.
  - `summarize(records: list[dict]) -> dict` — 키: `requests`, `ok_rate`, `fallback_rate`(분모: LLM 호출이 1회 이상인 요청), `local_report_rate`, `drop_rate`(= Σdropped_claims / Σ(dropped_claims+kept_claims), 분모 0이면 `None`), `dropped_sentences`, `p50_seconds`, `p95_seconds`, `tokens`({모델: {"input": n, "output": n}}). 비율은 `Decimal`, 소수 셋째 자리까지.
  - `main(argv: list[str] | None = None) -> int` — 인자 `--dir`(기본 `METRICS_DIR` 또는 `data/metrics`), `--since`, `--until`(YYYY-MM-DD), `--by day|week|month|all`(기본 `day`, 주는 ISO 주 월요일 날짜). 기간별 한 블록씩 한국어 표 출력, 깨진 줄이 있으면 `깨진 줄 N개를 건너뛰었습니다.`.
- [ ] **Step 1: 실패하는 테스트**
  - `test_percentile_nearest_rank`: `[1..10]`에서 p50 = 5, p95 = 10, 빈 목록 `None`.
  - `test_summarize_rates_and_tokens`: 레코드 4개(성공 3, 대체 1, 로컬 1, LLM 없는 fast_lookup 1, Drop 2/kept 6) → `fallback_rate == Decimal("0.333")`, `drop_rate == Decimal("0.250")`, 토큰 합.
  - `test_load_skips_broken_lines_and_filters_dates(tmp_path)`: 두 날짜 파일, 한 파일에 깨진 줄 → 범위 밖 제외, 깨진 줄 1.
  - `test_main_prints_period_blocks(tmp_path, capsys)`: `--by day` 출력에 두 날짜와 `p95`가 보인다.
- [ ] **Step 2: 실패 확인.**
- [ ] **Step 3: 구현**, docker-compose 볼륨, README 절 추가.
- [ ] **Step 4: 전체 확인** — `C:\Users\kimps\Desktop\finguard-ai\.venv\Scripts\python.exe -m pytest -q -m "not gpu and not db"` 전부 PASS.
- [ ] **Step 5: 커밋** — `feat(metrics): 기간별 대체·Drop 비율과 지연·토큰을 집계하는 스크립트를 추가한다`
