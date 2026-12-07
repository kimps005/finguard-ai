import assert from "node:assert/strict";
import test from "node:test";
import { SessionExpired, streamChat } from "../lib/chat-stream.ts";
import { LOCKED_MESSAGE, formatRemaining, retryAfterSeconds } from "../lib/pin-lockout.ts";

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
  t.mock.method(globalThis, "fetch", async () =>
    new Response("{}", { status: 429, headers: { "Retry-After": "120" } }));
  const events = streamChat({}, { pin: "x", pinHeader: "X-App-Pin", signal: new AbortController().signal }, "시작 실패");
  await assert.rejects(events.next(), (error: unknown) => {
    assert.ok(error instanceof SessionExpired);
    assert.equal(error.retryAfter, 120);
    assert.equal(error.message, LOCKED_MESSAGE);
    return true;
  });
});
