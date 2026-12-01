# 최신 정보 채팅 답변 구현 계획

> **For agentic workers:** 기능(Task) 하나를 새 세션 하나가 맡는다. `superpowers:executing-plans`와 TDD로 자기 Task만 구현하고 끝낸다. 서브에이전트를 쓰지 않는다.

**Goal:** 채팅이 질문에 맞는 최신 자료를 모아 사실과 판단을 구분해 답하게 한다.

**Architecture:** 정규식 라우터가 대상을 정하고, 코드가 근거 묶음을 동시에 모으고, 답변 LLM 1회가 주장 목록을 만들고, 로컬 검사가 걸러 SSE로 보낸다. 할루시네이션 검증기는 요청 경로 밖의 스크립트다.

**Tech Stack:** Python 3.11, FastAPI, LangGraph, httpx, pydantic, pytest, Next.js 14

**Spec:** `docs/superpowers/specs/2026-12-01-grounded-chat-answer-design.md`

## Global Constraints

- 브랜치는 `feat/grounded-chat-answer`. `main`에 커밋·푸시하지 않고 브랜치를 바꾸지 않는다. 강제 푸시하지 않는다.
- Task마다 테스트 통과 후 **커밋하고 푸시**한다. 커밋은 한국어로 `feat(module-N): 짧은 제목`과 간단한 [문제]/[해결]/[검증] 본문. 한 Task 안에 서로 다른 문제가 있으면 문제별로 나눈다.
- `git add`는 자기 파일만 지정한다. `.claude/launch.json`과 `.env`는 커밋하지 않는다.
- 실행은 `.venv\Scripts\python.exe`만. 새 의존성 추가 금지. `fastembed` 금지. 금융·수량·비중은 `Decimal`.
- DB 테스트는 일회용 `pgvector/pgvector:0.8.7-pg15` 컨테이너의 `finguard_test`만 쓴다. `finguard`, `finguard_eval`, 포트 55432·55498, 컨테이너 `finguard-eval-copy`·`finguard-ai-db-1`은 건드리지 않는다. 자기가 만든 컨테이너만 지운다.
- 테스트와 검증 중에 실제 LLM, 증권사 계좌, 실제 PIN을 쓰지 않는다. 유료 평가는 돌리지 않는다.
- 채팅당 LLM 호출은 답변 1회, 장애 시 Gemini 1회. 라우터·워커·문장 대조 LLM 금지.
- 빈 Fan-Out은 `"synthesizer_node"` 반환, `verified_stock_results`에 리듀서 추가 금지, GPU는 단일 `gpu_semaphore`, `workers=1`, DB 스키마 변경 금지.
- 기존 테스트가 바뀐 규칙과 충돌하면 테스트를 새 규칙에 맞춰 고치고 보고한다. 검사를 느슨하게 하려고 테스트를 지우지 않는다.
- 전체 확인: `.venv\Scripts\python.exe -m pytest -q` (Task 4는 `frontend`에서 `npm test`, `npm run build`도).

## Review Focus

1. 질문의 종목명이 다른 종목명의 일부일 때(삼성전자/삼성전자우): 더 긴 이름만 잡는다. → Task 1
2. 장 시작 전·휴장일에 당일 봉이 없을 때: 전일 봉을 당일이라고 하지 않는다. → Task 2
3. 뉴스 주소가 사설 IP로 리다이렉트될 때: 열지 않는다. → Task 3
4. 자료 수집 하나가 멈출 때: 15초에 끊고 나머지로 답한다. → Task 2
5. 모델이 사실에 엉뚱한 숫자를 붙일 때: 그 주장만 빠지고 나머지는 남는다. → Task 4

---

### Task 1: 질문 분류와 대상 종목

**Files:** Modify `backend/portfolio_graph.py`, `backend/stock_master.py`; Test `tests/test_chat_routing.py`

