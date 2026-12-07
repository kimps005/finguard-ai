import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import { GET as hitRateRoute } from "../app/api/v1/price-cards/hit-rate/route.ts";
import {
  countText, gapText, hitRateUrl, rateText, sampleNote,
  type HitMetric, type HitRateReport, type Tally,
} from "../lib/hit-rate.ts";

function configureProxy(t: TestContext) {
  const previous = { pin: process.env.APP_ACCESS_PIN, url: process.env.BACKEND_INTERNAL_URL };
  t.after(() => {
    for (const [key, value] of [["APP_ACCESS_PIN", previous.pin], ["BACKEND_INTERNAL_URL", previous.url]]) {
      if (value === undefined) delete process.env[key as string];
      else process.env[key as string] = value;
    }
  });
  process.env.APP_ACCESS_PIN = "test-pin";
  process.env.BACKEND_INTERNAL_URL = "http://backend:8000/";
}

function get(path: string, pin: string | undefined = "test-pin") {
  return new Request(`http://localhost${path}`, { headers: pin === undefined ? {} : { "X-App-Pin": pin } });
}

const tally = (rate: Tally["rate"], hits = 0, total = 0): Tally => ({ hits, total, rate });

function metric(ai: Tally["rate"], local: Tally["rate"]): HitMetric {
  return {
    key: "low_held", label: "매수가 유지",
    ai: tally(ai), local_same: tally(local), local_all: tally(local),
  };
}

function report(scored: number): HitRateReport {
  return {
    period_days: 90, stock_code: null, since: "2026-09-02", min_sample: 20, pending: 0,
    last_scored_at: null, scored, metrics: [], stocks: [],
  };
}

test("hit-rate route refuses bad PINs and invalid input before the backend", async (t) => {
  configureProxy(t);
  const upstream = t.mock.method(globalThis, "fetch", () => assert.fail("unexpected backend request"));
  const unauthorized = await hitRateRoute(get("/api/v1/price-cards/hit-rate", "wrong"));
  assert.equal(unauthorized.status, 401);
  assert.equal(unauthorized.headers.get("Cache-Control"), "no-store");
  for (const path of ["/api/v1/price-cards/hit-rate?days=7", "/api/v1/price-cards/hit-rate?stock_code=12345"]) {
    const response = await hitRateRoute(get(path));
    assert.equal(response.status, 422);
  }
  assert.equal(upstream.mock.callCount(), 0);
});

test("hit-rate route forwards a valid query and defaults days to 90", async (t) => {
  configureProxy(t);
  const urls: string[] = [];
  t.mock.method(globalThis, "fetch", async (url: URL) => {
    urls.push(url.href);
    return Response.json({ scored: 0 });
  });
  const ok = await hitRateRoute(get("/api/v1/price-cards/hit-rate?days=30&stock_code=005930"));
  assert.equal(ok.status, 200);
  assert.deepEqual(await ok.json(), { scored: 0 });
  await hitRateRoute(get("/api/v1/price-cards/hit-rate"));
  await hitRateRoute(get("/api/v1/price-cards/hit-rate?days=all"));
  assert.deepEqual(urls, [
    "http://backend:8000/api/v1/price-cards/hit-rate?days=30&stock_code=005930",
    "http://backend:8000/api/v1/price-cards/hit-rate?days=90",
    "http://backend:8000/api/v1/price-cards/hit-rate?days=all",
  ]);
});

test("hit-rate route maps a backend failure to a fixed message", async (t) => {
  configureProxy(t);
  t.mock.method(globalThis, "fetch", async () => new Response("<html>private stack trace</html>", { status: 500 }));
  const failed = await hitRateRoute(get("/api/v1/price-cards/hit-rate?days=30"));
  assert.equal(failed.status, 502);
  assert.deepEqual(await failed.json(), { message: "카드 적중률을 불러올 수 없습니다." });
});

test("hitRateUrl builds the proxy path", () => {
  assert.equal(hitRateUrl("90", null), "/api/v1/price-cards/hit-rate?days=90");
  assert.equal(hitRateUrl("all", "005930"), "/api/v1/price-cards/hit-rate?days=all&stock_code=005930");
});

test("rateText and countText format a tally", () => {
  assert.equal(rateText(tally("62.5", 5, 8)), "62.5%");
  assert.equal(rateText(tally(null)), "-");
  assert.equal(countText(tally("62.5", 5, 8)), "5/8");
});

test("sampleNote explains empty and small samples", () => {
  assert.equal(sampleNote(report(0)), "아직 채점된 카드가 없습니다. 카드는 10거래일이 지나야 채점됩니다.");
  assert.equal(sampleNote(report(8)), "표본이 8건뿐이라 AI와 로컬의 차이를 판단하기 이릅니다.");
  assert.equal(sampleNote(report(20)), null);
});

test("gapText compares decimal strings without floats", () => {
  assert.equal(gapText(metric("62.5", "58.0")), "AI가 로컬보다 4.5%p 높음");
  assert.equal(gapText(metric("50.0", "62.0")), "AI가 로컬보다 12.0%p 낮음");
  assert.equal(gapText(metric("58", "100.0")), "AI가 로컬보다 42.0%p 낮음");
  assert.equal(gapText(metric("0.3", "0.1")), "AI가 로컬보다 0.2%p 높음");
  assert.equal(gapText(metric("50", "50.0")), "AI와 로컬이 같음");
  assert.equal(gapText(metric(null, "50.0")), null);
  assert.equal(gapText(metric("50.0", null)), null);
});
