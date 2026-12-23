"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { LoaderCircle, RefreshCw, X } from "lucide-react";
import {
  changeText, direction, gaugePosition, headline, plainPercent, wonText,
  type Action, type BotView, type Holding, type Summary,
} from "../../lib/bot";
import type { DecimalString } from "../../lib/chat-stream";
import { LOCKED_MESSAGE, retryAfterSeconds } from "../../lib/pin-lockout";
import { PIN_HEADER, usePin } from "../../lib/use-pin";
import LockCard from "../lock-card";
import Topbar from "../topbar";
import EquityChart from "./equity-chart";
import FillForm from "./fill-form";
import Tuning from "./tuning";

/** 바꾸는 요청을 보낸다. 되면 화면을 새 값으로 바꾸고 null, 안 되면 이유를 돌려준다. */
export type Send = (method: "PUT" | "POST" | "DELETE", path: string, body?: unknown) => Promise<string | null>;

const FAILURE = "봇 정보를 불러올 수 없습니다.";
const EXPIRED = "접근이 만료되었습니다. PIN을 다시 입력해 주세요.";
const moment = new Intl.DateTimeFormat("ko-KR", { timeZone: "Asia/Seoul", month: "long", day: "numeric", weekday: "short", hour: "numeric", minute: "2-digit" });
const dayText = (day: string) => `${Number(day.slice(5, 7))}월 ${Number(day.slice(8, 10))}일`;
const sideText = { buy: "사기", sell: "팔기", skip: "건너뜀" };

function Change({ value }: { value: DecimalString | null }) {
  if (value === null) return <span className="delta">-</span>;
  return <span className="delta" data-direction={direction(value)}>{changeText(value)}</span>;
}

function Power({ view, send }: { view: BotView; send: Send }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const { status } = view;
  const now = headline(view);
  const next = status.next_run_at && (Date.parse(status.next_run_at) <= Date.now() ? "곧" : moment.format(new Date(status.next_run_at)));

  async function act(...request: Parameters<Send>) {
    setSaving(true);
    setError(await send(...request) ?? "");
    setSaving(false);
  }

  return (
    <section className="sheet power" aria-label="봇 상태" data-tone={now.tone}>
      <button type="button" role="switch" aria-checked={view.enabled} aria-label="봇" className="switch" disabled={saving}
        onClick={() => void act("PUT", "power", { enabled: !view.enabled })}>
        <span className="switch-knob" aria-hidden="true" /><span className="switch-text">{view.enabled ? "켜짐" : "꺼짐"}</span>
      </button>
      <div className="power-now" role="status">
        <p className="power-title">{now.tone === "busy" && <span className="pulse" aria-hidden="true" />}{now.title}</p>
        {now.detail && <p>{now.detail}</p>}
      </div>
      <dl className="power-times">
        <div><dt>마지막 계산</dt><dd>{status.last_computed_at ? moment.format(new Date(status.last_computed_at)) : "없음"}</dd></div>
        <div><dt>다음 계산</dt><dd>{next ?? "꺼져 있음"}</dd></div>
      </dl>
      <button type="button" className="ghost-button" disabled={saving || !status.can_run_now} onClick={() => void act("POST", "run")}>
        <RefreshCw size={14} aria-hidden="true" /> 지금 계산
      </button>
      {error && <p className="inline-error" role="alert">{error}</p>}
      <p className="power-rule"><strong>주문은 직접 하셔야 합니다.</strong> 이 봇은 할 일만 정하고 증권사에 주문을 보내지 않습니다. 계산은 거래일 저녁 8시 35분부터 다음 거래일 아침 7시 50분 사이에만 합니다.</p>
    </section>
  );
}