**Produces:** `async mentioned_stocks(query: str) -> list[Stock]` (`stock_master.py`). 질문에 나온 이름·코드를 위치 순으로 반환하고, 겹치면 긴 이름만 남긴다. `PortfolioState["mentioned_codes"]: list[str]`(내부 필드). `target_codes(state)`는 `state.get("mentioned_codes", [])`를 읽는다.

- [ ] 실패하는 테스트:
  - `router_node`가 다음을 `deep_diagnosis`로 분류: "주가 언제쯤 오를까?", "더 보유할까 팔까?", "수익률 언제 회복될까?", "이 종목 비중 줄여야 해?", "지금 한온시스템이 급등하는 이유가 뭐고 내가 지금 본전인데 언제 팔아야 해?"
  - "잔고 보여줘", "삼성전자 현재가", "보유 비중 알려줘"는 `fast_lookup` 유지
  - 질문에 종목이 있으면 `target_codes`는 **그 종목만**(최대 3), 화면 선택 종목은 넣지 않음
  - 질문에 종목이 없으면 화면 선택 종목만
  - "내 계좌", "포트폴리오", "보유 종목" 질문은 비중 상위 STOCK 최대 3, 선택 종목도 없고 언급도 없을 때도 동일
  - "삼성전자우 왜 올라?"에서 `mentioned_stocks`는 005935만, "삼성전자랑 한온시스템"은 순서대로 둘
  - `mentioned_stocks`가 DB 오류를 내면 보유 종목 이름 매칭으로 계속 진행
- [ ] 실패 확인 → 구현(단순 조회는 DB를 추가로 조회하지 않게 `market_data_node` 단계에서 조회) → 전체 테스트 → 커밋·푸시

### Task 2: 근거 묶음

**Files:** Create `backend/evidence.py`; Modify `backend/portfolio_graph.py`, `backend/price_card.py`, `backend/dart_etl.py`; Test `tests/test_evidence.py`

**Consumes:** Task 1의 `target_codes`.

**Produces** (`backend/evidence.py`):
```python
@dataclass(frozen=True)
class Evidence:
    id: str                  # 전역 "P-1" | "NEWS-1" | "DOC-1"
    kind: Literal["price", "flow", "macro", "score", "card", "news", "filing"]
    stock_code: str | None
    title: str
    text: str                # 모델 입력. 14자리 공시번호는 마스킹
    source: str              # 화면에 보일 출처 이름
    link: str | None         # 공시 접수번호로 만든 DART 링크 또는 http(s)
    published_at: datetime | None
    collected_at: datetime
    partial: bool = False    # 요약·제목만 확인한 자료

@dataclass(frozen=True)
class EvidenceBundle:
    items: tuple[Evidence, ...]
    missing: tuple[str, ...]   # "한온시스템 뉴스" 같은 한국어 이름
    previous_close_at: datetime | None

COLLECT_SECONDS = 15
async def collect_evidence(market, state, codes: list[str], question: str) -> EvidenceBundle
```
`stock_worker`는 종목별 자료를 모으고 `synthesizer_node`가 전역 번호를 매긴 `EvidenceBundle`을 상태의 내부 필드 `evidence`에 둔다. 기존 카드 행도 유지한다. 이 Task에서 뉴스는 기존 `get_news`를 쓴다.

- [ ] 실패하는 테스트:
  - 당일 시가·고가·저가·현재가·거래량과 전일 대비 거래량 배수가 `Decimal`로 계산되어 근거에 들어감. 예: 어제 2,711,597, 오늘 8,453,963 → `3.12`배
  - 당일 봉이 없으면 당일 근거를 만들지 않고 `missing`에 적음
  - 5일 수급 근거에 기준일이 있고 "당일" 표현이 없음
  - 환율·금리, 네 가지 점수·희석률이 각각 근거로 들어감(없는 점수는 만들지 않음)
  - 공시 검색이 고정 문구가 아니라 질문으로, `limit=5`로 호출됨
  - 최근 청크가 이미 있어도 새 공시 목록을 확인하며, 적재 못 한 공시는 제목·접수일만 `partial=True`
  - 두 종목의 번호가 겹치지 않고 14자리 번호와 계좌번호가 없음
  - 자료 하나가 무한 대기하면 15초(테스트에서는 짧게 patch) 뒤 나머지로 반환하고 `missing`에 적음
  - 채팅은 카드의 첫 업데이트만 받고 분석가를 기다리지 않음(`CARD_WAIT_SECONDS` 제거)
