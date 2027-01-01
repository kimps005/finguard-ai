import assert from "node:assert/strict";
import test, { type TestContext } from "node:test";
import { DELETE, GET, POST, PUT } from "../app/api/bot/[[...path]]/route.ts";
import {
  changeText, direction, followsMarket, gaugePosition, headline, partLabel, perStockByMarket, percentToRatio, ratioToPercent, recordCaution, relativeHistory, signalName, signalNotice,
  type Signals, type Status,
} from "../lib/bot.ts";
import { pinLimiter } from "../lib/pin-limiter.ts";

function configure(t: TestContext) {
  const keys = ["APP_ACCESS_PIN", "BACKEND_INTERNAL_URL", "BACKEND_INTERNAL_TOKEN"];
  const previous = keys.map((key) => process.env[key]);
  pinLimiter.reset();
  t.after(() => {
    pinLimiter.reset();
    keys.forEach((key, index) => {
      if (previous[index] === undefined) delete process.env[key];
      else process.env[key] = previous[index];
    });
  });
  process.env.APP_ACCESS_PIN = "test-pin";
  process.env.BACKEND_INTERNAL_URL = "http://backend:8000/";
  process.env.BACKEND_INTERNAL_TOKEN = "test-internal-token";
}

const same = { "X-App-Pin": "test-pin", Origin: "http://localhost", Host: "localhost", "Sec-Fetch-Site": "same-origin" };
const request = (method: string, path: string, headers: Record<string, string> = same, body?: string) =>
  new Request(`http://localhost/api/bot${path && `/${path}`}`, { method, headers, body });
const at = (path: string) => ({ params: path ? { path: path.split("/") } : {} });

test("bot requests need the PIN, a known path and this site's own page", async (t) => {
  configure(t);
  const upstream = t.mock.method(globalThis, "fetch", () => assert.fail("unexpected backend request"));
  assert.equal((await GET(request("GET", "", {}), at(""))).status, 401);
  assert.equal((await PUT(request("PUT", "power", { ...same, "X-App-Pin": "bad" }, "{}"), at("power"))).status, 401);
  assert.equal((await POST(request("POST", "power", same, "{}"), at("power"))).status, 404);
  assert.equal((await DELETE(request("DELETE", "fills/1%2F..", same), at("fills/1/.."))).status, 404);
  for (const headers of [
    { "X-App-Pin": "test-pin" },
    { ...same, "Sec-Fetch-Site": "cross-site" },
    { ...same, "Sec-Fetch-Site": "same-site" },
    { ...same, Origin: "https://evil.example" },
    { ...same, Origin: "null" },
  ]) {
    assert.equal((await PUT(request("PUT", "power", headers, '{"enabled":true}'), at("power"))).status, 403);
  }
  assert.equal((await PUT(request("PUT", "settings", same, "x".repeat(20_000)), at("settings"))).status, 413);
  assert.equal(upstream.mock.callCount(), 0);
});

test("a change is forwarded with the internal token, and only our own refusals reach the screen", async (t) => {
  configure(t);
  const replies = [
    Response.json({ enabled: true }),
    Response.json({ message: "이미 계산하고 있습니다." }, { status: 409 }),
    Response.json({ detail: [{ loc: ["body"], input: "private" }] }, { status: 422 }),
    Response.json({ detail: "stack trace" }, { status: 500 }),
  ];
  const upstream = t.mock.method(globalThis, "fetch", async () => replies.shift()!);
  const ok = await PUT(request("PUT", "power", same, '{"enabled":true}'), at("power"));
  assert.deepEqual(await ok.json(), { enabled: true });
  assert.equal(ok.headers.get("Cache-Control"), "no-store");
  const [url, init] = upstream.mock.calls[0].arguments as unknown as [URL, RequestInit];
  assert.equal(String(url), "http://backend:8000/api/v1/bot/power");
  assert.equal(new Headers(init.headers).get("X-Internal-Token"), "test-internal-token");
  assert.equal(init.body, '{"enabled":true}');

  const busy = await POST(request("POST", "run"), at("run"));
  assert.deepEqual([busy.status, await busy.json()], [409, { message: "이미 계산하고 있습니다." }]);
  const invalid = await POST(request("POST", "fills", same, "{}"), at("fills"));
  assert.deepEqual([invalid.status, await invalid.json()], [422, { message: "입력한 값이 정해진 범위를 벗어났습니다." }]);
  const broken = await GET(request("GET", ""), at(""));
  assert.deepEqual([broken.status, await broken.json()], [502, { message: "봇 정보를 불러올 수 없습니다." }]);
});

