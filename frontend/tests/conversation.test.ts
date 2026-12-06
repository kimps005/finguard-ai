import assert from "node:assert/strict";
import test from "node:test";
import type { Diagnosis } from "../lib/chat-stream.ts";
import { MAX_TURNS, nextHistory, type Turn } from "../lib/conversation.ts";

function done(overrides: Partial<Diagnosis>): Diagnosis {
  return {
    ok: true, intent_type: "deep_diagnosis", followup: false, quant_scorecards: {}, macro_context: null,
    simulation_result: null, verified_stock_results: [], guardrail_warnings: [], final_report: "",
    account_summary: { total_value: "0", cash_deposit: null, cash_weight: null }, holdings: [],
    ...overrides,
  };
}

test("the first successful turn is recorded with the simulated stock", () => {
  const history = nextHistory([], "한온시스템 20% 추매하면?",
    done({ intent_type: "simulation", simulation_result: { stock_code: "018880" } }));
  assert.deepEqual(history, [{ user_query: "한온시스템 20% 추매하면?", intent_type: "simulation", target_codes: ["018880"] }]);
});

test("follow-up turns keep only the latest MAX_TURNS", () => {
  let history: Turn[] = [];
  for (let n = 1; n <= 4; n += 1) history = nextHistory(history, `질문 ${n}`, done({ followup: true }));
  assert.equal(history.length, MAX_TURNS);
  assert.deepEqual(history.map((turn) => turn.user_query), ["질문 2", "질문 3", "질문 4"]);
});

test("a turn that is not a follow-up drops the earlier history", () => {
  const old: Turn[] = [{ user_query: "이전", intent_type: "deep_diagnosis", target_codes: ["005930"] }];
  const history = nextHistory(old, "새 주제", done({ followup: false }));
  assert.deepEqual(history.map((turn) => turn.user_query), ["새 주제"]);
});

test("a follow-up lookup without stocks inherits the previous target codes", () => {
  const old: Turn[] = [{ user_query: "한온시스템 20%?", intent_type: "simulation", target_codes: ["018880"] }];
  const history = nextHistory(old, "잔고는?", done({ intent_type: "fast_lookup", followup: true }));
  assert.deepEqual(history[1].target_codes, ["018880"]);
});

test("verified stock results supply up to three unique codes", () => {
  const stocks = ["1", "1", "2", "3", "4"].map((n) => ({ stock_code: `00000${n}` }));
  const history = nextHistory([], "전체 진단", done({ verified_stock_results: stocks }));
  assert.deepEqual(history[0].target_codes, ["000001", "000002", "000003"]);
});
