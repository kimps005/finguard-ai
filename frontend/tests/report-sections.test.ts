import assert from "node:assert/strict";
import test from "node:test";
import { evidenceSummary, splitReport, splitTags } from "../lib/report-sections.ts";

const current = [
  "### 핵심 답변", "공급계약이 유력합니다. (판단) [NEWS-1]", "확신 정도: **보통**",
  "**판단이 바뀌는 조건**", "- 거래량이 줄면 판단이 바뀝니다. (판단) [P-1]",
  "### 판단 근거", "**확인된 사실**", "- 계약을 보도했습니다. [NEWS-1]",
  "**다른 가능성과 반대 근거**", "- 단기 과열일 수 있습니다. (판단) [P-1]",
  "**인용 자료**", "- [P-1] 현재가 · KIS · 2026-12-01\n- [NEWS-1](https://a.example/1) · 기사 · a.example · 2026-12-01 10:42",
].join("\n\n");

test("the answer keeps the conclusion, confidence and change conditions; the rest folds", () => {
  const { answer, evidence, count } = splitReport(current);
  assert.equal(answer, [
    "공급계약이 유력합니다. (판단) [NEWS-1]", "확신 정도: **보통**",
    "**판단이 바뀌는 조건**", "- 거래량이 줄면 판단이 바뀝니다. (판단) [P-1]",
  ].join("\n\n"));
  assert.ok(evidence.startsWith("**확인된 사실**") && evidence.includes("**인용 자료**"));
  assert.ok(!answer.includes("판단 근거") && !evidence.includes("핵심 답변"));
  assert.equal(count, 4);
  assert.equal(evidenceSummary(count), "근거 보기 (4개)");
});

test("an older report with facts above the evidence heading still folds them", () => {
  const older = [
    "### 핵심 답변", "결론입니다. [P-1]", "**확인된 사실**", "- 사실입니다. [P-1]",
    "**판단이 바뀌는 조건**", "- 조건입니다. [P-1]", "### 판단 근거", "- [P-1] 현재가",
  ].join("\n\n");
  const { answer, evidence, count } = splitReport(older);
  assert.equal(answer, "결론입니다. [P-1]\n\n**판단이 바뀌는 조건**\n\n- 조건입니다. [P-1]");
  // The source list gets a label so it does not run on as part of the moved facts.
  assert.equal(evidence, "**확인된 사실**\n\n- 사실입니다. [P-1]\n\n**인용 자료**\n\n- [P-1] 현재가");
  assert.equal(count, 2);
});

test("the local diagnosis report folds its evidence list", () => {
  const report = "### 핵심 답변\n\n**한온시스템** 보유 판단입니다.\n\n### 판단 근거\n\n- 한온시스템 2주 가격 카드 · 보유";
  assert.deepEqual(splitReport(report), {
    answer: "**한온시스템** 보유 판단입니다.", evidence: "- 한온시스템 2주 가격 카드 · 보유", count: 1,
  });
});

test("a report without headings stays whole and has nothing to fold", () => {
  assert.deepEqual(splitReport("LLM 장애로 로컬 결과만 보여 줍니다.\n\n- 점수 80"),
    { answer: "LLM 장애로 로컬 결과만 보여 줍니다.\n\n- 점수 80", evidence: "", count: 0 });
});

test("model-written evidence heading variants still split", () => {
  for (const heading of ["**근거**", "## 1. 출처:", "### 인용 공시"]) {
    const { answer, evidence } = splitReport(`**핵심 답변**\n결론입니다.\n\n${heading}\n\n- 공시`);
    assert.equal(answer, "결론입니다.");
    assert.equal(evidence, "- 공시");
  }
  assert.equal(evidenceSummary(0), "근거 보기");
});

test("evidence tags are split out for badges without changing the text", () => {
  const text = "계약이 유력합니다. (판단) [NEWS-1] [DOC-12] 그리고 [P-3]";
  const parts = splitTags(text);
  assert.equal(parts.map((part) => part.text).join(""), text);
  assert.deepEqual(parts.filter((part) => part.tag).map((part) => part.text), ["[NEWS-1]", "[DOC-12]", "[P-3]"]);
  assert.deepEqual(splitTags("[X-1] 태그 아님"), [{ text: "[X-1] 태그 아님", tag: false }]);
});