function Overview({ view, summary }: { view: BotView; summary: Summary }) {
  const shares = [
    { key: "stock", label: "종목", pct: summary.stock_pct, value: summary.stock_value },
    { key: "kodex", label: "KODEX 200", pct: summary.kodex_pct, value: summary.kodex_value },
    { key: "cash", label: "현금", pct: summary.cash_pct, value: summary.cash },
  ];
  return (
    <section className="sheet overview" aria-labelledby="overview-title">
      <div className="block-head">
        <h2 id="overview-title">{view.mode === "virtual" ? "가상 계좌" : "직접 매매 계좌"}</h2>
        <p>{view.day ? `${dayText(view.day)} 종가 기준` : "아직 종가가 없어 산 값으로 셉니다"}</p>
      </div>
      <p className="overview-equity"><strong>{wonText(summary.equity)}</strong><Change value={summary.return_pct} /></p>
      {summary.killed_on && <p className="tuning-warning" role="alert">{dayText(summary.killed_on)}에 고점에서 25% 넘게 떨어져 멈췄습니다. 더 사지 않습니다. 다시 하려면 처음부터 다시 시작하세요.</p>}

      <div className="gauge" role="group" aria-label="고점과 정지선 사이의 지금 위치">
        <div className="gauge-track" aria-hidden="true">
          <span className="gauge-fill" style={{ width: `${gaugePosition(summary)}%` }} />
          <span className="gauge-now" style={{ left: `${gaugePosition(summary)}%` }} />
        </div>
        <dl>
          <div><dt>정지선(고점의 75%)</dt><dd>{wonText(summary.stop_equity)}</dd></div>
          <div><dt>정지선까지 남은 폭</dt><dd>{wonText(summary.to_stop)}</dd></div>
          <div><dt>고점에서</dt><dd>{changeText(summary.drawdown_pct)}</dd></div>
          <div><dt>고점</dt><dd>{wonText(summary.peak)}</dd></div>
        </dl>
      </div>

      <div className="overview-pair">
        <div>
          <h3>{dayText(view.history[0]?.day ?? view.started_at)}부터 비교</h3>
          <dl className="versus">
            <div><dt>봇</dt><dd><Change value={summary.return_pct} /></dd></div>
            <div><dt>코스피</dt><dd><Change value={summary.kospi_return_pct} /></dd></div>
            <div><dt>KODEX 200만 샀다면</dt><dd><Change value={summary.kodex_return_pct} /></dd></div>
          </dl>
        </div>
        <div>
          <h3>지금 나눠 든 모습</h3>
          <div className="mix" aria-hidden="true">
            {shares.map((part) => <span key={part.key} data-part={part.key} style={{ width: plainPercent(part.pct) }} />)}
          </div>
          <dl className="mix-list">
            {shares.map((part) => (
              <div key={part.key} data-part={part.key}><dt>{part.label}</dt><dd>{plainPercent(part.pct)} <small>{wonText(part.value)}</small></dd></div>
            ))}
          </dl>
          {summary.invest_limit_pct && <p className="field-note">지금 규칙으로 투자할 수 있는 최대는 평가액의 {plainPercent(summary.invest_limit_pct)}입니다.</p>}
        </div>
      </div>
    </section>
  );
}

function Todo({ view, send }: { view: BotView; send: Send }) {
  const [open, setOpen] = useState<number | null>(null);
  const work = view.actions.filter((action) => action.side !== "skip");
  const skipped = view.actions.filter((action) => action.side === "skip");
  const manual = view.mode === "manual";

  const row = (action: Action) => (
    <li key={action.id} className="todo-row" data-side={action.side}>
      <span className="todo-side">{sideText[action.side]}</span>
      <span className="todo-name"><strong>{action.name}</strong> <small>{action.stock_code}</small></span>
      <span className="todo-amount">{action.quantity !== null && <strong>{action.quantity}주</strong>}
        {action.price && <small>1주 {wonText(action.price)}</small>}</span>
      <span className="todo-reason">{action.reason}</span>
      {manual && action.side !== "skip" && open !== action.id && (
        <button type="button" className="ghost-button" onClick={() => setOpen(action.id)}>체결 적기</button>
      )}
      {open === action.id && action.side !== "skip" && (
        <FillForm side={action.side} code={action.stock_code} name={action.name} quantity={action.quantity} price={action.price}
          since={view.started_at} send={send} onDone={() => setOpen(null)} />
      )}
    </li>
  );

  return (
    <section className="sheet todo" aria-labelledby="todo-title">
      <div className="block-head">
        <h2 id="todo-title">다음 거래일 할 일</h2>
        {view.day && <p>{dayText(view.day)} 종가로 계산한 수량입니다. 실제 시가에 따라 달라질 수 있습니다.</p>}
      </div>
      {work.length > 0 ? <ul>{work.map(row)}</ul> : (
        <p className="empty">{view.day ? "사거나 팔 것이 없습니다." : "아직 계산한 적이 없습니다. 봇을 켜면 거래일 저녁에 첫 할 일을 만듭니다."}</p>
      )}
      {skipped.length > 0 && <><h3>사거나 팔지 못하는 종목</h3><ul>{skipped.map(row)}</ul></>}
      {view.day && (manual
        ? <p className="field-note">장이 열리면 직접 주문하고, 체결된 만큼 적어 주세요. 적지 않은 것은 하지 않은 것으로 봅니다. 저녁 계산 뒤에 적으면 2분쯤 뒤 다시 계산합니다.</p>
        : <p className="field-note">가상 계좌는 다음 거래일 실제 시가에 저절로 사고판 것으로 칩니다. 실제 체결을 적으려면 조정에서 계좌 방식을 ‘직접 매매’로 바꾸세요.</p>)}
    </section>
  );
}

