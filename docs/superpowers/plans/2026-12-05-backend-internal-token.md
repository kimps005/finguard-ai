# 백엔드 내부 토큰 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Next.js 프록시와 FastAPI 백엔드만 아는 내부 토큰으로, PIN을 거치지 않은 로컬 프로세스가 `/api/v1/*`(계좌 잔고 등)를 읽지 못하게 막는다.

**Architecture:** 새 모듈 `backend/internal_auth.py`의 순수 ASGI 미들웨어가 `/health`를 뺀 모든 HTTP 요청에서 `X-Internal-Token` 헤더를 `BACKEND_INTERNAL_TOKEN`과 상수 시간 비교하고 틀리면 401을 낸다. 토큰이 없거나 32자 미만이면 백엔드는 시작하지 않는다(사용자 결정). `fetchBackend`가 헤더를 붙이고, `scripts/dev.py`는 토큰이 없으면 실행마다 만들어 두 서버에 넘긴다.

**Tech Stack:** FastAPI/Starlette(ASGI), Python `hmac`·`hashlib`·`secrets`, Next.js Route Handler(`node:test`), Docker Compose.

**Spec:** 이 계획 위쪽의 작업 지시(세션 브리프)와 `CLAUDE.md`. 사용자 결정: "토큰이 없으면 서버를 켜지 않는다(dev.py는 자동 생성)".

## Global Constraints

- 헤더 이름 `X-Internal-Token`, 환경변수 이름 `BACKEND_INTERNAL_TOKEN`, 최소 길이 `32`자.
- Uvicorn `workers=1` 유지. `backend/server.py`의 `uvicorn.run` 인자는 바꾸지 않는다.
- Windows Python은 `.venv\Scripts\python.exe`만 쓴다. `.env`는 읽지도 열지도 않는다. `.env.example`만 수정한다.
- 사용자에게 보이는 메시지·문서·커밋은 한국어. 코드 주석·로그 문구는 주변 코드처럼 영어.
- 다른 세션이 동시에 `backend/main.py`의 `/health`와 `chat_events`, `frontend/lib/backend-proxy.ts`의 `hasValidPin`을 고친다. 이 파일들에서는 아래 지정한 줄만 건드린다.
- 비교는 반드시 상수 시간: 양쪽을 SHA-256으로 해시한 뒤 `hmac.compare_digest`.
- 서브에이전트는 커밋하지 않는다. Opus가 diff를 리뷰한 뒤 작업 단위로 커밋한다.

## Review Focus

1. `/health/`·`/HEALTH`·`//api/v1/account`·`/docs`·`/openapi.json` 같은 변형 경로 → `/health`(정확히 일치)만 열리고 나머지는 토큰 없으면 401.
2. 토큰 헤더가 비어 있거나(`""`) 정답보다 길거나 짧은 값 → 401, 예외 없음.
3. SSE(`/api/v1/chat/stream`)가 미들웨어를 거쳐도 스트리밍이 끊기지 않음(순수 ASGI라 본문을 버퍼링하지 않음).
4. 프록시가 `init.headers`로 넘긴 `Content-Type`·`Accept`를 토큰 헤더가 덮어쓰지 않음.
5. `docker compose up db redis`(dev.py 경유)가 `:?` 필수 변수 때문에 깨지지 않음 — dev.py가 compose 실행 전에 토큰을 env에 넣는다.

---

### Task 1: 백엔드 토큰 검사 (미들웨어·시작 거부)

**Files:**
- Create: `backend/internal_auth.py`
- Modify: `backend/main.py` — `import`, `lifespan` 첫 줄, `app = FastAPI(...)` 바로 다음 한 줄만
- Modify: `backend/server.py` — `main()`에서 `uvicorn.run` 전 검사
- Create: `tests/internal_headers.py`, `tests/test_internal_auth.py`
- Modify: `tests/conftest.py` — autouse 픽스처
- Modify: ASGITransport로 `app`을 부르는 기존 테스트(`tests/test_chat_answer.py`, `tests/test_module2_broker.py`, `tests/test_module6_langgraph.py`, `tests/test_price_bands.py`): `httpx.AsyncClient(..., headers=INTERNAL_HEADERS)`만 추가

