import type { DecimalString } from "./chat-stream.ts";

export type Tally = { hits: number; total: number; rate: DecimalString | null };

export type HitMetric = {
  key: "low_held" | "high_reached";
  label: string;
  ai: Tally;
  local_same: Tally;
  local_all: Tally;
};

export type HitSummary = { scored: number; metrics: HitMetric[] };

export type HitRateStock = HitSummary & { stock_code: string; name: string | null };

export type HitRateReport = HitSummary & {
  period_days: number | null;
  stock_code: string | null;
  since: string | null;
  min_sample: number;
  pending: number;
  last_scored_at: string | null;
  stocks: HitRateStock[];
};

export type Period = "30" | "90" | "all";

export function hitRateUrl(period: Period, stockCode: string | null): string {
  const query = new URLSearchParams({ days: period });
  if (stockCode !== null) query.set("stock_code", stockCode);
  return `/api/v1/price-cards/hit-rate?${query}`;
}

export const rateText = (tally: Tally): string => (tally.rate === null ? "-" : `${tally.rate}%`);

export const countText = (tally: Tally): string => `${tally.hits}/${tally.total}`;

export function sampleNote(report: HitRateReport): string | null {
  if (report.scored === 0) return "아직 채점된 카드가 없습니다. 카드는 10거래일이 지나야 채점됩니다.";
  if (report.scored < report.min_sample) {
    return `표본이 ${report.scored}건뿐이라 AI와 로컬의 차이를 판단하기 이릅니다.`;
  }
  return null;
}

// "62.5" -> 625 (tenths); no float math. Extra fractional digits are truncated.
function tenths(value: string): number {
  const negative = value.startsWith("-");
  const [whole = "0", fraction = ""] = value.replace(/^[-+]/, "").split(".");
  const result = Number(whole) * 10 + Number((fraction + "0").slice(0, 1));
  return negative ? -result : result;
}

export function gapText(metric: HitMetric): string | null {
  if (metric.ai.rate === null || metric.local_same.rate === null) return null;
  const diff = tenths(metric.ai.rate) - tenths(metric.local_same.rate);
  if (diff === 0) return "AI와 로컬이 같음";
  const size = Math.abs(diff);
  const text = `${Math.trunc(size / 10)}.${size % 10}%p`;
  return `AI가 로컬보다 ${text} ${diff > 0 ? "높음" : "낮음"}`;
}
