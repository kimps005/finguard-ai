import assert from "node:assert/strict";
import test from "node:test";
import {
  analysisReducer, conversationReducer, idleRun, type AnalysisAction, type ConversationAction, type Turn,
} from "../lib/analysis-run.ts";

const run = (actions: AnalysisAction[], state = idleRun) => actions.reduce(analysisReducer, state);
const talk = (actions: ConversationAction[], state: Turn[] = []) => actions.reduce(conversationReducer, state);

test("a new question clears the previous run but keeps nothing stale", () => {
  const previous = run([{ type: "start" }, { type: "token", text: "이전" }, { type: "fail", message: "오류" },
    { type: "done", report: "이전 리포트", warnings: ["경고"], elapsed: 1200 }]);
  assert.deepEqual(analysisReducer(previous, { type: "start" }), { ...idleRun, running: true });
});

test("statuses merge per task, move the latest update last, and keep earlier metadata", () => {
  const state = run([
    { type: "start" },
    { type: "status", status: { node: "router_node", phase: "started" } },
    { type: "status", status: { node: "stock_worker", phase: "started", task_id: "a", stock_code: "005930" } },
    { type: "status", status: { node: "stock_worker", phase: "started", task_id: "b" } },
    { type: "status", status: { node: "router_node", phase: "completed", task_id: "router-run" } },
    { type: "status", status: { node: "stock_worker", phase: "completed", task_id: "a" } },
  ]);
  assert.deepEqual(Object.keys(state.statuses), ["b", "router_node", "a"]);
  assert.deepEqual(state.statuses.a, { node: "stock_worker", phase: "completed", task_id: "a", stock_code: "005930" });
  assert.equal(state.statuses.router_node.phase, "completed");
});

test("tokens stream into the report until done replaces it with the final text", () => {
  const streaming = run([{ type: "start" }, { type: "token", text: "총 " }, { type: "token", text: "평가액" }]);
  assert.equal(streaming.report, "총 평가액");
  const done = run([{ type: "done", report: "최종", warnings: ["참고"], elapsed: 900 }, { type: "finish" }], streaming);
  assert.deepEqual([done.report, done.warnings, done.elapsed, done.running], ["최종", ["참고"], 900, false]);
});

test("reset returns to the idle panel", () => {
  assert.equal(run([{ type: "start" }, { type: "reset" }]), idleRun);
});

test("a follow-up question keeps earlier answers and starts its own running turn", () => {
  const turns = talk([
    { type: "ask", id: 1, question: "  첫 질문\n둘째 줄 " },
    { type: "turn", id: 1, action: { type: "token", text: "첫 답" } },
    { type: "turn", id: 1, action: { type: "done", report: "첫 답변", warnings: [], elapsed: 700 } },
    { type: "turn", id: 1, action: { type: "finish" } },
    { type: "ask", id: 2, question: "추가 질문" },
    { type: "turn", id: 2, action: { type: "token", text: "둘째" } },
  ]);
  assert.deepEqual(turns.map(({ id, question, report, running }) => [id, question, report, running]),
    [[1, "  첫 질문\n둘째 줄 ", "첫 답변", false], [2, "추가 질문", "둘째", true]]);
});

test("stream events for a finished or replaced turn are ignored", () => {
  const finished = talk([
    { type: "ask", id: 1, question: "질문" },
    { type: "turn", id: 1, action: { type: "fail", message: "연결이 끊겼습니다." } },
    { type: "turn", id: 1, action: { type: "finish" } },
  ]);
  assert.equal(finished[0].error, "연결이 끊겼습니다.");
  assert.equal(conversationReducer(finished, { type: "turn", id: 1, action: { type: "token", text: "늦은 토큰" } }), finished);
  const next = talk([{ type: "ask", id: 2, question: "다음" }], finished);
  assert.equal(conversationReducer(next, { type: "turn", id: 1, action: { type: "token", text: "x" } }), next);
});

test("clear empties the conversation", () => {
  assert.deepEqual(talk([{ type: "ask", id: 1, question: "질문" }, { type: "clear" }]), []);
});