**Interfaces:**
- Produces (`backend/internal_auth.py`):
  - `TOKEN_HEADER = "X-Internal-Token"`, `TOKEN_ENV = "BACKEND_INTERNAL_TOKEN"`, `MIN_TOKEN_LENGTH = 32`, `PUBLIC_PATHS = frozenset({"/health"})`
  - `class InternalTokenError(RuntimeError)` — 한국어 메시지: 변수 이름, 최소 길이, 생성 명령 `python -c "import secrets; print(secrets.token_urlsafe(32))"`를 담는다.
  - `configured_token(environ: Mapping[str, str] = os.environ) -> str` — 없음/공백/32자 미만이면 `InternalTokenError`.
  - `token_matches(supplied: str | None, expected: str | None) -> bool` — 둘 중 하나라도 비면 `False`, 아니면 SHA-256 다이제스트를 `hmac.compare_digest`.
  - `class InternalTokenMiddleware` — 순수 ASGI(`__init__(self, app)`, `async __call__(self, scope, receive, send)`). `scope["type"] != "http"`이거나 `scope["path"] in PUBLIC_PATHS`면 통과. 그 외에는 요청마다 `os.environ.get(TOKEN_ENV)`를 기대값으로 읽어(테스트가 monkeypatch로 바꿀 수 있게) `token_matches`가 거짓이면 `JSONResponse({"detail": "Invalid internal token"}, status_code=401, headers={"Cache-Control": "no-store"})`를 보낸다. 기대값이 없을 때도 401(fail closed).
- Produces (`tests/internal_headers.py`): `TEST_TOKEN = "test-internal-token-" + "x" * 32`, `INTERNAL_HEADERS = {"X-Internal-Token": TEST_TOKEN}`. 테스트는 `db_guard`처럼 `from internal_headers import INTERNAL_HEADERS, TEST_TOKEN`으로 가져온다.

- [ ] **Step 1: `tests/conftest.py`에 autouse 픽스처 추가** — `monkeypatch.setenv("BACKEND_INTERNAL_TOKEN", TEST_TOKEN)`.

- [ ] **Step 2: 실패하는 테스트 작성 `tests/test_internal_auth.py`**
  - `test_api_rejects_missing_token`: 헤더 없이 `GET /api/v1/stocks/search?q=삼성` → 401, `json() == {"detail": "Invalid internal token"}`, `Cache-Control: no-store`. (`backend.main.search_stocks`를 monkeypatch해 호출되지 않았음을 확인)
  - `test_api_rejects_wrong_token`: `@pytest.mark.parametrize("token", ["", "wrong", TEST_TOKEN[:-1], TEST_TOKEN + "x"])` → 401.
  - `test_api_accepts_right_token`: `INTERNAL_HEADERS`로 같은 요청 → 200, monkeypatch한 검색 결과 그대로.
  - `test_api_rejects_when_backend_token_unset`: `monkeypatch.delenv("BACKEND_INTERNAL_TOKEN")` 후 `INTERNAL_HEADERS`로 요청 → 401.
  - `test_health_needs_no_token`: 헤더 없이 `/health` → 200.
  - `test_only_exact_health_is_public`: `parametrize("path", ["/health/", "/HEALTH", "//api/v1/account", "/docs", "/openapi.json"])` 헤더 없이 → 401.
  - `test_configured_token_rules`: `{}`·`{"BACKEND_INTERNAL_TOKEN": "  "}`·31자 → `InternalTokenError`; 32자 → 그 값 반환.
  - `test_lifespan_refuses_to_start_without_token`: `delenv` 후 `app.router.lifespan_context(app)` 진입이 `InternalTokenError`. 브로커 생성 전에 실패해야 하므로 `BrokerConnector.from_env`를 `AssertionError`를 내는 mock으로 바꿔 둔다.
  - `test_server_main_exits_without_token`: `delenv` 후 `server.main([])` → `SystemExit` code 2, `uvicorn.run`(monkeypatch) 미호출, stderr에 `BACKEND_INTERNAL_TOKEN` 포함.

