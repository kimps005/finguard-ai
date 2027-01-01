import type { DecimalString } from "./chat-stream.ts";

export type Mode = "virtual" | "manual";
/** Y: 오래 드는 봇. B: Y에 지정가 매수를 얹고 단타를 함께 하는 봇(가상 계좌만). */
export type Algorithm = "Y" | "B" | "C" | "E" | "S" | "M" | "P" | "Q" | "R" | "T";
/** long: 오래 드는 몫, quick: 지정가로 사서 5거래일 뒤 파는 단타 몫. 한 종목이 양쪽에 있을 수 있다. */
export type Part = "long" | "quick";
export type Excluded = { code: string; name: string };

export type Tuning = {
  per_stock: DecimalString;
  stop_loss: DecimalString;
  cash_level: number;
  use_kodex: boolean;
  excluded: Excluded[];
};

export type Signal = "sell" | "buy" | "hold" | "skip";

/** KODEX 200은 수량, 평가액, 비중만 있고 나머지는 null이다. */
export type SignalHolding = {
  quantity: number; bought_on: string | null; buy_price: DecimalString | null; price: DecimalString | null; value: DecimalString;
  return_pct: DecimalString | null; weight_pct: DecimalString; stop_price: DecimalString | null; top_pct: DecimalString | null;
  held_days: number | null; note: string | null; to_stop: DecimalString | null; to_stop_pct: DecimalString | null;
};

export type SignalCard = {
  signal: Signal; stock_code: string; part: Part; name: string; quantity: number | null; price: DecimalString | null;
  limit_price: DecimalString | null;
  why: string[]; exit: string | null; can_log_buy: boolean; holding: SignalHolding | null;
};

export type Signals = {
  state: "none" | "off" | "old" | "now";
  for_day: string | null;
  settings_changed: boolean;
  cards: SignalCard[];
};

export type RecordExtreme = { name: string; return_pct: DecimalString; sold_on: string };
export type FinishedTrade = {
  bought_on: string | null; sold_on: string; quantity: number; buy_price: DecimalString | null; sell_price: DecimalString;
  return_pct: DecimalString; profit: DecimalString | null; reason: string | null;
};
type RecordSum = { count: number; wins: number; win_pct: DecimalString | null; average_pct: DecimalString | null };
export type TradeRecord = RecordSum & {
  enough: boolean; needed: number; best: RecordExtreme | null; worst: RecordExtreme | null;
  stocks: (RecordSum & { stock_code: string; part: Part; name: string; trades: FinishedTrade[] })[];
};

export type Trade = {
  day: string; side: "buy" | "sell"; stock_code: string; part: Part; name: string; quantity: number; price: DecimalString;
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
  settings: Tuning & { start_cash: Record<Mode, DecimalString>; algorithm: Record<Mode, Algorithm> };
  defaults: Tuning;
  is_default: boolean;
  started_at: string;
  status: Status;
  day: string | null;
  summary: Summary | null;
  signals: Signals;
  record: TradeRecord;
  trades: Trade[];
  fills: Fill[];
  history: HistoryPoint[];
};

export const SMALL_START = 300_000;

const whole = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 0 });
export const wonText = (value: DecimalString): string => `${whole.format(value)}원`;

/** "2026-12-04" -> "12월 4일" */
export const dayText = (day: string): string => `${Number(day.slice(5, 7))}월 ${Number(day.slice(8, 10))}일`;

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
    return { tone: "busy", title: run.stage ?? "계산 중", detail: "자료를 새로 받으면 15분쯤 걸립니다. 화면을 닫아도 계속합니다." };
  }
  if (run?.status === "failed") return { tone: "error", title: "계산하지 못했습니다", detail: run.reason };
  return { tone: "idle", title: "다음 계산을 기다립니다", detail: run?.status === "nothing" ? run.reason : null };
}

export const signalName: Record<Signal, string> = { sell: "팔기", buy: "사기", hold: "들고 있기", skip: "못 삼" };

export const partName: Record<Part, string> = { long: "오래 들기", quick: "단타" };

/** 오래 들기와 단타를 함께 하고, 값을 바꿀 수 없는 봇. */
export const isMixed = (algorithm: Algorithm): boolean => algorithm !== "Y";

/** 봇 B, C, E, S에서만 붙이는 표시. Y는 모두 오래 드는 종목이고, KODEX 200은 남는 돈을 넣어 두는 곳이라 붙이지 않는다. */
export function partLabel(algorithm: Algorithm, part: Part, code: string): string | null {
  return isMixed(algorithm) && code !== "069500" ? partName[part] : null;
}

/** 투자 한도를 정하는 고점이 서서히 내려오고, 시장에 따라 두 쪽의 몫을 바꾸는 봇. */
export const followsMarket = (algorithm: Algorithm): boolean => ["C", "E", "S", "M", "P", "Q", "R", "T"].includes(algorithm);

/** 봇 C와 E가 비중이 작은 쪽의 한 종목에 쓰는 돈(평가액의 3.75%)과 큰 쪽의 한 종목에 쓰는 돈(8.75%). 봇 S가 오래 들 종목에 쓰는 돈은 그 1.2배(4.5%와 10.5%)다. */
export function perStockByMarket(startCash: number, algorithm: Algorithm): [number, number] {
  return algorithm === "S" ? [Math.floor(startCash * 9 / 200), Math.floor(startCash * 21 / 200)] : [Math.floor(startCash * 3 / 80), Math.floor(startCash * 7 / 80)];
}

export type Notice = { current: boolean; title: string | null; detail: string | null };

/** 이 신호를 오늘의 할 일로 봐도 되는지. 아니면 왜 아닌지 말한다. */
export function signalNotice({ enabled, day, signals }: Pick<BotView, "enabled" | "day" | "signals">): Notice {
  if (signals.state === "now") return { current: true, title: null, detail: null };
  if (signals.state === "none" || !day || !signals.for_day) {
    return { current: false, title: "아직 계산한 적이 없습니다.",
             detail: enabled ? "거래일 저녁에 첫 신호를 만듭니다." : "봇을 켜면 거래일 저녁에 첫 신호를 만듭니다." };
  }
  const made = `아래는 ${dayText(day)} 종가로 만든 지난 신호이니 이대로 사고팔지 마세요.`;
  return signals.state === "off"
    ? { current: false, title: "봇이 꺼져 있어 지금 신호가 없습니다.", detail: made }
    : { current: false, title: `${dayText(signals.for_day)} 장이 끝나 이 신호는 지났습니다.`, detail: `${made} 다음 계산이 끝나면 새 신호로 바뀝니다.` };
}

/** 성적 위에 늘 적는 말: 몇 건뿐인지, 무엇을 센 것인지. */
export function recordCaution({ count, enough, needed }: Pick<TradeRecord, "count" | "enough" | "needed">): string {
  if (count === 0) return "아직 끝난 매매가 없어 성적을 낼 수 없습니다. 산 종목을 모두 판 뒤부터 셉니다.";
  if (!enough) return `끝난 매매가 ${count}건뿐이라 이 숫자는 믿기 어렵습니다. 적어도 ${needed}건은 쌓인 뒤에 보세요.`;
  return "이 계좌에 기록된 매매만 셌습니다. 앞으로도 이만큼 번다는 뜻은 아닙니다.";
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
