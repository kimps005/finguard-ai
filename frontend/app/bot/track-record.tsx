"use client";

import { useState } from "react";
import { dayText, isMixed, partLabel, plainPercent, recordCaution, wonText, type BotView, type FinishedTrade, type RecordExtreme } from "../../lib/bot";
import Change from "./change";

const FIRST = 8;

function Extreme({ value, none }: { value: RecordExtreme | null; none: string }) {
  if (!value) return <>{none}</>;
  return <><Change value={value.return_pct} /> <small>{value.name}</small></>;
}

const line = (trade: FinishedTrade) => [
  trade.buy_price && `${wonText(trade.buy_price)}에 사서`, `${wonText(trade.sell_price)}에 팔았음`,
].filter(Boolean).join(" ");

/** 이 계좌에서 실제로 끝난 매매만 센다. 과거 자료로 돌린 모의시험 성적은 여기에 넣지 않는다. */
export default function TrackRecord({ view }: { view: BotView }) {
  const [all, setAll] = useState(false);
  const { record } = view;
  const manual = view.mode === "manual";
  const stocks = all ? record.stocks : record.stocks.slice(0, FIRST);
  return (
    <section className="sheet track" aria-labelledby="track-title">
      <div className="block-head">
        <h2 id="track-title">지난 매매 성적</h2>
        <p>{manual ? "직접 매매 계좌" : "가상 계좌"}, {dayText(view.started_at)}부터</p>
      </div>
      <p className="signal-notice">{recordCaution(record)}</p>
      {record.count > 0 && (
        <>
          <dl className="track-numbers">
            <div><dt>끝난 매매</dt><dd>{record.count}건</dd></div>
            <div><dt>이긴 비율</dt><dd>{plainPercent(record.win_pct!)} <small>{record.count}건 중 {record.wins}건</small></dd></div>
            <div><dt>평균 수익률</dt><dd><Change value={record.average_pct} /></dd></div>
            <div><dt>가장 큰 이익</dt><dd><Extreme value={record.best} none="이익 난 매매 없음" /></dd></div>
            <div><dt>가장 큰 손실</dt><dd><Extreme value={record.worst} none="손실 난 매매 없음" /></dd></div>
          </dl>
          <h3>종목별 지난 매매</h3>
          <ul className="track-stocks">
            {stocks.map((stock) => (
              <li key={`${stock.stock_code}-${stock.part}`}>
                <details>
                  <summary><strong>{stock.name}</strong> {isMixed(view.settings.algorithm[view.mode]) && <span className="part-label" data-part={stock.part}>{partLabel(view.settings.algorithm[view.mode], stock.part, stock.stock_code)}</span>} <small>{stock.count}건 중 {stock.wins}건 이김</small> <span>평균 <Change value={stock.average_pct} /></span></summary>
                  <ul>
                    {stock.trades.map((trade, index) => (
                      <li key={index}>
                        <p><Change value={trade.return_pct} /> {trade.bought_on && `${dayText(trade.bought_on)}부터 `}{dayText(trade.sold_on)}까지, {trade.quantity}주</p>
                        <p>{line(trade)}{trade.profit !== null && `, 손익 ${wonText(trade.profit)}`}{trade.reason && `. ${trade.reason}`}</p>
                      </li>
                    ))}
                  </ul>
                </details>
              </li>
            ))}
          </ul>
          {record.stocks.length > FIRST && (
            <button type="button" className="ghost-button" onClick={() => setAll(!all)}>{all ? "줄여 보기" : `나머지 ${record.stocks.length - FIRST}종목 더 보기`}</button>
          )}
        </>
      )}
      <p className="field-note">처음 산 날부터 모두 판 날까지를 한 건으로 셉니다. 아직 들고 있는 종목과 KODEX 200은 빼고, {manual ? "적은 수수료와 세금을 뺀 수익률입니다." : "수수료와 세금을 뺀 것으로 친 수익률입니다. 실제 돈으로 거둔 성적이 아닙니다."}</p>
    </section>
  );
}