- [ ] **Step 3: 실패 확인** — `.venv\Scripts\python.exe -m pytest tests/test_internal_auth.py -q` → ImportError/FAIL.

- [ ] **Step 4: 구현** — `backend/internal_auth.py` 작성. `backend/main.py`: `from backend.internal_auth import InternalTokenMiddleware, configured_token`, `lifespan` 첫 줄에 `configured_token()`, `app = FastAPI(...)` 다음 줄에 `app.add_middleware(InternalTokenMiddleware)`. `backend/server.py`: `args` 파싱 직후 `try: configured_token() except InternalTokenError as exc: parser.exit(2, f"{exc}\n")`.

- [ ] **Step 5: 기존 테스트 갱신** — ASGITransport로 `app`에 `/api/v1/*`를 부르는 `AsyncClient` 생성 호출마다 `headers=INTERNAL_HEADERS` 추가(`/health`만 부르는 곳은 그대로 둬도 된다). `grep -rn "ASGITransport(app=app" tests`로 빠짐없이 찾는다.

- [ ] **Step 6: 전체 통과 확인** — `.venv\Scripts\python.exe -m pytest -q -m "not gpu and not db"` → 전부 PASS.

### Task 2: 프론트 프록시가 토큰을 보낸다

**Files:**
- Modify: `frontend/lib/backend-proxy.ts` — `fetchBackend`와 새 상수만 (`hasValidPin`은 건드리지 않는다)
- Modify: `frontend/tests/json-proxy.test.ts`, `frontend/tests/chat-proxy.test.ts`

**Interfaces:**
- Produces: `export const INTERNAL_TOKEN_HEADER = "X-Internal-Token";`. `fetchBackend`는 `new Headers(init?.headers)`에 `INTERNAL_TOKEN_HEADER`를 `process.env.BACKEND_INTERNAL_TOKEN`으로 설정해 넘긴다. 환경변수가 없으면 헤더를 넣지 않는다(백엔드가 401 → 기존 경로가 502 `failure`로 바꾼다).

- [ ] **Step 1: 테스트 갱신** — 각 테스트의 `configureProxy`(또는 해당 설정 함수)에서 `BACKEND_INTERNAL_TOKEN = "test-internal-token"`을 설정·복원. 백엔드로 가는 `fetch` mock마다 `new Headers(init.headers).get("X-Internal-Token") === "test-internal-token"`을 단언. chat 테스트는 `Content-Type: application/json`과 `Accept: text/event-stream`이 함께 남는지도 단언. 새 테스트 `"backend 401 from a missing internal token becomes a 502 without leaking the body"`: 환경변수를 지우고, mock이 헤더가 없음을 확인한 뒤 `401` JSON을 돌려주면 검색 라우트가 502를 내는지 확인.
- [ ] **Step 2: 실패 확인** — `frontend`에서 `npm test` → 새 단언 FAIL.
- [ ] **Step 3: 구현** — 위 Interfaces대로 `fetchBackend` 수정.
- [ ] **Step 4: 통과 확인** — `npm test`, `npm run build` 모두 성공.

### Task 3: 실행 환경 배선과 문서

**Files:**
- Modify: `scripts/dev.py`, `tests/test_dev_runner.py`
- Modify: `docker-compose.yml`, `.env.example`, `README.md`

**Interfaces:**
- Produces (`scripts/dev.py`): `ensure_internal_token(env: dict[str, str]) -> str | None` — `env`에 `BACKEND_INTERNAL_TOKEN`이 없거나 공백이면 `secrets.token_urlsafe(32)`를 넣고 `None`을 반환. 있는데 32자 미만이면 env를 바꾸지 않고 한국어 오류 문자열을 반환. `main()`은 `build_env` 직후(compose 실행 전) 호출해, 오류면 stderr에 출력하고 `return 2`, 생성했으면 `"BACKEND_INTERNAL_TOKEN이 없어 이번 실행용 토큰을 만들었습니다"` 류의 안내를 출력(토큰 값은 출력하지 않는다).

