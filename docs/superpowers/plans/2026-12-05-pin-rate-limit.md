# PIN 실패 제한기 구현 계획

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 틀린 `APP_ACCESS_PIN`을 5분 안에 5번 넣으면 15분 동안 모든 PIN 보호 라우트가 429와 `Retry-After`를 돌려주고, 대시보드는 잠금 안내와 남은 시간을 보여 준다.

**Architecture:** `frontend/lib/pin-limiter.ts`가 프로세스 메모리에 실패 시각과 잠금 만료 시각을 들고 있는 전역 카운터 하나를 둔다(키는 IP가 아니다, 아래 결정 참고). `backend-proxy.ts`에 `checkPin(request): Response | null`을 더해 네 라우트가 `hasValidPin` 대신 이것을 부른다. 브라우저 쪽은 `frontend/lib/pin-lockout.ts`의 순수 함수로 `Retry-After`를 읽고 남은 시간을 한국어로 만든다.

**Tech Stack:** Next.js 14 Route Handler(Node 런타임), TypeScript 5.8, `node:test`(`npm test` = `node --experimental-strip-types --test tests/*.test.ts`), Node ≥ 22.18.

**Spec:** 상위 세션 작업 지시(이 문서의 "요구사항"에 옮김)와 `docs/finguard_ai_prd_v3.8.md`의 보안·프록시 항목.

## 요구사항 (작업 지시 원문 요약)

- PIN 실패를 세는 공통 제한기: 5분에 5회 실패 → 15분 잠금, 429 + `Retry-After`. 메모리로 충분, 오래된 항목 정리, 성공 시 초기화.
- `dashboard.tsx`는 429에서 잠금 안내와 남은 시간을 보여 준다.
- `APP_ACCESS_PIN`이 6자리 미만이면 경고.
- `frontend/tests/`에 실패 누적→429, 잠금 만료 후 재시도, 성공 시 초기화 테스트. `npm test`, `npm run build` 통과.

## 설계 결정 (사용자 확인 완료)

- **카운터 키는 전역 1개다.** Next 14.2 `base-server.js`는 `x-forwarded-for`가 비어 있을 때만 소켓 주소로 채우므로 그 헤더는 클라이언트가 위조할 수 있다. 프론트는 `127.0.0.1:3000`에만 바인딩된 단일 사용자 서비스이므로 IP 구분 없이 모든 실패를 합산한다. 그래서 Map이 필요 없고, "오래된 항목 정리"는 창 밖 실패 시각을 버리는 것이다.
- **잠금 중에는 맞는 PIN도 429다.** 그러지 않으면 잠금이 무차별 대입을 막지 못한다.
- **5번째 실패 응답부터 429다.** 1~4번째 실패는 401.
- **세지 않는 경우:** PIN 헤더가 없거나 빈 문자열, 또는 `APP_ACCESS_PIN`이 설정되지 않은 경우는 추측이 아니므로 세지 않고 401만 준다(잠금 중이면 이것도 429).
- **짧은 PIN 경고:** `APP_ACCESS_PIN`이 6자 미만이면 프로세스당 한 번 `console.warn`. 요청은 막지 않는다.
- `hasValidPin`의 비교 로직(SHA-256 + `timingSafeEqual`)은 바꾸지 않는다. `fetchBackend`는 다른 세션이 고치므로 손대지 않는다.

## Global Constraints

- 사용자에게 보이는 문구, 주석, 문서는 한국어. 코드 식별자는 영어.
- 모든 PIN 보호 응답은 `Cache-Control: no-store`.
- 상수: `MAX_FAILURES = 5`, `FAILURE_WINDOW_MS = 5 * 60_000`, `LOCK_MS = 15 * 60_000`, `MIN_PIN_LENGTH = 6`.
- 429 본문: `{ "message": "PIN을 여러 번 틀려 접근이 잠겼습니다. N분 후 다시 시도해 주세요." }` (N = `Math.ceil(retryAfterSeconds / 60)`), 헤더 `Retry-After: <정수 초, 최소 1>`.
- 새 의존성 추가 금지. 테스트는 `node:test`와 `t.mock.timers`(Date 포함)만 쓴다.
- `frontend/lib/backend-proxy.ts`의 `fetchBackend`, `forwardJson`은 수정하지 않는다.
- 서브에이전트는 커밋하지 않는다. 오케스트레이터가 리뷰 후 커밋한다.

## Review Focus

