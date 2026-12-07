# 헬스 엔드포인트 의존성 점검 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**목표:** `/health`(생존)와 `/health/ready`(준비)를 나눠, compose 헬스체크와 frontend `depends_on: service_healthy`가 DB·Redis·증권사 설정·모델 warm-up 상태를 실제로 반영하게 한다.

**구조:** 점검 로직은 새 모듈 `backend/health.py`에 둔다. `backend/main.py`는 warm-up 상태 기록과 라우트 한 개만 추가한다(요청별 지표 세션과 충돌을 줄이려고 헬스 주변으로만 수정). 각 점검은 짧은 타임아웃으로 동시에 돈다.

**기술:** FastAPI, psycopg_pool(`backend/db.py`), redis.asyncio, pytest + httpx `ASGITransport`.

**명세:** 상위 세션 작업 지시(이 문서 "결정 사항" 절에 요약).

## 결정 사항 (사용자 확인 완료)

- 모델 warm-up **진행 중**이면 not ready(503). **완료**면 ready. **실패**(GPU 없음, 가중치 없음)는 200을 유지하고 `models: "failed"`로 표시한다. 실패 후 첫 요청이 모델을 로드하면 `dart_rag._models` 캐시가 차므로 그때부터 `"ready"`로 보인다.
- 증권사 자격증명이 비어 있으면 not ready(503). compose 헬스체크는 `/health/ready`를 쓴다. 이 경우 frontend는 뜨지 않고 `docker compose ps`에 unhealthy로 보인다.

## Global Constraints

- 경로는 `/health`로 시작한다(백엔드 공유 토큰 세션이 `/health` 계열을 인증에서 뺀다).
- 응답과 로그에 비밀값이나 예외 메시지 원문을 넣지 않는다. 로그는 `type(exc).__name__`만 남긴다(URL에 키가 들어갈 수 있음).
- `workers=1`, `dart_rag.gpu_semaphore`는 그대로 둔다. 헬스 점검은 GPU 세마포어를 잡지 않는다.
- Python은 `.venv\Scripts\python.exe`만 쓴다. 테스트: `.venv\Scripts\python.exe -m pytest -q -m "not gpu and not db"`.
- 코드 주석·docstring은 기존 파일처럼 영어, 커밋·문서는 한국어.

## 응답 형식 (고정)

```json
{"status": "ready" | "not_ready",
 "checks": {"database": "ok" | "error" | "timeout",
            "redis": "ok" | "error" | "timeout",
            "broker": "ok" | "not_configured",
            "models": "ready" | "loading" | "failed"}}
```

- 503 조건: database≠ok, redis≠ok, broker≠ok, models=="loading". 그 외 200.
- 헤더 `Cache-Control: no-store`.
- `/health`는 지금처럼 `{"status": "ok"}` 200.

## Review Focus

1. DB가 멈춰 응답하지 않을 때(연결 대기) — 점검 하나가 `CHECK_TIMEOUT`을 넘기면 `"timeout"`이고 전체 응답은 compose `urlopen(timeout=3)`보다 먼저 와야 한다 → Task 1 `test_ready_db_hang_reports_timeout`.
2. 예외 메시지에 키가 든 URL이 있을 때 — 응답 본문에 나오지 않아야 한다 → Task 1 `test_ready_hides_error_detail`.
3. KIS 모드에서 `IS_VIRTUAL`에 맞는 쪽 자격증명만 비어 있을 때 — 그 모드 기준으로 판정한다 → Task 1 `test_kis_checks_active_mode_only`.
4. warm-up 실패 후 첫 요청이 모델을 로드한 경우 — `"ready"`로 바뀐다 → Task 1 `test_models_ready_after_lazy_load`.
5. lifespan 없이 앱 상태가 비어 있을 때(테스트, 기동 직후) — 500이 아니라 503 → Task 1 `test_ready_without_state_is_503`.

---

### Task 1: `backend/health.py` 점검 모듈과 `/health/ready` 라우트

**Files:**
- Create: `backend/health.py`
- Modify: `backend/main.py` (`warm_models`, `lifespan`의 warm-up 시작 부분, `/health` 바로 아래에 라우트 추가)
- Test: `tests/test_health.py`

**Interfaces:**
- Produces:
  - `CHECK_TIMEOUT: float = 2.0` (모듈 상수, 테스트가 monkeypatch로 줄인다)
  - `async def check_database() -> str` — `db.connection()` 안에서 `SELECT 1`. `asyncio.wait_for(..., CHECK_TIMEOUT)`. 반환 `"ok"|"error"|"timeout"`.
  - `async def check_redis(redis) -> str` — `await redis.ping()`. `redis`가 `None`이면 `"error"`. 같은 반환값.
  - `def broker_configured(broker) -> bool` — `broker`가 `None`이면 False. `broker.account`가 `TossAccount`이면 `settings.client_id`와 `settings.client_secret`이 모두 있어야 True. 그 외(KIS)는 `broker.settings.is_virtual`에 따라 `settings.virtual` 또는 `settings.live`의 `app_key`, `app_secret`, `account_no`가 모두 있어야 True. `account_seq`는 선택이다.
  - `def models_state(warmup: str) -> str` — `dart_rag._models.cache_info().currsize`가 1 이상이면 `"ready"`, 아니면 `warmup`(`"loading"` 또는 `"failed"`) 그대로.
  - `async def readiness(state) -> tuple[int, dict]` — `state`는 `app.state`. `getattr(state, "broker", None)`, `getattr(state, "models_warmup", "loading")`을 쓴다. DB·Redis 점검은 `asyncio.gather`로 동시에 돈다. 위 "응답 형식"대로 `(200|503, body)` 반환.
  - 예외는 `except Exception`으로 잡고 `logger.warning("Readiness %s check failed (%s)", name, type(exc).__name__)`만 남긴다.
