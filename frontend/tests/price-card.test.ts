import assert from "node:assert/strict";
import test from "node:test";
import { cacheableCard, cardWarnings, ladderRows, priceFacts, rangeNote, sourceBadge, verdictView } from "../app/price-card-rows.ts";
import type { DecimalString, StockPriceBand } from "../lib/chat-stream.ts";

type Source = "ai" | "local";
const level = (price: DecimalString, source: Source) => ({ price, reason: "근거", current_pct: "1.5" as DecimalString, source, basis: ["P-1"] });
const band = (sources: [Source, Source, Source] = ["ai", "ai", "ai"]): StockPriceBand => ({
  stock_code: "005930", name: "삼성전자", current_price: "70000", change_pct: "0.5", position_pct: "50",
  indicative: false, ma20: null, recent_range: null, flow: null, disclosures: [],
  horizon_sessions: 10, summary: "", risks: [], news: [], facts: [], ai_status: "ai", warnings: [],
  levels: { buy_zone: level("66000", sources[0]), sell_zone: level("73000", sources[1]), peak_limit: level("76000", sources[2]) },
});

test("rows use the fixed four labels in descending price order", () => {
  const rows = ladderRows(band());
  assert.deepEqual(rows.map((row) => row.label), ["2주 상단", "단기 고점", "현재가", "단기 저점"]);
  assert.deepEqual(rows.map((row) => row.price), ["76000", "73000", "70000", "66000"]);
  assert.equal(rows[1].hint, "차익 실현 검토");
  assert.equal(rows[2].hint, "분석 시점");
  assert.equal(rows[3].hint, "매수 검토");
});

test("rows re-sort when levels cross the current price", () => {
  const crossed = band();
  crossed.levels.buy_zone.price = "71000";
  assert.deepEqual(ladderRows(crossed).map((row) => row.label), ["2주 상단", "단기 고점", "단기 저점", "현재가"]);
});

test("badge text maps the source and the current row has none", () => {
  const rows = ladderRows(band(["local", "ai", "local"]));
  assert.deepEqual(rows.map((row) => row.source), ["local", "ai", undefined, "local"]);
  assert.equal(sourceBadge("ai"), "AI");
  assert.equal(sourceBadge("local"), "기본 계산");
});

test("a local card shows the basic-calculation badge on every level", () => {
  const rows = ladderRows({ ...band(["local", "local", "local"]), ai_status: "local" });
  assert.deepEqual(rows.filter((row) => row.key !== "current").map((row) => sourceBadge(row.source!)),
    ["기본 계산", "기본 계산", "기본 계산"]);
});

test("price facts drop the share-count flow facts and keep their ids", () => {
  const facts = [
    { id: "P-1", label: "20일 이동평균", value: "69000" as DecimalString, upper: null, session: null },
    { id: "P-2", label: "외국인 5일 순매수", value: "120000" as DecimalString, upper: null, session: null },
    { id: "P-3", label: "기관 5일 순매수", value: "-5000" as DecimalString, upper: null, session: null },
    { id: "P-4", label: "최근 저점", value: "66000" as DecimalString, upper: "66500" as DecimalString, session: "2026-11-20" },
  ];
  const rows = priceFacts({ ...band(), facts });
  assert.deepEqual(rows.map((fact) => fact.id), ["P-1", "P-4"]);
});

const RISK = "펀더멘털 위험(오버행 희석률 12.5%)이 큰 종목이라 매수 검토가는 기술적 참고선일 뿐입니다.";
const UNKNOWN = "실적·오버행 점수를 확인하지 못했습니다. 매수 검토가는 가격 흐름만 반영했으며 펀더멘털 위험이 없다는 뜻은 아닙니다.";

test("a zero fundamental score puts the warning on the buy row only, without repeating it below", () => {
  const risky = band();
  risky.levels.buy_zone = { ...risky.levels.buy_zone, warning: RISK };
  risky.warnings = ["AI 분석을 사용할 수 없어 기본 계산을 사용했습니다.", RISK];
  risky.fundamental = { status: "risk", message: RISK };
  const rows = ladderRows(risky);
  assert.deepEqual(rows.find((row) => row.key === "buy")?.notice, { tone: "risk", text: RISK });
  assert.ok(rows.filter((row) => row.key !== "buy").every((row) => row.notice === null));
  assert.deepEqual(cardWarnings(risky), ["AI 분석을 사용할 수 없어 기본 계산을 사용했습니다."]);
  assert.equal(rows.find((row) => row.key === "buy")?.price, "66000");
});

test("an unchecked score is shown as unknown, and a pending one as checking", () => {
  const unknown = { ...band(), fundamental: { status: "unknown" as const, message: UNKNOWN } };
  assert.deepEqual(ladderRows(unknown).find((row) => row.key === "buy")?.notice, { tone: "unknown", text: UNKNOWN });
  const pending = { ...band(), fundamental: { status: "pending" as const, message: "실적·오버행 점수를 확인하고 있습니다." } };
  assert.deepEqual(ladderRows(pending).find((row) => row.key === "buy")?.notice,
    { tone: "pending", text: "실적·오버행 점수를 확인하고 있습니다." });
});

test("clear, ETF and older cards show no notice", () => {
  for (const fundamental of [{ status: "clear" as const, message: null },
    { status: "not_applicable" as const, message: null }, undefined]) {
    assert.ok(ladderRows({ ...band(), fundamental }).every((row) => row.notice === null));
  }
});

test("verdict view maps buy blue, hold gray and sell red with its source badge", () => {
  const card = band();
  card.verdict = { verdict: "매수", reason: "[P-1] 매수가 부근입니다.", source: "ai" };
  assert.deepEqual(verdictView(card), { label: "매수", tone: "buy", reason: "[P-1] 매수가 부근입니다.", badge: "AI" });
  card.verdict = { verdict: "관망", reason: "현재가가 매수가와 매도가 사이입니다.", source: "local" };
  assert.deepEqual(verdictView(card), { label: "관망", tone: "hold", reason: "현재가가 매수가와 매도가 사이입니다.", badge: "기본 계산" });
  card.verdict = { verdict: "매도", reason: "", source: "local" };
  assert.equal(verdictView(card)?.tone, "sell");
});

test("a card cached before verdicts, or with an unknown word, shows no verdict", () => {
  assert.equal(verdictView(band()), null);
  const odd = band();
  odd.verdict = { verdict: "강력매수" as never, reason: "", source: "ai" };
  assert.equal(verdictView(odd), null);
});

test("the range note tells a failed daily-bar lookup from too few bars", () => {
  assert.equal(rangeNote({ indicative: true, range_status: "unavailable" }), "시세(일봉) 조회에 실패해 현재가 기준 참고 가격입니다. 잠시 후 다시 분석해 주세요.");
  assert.equal(rangeNote({ indicative: true, range_status: "insufficient" }), "변동폭 자료가 부족해 현재가 기준 참고 가격입니다.");
  // Cards cached before range_status existed keep the old note.
  assert.equal(rangeNote({ indicative: true }), "변동폭 자료가 부족해 현재가 기준 참고 가격입니다.");
  assert.equal(rangeNote({ indicative: false, range_status: "ok" }), null);
});

test("a card built without daily bars is never cached in the browser", () => {
  assert.equal(cacheableCard({ range_status: "unavailable" }), false);
  assert.equal(cacheableCard({ range_status: "insufficient" }), true);
  assert.equal(cacheableCard({ range_status: "ok" }), true);
  assert.equal(cacheableCard({}), true);
});