1. 잠금 중 맞는 PIN → 429여야 한다(성공으로 카운터를 지우면 안 된다). Task 1·2 테스트로 고정.
2. 잠금 만료 직후 첫 실패는 1회째로 다시 센다(이전 실패가 남아 바로 재잠금되면 안 된다). Task 1 테스트로 고정.
3. 창(5분) 밖으로 밀려난 실패는 세지 않는다: 4회 실패 → 5분 1ms 경과 → 1회 실패는 401. Task 1 테스트로 고정.
4. 헤더 없음·빈 PIN·서버 PIN 미설정은 카운트하지 않는다(브라우저가 저장된 PIN 없이 HEAD를 보내도 잠기지 않게). Task 2 테스트로 고정.
5. 계좌 `HEAD`는 본문 없이 429와 `Retry-After`를 돌려준다(대시보드 잠금 해제가 HEAD를 쓴다). Task 2 테스트로 고정.

---

### Task 1: 전역 PIN 실패 제한기

**Files:**
- Create: `frontend/lib/pin-limiter.ts`
- Test: `frontend/tests/pin-limiter.test.ts`

**Interfaces:**
- Produces:
  - `export type PinLimiter = { retryAfter(): number | null; recordFailure(): number | null; reset(): void }`
    - `retryAfter()`: 잠겨 있으면 남은 초(`Math.max(1, Math.ceil(ms / 1000))`), 아니면 `null`. 잠금이 만료됐으면 상태를 비우고 `null`.
    - `recordFailure()`: 창 밖 실패를 버리고 지금 시각을 추가한다. 실패가 `maxFailures`에 닿으면 잠그고(실패 목록 비움) 남은 초(= `lockMs/1000`)를 반환, 아니면 `null`.
    - `reset()`: 실패 목록과 잠금을 모두 지운다.
  - `export function createPinLimiter(options?: { maxFailures?: number; windowMs?: number; lockMs?: number; now?: () => number }): PinLimiter` — 기본값은 Global Constraints 상수, `now` 기본값 `() => Date.now()`(호출 시점에 읽어야 `t.mock.timers`가 먹힌다).
  - `export const pinLimiter: PinLimiter` — 프로세스 전역 싱글턴(`createPinLimiter()`).

- [ ] **Step 1: 실패하는 테스트 작성** — `tests/pin-limiter.test.ts`. 가짜 시계 `let clock = 0; const limiter = createPinLimiter({ now: () => clock });`

```ts
test("다섯 번째 실패에서 15분 잠긴다", () => {
  for (let i = 0; i < 4; i++) assert.equal(limiter.recordFailure(), null);
  assert.equal(limiter.retryAfter(), null);
  assert.equal(limiter.recordFailure(), 900);
  assert.equal(limiter.retryAfter(), 900);
  clock += 60_000;
  assert.equal(limiter.retryAfter(), 840);
});
test("잠금이 끝나면 다시 처음부터 센다", () => {
  // 5회 실패로 잠근 뒤 clock += 900_000
  assert.equal(limiter.retryAfter(), null);
  assert.equal(limiter.recordFailure(), null); // 만료 직후 첫 실패는 1회째
});
test("5분 창 밖의 실패는 버린다", () => {
  // 4회 실패, clock += 300_001, 1회 실패
  assert.equal(limiter.recordFailure(), null);
  assert.equal(limiter.retryAfter(), null);
});
test("reset은 실패 횟수를 지운다", () => {
  // 4회 실패, reset(), 4회 실패 → 모두 null, retryAfter() null
});
test("남은 초는 올림하고 최소 1이다", () => {
  // 잠근 뒤 clock += 899_500 → retryAfter() === 1
});
```

- [ ] **Step 2: 실패 확인** — `cd frontend && npm test` → `pin-limiter.test.ts`가 모듈을 찾지 못해 FAIL.
- [ ] **Step 3: `createPinLimiter`, `pinLimiter` 구현** — 상태는 `failures: number[]`와 `lockedUntil: number | null` 두 개뿐이다.
- [ ] **Step 4: 통과 확인** — `npm test` 전체 PASS.

### Task 2: 라우트에 제한기 연결, 짧은 PIN 경고, 문서

**Files:**
- Modify: `frontend/lib/backend-proxy.ts` (`hasValidPin` 아래에 추가만; 기존 함수 본문은 그대로)
- Modify: `frontend/app/api/account/route.ts`, `frontend/app/api/chat/route.ts`, `frontend/app/api/stocks/search/route.ts`, `frontend/app/api/v1/stocks/[stock_code]/candles/route.ts`
- Modify: `frontend/tests/chat-proxy.test.ts`, `frontend/tests/json-proxy.test.ts` (각 `configureProxy`에서 `pinLimiter.reset()` 호출, `t.after`에서도 reset)
- Create: `frontend/tests/pin-rate-limit.test.ts`
- Modify: `README.md` 3.9절(`hasValidPin()` 항목 바로 아래 한 줄), `.env.example`의 `APP_ACCESS_PIN` 주석