- [ ] 실패 확인 → 구현 → 전체 테스트 → "수집 확장", "새 공시 확인", "카드 대기 제거"를 문제별로 커밋·푸시

### Task 3: 질문별 뉴스와 본문

**Files:** Create `backend/news_body.py`; Modify `backend/connectors.py`, `backend/evidence.py`; Test `tests/test_news_body.py`, `tests/test_module5_connectors.py`

**Consumes:** `Evidence`, `collect_evidence`.

**Produces:** `ExternalConnectors.search_news(corp_name: str, question: str, *, limit=10) -> list[dict]`(기존 기사 dict와 같은 모양), `async fetch_body(http, redis, url: str) -> str | None`.

- [ ] 실패하는 테스트:
  - `search_news`는 종목명 최신순과 "종목명+질문 핵심어" 관련도순 두 검색을 합쳐 중복 제거, 최대 10건. 핵심어가 없으면 첫 검색만. 한쪽 실패 시 다른 쪽 사용
  - 관련도순 결과는 제목에 종목명이 없어도 요약에 있으면 허용
  - `fetch_body`는 상위 4건만, 기사당 3초, 1MB 초과·비HTML이면 `None`, 본문 최대 2,000자
  - `robots.txt`가 막거나 조회에 실패하면 `None`(404는 허용). 로그인·페이월 우회 헤더를 쓰지 않음
  - `127.0.0.1`, `10.0.0.1`, `169.254.169.254`, `[::1]`, 이들로 해석되는 호스트, 이들로 가는 리다이렉트는 요청하지 않음. 검사한 IP로 연결해 DNS 재바인딩을 막음
  - Redis 캐시 TTL 600초, Redis 장애 시에도 동작, DB에 쓰지 않음
  - 본문이 없으면 요약 + `partial=True`. 요청에 사용자 식별 정보나 질문을 넣지 않음
- [ ] 실패 확인 → 구현(HTML 추출은 기존 의존성 안에서) → 전체 테스트 → "질문별 검색", "본문 수집"을 나눠 커밋·푸시

### Task 4: 주장 형식, 로컬 검사, 화면, 규칙 문서

**Files:** Modify `backend/stock_analysis.py`, `backend/llm.py`, `backend/report.py`, `backend/portfolio_graph.py`, `backend/citations.py`(필요 시), `scripts/eval_ragas.py`, `scripts/smoke_test_e2e.py`, `CLAUDE.md`, `AGENTS.md`, `README.md`, `docs/finguard_ai_prd_v3.8.md`; Test `tests/test_grounded_answer.py`와 기존 답변 테스트. `frontend/app/dashboard.tsx`는 파서가 깨질 때만.

**Consumes:** `EvidenceBundle`.

**Produces** (`backend/stock_analysis.py`):
```python
class Claim(BaseModel):
    kind: Literal["fact", "judgement", "concept"]
    text: str
    basis: list[Tag] = []
    direct: bool = False

class GroundedAnswer(BaseModel):
    conclusion: list[Claim]
    facts: list[Claim] = []
    other_views: list[Claim] = []
    change_conditions: list[Claim] = []
    forecast: bool = False     # 결론이 미래 전망인가

@dataclass(frozen=True)
class CheckedAnswer:
    answer: GroundedAnswer
    confidence: Literal["높음", "보통", "낮음"] | None   # 원인·전망이 아니면 None
    warnings: list[str]

def check_answer(raw: GroundedAnswer, bundle: EvidenceBundle, allowed: set[Decimal], near=()) -> CheckedAnswer
async def grounded_answer(state, account_numbers=()) -> CheckedAnswer
```
`report.grounded_report(state, checked) -> str`이 `### 핵심 답변`/`### 판단 근거`를 만든다.

