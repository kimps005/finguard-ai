import type { DecimalString } from "./chat-stream.ts";

export type Mode = "virtual" | "manual";
export type Side = "buy" | "sell" | "skip";
export type Excluded = { code: string; name: string };

export type Tuning = {
  per_stock: DecimalString;
  stop_loss: DecimalString;
  cash_level: number;
  use_kodex: boolean;
  excluded: Excluded[];
};

export type Holding = {
  stock_code: string; name: string; quantity: number; bought_on: string; buy_price: DecimalString;
  price: DecimalString | null; value: DecimalString; return_pct: DecimalString | null; weight_pct: DecimalString;
  stop_price: DecimalString; top_pct: DecimalString | null; held_days: number | null;
  sell_reason: string | null; note: string | null;
};

export type Action = {
  id: number; side: Side; stock_code: string; name: string; quantity: number | null; price: DecimalString | null; reason: string;
};

export type Trade = {
  day: string; side: "buy" | "sell"; stock_code: string; name: string; quantity: number; price: DecimalString;
  return_pct: DecimalString | null; reason: string;
};

export type Fill = {
  id: number; trade_date: string; side: "buy" | "sell"; stock_code: string; name: string; quantity: number;
  price: DecimalString; fee: DecimalString;
};

export type HistoryPoint = { day: string; equity: DecimalString; kospi: DecimalString; kodex: DecimalString; missed: boolean };

export type Summary = {
  equity: DecimalString; return_pct: DecimalString; kospi_return_pct: DecimalString | null; kodex_return_pct: DecimalString | null;
  peak: DecimalString; drawdown_pct: DecimalString; stop_equity: DecimalString; to_stop: DecimalString; killed_on: string | null;
  cash: DecimalString; cash_pct: DecimalString; stock_value: DecimalString; stock_pct: DecimalString;
  kodex_value: DecimalString; kodex_pct: DecimalString; kodex_quantity: number; invest_limit_pct: DecimalString | null;
};

export type RunState = "requested" | "running" | "done" | "nothing" | "failed" | "cancelled";

export type Status = {
  worker_alive: boolean;
  problem: string | null;
  run: { status: RunState; stage: string | null; reason: string | null; at: string } | null;
  last_computed_at: string | null;
  next_run_at: string | null;
  can_run_now: boolean;
};

export type BotView = {
  enabled: boolean;
  mode: Mode;
  settings: Tuning & { start_cash: Record<Mode, DecimalString> };
  defaults: Tuning;
  is_default: boolean;
  started_at: string;
  status: Status;
  day: string | null;
  summary: Summary | null;
  holdings: Holding[];
  actions: Action[];
  trades: Trade[];
  fills: Fill[];
  history: HistoryPoint[];
};

export const SMALL_START = 300_000;

const whole = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 0 });
export const wonText = (value: DecimalString): string => `${whole.format(value)}원`;

/** "3.1400" -> "+3.14%". 문자열을 그대로 다듬어 부동소수점을 거치지 않는다. */
export function changeText(value: DecimalString): string {
  const text = plainPercent(value.replace(/^[-+]/, "") as DecimalString);
  if (!/[1-9]/.test(text)) return "0%";
  return `${value.startsWith("-") ? "-" : "+"}${text}`;
}

export function plainPercent(value: DecimalString): string {
  const [integer, fraction = ""] = value.split(".");
  const kept = fraction.slice(0, 2).replace(/0+$/, "");
  return `${integer}${kept ? `.${kept}` : ""}%`;
}

export function direction(value: DecimalString): "gain" | "loss" | "flat" {
  if (changeText(value) === "0%") return "flat";
  return value.startsWith("-") ? "loss" : "gain";
}

/** "0.15" -> "15", "0.075" -> "7.5". 설정은 비율로 저장하고 화면에는 퍼센트로 적는다. */
export function ratioToPercent(ratio: DecimalString): string {
  const [integer, fraction = ""] = ratio.split(".");
  const digits = fraction.padEnd(2, "0");
  const head = String(Number(integer + digits.slice(0, 2)));
  const tail = digits.slice(2).replace(/0+$/, "");
  return tail ? `${head}.${tail}` : head;
}

/** "7.5" -> "0.075". 범위를 벗어나거나 숫자가 아니면 null. */
export function percentToRatio(text: string, min: number, max: number): DecimalString | null {
  const match = /^(\d{1,3})(?:\.(\d{1,2}))?$/.exec(text.trim());
  if (!match || Number(text) < min || Number(text) > max) return null;
  const digits = match[1].padStart(3, "0");
  return `${Number(digits.slice(0, 1))}.${digits.slice(1)}${match[2] ?? ""}` as DecimalString;
}

export type Headline = { tone: "off" | "idle" | "busy" | "error"; title: string; detail: string | null };

/** 맨 위 한 줄: 지금 무엇을 하고 있는지, 문제가 있으면 무엇을 해야 하는지. */
export function headline(view: Pick<BotView, "enabled" | "status">): Headline {
  const { enabled, status } = view;
  const run = status.run;
  if (enabled && !status.worker_alive) {
    return { tone: "error", title: "계산 프로그램이 꺼져 있습니다",
             detail: "scripts/dev.py로 사이트를 켜면 함께 켜집니다. 잠시 뒤에도 그대로면 다시 켜 주세요." };
  }
  if (enabled && status.problem) return { tone: "error", title: "엔진을 찾을 수 없습니다", detail: status.problem };
  if (!enabled) return { tone: "off", title: "봇이 꺼져 있습니다", detail: "켜면 거래일 저녁마다 한 번 계산합니다." };
  if (run?.status === "requested") return { tone: "busy", title: "곧 계산을 시작합니다", detail: null };
  if (run?.status === "running") {
    return { tone: "busy", title: run.stage ?? "계산 중", detail: "자료를 새로 받으면 20분쯤 걸립니다. 화면을 닫아도 계속합니다." };
  }
  if (run?.status === "failed") return { tone: "error", title: "계산하지 못했습니다", detail: run.reason };
  return { tone: "idle", title: "다음 계산을 기다립니다", detail: run?.status === "nothing" ? run.reason : null };
}

/** 고점(100)과 정지선(75) 사이에서 지금 평가액이 놓인 자리(0~100%). */
export function gaugePosition(summary: Pick<Summary, "drawdown_pct">): number {
  return Math.min(100, Math.max(0, 100 + Number(summary.drawdown_pct) * 4));
}

export type Series = { day: string; bot: number; kospi: number; kodex: number }[];

/** 그래프용: 시작한 날을 0%로 놓은 변화율. 좌표로만 쓰고 글자로 적는 값은 백엔드 문자열을 쓴다. */
export function relativeHistory(history: HistoryPoint[]): Series {
  const first = history[0];
  if (!first) return [];
  const change = (value: string, base: string) => (Number(value) / Number(base) - 1) * 100;
  return history.map((point) => ({
    day: point.day, bot: change(point.equity, first.equity),
    kospi: change(point.kospi, first.kospi), kodex: change(point.kodex, first.kodex),
  }));
}
