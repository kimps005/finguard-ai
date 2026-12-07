import type { Status } from "./chat-stream";

/** Everything the diagnosis panel shows for one question, from submission to the done event. */
export interface AnalysisRun {
  running: boolean;
  elapsed: number | null;
  statuses: Record<string, Status>;
  report: string;
  warnings: string[];
  error: string;
}

export type AnalysisAction =
  | { type: "start" }
  | { type: "status"; status: Status }
  | { type: "token"; text: string }
  | { type: "done"; report: string; warnings: string[]; elapsed: number }
  | { type: "fail"; message: string }
  | { type: "finish" }
  | { type: "reset" };

export const idleRun: AnalysisRun = {
  running: false, elapsed: null, statuses: {}, report: "", warnings: [], error: "",
};

export function analysisReducer(state: AnalysisRun, action: AnalysisAction): AnalysisRun {
  switch (action.type) {
    case "start":
      return { ...idleRun, running: true };
    case "status": {
      const { status } = action;
      // The router has one task; workers are keyed per task so parallel stocks stay separate.
      const key = status.node === "router_node" ? status.node : status.task_id ?? status.node;
      // Re-insert the key so the latest update sorts last; keep metadata a later phase omits.
      const { [key]: previous, ...rest } = state.statuses;
      return { ...state, statuses: { ...rest, [key]: { ...previous, ...status } } };
    }
    case "token":
      return { ...state, report: state.report + action.text };
    case "done":
      return { ...state, report: action.report, warnings: action.warnings, elapsed: action.elapsed };
    case "fail":
      return { ...state, error: action.message };
    case "finish":
      return { ...state, running: false };
    case "reset":
      return idleRun;
  }
}

/**
 * One question and its answer in the diagnosis conversation.
 * The question is kept verbatim so a later version can send recent turns as history.
 */
export interface Turn extends AnalysisRun {
  id: number;
  question: string;
}

export type ConversationAction =
  | { type: "ask"; id: number; question: string }
  | { type: "turn"; id: number; action: Exclude<AnalysisAction, { type: "start" | "reset" }> }
  | { type: "clear" };

export function conversationReducer(turns: Turn[], action: ConversationAction): Turn[] {
  switch (action.type) {
    case "ask":
      return [...turns, { ...analysisReducer(idleRun, { type: "start" }), id: action.id, question: action.question }];
    case "turn": {
      // Stream events only reach the latest turn, and only while it is still running.
      const last = turns.at(-1);
      if (!last || last.id !== action.id || !last.running) return turns;
      return [...turns.slice(0, -1), { ...last, ...analysisReducer(last, action.action) }];
    }
    case "clear":
      return turns.length === 0 ? turns : [];
  }
}
