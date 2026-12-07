/** 브라우저에서도 쓰므로 `node:` 모듈을 가져오지 않는다. */
export const LOCKED_MESSAGE = "PIN을 여러 번 틀려 접근이 잠겼습니다.";

const DEFAULT_LOCK_SECONDS = 900;

/** 429 응답의 `Retry-After`(초). 429가 아니면 null, 헤더가 없거나 잘못되면 900초. */
export function retryAfterSeconds(response: Response): number | null {
  if (response.status !== 429) return null;
  const header = response.headers.get("Retry-After");
  if (header === null || !/^\d+$/u.test(header.trim())) return DEFAULT_LOCK_SECONDS;
  const seconds = Number(header);
  return seconds > 0 ? seconds : DEFAULT_LOCK_SECONDS;
}

/** 남은 밀리초를 올림한 초 기준으로 "N분 M초" 형태로 쓴다. */
export function formatRemaining(ms: number): string {
  if (ms <= 0) return "0초";
  const total = Math.ceil(ms / 1000);
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  if (minutes === 0) return `${seconds}초`;
  return seconds === 0 ? `${minutes}분` : `${minutes}분 ${seconds}초`;
}