**Interfaces:**
- Consumes: Task 1의 `pinLimiter`.
- Produces:
  - `export function checkPin(request: Request): Response | null` — 통과면 `null`, 아니면 401 또는 429 응답.
    순서: ① 짧은 PIN 경고(한 번) ② `pinLimiter.retryAfter()`가 있으면 429 ③ `hasValidPin`이 참이면 `pinLimiter.reset()` 후 `null` ④ 헤더가 비었거나 `APP_ACCESS_PIN`이 비었으면 401(카운트 안 함) ⑤ `pinLimiter.recordFailure()`가 초를 주면 429, 아니면 401(`privateResponse("Unauthorized", 401)`).
  - `export function lockedResponse(retryAfterSeconds: number): Response` — Global Constraints의 429 본문·헤더.
  - 짧은 PIN 경고 문구: `"[보안] APP_ACCESS_PIN이 6자리보다 짧습니다. 더 긴 PIN을 쓰세요."` — 모듈 변수로 한 번만.
- 라우트 변경: `if (!hasValidPin(request)) return privateResponse("Unauthorized", 401);` → `const denied = checkPin(request); if (denied) return denied;`. 계좌 `HEAD`는 `denied`가 있으면 `new Response(null, { status: denied.status, headers: denied.headers })`, 없으면 204. 라우트에서 `hasValidPin` import가 안 쓰이면 지운다.

- [ ] **Step 1: 실패하는 테스트 작성** — `tests/pin-rate-limit.test.ts`. `configureProxy`는 `chat-proxy.test.ts`와 같은 방식(`APP_ACCESS_PIN="test-pin"`) + `pinLimiter.reset()`; `t.mock.method(globalThis, "fetch", …)`로 백엔드를 막는다. 시간은 `t.mock.timers.enable({ apis: ["Date"], now: 0 })`와 `t.mock.timers.tick(ms)`.

```ts
test("실패가 쌓이면 429와 Retry-After를 주고 맞는 PIN도 막는다", async (t) => {
  // search 라우트에 "wrong" 4번 → 모두 401
  // 5번째 → 429, Retry-After "900", Cache-Control no-store, message에 "15분"
  // account GET에 "test-pin" → 429 (백엔드 fetch 0회)
  // chat POST, candles GET도 429
});
test("잠금이 끝나면 맞는 PIN이 다시 통과한다", async (t) => {
  // 5번 실패 → tick(900_000) → account GET "test-pin" → 200 (fetch 1회)
});
test("성공하면 실패 횟수를 초기화한다", async (t) => {
  // 4번 실패 → "test-pin" 성공 → 4번 실패 → 모두 401
});
test("PIN이 없거나 비었거나 서버 PIN이 없으면 세지 않는다", async (t) => {
  // 헤더 없음 3번 + 빈 문자열 3번 → 401; "wrong" 4번 → 401 (아직 안 잠김)
  // delete APP_ACCESS_PIN 상태에서 "x" 6번 → 401
});
test("계좌 HEAD는 본문 없이 429를 준다", async (t) => {
  // 5번 실패 후 HEAD → status 429, Retry-After 있음, await res.text() === ""
});
test("짧은 APP_ACCESS_PIN은 한 번만 경고한다", async (t) => {
  // APP_ACCESS_PIN="12345", t.mock.method(console, "warn") → 요청 2번 → warn callCount 1, 인자에 "APP_ACCESS_PIN"
  // 주의: 경고 플래그는 모듈 전역이므로 이 테스트를 파일 안 첫 checkPin 호출보다 먼저 두거나, 다른 테스트는 6자 이상 PIN만 쓴다.
});
```

- [ ] **Step 2: 실패 확인** — `npm test` → `checkPin`이 없어 FAIL.
- [ ] **Step 3: `checkPin`, `lockedResponse` 구현, 네 라우트 교체, 기존 두 테스트 파일의 `configureProxy`에 reset 추가.**
- [ ] **Step 4: 문서** — README 3.9절에 "틀린 PIN이 5분에 5번이면 15분 동안 모든 PIN 라우트가 `429`와 `Retry-After`를 줍니다. 헤더를 위조할 수 있어 IP별이 아니라 전역 카운터 하나로 셉니다. 잠금 중에는 맞는 PIN도 거절합니다." 한 항목. `.env.example` 주석을 "대시보드 접속 시 입력할 PIN을 직접 정하세요. 6자리 이상을 권장합니다(짧으면 서버가 경고합니다)."로.
- [ ] **Step 5: 통과 확인** — `npm test` 전체 PASS.

### Task 3: 대시보드 잠금 안내와 남은 시간