- [ ] 실패하는 테스트:
  - 모델 입력은 질문(계좌번호 마스킹)·계좌·근거·카드·시뮬레이션·`missing`뿐이고 키·PIN·계좌번호·14자리 번호가 없음
  - 미등록 번호, 14자리 번호, 입력에 없는 숫자, "매도하세요", `basis` 없는 fact·judgement, 종목명·금액·비율이 든 concept은 그 주장만 빠지고 경고
  - "오늘 더 오르고 내일은 내릴 것 같습니다"(judgement, basis 있음)는 남음
  - 확신: 직접 공시 1 → 높음, 다른 매체 기사 2 → 높음, 같은 매체 2 → 보통, 직접 기사 1 → 보통, 없음 → 낮음, `forecast=True`는 최대 보통. `previous_close_at` 이전 자료는 직접 근거로 세지 않음
  - 화면 문구: judgement에 "(판단)", 출처에 시각, `partial`에 "요약만 확인", `missing`은 "확인하지 못한 자료"로 표시
  - 카드·점수 줄이 자동으로 붙지 않고, 시뮬레이션 줄은 유지
  - 결론이 모두 빠지거나 LLM이 실패하면 로컬 리포트 + 경고 + `done(ok=true)`
  - 답변 시간 제한: DashScope 30초, 전환된 Gemini 15초. Gemini가 JSON이 아닌 글을 주면 형식 오류로 로컬 리포트
- [ ] 실패 확인 → 구현(프롬프트는 설계서 5.4 규칙) → 전체 테스트와 프론트엔드 테스트·빌드
- [ ] `CLAUDE.md`·`AGENTS.md`·PRD 3.1·README에 설계서 7절 반영. 낡은 카드 전용 설명 제거
- [ ] "답변 형식·검사", "화면 근거", "규칙 문서"를 나눠 커밋·푸시

### Task 5: 오프라인 검증기 코드

**Files:** Create `scripts/verify_answers.py`, `data/eval/answer_cases.json`, `data/eval/verifier_labels.json`; Test `tests/test_verify_answers.py`; Modify `README.md`, PRD 6절

**Consumes:** `grounded_answer`, `check_answer`, `EvidenceBundle`, `llm.invoke("judge", ...)`.

**Produces:** CLI `--calibrate`(검증기 자체 검증), `--run`(문항 × 3회), `--answer-model`, `--out`.

- [ ] 실패하는 테스트(LLM은 모두 mock):
  - 문항 30개, 설계서 6.2의 함정 6종이 각각 2개 이상, 자료는 모두 가상
  - 정답 라벨 80개(거짓 40, 참 40). 사람 확인 전이므로 파일에 `"reviewed": false`, 이때 `--run`은 시작을 거부하고 종료 코드 2
  - 판정 5종, 6.5의 기준을 하나라도 못 넘으면 종료 코드 1, Judge 실패는 `error`이며 통과로 세지 않음
  - 결과 JSON에 모델·프롬프트 해시·커밋·문항 해시·모든 판정이 있고 키가 없음
  - 운영 DB·네트워크 커넥터를 열지 않음
- [ ] 실패 확인 → 구현 → 전체 테스트 → 커밋·푸시. **`--calibrate`와 `--run`은 실행하지 않는다**(유료이며 사람 검수가 먼저다).

### 마지막: 통합 (조율 세션)

- [ ] 전체 diff 검토, DB 테스트를 포함한 전체 pytest, 프론트엔드 테스트·빌드
- [ ] PR 생성 → GitHub Actions 4개 작업 통과 확인 → 실패하면 수정 → `main` 병합
- [ ] PR과 README에 "할루시네이션 검증 전"이라고 적는다. 설계서 9절의 유료·실측 항목은 병합 뒤에 한다.