test("percent and ratio texts convert without floating point", () => {
  assert.deepEqual(["0.1000", "0.15", "0.075", "0.5"].map((v) => ratioToPercent(v as `${number}`)), ["10", "15", "7.5", "50"]);
  assert.deepEqual(["10", "7.5", "12.25", "5"].map((v) => percentToRatio(v, 5, 50)), ["0.10", "0.075", "0.1225", "0.05"]);
  for (const bad of ["", "4.9", "50.1", "1e1", "-10", "abc", "10.123"]) assert.equal(percentToRatio(bad, 5, 50), null);
  assert.deepEqual((["3.1400", "-0.5000", "0.0000", "-0.0010", "12"] as const).map(changeText), ["+3.14%", "-0.5%", "0%", "0%", "+12%"]);
  assert.deepEqual((["1.2", "-1.2", "-0.001"] as const).map(direction), ["gain", "loss", "flat"]);
});

test("the gauge runs from the stop line to the peak", () => {
  assert.deepEqual((["0.00", "-12.50", "-25.00", "-30.00"] as const).map((drawdown_pct) => gaugePosition({ drawdown_pct })), [100, 50, 0, 0]);
});

test("the headline names the most pressing thing first", () => {
  const status: Status = { worker_alive: true, problem: null, run: null, last_computed_at: null, next_run_at: null, can_run_now: false };
  const run = (state: "running" | "failed" | "done", stage: string | null, reason: string | null) => ({ ...status, run: { status: state, stage, reason, at: "" } });
  assert.equal(headline({ enabled: false, status }).tone, "off");
  assert.equal(headline({ enabled: false, status: { ...status, worker_alive: false } }).tone, "off");
  assert.match(headline({ enabled: true, status: { ...status, worker_alive: false } }).title, /꺼져/);
  assert.equal(headline({ enabled: true, status: { ...status, problem: "폴더가 없습니다" } }).detail, "폴더가 없습니다");
  assert.deepEqual([headline({ enabled: true, status: run("running", "자료 받는 중", null) })].map((h) => [h.tone, h.title]), [["busy", "자료 받는 중"]]);
  assert.equal(headline({ enabled: true, status: run("failed", null, "이유") }).detail, "이유");
  assert.equal(headline({ enabled: true, status: run("done", null, null) }).tone, "idle");
});

test("history is drawn as change from the first day", () => {
  const point = (day: string, equity: `${number}`, kospi: `${number}`, kodex: `${number}`) => ({ day, equity, kospi, kodex, missed: false });
  const series = relativeHistory([point("2026-12-01", "100000", "2000", "80000"), point("2026-12-02", "110000", "1900", "80000")]);
  assert.deepEqual(series.map((p) => [p.bot, p.kospi, p.kodex].map((v) => Math.round(v))), [[0, 0, 0], [10, -5, 0]]);
  assert.deepEqual(relativeHistory([]), []);
});

test("each signal has one plain name", () => {
  assert.deepEqual(signalName, { sell: "팔기", buy: "사기", hold: "들고 있기", skip: "못 삼" });
});

test("only bots B, C, E and S label their two kinds of holdings, and never KODEX 200", () => {
  assert.equal(partLabel("B", "long", "000010"), "오래 들기");
  assert.equal(partLabel("B", "quick", "000010"), "단타");
  assert.equal(partLabel("B", "long", "069500"), null);
  assert.equal(partLabel("Y", "long", "000010"), null);
  assert.equal(partLabel("C", "quick", "000010"), "단타");
  assert.equal(partLabel("E", "quick", "000010"), "단타");
  assert.deepEqual((["Y", "B", "C", "E", "S", "M", "P", "Q", "R", "T"] as const).map(followsMarket), [false, false, true, true, true, true, true, true, true, true]);
  assert.deepEqual([100_000, 1_000_000].map((cash) => perStockByMarket(cash, "E")), [[3_750, 8_750], [37_500, 87_500]]);
  assert.deepEqual(perStockByMarket(1_000_000, "S"), [45_000, 105_000]);
});

test("only a signal whose trading day is not over is called current", () => {
  const view = (state: Signals["state"], enabled = true) => ({
    enabled, day: state === "none" ? null : "2026-12-23",
    signals: { state, for_day: state === "none" ? null : "2026-12-24", settings_changed: false, cards: [] },
  });
  assert.deepEqual(signalNotice(view("now")), { current: true, title: null, detail: null });
  for (const state of ["none", "off", "old"] as const) assert.equal(signalNotice(view(state)).current, false);
  assert.match(signalNotice(view("none")).title!, /계산한 적이 없습니다/);
  assert.match(signalNotice(view("none", false)).detail!, /봇을 켜면/);
  assert.match(signalNotice(view("off", false)).title!, /꺼져/);
  assert.match(signalNotice(view("off", false)).detail!, /12월 23일 종가로 만든 지난 신호/);
  assert.match(signalNotice(view("old")).title!, /12월 24일 장이 끝나/);
});

test("a short record always comes with a warning", () => {
  assert.match(recordCaution({ count: 0, enough: false, needed: 20 }), /성적을 낼 수 없습니다/);
  assert.match(recordCaution({ count: 19, enough: false, needed: 20 }), /19건뿐이라 이 숫자는 믿기 어렵습니다/);
  assert.doesNotMatch(recordCaution({ count: 20, enough: true, needed: 20 }), /믿기 어렵/);
});