**Files:**
- Create: `frontend/lib/pin-lockout.ts`
- Test: `frontend/tests/pin-lockout.test.ts`
- Modify: `frontend/lib/chat-stream.ts` (`SessionExpired`, `streamChat`)
- Modify: `frontend/app/price-outlook.tsx` (`onUnauthorized` 타입과 401 처리 두 곳)
- Modify: `frontend/app/dashboard.tsx` (`lock`, `unlock`, 계좌 `loadAccount`, 잠금 폼)

**Interfaces:**
- Consumes: Task 2의 429 응답 형식(`Retry-After` 초, `{message}`).
- Produces (`lib/pin-lockout.ts`, 브라우저용이라 `node:` 모듈 금지):
  - `export function retryAfterSeconds(response: Response): number | null` — 상태가 429이고 `Retry-After`가 양의 정수면 그 값, 아니면 `null`(429인데 헤더가 없거나 잘못되면 900).
  - `export function formatRemaining(ms: number): string` — `ms <= 0`이면 `"0초"`; 그 외 올림한 초를 `"N분 M초"`, 1분 미만이면 `"M초"`, 초가 0이면 `"N분"`.
  - `export const LOCKED_MESSAGE = "PIN을 여러 번 틀려 접근이 잠겼습니다."`
- `chat-stream.ts`: `SessionExpired`에 선택 필드 `retryAfter?: number`(생성자 `(message: string, retryAfter?: number)`). `streamChat`은 429면 `new SessionExpired(LOCKED_MESSAGE, retryAfterSeconds(response)!)`를 던진다.
- `price-outlook.tsx`: `onUnauthorized: (message: string, retryAfter?: number) => void`. `SessionExpired`를 받으면 `onUnauthorized(problem.message, problem.retryAfter)`. 종목 검색 fetch가 429면 `onUnauthorized(LOCKED_MESSAGE, retryAfterSeconds(response)!)`.
- `dashboard.tsx`:
  - 새 상태 `lockedUntil: number | null`(epoch ms)와 1초마다 갱신되는 `now`(잠겨 있을 때만 `setInterval`, 만료되면 `lockedUntil`을 `null`로, `accessError`도 비움).
  - `lock(message = "", retryAfter?: number)` — 기존 동작 + `retryAfter`가 있으면 `setLockedUntil(Date.now() + retryAfter * 1000)`.
  - `unlock`의 HEAD, `loadAccount`의 GET이 429면 `lock(LOCKED_MESSAGE, retryAfterSeconds(response)!)`. `analyze`의 `SessionExpired` 처리도 `lock(error.message, error.retryAfter)`.
  - 잠금 폼: 잠겨 있으면 `accessError` 자리(`role="alert"`)에 `"{LOCKED_MESSAGE} {formatRemaining(lockedUntil - now)} 후 다시 시도해 주세요."`를 보이고 PIN 입력과 버튼을 `disabled`.
  - 저장된 PIN으로 자동 잠금 해제(`useEffect`의 `unlock(stored)`)가 429를 받아도 같은 경로로 안내된다.

- [ ] **Step 1: 실패하는 테스트 작성** — `tests/pin-lockout.test.ts`

```ts
test("429의 Retry-After를 초로 읽는다", () => {
  assert.equal(retryAfterSeconds(new Response(null, { status: 429, headers: { "Retry-After": "840" } })), 840);
  assert.equal(retryAfterSeconds(new Response(null, { status: 429 })), 900);
  assert.equal(retryAfterSeconds(new Response(null, { status: 429, headers: { "Retry-After": "abc" } })), 900);
  assert.equal(retryAfterSeconds(new Response(null, { status: 401, headers: { "Retry-After": "5" } })), null);
});
test("남은 시간을 분과 초로 쓴다", () => {
  assert.equal(formatRemaining(900_000), "15분");
  assert.equal(formatRemaining(839_001), "14분"); // 올림해 840초
  assert.equal(formatRemaining(61_000), "1분 1초");
  assert.equal(formatRemaining(500), "1초");
  assert.equal(formatRemaining(0), "0초");
});
test("streamChat은 429를 남은 초가 담긴 SessionExpired로 바꾼다", async (t) => {
  // t.mock.method(globalThis, "fetch", async () => new Response("{}", { status: 429, headers: { "Retry-After": "120" } }))
  // streamChat(...).next()가 SessionExpired로 reject, retryAfter === 120, message === LOCKED_MESSAGE
});
```

- [ ] **Step 2: 실패 확인** — `npm test` FAIL.
- [ ] **Step 3: `pin-lockout.ts` 구현, `chat-stream.ts`·`price-outlook.tsx`·`dashboard.tsx` 수정.**
- [ ] **Step 4: 확인** — `npm test` 전체 PASS, `npm run build` 성공(타입 오류 없음).
