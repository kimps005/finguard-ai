"use client";

import { useState, type ReactNode } from "react";
import { dayText, isMixed, partLabel, plainPercent, signalName, signalNotice, wonText, type BotView, type SignalCard, type SignalHolding } from "../../lib/bot";
import type { DecimalString } from "../../lib/chat-stream";
import type { Send } from "./bot-screen";
import Change from "./change";
import FillForm from "./fill-form";

const KODEX = "069500";
const moment = new Intl.DateTimeFormat("ko-KR", { timeZone: "Asia/Seoul", month: "long", day: "numeric", weekday: "short", hour: "numeric", minute: "2-digit" });

function score(top: DecimalString | null): string {
  if (top === null) return "다음 계산부터";
  const text = plainPercent(top);
  return text === "0%" ? "가장 높음" : `상위 ${text}`;
}

function facts(card: SignalCard, held: SignalHolding): [string, ReactNode][] {
  const amount: [string, ReactNode][] = [["들고 있는 수량", `${held.quantity}주`]];
  if (card.stock_code === KODEX) return [...amount, ["평가액", wonText(held.value)], ["비중", plainPercent(held.weight_pct)]];
  const long = card.part === "long";
  return [
    ["산 값", <>{wonText(held.buy_price!)} <small>{dayText(held.bought_on!)}</small></>],
    ["지금 값", held.price ? wonText(held.price) : "다음 종가부터"],
    ...(!long ? [] : [["손절 가격", wonText(held.stop_price!)],
    ["손절까지", held.to_stop_pct === null ? "다음 종가부터" : held.to_stop_pct.startsWith("-") ? "이미 아래" : `${plainPercent(held.to_stop_pct)} 남음`]] as [string, ReactNode][]),
    ["보유", held.held_days ? `${held.held_days}일째` : "다음 계산부터"],
    ...(long ? [["점수", score(held.top_pct)]] as [string, ReactNode][] : []),
    ...amount,
    ["비중", plainPercent(held.weight_pct)],
  ];
}

function Card({ card, view, send }: { card: SignalCard; view: BotView; send: Send }) {
  const [form, setForm] = useState<"buy" | "sell" | null>(null);
  const manual = view.mode === "manual";
  const current = view.signals.state === "now";
  const { signal, holding } = card;
  const part = partLabel(view.settings.algorithm[view.mode], card.part, card.stock_code);
  return (
    <li className="signal" data-signal={signal} data-current={current}>
      <p className="signal-badge">{!current && <small>지난 신호</small>}{signalName[signal]}</p>
      <div className="signal-body">
        <div className="signal-head">
          <h3>{card.name} <small>{card.stock_code}</small></h3>
          {part && <span className="part-label" data-part={card.part}>{part}</span>}
          {holding?.return_pct && <Change value={holding.return_pct} />}
          {card.quantity !== null && <p className="signal-amount"><strong>{card.quantity}주</strong></p>}
          {signal !== "hold" && (card.limit_price ? <small>지정가 {wonText(card.limit_price)}</small> : card.price && <small>1주 {wonText(card.price)}</small>)}
        </div>
        <p className="signal-why">{card.why.join(" ")}</p>
        {holding && <dl>{facts(card, holding).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>}
        {card.exit && <p className="signal-exit"><strong>언제 파나</strong> {card.exit}</p>}
        {holding?.note && <p className="signal-exit"><strong>확인</strong> {holding.note}</p>}
        {manual && form === null && (card.can_log_buy || holding) && (
          <div className="signal-buttons">
            {card.can_log_buy && <button type="button" className="ghost-button" aria-label={`${card.name} 산 기록 적기`} onClick={() => setForm("buy")}>산 기록 적기</button>}
            {holding && <button type="button" className="ghost-button" aria-label={`${card.name} 판 기록 적기`} onClick={() => setForm("sell")}>판 기록 적기</button>}
          </div>
        )}
        {manual && form && (
          <FillForm side={form} code={card.stock_code} name={card.name} since={view.started_at} send={send} onDone={() => setForm(null)}
            quantity={signal === form ? card.quantity : form === "sell" ? holding?.quantity ?? null : null}
            price={card.price ?? holding?.price ?? null} />
        )}
      </div>
    </li>
  );
}

/** 종목마다 하나씩: 지금 할 일, 이유, 파는 때. 팔기, 사기, 들고 있기, 못 삼 순서는 백엔드가 정한다. */
export default function Signals({ view, send }: { view: BotView; send: Send }) {
  const { signals, status, summary } = view;
  const notice = signalNotice(view);
  const manual = view.mode === "manual";
  const mixed = isMixed(view.settings.algorithm[view.mode]);
  const count = (signal: SignalCard["signal"]) => signals.cards.filter((card) => card.signal === signal).length;
  return (
    <section className="sheet signals" aria-labelledby="signals-title">
      <div className="block-head">
        <h2 id="signals-title">{notice.current ? "지금 신호" : view.day ? "지난 신호" : "신호"}</h2>
        {status.last_computed_at && view.day && signals.for_day && (
          <p>{moment.format(new Date(status.last_computed_at))}에 계산, {dayText(signals.for_day)}에 할 일</p>
        )}
      </div>
      {notice.title && <p className="signal-notice" role="status"><strong>{notice.title}</strong> {notice.detail}</p>}
      {summary?.killed_on && (
        <p className="signal-notice" role="alert"><strong>{dayText(summary.killed_on)}에 전체 정지가 걸렸습니다.</strong> 계좌가 고점에서 25% 넘게 떨어져 더 사지 않고, 남은 것은 모두 팝니다.</p>
      )}
      {view.day && (
        <dl className="signal-count" data-current={notice.current}>
          {(["sell", "buy", "hold", "skip"] as const).map((signal) => <div key={signal} data-signal={signal}><dt>{signalName[signal]}</dt><dd>{count(signal)}</dd></div>)}
        </dl>
      )}
      {signals.cards.length > 0 ? <ul>{signals.cards.map((card) => <Card key={`${card.stock_code}-${card.part}`} card={card} view={view} send={send} />)}</ul>
        : view.day && <p className="empty">사거나 팔 것이 없고 들고 있는 종목도 없습니다.</p>}
      {signals.settings_changed && <p className="field-note">조정에서 바꾼 설정은 아직 이 신호에 들어 있지 않습니다. 다음 계산부터 씁니다.</p>}
      {view.day && <p className="field-note">값과 수량은 {dayText(view.day)} 종가로 셈했습니다. 실제 시가에 따라 달라질 수 있습니다. {manual
        ? "장이 열리면 직접 주문하고, 체결된 만큼 적어 주세요. 적지 않은 것은 하지 않은 것으로 봅니다. 저녁 계산 뒤에 적으면 2분쯤 뒤 다시 계산합니다."
        : mixed ? "가상 계좌는 그날 실제 시세로 저절로 사고판 것으로 칩니다. 그날 가장 싼 값이 지정가보다 낮으면 사진 것으로 봅니다. 실제로 주문했다면 안 사졌을 수도 있습니다."
        : "가상 계좌는 그날 실제 시가에 저절로 사고판 것으로 칩니다. 실제 체결을 적으려면 조정에서 계좌 방식을 ‘직접 매매’로 바꾸세요."}</p>}
    </section>
  );
}
