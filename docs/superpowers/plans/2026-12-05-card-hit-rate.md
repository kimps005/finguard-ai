# 가격 카드 적중률 자동 채점·API·대시보드 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `price_card_log`의 10거래일 채점을 평일 장 마감 후 자동으로 돌리고, AI vs 로컬 적중률을 API와 대시보드 패널로 보여 준다.

**Architecture:** 채점 로직을 `scripts/score_price_cards.py`에서 `backend/card_scoring.py`로 옮겨 스크립트·백엔드가 함께 쓴다. FastAPI lifespan이 `score_daily` 백그라운드 작업을 띄워 기동 직후 한 번, 그 뒤 평일 15:45 KST마다 채점한다(사용자 선택: FastAPI 백그라운드). `GET /api/v1/price-cards/hit-rate`가 Decimal로 집계한 결과를 반환하고, Next.js PIN 프록시와 `card-hit-rate.tsx` 패널이 이를 보여 준다.

**Tech Stack:** Python 3.11, FastAPI, psycopg 3(async), exchange_calendars / Next.js 14, React 18, node:test

**Spec:** `docs/finguard_ai_prd_v3.8.md` 6절 3항(2주 가격 카드 적중률), `CLAUDE.md`

## Global Constraints

- 금융·비율 계산은 `decimal.Decimal`만 쓴다. API의 비율은 `Decimal` → 문자열(`backend.serialization.dump`)로 내보낸다.
- 매수가 유지: 기간 최저가 ≥ low × 0.99. 매도가 도달: 기간 최고가 ≥ high. 10거래일(`HORIZON_SESSIONS`) 창, 미완성 봉 제외(`window_bars`), 이미 채점한 행(`scored_at IS NOT NULL`)은 다시 채점하지 않는다.
- AI 적중률은 그 레벨의 source가 `'ai'`인 행만 센다. 로컬은 같은 행(local_same)과 전체 행(local_all) 두 가지.
- `ceiling` 계열 열은 읽지도 채점하지도 않는다(008).
- Uvicorn workers=1. 채점 작업은 lifespan 종료 시 cancel된다.
- Windows Python은 `.venv\Scripts\python.exe`만 쓴다. DB 테스트는 `db` 마커(conftest의 `database` 픽스처 사용 시 자동)이며 버려도 되는 pgvector 컨테이너(`MODULE4_TEST_DSN`)에서만 돌린다. `finguard`·`finguard_eval` DB는 건드리지 않는다.
- 사용자에게 보이는 문구·커밋·문서는 한국어.
- 대시보드는 단색 시스템: 빨강·파랑은 가격 방향 전용이다. AI 막대는 `--ink`, 로컬 막대는 `--muted`(#7d8592, 대비 3.7:1)로 그리고 숫자 라벨을 항상 함께 보인다(색만으로 구분하지 않음).
- `dashboard.tsx`는 다른 세션(PIN 방어, 이어지는 대화)도 고친다. 이 작업의 변경은 import 한 줄과 패널 한 줄로 제한한다.

## Review Focus

1. 채점된 행이 0건(신규 설치) — API는 200과 rate `null`, 화면은 "아직 채점된 카드가 없습니다"와 대기 건수를 보인다. (Task 2, Task 4 테스트)
2. AI 출처 행이 0건이지만 로컬 행은 있음(LLM 장애 기간) — AI rate `null`, 로컬 rate는 숫자. (Task 2)
3. 채점 중 브로커 오류·DB 오류 — 루프가 죽지 않고 다음 실행을 예약한다. (Task 1 `score_daily` 테스트)
4. 주말·금요일 장 마감 후 기동 — 다음 실행 시각이 월요일 15:45 KST. (Task 1 `next_run_after`)
5. 잘못된 쿼리(`days=7`, `stock_code=12345`) — 백엔드 422, 프록시는 백엔드 호출 전에 422. (Task 2, Task 3)

---

### Task 1: 채점 로직 이동과 평일 자동 채점

**Files:**
- Create: `backend/card_scoring.py`
- Modify: `scripts/score_price_cards.py`(채점 함수를 `backend.card_scoring`에서 import, CLI·`summary_table`·`hit_rate` 유지, `window_bars`는 재노출)
- Modify: `backend/main.py` lifespan(작업 생성·종료 시 cancel)
- Test: `tests/test_card_scoring.py`(신규), `tests/test_card_log.py`는 그대로 통과해야 한다

**Interfaces:**
- Produces (`backend/card_scoring.py`):
  - `MAX_FETCH_DAYS = 45`, `METRICS`, `RESULT_COLUMNS` (스크립트에서 이동)
  - `async def unscored_rows(confirmed: date) -> list[dict]`, `def window_bars(as_of, bars, confirmed) -> list`, `async def fetch_window(broker, row, confirmed) -> list`, `async def save_score(row, result) -> None`, `async def score_pending(broker, confirmed: date) -> int` (본문은 스크립트 그대로)
  - `SCORING_TIME = time(15, 45)` (KST, `CONFIRMATION_TIME` 15:40 + 5분 여유)
  - `def next_run_after(now: datetime) -> datetime` — `now`보다 엄격히 뒤인 가장 이른 평일(월~금) 15:45 KST. 휴장일은 거르지 않는다(새 봉이 없으면 채점 0건이라 무해).
  - `async def score_daily(broker, *, sleep=asyncio.sleep) -> None` — 무한 루프: `score_pending(broker, confirmed_day(broker.clock().astimezone(KST)))`를 실행하고 예외는 `logger.warning("Card scoring failed (%s)", type(exc).__name__)`로 남긴 뒤, `next_run_after(broker.clock())`까지 `sleep(seconds)`. 첫 실행은 기동 직후(놓친 날 따라잡기).

- [ ] **Step 1: 실패하는 테스트 작성** (`tests/test_card_scoring.py`, DB 불필요)

```python
KST = ZoneInfo("Asia/Seoul")

def test_next_run_is_same_weekday_before_scoring_time():
    assert next_run_after(datetime(2026, 12, 4, 15, 0, tzinfo=KST)) == datetime(2026, 12, 4, 15, 45, tzinfo=KST)

def test_next_run_after_friday_close_is_monday():
    assert next_run_after(datetime(2026, 12, 4, 15, 45, tzinfo=KST)) == datetime(2026, 12, 7, 15, 45, tzinfo=KST)
    assert next_run_after(datetime(2026, 12, 5, 9, 0, tzinfo=KST)) == datetime(2026, 12, 7, 15, 45, tzinfo=KST)

def test_next_run_accepts_utc_input():
    assert next_run_after(datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc)) == datetime(2026, 12, 4, 15, 45, tzinfo=KST)

def test_score_daily_scores_then_sleeps_until_next_run_and_survives_errors(monkeypatch):
    # broker.clock() 고정: 2026-12-04 16:00 KST. score_pending을 [RuntimeError, 2]로 mock,
    # sleep mock은 두 번째 호출에서 asyncio.CancelledError를 던져 루프를 끝낸다.
    # 단언: score_pending 2회, 첫 인자 confirmed == date(2026, 12, 4),
    #       sleep 인자 == (월 15:45 - 금 16:00).total_seconds() == 258300
```

- [ ] **Step 2: 실패 확인** — `.venv\Scripts\python.exe -m pytest tests/test_card_scoring.py -q` → ImportError
- [ ] **Step 3: `backend/card_scoring.py` 구현, 스크립트를 얇게 만들기, lifespan에 `scoring_task = asyncio.create_task(card_scoring.score_daily(broker))` 추가하고 finally에서 cancel**
- [ ] **Step 4: 통과 확인** — `.venv\Scripts\python.exe -m pytest tests/test_card_scoring.py tests/test_card_log.py -q -m "not db"` → PASS
- [ ] **Step 5: 커밋** — `feat(module-8): 가격 카드 채점을 평일 장 마감 후 백엔드에서 자동으로 돌린다`

### Task 2: 적중률 집계와 API

**Files:**
- Modify: `backend/card_scoring.py`
- Modify: `backend/main.py`(엔드포인트)
- Test: `tests/test_card_scoring.py`(순수 집계 + ASGI 엔드포인트, DB는 mock), DB 쿼리 1건은 `db` 픽스처로

**Interfaces:**
- Consumes: Task 1의 `METRICS`.
- Produces:
  - `MIN_SAMPLE = 20` — 이 미만이면 표본이 적다고 표시.
  - `def rate(hits: int, total: int) -> Decimal | None` — `Decimal(hits * 100) / Decimal(total)`를 `Decimal("0.1")`로 `ROUND_HALF_UP` 양자화, total 0이면 None.
  - `def summarize(rows: list[dict]) -> dict` — 채점된 행 목록 → `{"scored": int, "metrics": [Metric, Metric]}`. `Metric = {"key": "low_held"|"high_reached", "label": "매수가 유지"|"매도가 도달", "ai": Tally, "local_same": Tally, "local_all": Tally}`, `Tally = {"hits": int, "total": int, "rate": Decimal | None}`. AI·local_same은 source가 'ai'인 행, local_all은 전체 행, 값이 NULL인 열은 제외(스크립트 `hit_rate`와 같은 규칙).
  - `async def hit_rate_report(days: int | None, stock_code: str | None, today: date) -> dict` — 반환:
    ```
    {"period_days": days, "stock_code": stock_code, "since": date | None,
     "min_sample": 20, "pending": int, "last_scored_at": datetime | None,
     **summarize(채점 행), "stocks": [{"stock_code", "name": str | None, **summarize(그 종목 행)}]}
    ```
    `since = today - timedelta(days=days)`이고 필터는 `as_of >= since`. `pending`은 같은 필터의 `scored_at IS NULL` 행 수. `stocks`는 `stock_code`가 None일 때만 채우며(아니면 `[]`), scored 내림차순·코드 오름차순, 이름은 `stock_master.corp_name` LEFT JOIN.
  - `GET /api/v1/price-cards/hit-rate?days=30|90|all&stock_code=XXXXXX`(기본 `days=90`; `stock_code` 패턴 `^[0-9A-Za-z]{6}$`, 대문자로 정규화). 오늘은 `confirmed_day(broker.clock())`가 아니라 `broker.clock().astimezone(KST).date()`. DB 오류 시 503 `{"message": "카드 적중률을 불러올 수 없습니다."}`. 성공 시 `Response(dump(report), media_type="application/json", headers={"Cache-Control": "no-store"})`.

- [ ] **Step 1: 실패하는 테스트 작성**

```python
def test_rate_rounds_half_up_to_one_decimal():
    assert rate(1, 3) == Decimal("33.3") and rate(2, 3) == Decimal("66.7") and rate(0, 0) is None

def test_summarize_counts_ai_only_on_ai_sourced_levels():
    # test_card_log.test_summary_rates_ai_levels_only_over_ai_sourced_rows와 같은 3행
    # low_held: ai 1/1 100.0, local_same 0/1, local_all 0/3
    # high_reached: ai 1/2 50.0, local_same 1/2 50.0, local_all 1/3 33.3

def test_summarize_empty_has_null_rates():
    s = summarize([])
    assert s["scored"] == 0 and all(m[k]["rate"] is None for m in s["metrics"] for k in ("ai", "local_same", "local_all"))

def test_hit_rate_endpoint_validates_and_serializes(monkeypatch):
    # hit_rate_report를 AsyncMock으로 바꾸고 app.state.broker.clock 고정, httpx ASGITransport 사용
    # days=all → hit_rate_report(None, None, today); days=30&stock_code=a0b1c2 → (30, "A0B1C2", today)
    # days=7, stock_code=12345 → 422; rate Decimal("33.3")는 JSON "33.3"; Cache-Control no-store
    # hit_rate_report가 psycopg.OperationalError → 503 + 한국어 메시지

def test_hit_rate_report_filters_period_and_stock(db):  # db 마커
    # 행 4개: 005930 as_of 11-02 채점(ai/ai), 005930 11-20 미채점, 000660 10-01 채점, 000660 11-25 채점(low_source local)
    # stock_master에 005930 삼성전자만. today=2026-12-01
    # days=30 → since 11-01, scored 2, pending 1, stocks: 005930(이름 삼성전자) 1건, 000660(name None) 1건
    # days=None, stock_code="000660" → scored 2, pending 0, stocks == []
```

- [ ] **Step 2: 실패 확인** → ImportError
- [ ] **Step 3: 구현** (`hit_rate_report`는 `db.connection(row_factory=dict_row)`로 SELECT 2회: 채점 행 + 대기 수/최근 채점 시각)
- [ ] **Step 4: 통과 확인** — `.venv\Scripts\python.exe -m pytest tests/test_card_scoring.py -q -m "not db"`; DB 테스트는 버려도 되는 pgvector 컨테이너에 `MODULE4_TEST_DSN`을 주고 `-m db -k hit_rate`
- [ ] **Step 5: 커밋** — `feat(module-8): AI·로컬 카드 적중률 집계 API를 추가한다`

### Task 3: Next.js 프록시와 화면 모델

**Files:**
- Create: `frontend/app/api/v1/price-cards/hit-rate/route.ts`
- Create: `frontend/lib/hit-rate.ts`
- Test: `frontend/tests/hit-rate.test.ts`

**Interfaces:**
- Consumes: Task 2의 응답 JSON (Decimal은 문자열).
- Produces (`frontend/lib/hit-rate.ts`):
  - 타입 `Tally = { hits: number; total: number; rate: DecimalString | null }`, `HitMetric`, `HitRateReport`(Task 2 모양 그대로, `stocks[]` 포함), `Period = "30" | "90" | "all"`.
  - `hitRateUrl(period: Period, stockCode: string | null): string` → `/api/v1/price-cards/hit-rate?days=…[&stock_code=…]`
  - `rateText(tally: Tally): string` → `"62.5%"` 또는 `"-"`; `countText(tally)` → `"5/8"`.
  - `sampleNote(report): string | null` — `scored === 0`이면 `"아직 채점된 카드가 없습니다. 카드는 10거래일이 지나야 채점됩니다."`, `0 < scored < min_sample`이면 `` `표본이 ${scored}건뿐이라 AI와 로컬의 차이를 판단하기 이릅니다.` ``, 아니면 null.
  - `gapText(metric): string | null` — AI·local_same 둘 다 rate가 있을 때 `"AI가 로컬보다 4.5%p 높음"`/`"낮음"`/`"AI와 로컬이 같음"`. 차이는 문자열 소수를 정수 스케일(×10)로 바꿔 계산해 float를 쓰지 않는다.
- Route: PIN 확인(401) → `days ∈ {30,90,all}`(없으면 90), `stock_code`는 없거나 `^[0-9A-Za-z]{6}$`, 아니면 422 `"조회 기간과 종목 코드를 확인해 주세요."` → `forwardJson(…, { failure: "카드 적중률을 불러올 수 없습니다.", unreachable: "카드 적중률 서버에 연결할 수 없습니다." })`.

- [ ] **Step 1: 실패하는 테스트** — 프록시: 잘못된 PIN 401, `days=7`·`stock_code=12345` 422(백엔드 미호출), 정상 요청 URL `http://backend:8000/api/v1/price-cards/hit-rate?days=30&stock_code=005930`, 백엔드 500 → 502 고정 문구. 화면 모델: `sampleNote` 세 경우, `gapText("62.5","58.0")` → `"AI가 로컬보다 4.5%p 높음"`, rate null이면 null, `rateText` null → `"-"`.
- [ ] **Step 2: 실패 확인** — `cd frontend; npm test` → 모듈 없음
- [ ] **Step 3: 구현**
- [ ] **Step 4: 통과 확인** — `npm test` PASS
- [ ] **Step 5: 커밋** — `feat(module-8): 카드 적중률 PIN 프록시와 화면 모델을 추가한다`

### Task 4: 대시보드 패널과 README

**Files:**
- Create: `frontend/app/card-hit-rate.tsx`
- Modify: `frontend/app/dashboard.tsx`(import 1줄, `<PriceOutlook …/>` 바로 아래 `<CardHitRate pin={pin} pinHeader={PIN_HEADER} stock={stock} onUnauthorized={lock} />` 1줄)
- Modify: `frontend/app/globals.css`(끝에 `.hit-rate*` 블록)
- Modify: `README.md` 7.3절, 디렉터리 트리의 `card_scoring.py` 줄

**Interfaces:**
- Consumes: Task 3의 `hitRateUrl`, `rateText`, `countText`, `sampleNote`, `gapText`, 타입.
- Produces: `export default function CardHitRate({ pin, pinHeader, stock, onUnauthorized }: { pin: string; pinHeader: string; stock: StockSearchResult; onUnauthorized: (message: string) => void })`.

설계(단색 시스템, 기존 `.sheet`/`.block-head` 재사용):

```
┌ sheet ─────────────────────────────────────────────────────────┐
│ 카드 적중률                     [이 종목|전체 종목] [30일|90일|전체] │
│ 10거래일 뒤 실제 고가·저가로 채점한 결과입니다.                      │
│                                                                 │
│ 매수가 유지   10거래일 최저가가 매수가×0.99 이상                     │
│   AI   ████████████░░░░░░  62.5%  5/8                           │
│   로컬 ██████████░░░░░░░░  50.0%  4/8    AI가 로컬보다 12.5%p 높음 │
│ 매도가 도달   10거래일 최고가가 매도가 이상                          │
│   AI   ...                                                      │
│ (i) 표본이 8건뿐이라 …            채점 대기 3건 · 최근 채점 12월 4일 │
│ ▸ 종목별 보기 (전체 종목일 때만, <details> 안의 표)                │
└─────────────────────────────────────────────────────────────────┘
```

- 막대: 높이 8px, 끝 4px 라운드, 트랙 `--line-soft`, AI `--ink`, 로컬 `--muted`, 막대 사이 2px 간격. 이름(AI/로컬)과 숫자는 텍스트 색으로 항상 표시. 각 막대 행에 `title`과 `aria-label`(`"매수가 유지 AI 62.5%, 8건 중 5건"`).
- 범례는 막대 행의 "AI"/"로컬" 직접 라벨로 대신한다(두 계열, 모든 행에 라벨).
- 로컬 막대는 local_same(같은 행) 기준. local_all은 종목별 표 아래 한 줄 `"로컬 전체 행 기준 50.0% (6/12)"`로 보인다.
- 기간·범위 토글은 `role="radiogroup"` 버튼, 상태 변경 시 다시 불러온다. `stock`이 바뀌면 "이 종목" 범위에서 다시 불러온다. 401이면 `onUnauthorized("접근이 만료되었습니다. PIN을 다시 입력해 주세요.")`. 실패는 `.inline-error`.
- 로딩 중엔 이전 결과 유지 + `aria-busy`. 애니메이션 없음(막대 width 전이도 없음).
- 모바일: 토글은 줄바꿈, 막대 라벨 열 고정 폭.

README 7.3: 백엔드가 기동 직후와 평일 15:45 KST에 자동 채점(이미 채점한 행 제외, 미완성 봉 제외, 놓친 날은 다음 실행에서 따라잡음), `GET /api/v1/price-cards/hit-rate` 파라미터와 응답 필드, 표본 20건 미만 표시, 대시보드 패널, 수동 스크립트는 그대로 남음.

- [ ] **Step 1: 컴포넌트·CSS·README 작성**
- [ ] **Step 2: `npm test`, `npm run build` 통과**
- [ ] **Step 3: 미리보기로 확인** — 백엔드 없이 `/api/v1/price-cards/hit-rate`를 mock한 상태 또는 실제 dev 서버에서 패널 스크린샷(데스크톱·모바일 폭)
- [ ] **Step 4: 커밋** — `feat(module-8): 대시보드에 AI·로컬 카드 적중률 패널을 추가한다`
