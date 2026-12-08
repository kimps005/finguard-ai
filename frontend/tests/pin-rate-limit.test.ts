import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import { GET as account, HEAD as accountHead } from "../app/api/account/route.ts";
import { POST as chat } from "../app/api/chat/route.ts";
import { GET as searchStocks } from "../app/api/stocks/search/route.ts";
import { GET as candles } from "../app/api/v1/stocks/[stock_code]/candles/route.ts";
import { GET as hitRateRoute } from "../app/api/v1/price-cards/hit-rate/route.ts";
import { pinLimiter } from "../lib/pin-limiter.ts";

const GOOD = "test-pin";

function configureProxy(t: TestContext, pin = GOOD) {
  const keys = ["APP_ACCESS_PIN", "BACKEND_INTERNAL_URL"];
  const previous = keys.map((key) => [key, process.env[key]] as const);
  pinLimiter.reset();
  t.after(() => {
    pinLimiter.reset();
    for (const [key, value] of previous) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  });
  process.env.APP_ACCESS_PIN = pin;
  process.env.BACKEND_INTERNAL_URL = "http://backend:8000/";
}

function withPin(path: string, pin?: string, init: RequestInit = {}) {
  const headers = new Headers(init.headers);
  if (pin !== undefined) headers.set("X-App-Pin", pin);
  return new Request(`http://localhost${path}`, { ...init, headers });
}

const search = (pin?: string) => searchStocks(withPin("/api/stocks/search?q=삼성", pin));
const getAccount = (pin?: string) => account(withPin("/api/account", pin));

// 짧은 PIN 경고 플래그는 모듈 전역이므로 이 파일의 첫 테스트로 둔다.
test("짧은 APP_ACCESS_PIN은 한 번만 경고한다", async (t) => {
  configureProxy(t, "12345");
  t.mock.method(globalThis, "fetch", () => assert.fail("unexpected backend request"));
  const warn = t.mock.method(console, "warn", () => {});
  await search("wrong");
  await search("wrong");
  assert.equal(warn.mock.callCount(), 1);
  assert.match(String(warn.mock.calls[0].arguments[0]), /APP_ACCESS_PIN/);
});

test("실패가 쌓이면 429와 Retry-After를 주고 맞는 PIN도 막는다", async (t) => {
  configureProxy(t);
  t.mock.timers.enable({ apis: ["Date"], now: 0 });
  const upstream = t.mock.method(globalThis, "fetch", () => assert.fail("unexpected backend request"));
  for (let i = 0; i < 4; i++) assert.equal((await search("wrong")).status, 401);

  const locked = await search("wrong");
  assert.equal(locked.status, 429);
  assert.equal(locked.headers.get("Retry-After"), "900");
  assert.equal(locked.headers.get("Cache-Control"), "no-store");
  assert.match((await locked.json()).message, /15분/);

  assert.equal((await getAccount(GOOD)).status, 429);
  const chatResponse = await chat(withPin("/api/chat", GOOD, { method: "POST", body: "{}" }));
  assert.equal(chatResponse.status, 429);
  const candleResponse = await candles(withPin("/api/v1/stocks/005930/candles", GOOD),
    { params: { stock_code: "005930" } });
  assert.equal(candleResponse.status, 429);
  assert.equal(upstream.mock.callCount(), 0);
});

test("잠금이 끝나면 맞는 PIN이 다시 통과한다", async (t) => {
  configureProxy(t);
  t.mock.timers.enable({ apis: ["Date"], now: 0 });
  const upstream = t.mock.method(globalThis, "fetch", async () => Response.json({ holdings: [] }));
  for (let i = 0; i < 5; i++) await search("wrong");
  assert.equal((await getAccount(GOOD)).status, 429);
  t.mock.timers.tick(900_000);
  assert.equal((await getAccount(GOOD)).status, 200);
  assert.equal(upstream.mock.callCount(), 1);
});

test("성공하면 실패 횟수를 초기화한다", async (t) => {
  configureProxy(t);
  t.mock.timers.enable({ apis: ["Date"], now: 0 });
  t.mock.method(globalThis, "fetch", async () => Response.json({ holdings: [] }));
  for (let i = 0; i < 4; i++) assert.equal((await getAccount("wrong")).status, 401);
  assert.equal((await getAccount(GOOD)).status, 200);
  for (let i = 0; i < 4; i++) assert.equal((await getAccount("wrong")).status, 401);
});

test("PIN이 없거나 비었거나 서버 PIN이 없으면 세지 않는다", async (t) => {
  configureProxy(t);
  t.mock.timers.enable({ apis: ["Date"], now: 0 });
  t.mock.method(globalThis, "fetch", () => assert.fail("unexpected backend request"));
  for (let i = 0; i < 3; i++) {
    assert.equal((await search()).status, 401);
    assert.equal((await search("")).status, 401);
  }
  for (let i = 0; i < 4; i++) assert.equal((await search("wrong")).status, 401);

  pinLimiter.reset();
  delete process.env.APP_ACCESS_PIN;
  for (let i = 0; i < 6; i++) assert.equal((await search("x")).status, 401);
});

test("계좌 HEAD는 본문 없이 429를 준다", async (t) => {
  configureProxy(t);
  t.mock.timers.enable({ apis: ["Date"], now: 0 });
  t.mock.method(globalThis, "fetch", () => assert.fail("unexpected backend request"));
  for (let i = 0; i < 5; i++) await search("wrong");
  const response = accountHead(withPin("/api/account", GOOD, { method: "HEAD" }));
  assert.equal(response.status, 429);
  assert.equal(response.headers.get("Retry-After"), "900");
  assert.equal(response.headers.get("Cache-Control"), "no-store");
  assert.equal(await response.text(), "");
});

test("카드 적중률 라우트도 PIN 실패를 세고 잠금을 따른다", async (t) => {
  configureProxy(t);
  t.mock.timers.enable({ apis: ["Date"], now: 0 });
  t.mock.method(globalThis, "fetch", () => assert.fail("unexpected backend request"));
  const hitRate = (pin?: string) => hitRateRoute(withPin("/api/v1/price-cards/hit-rate", pin));
  for (let i = 0; i < 4; i++) assert.equal((await hitRate("wrong")).status, 401);
  assert.equal((await hitRate("wrong")).status, 429);
  assert.equal((await hitRate(GOOD)).status, 429);
  assert.equal((await search(GOOD)).status, 429);
});
