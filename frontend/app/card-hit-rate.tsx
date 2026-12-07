"use client";

import { useEffect, useState } from "react";
import { Info } from "lucide-react";
import {
  countText, gapText, hitRateUrl, rateText, sampleNote,
  type HitMetric, type HitRateReport, type Period, type Tally,
} from "../lib/hit-rate";
import type { StockSearchResult } from "../lib/chat-stream";

type Scope = "stock" | "all";

const FAILURE = "카드 적중률을 불러올 수 없습니다.";
const EXPIRED = "접근이 만료되었습니다. PIN을 다시 입력해 주세요.";
const PERIODS: { value: Period; label: string }[] = [
  { value: "30", label: "30일" },
  { value: "90", label: "90일" },
  { value: "all", label: "전체" },
];
const SCOPES: { value: Scope; label: string }[] = [
  { value: "stock", label: "이 종목" },
  { value: "all", label: "전체 종목" },
];
const RULES: Record<HitMetric["key"], string> = {
  low_held: "10거래일 최저가가 매수가×0.99 이상",
  high_reached: "10거래일 최고가가 매도가 이상",
};
const scoredOn = new Intl.DateTimeFormat("ko-KR", { dateStyle: "medium", timeZone: "Asia/Seoul" });

function Segment<T extends string>({ label, options, value, onChange }: {
  label: string;
  options: { value: T; label: string }[];
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <div className="hit-rate-toggle" role="radiogroup" aria-label={label}>
      {options.map((option) => (
        <button key={option.value} type="button" role="radio" aria-checked={option.value === value}
          onClick={() => onChange(option.value)}>{option.label}</button>
      ))}
    </div>
  );
}

function Bar({ metric, name, series, tally }: { metric: string; name: string; series: "ai" | "local"; tally: Tally }) {
  const summary = tally.rate === null
    ? `${metric} ${name} 채점 자료 없음`
    : `${metric} ${name} ${tally.rate}%, ${tally.total}건 중 ${tally.hits}건`;
  return (
    <div className="hit-rate-line" title={summary} aria-label={summary} role="group">
      <span className="hit-rate-name">{name}</span>
      <span className="hit-rate-track" aria-hidden="true">
        <span className="hit-rate-bar" data-series={series} style={{ width: tally.rate === null ? "0%" : `${tally.rate}%` }} />
      </span>
      <strong className="hit-rate-value">{rateText(tally)}</strong>
      <span className="hit-rate-count">{countText(tally)}</span>
    </div>
  );
}

function MetricRow({ metric }: { metric: HitMetric }) {
  const gap = gapText(metric);
  return (
    <li className="hit-rate-metric">
      <div className="hit-rate-metric-head">
        <h3>{metric.label}</h3>
        <span>{RULES[metric.key]}</span>
      </div>
      <Bar metric={metric.label} name="AI" series="ai" tally={metric.ai} />
      <Bar metric={metric.label} name="로컬" series="local" tally={metric.local_same} />
      {gap && <p className="hit-rate-gap">{gap}</p>}
    </li>
  );
}

function StockTable({ report }: { report: HitRateReport }) {
  const [low, high] = report.metrics;
  return (
    <details className="hit-rate-stocks">
      <summary>종목별 보기</summary>
      <div className="hit-rate-scroll">
        <table>
          <thead>
            <tr>
              <th scope="col">종목</th>
              <th scope="col">표본</th>
              <th scope="col">매수가 유지 AI</th>
              <th scope="col">매수가 유지 로컬</th>
              <th scope="col">매도가 도달 AI</th>
              <th scope="col">매도가 도달 로컬</th>
            </tr>
          </thead>
          <tbody>
            {report.stocks.map((item) => {
              const [itemLow, itemHigh] = item.metrics;
              const cell = (tally: Tally) => <td>{rateText(tally)} <small>{countText(tally)}</small></td>;
              return (
                <tr key={item.stock_code}>
                  <th scope="row">{item.name ?? item.stock_code}<small>{item.stock_code}</small></th>
                  <td>{item.scored}건</td>
                  {cell(itemLow.ai)}
                  {cell(itemLow.local_same)}
                  {cell(itemHigh.ai)}
                  {cell(itemHigh.local_same)}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {low && high && (
        <ul className="hit-rate-all">
          {[low, high].map((metric) => (
            <li key={metric.key}>{metric.label}: 로컬 카드 전체 기준 {rateText(metric.local_all)} ({countText(metric.local_all)})</li>
          ))}
        </ul>
      )}
    </details>
  );
}

export default function CardHitRate({ pin, pinHeader, stock, onUnauthorized }: {
  pin: string;
  pinHeader: string;
  stock: StockSearchResult;
  onUnauthorized: (message: string) => void;
}) {
  const [scope, setScope] = useState<Scope>("stock");
  const [period, setPeriod] = useState<Period>("90");
  const [report, setReport] = useState<HitRateReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const stockCode = scope === "stock" ? stock.stock_code : null;

  useEffect(() => {
    const controller = new AbortController();
    async function load() {
      setLoading(true);
      setError("");
      try {
        const response = await fetch(hitRateUrl(period, stockCode), {
          headers: { [pinHeader]: pin }, signal: controller.signal,
        });
        if (response.status === 401) {
          if (!controller.signal.aborted) onUnauthorized(EXPIRED);
          return;
        }
        if (!response.ok) {
          let message = FAILURE;
          try {
            const body = await response.json();
            if (typeof body?.message === "string" && body.message) message = body.message;
          } catch {
            // A non-JSON failure keeps the generic message.
          }
          throw new Error(message);
        }
        const data: HitRateReport = await response.json();
        if (!controller.signal.aborted) setReport(data);
      } catch (problem) {
        if (!controller.signal.aborted) setError(problem instanceof Error && problem.message ? problem.message : FAILURE);
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void load();
    return () => controller.abort();
  }, [onUnauthorized, period, pin, pinHeader, stockCode]);

  const note = report ? sampleNote(report) : null;
  return (
    <section className="sheet hit-rate" aria-labelledby="hit-rate-title" aria-busy={loading}>
      <div className="block-head">
        <h2 id="hit-rate-title">카드 적중률</h2>
        <div className="hit-rate-controls">
          <Segment label="조회 범위" options={SCOPES} value={scope} onChange={setScope} />
          <Segment label="조회 기간" options={PERIODS} value={period} onChange={setPeriod} />
        </div>
      </div>
      <p className="hit-rate-sub">10거래일 뒤 실제 고가·저가로 채점한 결과입니다.</p>
      {error && <p className="inline-error" role="alert">{error}</p>}
      {report && (
        <>
          <ul className="hit-rate-metrics">
            {report.metrics.map((metric) => <MetricRow key={metric.key} metric={metric} />)}
          </ul>
          <div className="hit-rate-foot">
            {note && <p className="hit-rate-note"><Info size={14} aria-hidden="true" /><span>{note}</span></p>}
            <p className="hit-rate-meta">
              <span>채점 대기 {report.pending}건</span>
              {report.last_scored_at && <span>최근 채점 {scoredOn.format(new Date(report.last_scored_at))}</span>}
            </p>
          </div>
          {scope === "all" && report.stocks.length > 0 && <StockTable report={report} />}
        </>
      )}
    </section>
  );
}