- `main.py` 변경:
  - `warm_models(state)`가 시작 전 `state.models_warmup = "loading"`, 성공 시 `"ready"`, 실패 시 `"failed"`로 기록한다. lifespan에서 `warm_models(app.state)`로 호출한다. 취소(`CancelledError`)는 기록하지 않고 다시 던진다(기존 `except Exception` 동작 유지).
  - `@app.get("/health/ready")` `async def health_ready(request)` → `JSONResponse(body, status_code=code, headers={"Cache-Control": "no-store"})`.

- [ ] **Step 1: 실패하는 테스트 작성** — `tests/test_health.py`. `from backend.main import app`, `from backend import health`. 픽스처:
  - `fake_db(monkeypatch, behavior)`: `health.db.connection`을 `asynccontextmanager`로 바꿔 `execute`가 `behavior`(정상/예외/`asyncio.sleep(10)`)를 따르게 한다.
  - Redis 가짜: `ping`이 `True` 반환·`RedisError("redis://:SECRET@host")` 발생·`asyncio.sleep(10)`.
  - 증권사 가짜: `SimpleNamespace(account=TossAccount(None, TossSettings("id", "secret")), redis=fake_redis)` 및 KIS용 `SimpleNamespace(account=KisAccount(None), settings=BrokerSettings(live=Credentials(...), virtual=Credentials(...), is_virtual=...), redis=fake_redis)`.
  - `monkeypatch.setattr(app.state, "broker", ..., raising=False)`, `monkeypatch.setattr(app.state, "models_warmup", "ready", raising=False)`, `monkeypatch.setattr(health, "CHECK_TIMEOUT", 0.05)`.
  - 요청: `httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")`.

  테스트와 핵심 단언:
  - `test_liveness_ok`: `/health` → 200, `{"status": "ok"}`.
  - `test_ready_all_ok`: 200, `status == "ready"`, checks 네 항목이 `ok/ok/ok/ready`, `Cache-Control == "no-store"`.
  - `test_ready_db_error`: 503, `checks["database"] == "error"`.
  - `test_ready_db_hang_reports_timeout`: 503, `"timeout"`, 응답이 1초 안에 온다.
  - `test_ready_redis_error` / `test_ready_redis_timeout`: 503, `"error"` / `"timeout"`.
  - `test_ready_hides_error_detail`: DB·Redis 예외 메시지에 `"SECRET"`을 넣고 `"SECRET" not in response.text`.
  - `test_ready_toss_not_configured`: `TossSettings("", "")` → 503, `broker == "not_configured"`.
  - `test_kis_checks_active_mode_only`: `is_virtual=False`, live 자격증명 완비·virtual 빈 값 → `broker_configured`가 True. `is_virtual=True`로 바꾸면 False.
  - `test_models_loading_is_not_ready`: `models_warmup="loading"`, 캐시 비어 있음(`dart_rag._models.cache_clear()`) → 503, `models == "loading"`.
  - `test_models_failed_stays_ready`: `"failed"` → 200, `models == "failed"`.
  - `test_models_ready_after_lazy_load`: `models_warmup="failed"`이지만 `monkeypatch.setattr(health.dart_rag, "_models", fake)`로 `cache_info().currsize == 1` → `models == "ready"`.
  - `test_ready_without_state_is_503`: `app.state`에서 `broker`·`models_warmup`을 지운 상태(`monkeypatch.delattr(app.state, "broker", raising=False)`) → 503, 예외 없음.
  - `test_warm_models_records_state`: `dart_rag.warm_up`을 성공/`RuntimeError`로 바꿔 `asyncio.run(main.warm_models(state))` 뒤 `state.models_warmup`이 `"ready"`/`"failed"`.

- [ ] **Step 2: 실패 확인** — `.venv\Scripts\python.exe -m pytest -q tests/test_health.py` → `backend.health` 없음으로 실패.
- [ ] **Step 3: `backend/health.py` 구현과 `main.py` 수정** (위 Interfaces 그대로).
- [ ] **Step 4: 통과 확인** — `.venv\Scripts\python.exe -m pytest -q tests/test_health.py` → 전부 PASS.
- [ ] **Step 5: 커밋 하지 않는다** — Opus가 리뷰 후 커밋한다.

### Task 2: compose 헬스체크를 `/health/ready`로 변경

**Files:**
- Modify: `docker-compose.yml` (backend `healthcheck.test`)
- Modify: `README.md` — API 표의 `GET /health` 행에 `GET /health/ready` 행을 더하고(판정 항목과 503 조건 한 줄), 기동 순서 4번과 문제 해결 표의 `/health` 언급을 `/health/ready`로 고친다.

- [ ] **Step 1:** URL만 `http://127.0.0.1:8000/health/ready`로 바꾼다. `urlopen`은 503에서 `HTTPError`를 던져 종료 코드 1이 되므로 다른 변경은 필요 없다. `interval 5s / timeout 5s / retries 6 / start_period 120s`는 유지한다(warm-up 약 20초 < start_period).
- [ ] **Step 2:** `docker compose config -q`가 가능하면 실행해 문법을 확인한다(도커가 없으면 YAML 파싱으로 대신: `.venv\Scripts\python.exe -c "import yaml,sys; yaml.safe_load(open('docker-compose.yml',encoding='utf-8'))"`, PyYAML이 없으면 생략).

### 최종 검증 (Opus)

- `.venv\Scripts\python.exe -m pytest -q -m "not gpu and not db"` 전체 통과.
- diff에서 응답·로그에 `str(exc)`가 없는지 확인.
