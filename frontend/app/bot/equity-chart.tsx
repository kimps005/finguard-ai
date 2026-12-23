"use client";

import { useEffect, useRef } from "react";
import { ColorType, LineSeries, LineStyle, createChart } from "lightweight-charts";
import { relativeHistory, type HistoryPoint } from "../../lib/bot";

// globals.css의 --ink, --muted와 같은 값. 빨강과 파랑은 오르내림에만 쓰므로 세 선은 굵기와 모양으로 구분한다.
const LINES = [
  { key: "kospi", color: "#7D8592", lineWidth: 1, lineStyle: LineStyle.Solid },
  { key: "kodex", color: "#7D8592", lineWidth: 2, lineStyle: LineStyle.Dotted },
  { key: "bot", color: "#1B2330", lineWidth: 3, lineStyle: LineStyle.Solid },
] as const;

export default function EquityChart({ history }: { history: HistoryPoint[] }) {
  const container = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const element = container.current;
    if (!element) return;
    const chart = createChart(element, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "#FFFFFF" }, textColor: "#7D8592",
        fontFamily: getComputedStyle(element).fontFamily, fontSize: 11, attributionLogo: true },
      grid: { horzLines: { color: "#EEF0F3" }, vertLines: { visible: false } },
      rightPriceScale: { borderVisible: false },
      timeScale: { borderColor: "#EEF0F3" },
      localization: { locale: "ko-KR", dateFormat: "yyyy-MM-dd" },
      handleScroll: false, handleScale: false,
    });
    const points = relativeHistory(history);
    for (const { key, ...style } of LINES) {
      const line = chart.addSeries(LineSeries, {
        ...style, priceLineVisible: false, lastValueVisible: key === "bot",
        priceFormat: { type: "custom", minMove: 0.01, formatter: (value: number) => `${value.toFixed(1)}%` },
      });
      line.setData(points.map((point) => ({ time: point.day, value: point[key] })));
    }
    chart.timeScale().fitContent();
    return () => chart.remove();
  }, [history]);

  return (
    <figure className="bot-chart">
      <figcaption>
        <span data-line="bot">봇</span><span data-line="kospi">코스피</span><span data-line="kodex">KODEX 200</span>
      </figcaption>
      <div ref={container} className="bot-chart-canvas" role="img"
        aria-label={`${history[0].day}부터 ${history[history.length - 1].day}까지 봇, 코스피, KODEX 200의 변화율 그래프`} />
    </figure>
  );
}
