import type { DecimalString, PriceSource, StockPriceBand, Verdict } from "../lib/chat-stream.ts";

export interface LevelNotice {
  /** risk: a zero earnings or overhang score. unknown: the scores could not be checked. pending: still checking. */
  tone: "risk" | "unknown" | "pending";
  text: string;
}

export interface LadderRow {
  key: "ceiling" | "sell" | "current" | "buy";
  label: string;
  hint: string;
  price: DecimalString;
  pct: DecimalString | null;
  reason: string;
  /** Undefined for the current-price row, which has no badge. */
  source: PriceSource | undefined;
  /** The fundamental note shown right under the buy price; null on every other row. */
  notice: LevelNotice | null;
}

/** The buy level's fundamental note. Clear and ETF cards have none, so "no note" never claims safety. */
export function buyNotice(band: StockPriceBand): LevelNotice | null {
  const fundamental = band.fundamental;
  if (!fundamental || fundamental.message === null) return null;
  return { tone: fundamental.status, text: fundamental.message };
}

/** Card-level notes, without the fundamental warning already shown beside the buy price. */
export function cardWarnings(band: StockPriceBand): string[] {
  const shown = buyNotice(band)?.text;
  return band.warnings.filter((warning) => warning !== shown);
}

/** Why the levels sit on an assumed ±5% range: a failed daily-bar lookup, or too few bars. Null for a real range. */
export function rangeNote(band: Pick<StockPriceBand, "indicative" | "range_status">): string | null {
  if (band.range_status === "unavailable") return "시세(일봉) 조회에 실패해 현재가 기준 참고 가격입니다. 잠시 후 다시 분석해 주세요.";
  return band.indicative ? "변동폭 자료가 부족해 현재가 기준 참고 가격입니다." : null;
}

/** A card built without daily bars is shown but never cached, so the next selection asks the server again. */
export const cacheableCard = (band: Pick<StockPriceBand, "range_status">) => band.range_status !== "unavailable";

export const sourceBadge = (source: PriceSource) => (source === "ai" ? "AI" : "기본 계산");

export interface VerdictView {
  label: Verdict;
  /** buy is blue, hold gray and sell red, like the buy and sell levels on the ladder. */
  tone: "buy" | "hold" | "sell";
  reason: string;
  badge: string;
}

const VERDICT_TONES: Record<Verdict, VerdictView["tone"]> = { 매수: "buy", 관망: "hold", 매도: "sell" };

/** The verdict banner above the ladder; null on a card cached before verdicts or with an unknown word. */
export function verdictView(band: StockPriceBand): VerdictView | null {
  const verdict = band.verdict;
  if (!verdict || !(verdict.verdict in VERDICT_TONES)) return null;
  return { label: verdict.verdict, tone: VERDICT_TONES[verdict.verdict], reason: verdict.reason, badge: sourceBadge(verdict.source) };
}

/** Four ladder rows, highest price first. Number() only orders rows; displayed values stay decimal strings. */
export function ladderRows(band: StockPriceBand): LadderRow[] {
  const { buy_zone: buy, sell_zone: sell, peak_limit: ceiling } = band.levels;
  const rows: LadderRow[] = [
    { key: "ceiling", label: "2주 상단", hint: "단기적으로 넘기 어려운 가격", price: ceiling.price, pct: ceiling.current_pct, reason: ceiling.reason, source: ceiling.source, notice: null },
    { key: "sell", label: "단기 고점", hint: "차익 실현 검토", price: sell.price, pct: sell.current_pct, reason: sell.reason, source: sell.source, notice: null },
    { key: "current", label: "현재가", hint: "분석 시점", price: band.current_price, pct: null, reason: "", source: undefined, notice: null },
    { key: "buy", label: "단기 저점", hint: "매수 검토", price: buy.price, pct: buy.current_pct, reason: buy.reason, source: buy.source, notice: buyNotice(band) },
  ];
  return rows.sort((left, right) => Number(right.price) - Number(left.price));
}

/** Flow facts are share counts and already shown as 주 above, so the 원 price-fact list skips them. */
const SHARE_FACT_LABELS = new Set(["외국인 5일 순매수", "기관 5일 순매수"]);

export function priceFacts(band: StockPriceBand): StockPriceBand["facts"] {
  return band.facts.filter((fact) => !SHARE_FACT_LABELS.has(fact.label));
}
