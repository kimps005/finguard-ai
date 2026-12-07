import assert from "node:assert/strict";
import test from "node:test";
import { createPinLimiter } from "../lib/pin-limiter.ts";

// 가짜 시계로 시간 흐름을 제어하는 제한기를 만든다.
function setup() {
  const clock = { now: 0 };
  const limiter = createPinLimiter({ now: () => clock.now });
  return { clock, limiter };
}

function fail(limiter: ReturnType<typeof createPinLimiter>, count: number) {
  for (let i = 0; i < count; i++) limiter.recordFailure();
}

test("다섯 번째 실패에서 15분 잠긴다", () => {
  const { clock, limiter } = setup();
  for (let i = 0; i < 4; i++) assert.equal(limiter.recordFailure(), null);
  assert.equal(limiter.retryAfter(), null);
  assert.equal(limiter.recordFailure(), 900);
  assert.equal(limiter.retryAfter(), 900);
  clock.now += 60_000;
  assert.equal(limiter.retryAfter(), 840);
});

test("잠금이 끝나면 다시 처음부터 센다", () => {
  const { clock, limiter } = setup();
  fail(limiter, 5);
  clock.now += 900_000;
  assert.equal(limiter.retryAfter(), null);
  // 만료 직후 첫 실패는 1회째이므로 바로 다시 잠기지 않는다.
  assert.equal(limiter.recordFailure(), null);
  assert.equal(limiter.retryAfter(), null);
});

test("5분 창 밖의 실패는 버린다", () => {
  const { clock, limiter } = setup();
  fail(limiter, 4);
  clock.now += 300_001;
  assert.equal(limiter.recordFailure(), null);
  assert.equal(limiter.retryAfter(), null);
});

test("reset은 실패 횟수를 지운다", () => {
  const { limiter } = setup();
  fail(limiter, 4);
  limiter.reset();
  for (let i = 0; i < 4; i++) assert.equal(limiter.recordFailure(), null);
  assert.equal(limiter.retryAfter(), null);
});

test("남은 초는 올림하고 최소 1이다", () => {
  const { clock, limiter } = setup();
  fail(limiter, 5);
  clock.now += 899_500;
  assert.equal(limiter.retryAfter(), 1);
});