function score(top: DecimalString | null): string {
  if (top === null) return "다음 계산부터";
  const text = plainPercent(top);
  return text === "0%" ? "가장 높음" : `상위 ${text}`;
}

function Holdings({ view, send }: { view: BotView; send: Send }) {
  const [open, setOpen] = useState<string | null>(null);
  const manual = view.mode === "manual";
  const kodex = view.summary?.kodex_quantity ?? 0;
  const sellForm = (code: string, name: string, quantity: number, price: string | null) => manual && (open === code
    ? <FillForm side="sell" code={code} name={name} quantity={quantity} price={price} since={view.started_at} send={send} onDone={() => setOpen(null)} />
    : <button type="button" className="ghost-button" onClick={() => setOpen(code)}>판 기록 적기</button>);
  const facts = (h: Holding): [string, ReactNode][] => [
    ["수량", `${h.quantity}주`],
    ["산 값", <>{wonText(h.buy_price)} <small>{dayText(h.bought_on)}</small></>],
    ["지금 값", h.price ? wonText(h.price) : "다음 종가부터"],
    ["비중", plainPercent(h.weight_pct)],
    ["손절 가격", wonText(h.stop_price)],
    ["점수", score(h.top_pct)],
    ["보유", h.held_days ? `${h.held_days}일째` : "다음 계산부터"],
  ];
  return (
    <section className="sheet holdings" aria-labelledby="bot-holdings-title">
      <div className="block-head"><h2 id="bot-holdings-title">보유 종목</h2><p>{view.holdings.length}개</p></div>
      {view.holdings.length === 0 && <p className="empty">들고 있는 종목이 없습니다.</p>}
      <ul>
        {view.holdings.map((h) => (
          <li key={h.stock_code} className="holding">
            <p className="holding-head"><strong>{h.name}</strong><small>{h.stock_code}</small><Change value={h.return_pct} /></p>
            <dl>{facts(h).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
            {h.sell_reason && <p className="holding-sell">다음 거래일에 팔기: {h.sell_reason}</p>}
            {h.note && <p className="field-note">{h.note}</p>}
            {sellForm(h.stock_code, h.name, h.quantity, h.price)}
          </li>
        ))}
        {kodex > 0 && (
          <li className="holding">
            <p className="holding-head"><strong>KODEX 200</strong><small>069500</small></p>
            <dl><div><dt>수량</dt><dd>{kodex}주</dd></div><div><dt>평가액</dt><dd>{wonText(view.summary!.kodex_value)}</dd></div></dl>
            {sellForm("069500", "KODEX 200", kodex, null)}
          </li>
        )}
      </ul>
    </section>
  );
}

function Records({ view, send }: { view: BotView; send: Send }) {
  const [error, setError] = useState("");
  const manual = view.mode === "manual";
  const trades = manual
    ? view.fills.map((fill) => ({ ...fill, key: String(fill.id), day: fill.trade_date, return_pct: null, reason: `수수료와 세금 ${wonText(fill.fee)}` }))
    : view.trades.map((trade, index) => ({ ...trade, key: `${trade.day}-${index}`, id: null }));
  return (
    <section className="sheet records" aria-labelledby="records-title">
      <div className="block-head"><h2 id="records-title">기록</h2>
        <p>{view.history.length > 1 ? "시작한 날을 0%로 놓은 변화율입니다." : ""}</p></div>
      {view.history.length > 1 ? <EquityChart history={view.history} />
        : <p className="empty">{view.history.length ? "두 번째 거래일부터 그래프를 그립니다." : "계산을 시작하면 봇, 코스피, KODEX 200을 한 그래프에 그립니다."}</p>}
      <h3>{manual ? "적은 체결" : "최근 매매"}</h3>
      {trades.length === 0 ? <p className="empty">{manual ? "적은 체결이 없습니다." : "아직 매매가 없습니다."}</p> : (
        <ul>
          {trades.map((trade) => (
            <li key={trade.key} className="todo-row" data-side={trade.side}>
              <span className="todo-side">{trade.side === "buy" ? "샀음" : "팔았음"}</span>
              <span className="todo-name"><strong>{trade.name}</strong> <small>{dayText(trade.day)}</small></span>
              <span className="todo-amount"><strong>{trade.quantity}주</strong><small>1주 {wonText(trade.price)}</small></span>
              <span className="todo-reason">{trade.return_pct && <Change value={trade.return_pct} />} {trade.reason}</span>
              {trade.id !== null && (
                <button type="button" className="ghost-button" aria-label={`${trade.name} ${trade.quantity}주 기록 지우기`}
                  onClick={async () => setError(await send("DELETE", `fills/${trade.id}`) ?? "")}><X size={14} aria-hidden="true" /> 지우기</button>
              )}
            </li>
          ))}
        </ul>
      )}
      {error && <p className="inline-error" role="alert">{error}</p>}
    </section>
  );
}

export default function BotScreen() {
  const { pin, checking, error: pinError, lockedFor, lock, unlock } = usePin();
  const [input, setInput] = useState("");
  const [view, setView] = useState<BotView | null>(null);
  const [error, setError] = useState("");
  // 늦게 온 조회가 방금 저장한 값을 덮지 않게, 가장 나중에 보낸 요청의 답만 쓴다.
  const latest = useRef(0);

  const request = useCallback(async (method: string, path: string, body?: unknown): Promise<string | null> => {
    const ticket = ++latest.current;
    try {
      const response = await fetch(path ? `/api/bot/${path}` : "/api/bot", {
        method, headers: { [PIN_HEADER]: pin, ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      if (response.status === 401 || response.status === 429) {
        setView(null);
        lock(response.status === 429 ? LOCKED_MESSAGE : EXPIRED, retryAfterSeconds(response) ?? undefined);
        return EXPIRED;
      }
      const data = await response.json().catch(() => null);
      if (!response.ok) return typeof data?.message === "string" ? data.message : FAILURE;
      if (ticket === latest.current) {
        setView(data);
        setError("");
      }
      return null;
    } catch {
      return "사이트 서버에 연결할 수 없습니다.";
    }
  }, [lock, pin]);

  const busy = view?.status.run?.status === "running" || view?.status.run?.status === "requested";
  useEffect(() => {
    if (!pin) return;
    let stopped = false;
    const load = async () => {
      const problem = await request("GET", "");
      if (!stopped && problem) setError(problem);
    };
    void load();
    const timer = window.setInterval(() => { if (!document.hidden) void load(); }, busy ? 4_000 : 20_000);
    return () => { stopped = true; window.clearInterval(timer); };
  }, [busy, pin, request]);

  function submitPin(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!checking && input.trim()) void unlock(input.trim()).then(() => setInput(""));
  }

  return (
    <>
      <Topbar page="bot" onLock={pin ? () => { setView(null); lock(); } : undefined} />
      {!pin ? (
        <LockCard title="봇 화면 잠금 해제" reason="봇을 보려면 접근 PIN을 입력하세요." value={input} onChange={setInput}
          onSubmit={submitPin} checking={checking} error={pinError} lockedFor={lockedFor} />
      ) : !view ? (
        <main className="shell bot-wait">
          {error ? (
            <div className="sheet bot-problem" role="alert"><h1>봇 화면을 열지 못했습니다</h1><p>{error}</p>
              <button type="button" className="primary-button" onClick={() => void request("GET", "").then((problem) => setError(problem ?? ""))}>다시 불러오기</button></div>
          ) : <p role="status"><LoaderCircle size={16} className="animate-spin motion-reduce:animate-none" aria-hidden="true" /> 봇 정보를 불러오는 중입니다.</p>}
        </main>
      ) : (
        <main className="shell bot">
          <h1 className="sr-only">봇</h1>
          {error && <p className="inline-error" role="alert">{error} 아래는 마지막으로 불러온 내용입니다.</p>}
          <Power view={view} send={request} />
          <div className="bot-main">
            {view.summary && <Overview view={view} summary={view.summary} />}
            <Todo view={view} send={request} />
            <Holdings view={view} send={request} />
            <Records view={view} send={request} />
          </div>
          <Tuning view={view} pin={pin} send={request} />
        </main>
      )}
    </>
  );
}
