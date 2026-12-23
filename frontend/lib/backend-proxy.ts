import { createHash, timingSafeEqual } from "node:crypto";
import { pinLimiter } from "./pin-limiter.ts";

export const PIN_HEADER = "X-App-Pin";
export const INTERNAL_TOKEN_HEADER = "X-Internal-Token";

// 라우트는 이 함수를 직접 쓰지 않고 checkPin을 거친다. 실패 횟수와 잠금이 거기서만 처리된다.
function hasValidPin(request: Request): boolean {
  const supplied = request.headers.get(PIN_HEADER);
  const expected = process.env.APP_ACCESS_PIN;
  if (!supplied || !expected) return false;
  const suppliedDigest = createHash("sha256").update(supplied).digest();
  const expectedDigest = createHash("sha256").update(expected).digest();
  return timingSafeEqual(suppliedDigest, expectedDigest);
}

export function privateResponse(message: string, status: number): Response {
  return Response.json({ message }, { status, headers: { "Cache-Control": "no-store" } });
}

const MIN_PIN_LENGTH = 6;
let warnedShortPin = false;

export function lockedResponse(retryAfterSeconds: number): Response {
  const seconds = Math.max(1, Math.ceil(retryAfterSeconds));
  const minutes = Math.ceil(seconds / 60);
  const response = privateResponse(`PIN을 여러 번 틀려 접근이 잠겼습니다. ${minutes}분 후 다시 시도해 주세요.`, 429);
  response.headers.set("Retry-After", String(seconds));
  return response;
}

// PIN 보호 라우트의 공통 관문이다. 통과하면 null, 아니면 401 또는 429 응답을 돌려준다.
export function checkPin(request: Request): Response | null {
  const expected = process.env.APP_ACCESS_PIN;
  if (expected && expected.length < MIN_PIN_LENGTH && !warnedShortPin) {
    warnedShortPin = true;
    console.warn("[보안] APP_ACCESS_PIN이 6자리보다 짧습니다. 더 긴 PIN을 쓰세요.");
  }
  const locked = pinLimiter.retryAfter();
  if (locked !== null) return lockedResponse(locked);
  if (hasValidPin(request)) {
    pinLimiter.reset();
    return null;
  }
  // 헤더가 없거나 서버 PIN이 없으면 추측이 아니므로 세지 않는다.
  if (!request.headers.get(PIN_HEADER) || !expected) return privateResponse("Unauthorized", 401);
  const lockSeconds = pinLimiter.recordFailure();
  return lockSeconds !== null ? lockedResponse(lockSeconds) : privateResponse("Unauthorized", 401);
}

export function fetchBackend(request: Request, path: string, init?: RequestInit) {
  const base = process.env.BACKEND_INTERNAL_URL || "http://127.0.0.1:8000";
  const headers = new Headers(init?.headers);
  const token = process.env.BACKEND_INTERNAL_TOKEN;
  if (token) headers.set(INTERNAL_TOKEN_HEADER, token);
  return fetch(new URL(path, base), {
    ...init,
    headers,
    signal: request.signal,
    cache: "no-store",
    redirect: "error",
  });
}

export function isJson(response: Response): boolean {
  return response.headers.get("Content-Type")?.split(";")[0].trim() === "application/json";
}

/**
 * Forward a JSON GET to the backend after the caller checked the PIN and validated input.
 * Upstream error bodies never reach the browser: any non-JSON or failed reply becomes
 * `failure`, and a network error becomes `unreachable`. Listed headers pass through both ways.
 */
export async function forwardJson(request: Request, path: string, messages: { failure: string; unreachable: string },
                                  passHeaders: string[] = []): Promise<Response> {
  let upstream: Response;
  try {
    upstream = await fetchBackend(request, path);
  } catch {
    return privateResponse(messages.unreachable, 502);
  }
  const ok = upstream.ok && upstream.body && isJson(upstream);
  const response = ok
    ? new Response(upstream.body, { headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } })
    : privateResponse(messages.failure, 502);
  if (!ok) await upstream.body?.cancel();
  for (const name of passHeaders) {
    const value = upstream.headers.get(name);
    if (value) response.headers.set(name, value);
  }
  return response;
}

/**
 * 값을 바꾸는 요청은 이 사이트의 화면에서 보낸 것만 받는다. PIN 헤더가 이미 다른 사이트의 요청을 막지만
 * (사용자 정의 헤더는 CORS 사전 요청이 필요하다), 그 설정이 바뀌어도 남도록 출처를 따로 확인한다.
 */
export function isSameOrigin(request: Request): boolean {
  const site = request.headers.get("Sec-Fetch-Site");
  if (site !== null && site !== "same-origin") return false;
  const origin = request.headers.get("Origin");
  if (origin === null) return site === "same-origin";
  const host = request.headers.get("Host") ?? new URL(request.url).host;
  try {
    return new URL(origin).host === host;
  } catch {
    return false;
  }
}