- [ ] **Step 1: 실패하는 테스트** (`tests/test_dev_runner.py`)
  - `test_internal_token_is_generated_when_missing`: `env = {}` → 반환 `None`, `len(env["BACKEND_INTERNAL_TOKEN"]) >= 32`, 두 번 호출해 만든 값이 서로 다름.
  - `test_internal_token_from_env_is_kept`: 40자 값 → 그대로, 반환 `None`.
  - `test_short_internal_token_is_rejected`: 10자 값 → 반환 문자열에 `BACKEND_INTERNAL_TOKEN` 포함, 값 그대로.
- [ ] **Step 2: 실패 확인 → 구현 → 통과 확인** — `.venv\Scripts\python.exe -m pytest tests/test_dev_runner.py -q`.
- [ ] **Step 3: `docker-compose.yml`** — `frontend`와 `backend`의 `environment`에 `BACKEND_INTERNAL_TOKEN: ${BACKEND_INTERNAL_TOKEN:?Set BACKEND_INTERNAL_TOKEN in .env}`. 확인: 임시로 `BACKEND_INTERNAL_TOKEN`·`POSTGRES_PASSWORD`를 셸 변수로 준 `docker compose config -q`가 성공(도커가 없으면 생략하고 보고).
- [ ] **Step 4: `.env.example`** — `APP_ACCESS_PIN=` 근처에 주석(용도, 32자 이상, 생성 명령, dev.py는 비어 있으면 실행마다 자동 생성, Docker는 필수)과 `BACKEND_INTERNAL_TOKEN=`.
- [ ] **Step 5: `README.md`** — 환경변수 표(`APP_ACCESS_PIN` 행 근처, 512행 부근)에 `BACKEND_INTERNAL_TOKEN` 행 추가. `hasValidPin()` 설명 문단(388행 부근) 다음에 내부 토큰 설명 한 문단(헤더 이름, `/health`만 예외, 상수 시간 비교, 없으면 시작 거부, dev.py 자동 생성).

### Task 4: 백엔드를 직접 부르는 스크립트

**Files:**
- Modify: `scripts/smoke_test_e2e.py`, `scripts/benchmark_latency.py`

**Interfaces:**
- Consumes: `backend.internal_auth.TOKEN_HEADER`, `TOKEN_ENV`.

- [ ] **Step 1: `smoke_test_e2e.py`** — `verify_http`에서 `token = secrets.token_urlsafe(32)`를 만들어 `patch.dict(os.environ, {TOKEN_ENV: token})`로 백엔드 실행 동안 설정(미들웨어가 요청마다 `os.environ`을 읽는다). 백엔드 직접 스트림은 `{TOKEN_HEADER: token}` 헤더로 부른다. 백엔드 직접 호출 전에 토큰 없이 `PATH`로 POST → 401 확인 후 `"PASS FastAPI missing internal token -> 401"` 출력. `run_frontend(client, backend_url, pin, token)`이 Node 환경에 `BACKEND_INTERNAL_TOKEN=token`을 넘긴다. `verify_stream`의 `headers` 인자를 그대로 활용한다.
- [ ] **Step 2: `benchmark_latency.py`** — 실측 모드(`--dry-run` 아님)에서 `os.getenv("BACKEND_INTERNAL_TOKEN")`이 없으면 `parser.error`로 안내. `run_live`의 `httpx.AsyncClient(..., headers={TOKEN_HEADER: token})`. `measure()` 시그니처는 그대로. `--dry-run`은 토큰 없이 동작.
- [ ] **Step 3: 확인** — `.venv\Scripts\python.exe scripts/benchmark_latency.py --dry-run` 성공, `.venv\Scripts\python.exe -m pytest -q -m "not gpu and not db"` PASS, `.venv\Scripts\python.exe -c "import ast,sys; ast.parse(open('scripts/smoke_test_e2e.py',encoding='utf-8').read())"`. 가능하면 `.venv\Scripts\python.exe scripts/smoke_test_e2e.py --backend-only` 실행(모델·GPU 불필요). 실패하면 원인과 함께 보고.
