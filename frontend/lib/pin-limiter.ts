// PIN 실패 제한기: 프로세스 메모리의 전역 카운터 하나로 센다.
// x-forwarded-for는 클라이언트가 위조할 수 있어 IP별로 나누지 않는다.

const MAX_FAILURES = 5;
const FAILURE_WINDOW_MS = 5 * 60_000;
const LOCK_MS = 15 * 60_000;

export type PinLimiter = {
  // 잠겨 있으면 남은 초, 아니면 null.
  retryAfter(): number | null;
  // 실패를 기록한다. 이번 실패로 잠겼으면 잠금 초, 아니면 null.
  recordFailure(): number | null;
  reset(): void;
};

export type PinLimiterOptions = {
  maxFailures?: number;
  windowMs?: number;
  lockMs?: number;
  now?: () => number;
};

export function createPinLimiter(options: PinLimiterOptions = {}): PinLimiter {
  const maxFailures = options.maxFailures ?? MAX_FAILURES;
  const windowMs = options.windowMs ?? FAILURE_WINDOW_MS;
  const lockMs = options.lockMs ?? LOCK_MS;
  // 호출 시점에 읽어야 mock 타이머가 적용된다.
  const now = options.now ?? (() => Date.now());

  let failures: number[] = [];
  let lockedUntil: number | null = null;

  function retryAfter(): number | null {
    if (lockedUntil === null) return null;
    const remaining = lockedUntil - now();
    if (remaining <= 0) {
      // 잠금이 만료되면 상태를 비워 처음부터 다시 센다.
      lockedUntil = null;
      failures = [];
      return null;
    }
    return Math.max(1, Math.ceil(remaining / 1000));
  }

  function recordFailure(): number | null {
    const current = now();
    // 창 밖으로 밀려난 오래된 실패는 버린다.
    failures = failures.filter((time) => current - time <= windowMs);
    failures.push(current);
    if (failures.length < maxFailures) return null;
    lockedUntil = current + lockMs;
    failures = [];
    return Math.max(1, Math.ceil(lockMs / 1000));
  }

  function reset() {
    failures = [];
    lockedUntil = null;
  }

  return { retryAfter, recordFailure, reset };
}

export const pinLimiter: PinLimiter = createPinLimiter();
