import type { Diagnosis } from "./chat-stream.ts";

/** The server accepts at most this many previous turns. */
export const MAX_TURNS = 3;

export interface Turn {
  user_query: string;
  intent_type: Diagnosis["intent_type"];
  target_codes: string[];
}

/** The stocks this answer was about; a follow-up that named none keeps the previous turn's. */
export function turnCodes(done: Diagnosis, previous?: Turn): string[] {
  const simulated = done.simulation_result?.stock_code;
  if (typeof simulated === "string") return [simulated];
  const codes = new Set<string>();
  for (const result of done.verified_stock_results) {
    const code = (result as { stock_code?: unknown } | null)?.stock_code;
    if (typeof code === "string") codes.add(code);
  }
  if (codes.size) return [...codes].slice(0, 3);
  return done.followup ? previous?.target_codes ?? [] : [];
}

export function nextHistory(history: Turn[], question: string, done: Diagnosis): Turn[] {
  const turn: Turn = {
    user_query: question,
    intent_type: done.intent_type,
    target_codes: turnCodes(done, history[history.length - 1]),
  };
  return done.followup ? [...history, turn].slice(-MAX_TURNS) : [turn];
}
