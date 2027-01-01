"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { Search, X } from "lucide-react";
import {
  SMALL_START, followsMarket, isMixed, perStockByMarket, percentToRatio, ratioToPercent, wonText, type Algorithm, type BotView, type Excluded, type Mode, type Tuning as Values,
} from "../../lib/bot";
import type { StockSearchResult } from "../../lib/chat-stream";
import { PIN_HEADER } from "../../lib/use-pin";
import type { Send } from "./bot-screen";

const MODES: { value: Mode; label: string; text: string }[] = [
  { value: "virtual", label: "가상", text: "다음 거래일의 실제 시세로 사고판 것으로 쳐서 계산합니다. 돈은 쓰지 않습니다." },
  { value: "manual", label: "직접 매매", text: "직접 주문하고 적은 체결만으로 보유와 현금을 계산합니다. 적지 않은 할 일은 하지 않은 것으로 봅니다." },
];
const LEVELS = [
  { value: 4, label: "안정" },
  { value: 6, label: "보통" },
  { value: 8, label: "적극" },
];

const ALGORITHMS: { value: Algorithm; label: string; text: string }[] = [
  { value: "R", label: "봇 R", text: "봇 Q와 같지만, 단타 종목을 고르는 모델이 더 잘게 나눠 배웁니다. 과거 18년 중 14년에서 봇 Q보다 많이 벌었고(한 해 수익의 가운데값 60%와 56%), 가장 크게 떨어진 폭은 평균 27%와 28%로 비슷했습니다. 2026년에는 봇 Q보다 낫지 않았고 코스피보다 낮았습니다." },
  { value: "T", label: "봇 T(연말형)", text: "봇 R과 같지만, 해마다 마지막 거래일의 사흘 앞부터 1월 첫 여섯 거래일까지 정하는 주문에서만 투자 한도와 종목마다 쓰는 돈을 1.25배로 늘립니다. 과거 18년 중 14년에서 봇 R보다 많이 벌었고 낙폭은 비슷했지만, 연말에 오르는 것을 본 뒤 같은 해들로 만든 규칙입니다. 2026년에는 봇 R보다 낫지 않았고 코스피보다 낮았습니다." },
  { value: "Q", label: "봇 Q", text: "봇 P와 같지만, 단타 종목을 고르는 모델이 평소 함께 움직이던 15종목의 움직임도 봅니다. 과거 시험에서 가장 크게 떨어진 폭이 평균 29%로 봇 M과 P(33%)보다 작았고, 한 해 수익은 봇 P와 비슷했습니다. 2026년에는 낙폭이 줄지 않았고 수익도 봇 P와 코스피보다 낮았습니다." },
  { value: "M", label: "봇 M", text: "봇 E에서, 나스닥이 200일 평균 아래로 내려가거나 미국의 단기 공포지수가 3개월 공포지수를 넘으면, 그때부터 약 한 달(미국 20거래일)까지 투자 한도를 75%나 50%로 줄입니다. 과거 시험에서 가장 크게 떨어진 폭이 평균 34%에서 30%로 줄었고, 수익도 조금 줄었습니다." },
  { value: "P", label: "봇 P", text: "봇 M에서, 단타 종목을 모델 하나 대신 셋의 평균으로 고르고 지정가를 더 낮게도 걸어 둡니다. 과거 시험에서 한 해 수익의 가운데값이 49%에서 56%로 올랐지만, 1년 뒤 손해인 때도 2.7%에서 3.4%로 조금 늘었습니다. 가장 크게 떨어진 폭은 평균 33%로 봇 M과 비슷합니다." },
  { value: "E", label: "봇 E", text: "봇 C와 같지만, 단타 종목을 고르는 모델이 최근 해의 자료를 더 무겁게 배웁니다. 과거 시험에서 1년 동안 손해로 끝난 때가 C보다 적었고, 2026년 수익은 C보다 낮았습니다." },
  { value: "S", label: "봇 S(안전형)", text: "봇 E에서 단타를 4분의 1로 줄이고 오래 들 종목을 조금 더 삽니다. 과거 시험에서 가장 크게 떨어진 폭이 평균 35%에서 27%로 줄었고, 수익도 함께 줄었습니다." },
  { value: "C", label: "봇 C", text: "오래 들 종목과 5거래일 단타에 돈을 나눠 씁니다. 코스피가 최근 200일 평균보다 높으면 오래 들기에 70%, 낮으면 단타에 70%를 줍니다. 대부분 지정가로 삽니다." },
  { value: "Y", label: "봇 Y", text: "오래 들 종목만 시가에 삽니다. 비율과 손절 같은 값을 조정할 수 있습니다." },
];

type Draft = { mode: Mode; per: string; stop: string; level: number; kodex: boolean; excluded: Excluded[] };

const draftOf = (mode: Mode, values: Values): Draft => ({
  mode, per: ratioToPercent(values.per_stock), stop: ratioToPercent(values.stop_loss),
  level: values.cash_level, kodex: values.use_kodex, excluded: values.excluded,
});

function StockPicker({ pin, onPick }: { pin: string; onPick: (stock: Excluded) => void }) {
  const [query, setQuery] = useState("");
  const [found, setFound] = useState<StockSearchResult[] | null>(null);
  const [error, setError] = useState("");

  async function search() {
    if (!query.trim()) return;
    setError("");
    try {
      const response = await fetch(`/api/stocks/search?${new URLSearchParams({ q: query.trim() })}`, { headers: { [PIN_HEADER]: pin } });
      if (!response.ok) throw new Error();
      setFound(await response.json());
    } catch {
      setError("종목을 찾지 못했습니다. 잠시 뒤 다시 찾아 주세요.");
    }
  }

  return (
    <div className="stock-picker">
      <div className="stock-picker-row">
        <input aria-label="사지 않을 종목 이름이나 코드" placeholder="종목 이름이나 코드" value={query}
          onChange={(event) => { setQuery(event.target.value); setFound(null); }}
          onKeyDown={(event) => {
            if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
            event.preventDefault();
            void search();
          }} />
        <button type="button" className="ghost-button" onClick={() => void search()}><Search size={14} aria-hidden="true" /> 찾기</button>
      </div>
      {error && <p className="inline-error" role="alert">{error}</p>}
      {found && (found.length === 0 ? <p className="field-note">찾는 종목이 없습니다.</p> : (
        <ul>
          {found.map((stock) => (
            <li key={stock.stock_code}>
              <button type="button" onClick={() => {
                onPick({ code: stock.stock_code, name: stock.corp_name });
                setQuery("");
                setFound(null);
              }}><strong>{stock.corp_name}</strong> {stock.stock_code}</button>
            </li>
          ))}
        </ul>
      ))}
    </div>
  );
}

function Restart({ mode, current, algorithm, send }: { mode: Mode; current: string; algorithm: Algorithm; send: Send }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [amount, setAmount] = useState(current);
  const [picked, setPicked] = useState<Algorithm>("R");
  const next = mode === "virtual" ? picked : "Y";
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  useEffect(() => setAmount(current), [current]);
  const valid = /^\d{6,9}$/.test(amount) && Number(amount) >= 100_000 && Number(amount) <= 100_000_000;
  const name = mode === "virtual" ? "가상" : "직접 매매";

  async function confirm() {
    setSaving(true);
    const problem = await send("POST", "restart", { mode, start_cash: amount, algorithm: next, confirm: true });
    setSaving(false);
    dialog.current?.close();
    setError(problem ?? "");
  }

  return (
    <div className="field">
      {mode === "virtual" && (
        <fieldset className="restart-bot">
          <legend>다시 시작할 때 쓸 봇</legend>
          <div className="segmented">
            {ALGORITHMS.map((item) => (
              <button key={item.value} type="button" aria-pressed={picked === item.value} onClick={() => setPicked(item.value)}>{item.label}</button>
            ))}
          </div>
          <p className="field-note">{ALGORITHMS.find((item) => item.value === picked)!.text} 지금 계좌는 봇 {algorithm}이고, 다시 시작하기 전에는 바뀌지 않습니다.</p>
        </fieldset>
      )}
      <label htmlFor="start-cash">시작 금액(원)</label>
      <div className="stock-picker-row">
        <input id="start-cash" inputMode="numeric" value={amount} onChange={(event) => setAmount(event.target.value.replace(/\D/g, ""))}
          aria-describedby="start-cash-note" aria-invalid={!valid} />
        <button type="button" className="ghost-button" disabled={!valid} onClick={() => dialog.current?.showModal()}>
          {amount === current ? "처음부터 다시" : "이 금액으로 시작"}
        </button>
      </div>
      <p id="start-cash-note" className="field-note">
        {!valid ? "10만 원부터 1억 원까지 적을 수 있습니다."
          : followsMarket(next)
            ? `봇 ${next}는 ${next === "S" ? "오래 들 종목 하나에 평가액의 4.5%나 10.5%" : "한 종목에 평가액의 3.75%나 8.75%"}를 씁니다. 이 금액이면 ${perStockByMarket(Number(amount), next).map((won) => wonText(`${won}`)).join("이나 ")}이고, 1주 값이 이보다 비싼 종목은 못 삽니다.${next === "S" ? " 단타 종목 하나에는 평가액의 1~2%만 씁니다." : ""}`
          : Number(amount) < SMALL_START
            ? "30만 원보다 적으면 1주 값이 비싸서 고른 종목을 대부분 못 삽니다. 최근 1년 추천 종목 가운데 1주 값이 1만 원 이하는 7%, 3만 원 이하는 34%였습니다."
            : "금액을 바꾸면 계좌를 처음부터 다시 시작합니다."}
      </p>
      {error && <p className="inline-error" role="alert">{error}</p>}
      <dialog ref={dialog} className="bot-dialog" aria-labelledby="restart-title">
        <h2 id="restart-title">{name} 계좌를 {mode === "virtual" && `봇 ${next}, `}{wonText(amount as `${number}`)}으로 다시 시작할까요?</h2>
        <p>지금 보유 종목, 할 일, 그래프가 화면에서 사라지고 되돌릴 수 없습니다. 실제 증권 계좌에는 아무 일도 생기지 않습니다.</p>
        <div className="bot-dialog-buttons">
          <button type="button" className="ghost-button" onClick={() => dialog.current?.close()}>그대로 두기</button>
          <button type="button" className="primary-button" disabled={saving} onClick={() => void confirm()}>다시 시작</button>
        </div>
      </dialog>
    </div>
  );
}

function FixedRules({ algorithm }: { algorithm: Algorithm }) {
  return (
    <div className="field">
      <span className="field-title">봇 {algorithm}의 정해진 값</span>
      <dl className="fixed-rules">
        <div><dt>한 종목에 쓰는 돈</dt><dd>{algorithm === "S" ? "오래 들기는 평가액의 4.5%나 10.5%, 단타는 1~2%(시장에 따라)" : followsMarket(algorithm) ? "평가액의 3.75%나 8.75%(시장에 따라)" : "평가액의 6.25%"}</dd></div>
        <div><dt>손절</dt><dd>오래 드는 종목만 15%</dd></div>
        <div><dt>현금을 남기는 정도</dt><dd>안정</dd></div>
        <div><dt>KODEX 200</dt><dd>남는 돈으로 삼</dd></div>
        <div><dt>사지 않을 종목</dt><dd>정할 수 없음</dd></div>
      </dl>
      <p className="field-note">봇 {algorithm}는 이 값들로만 시험했습니다. 하나라도 바꾸면 시험하지 않은 다른 봇이 되므로 여기서 바꿀 수 없습니다. 값을 바꾸고 싶으면 아래에서 봇 Y로 다시 시작하세요.</p>
    </div>
  );
}

export default function Tuning({ view, pin, send }: { view: BotView; pin: string; send: Send }) {
  const saved = draftOf(view.mode, view.settings);
  const savedKey = JSON.stringify(saved);
  const [draft, setDraft] = useState(saved);
  const [message, setMessage] = useState<{ text: string; error: boolean } | null>(null);
  const [saving, setSaving] = useState(false);
  // 화면은 주기적으로 새로 읽지만, 저장된 값이 실제로 바뀐 때만 입력 칸을 다시 채운다.
  useEffect(() => setDraft(JSON.parse(savedKey)), [savedKey]);

  // 봇 B, C, E, S는 정해진 값으로만 돈다. 저장할 때도 저장된 값을 그대로 보내고 계좌 방식만 바꾼다.
  const algorithm = view.settings.algorithm[draft.mode];
  const fixed = isMixed(algorithm);
  const values = fixed ? draftOf(draft.mode, view.settings) : draft;
  const defaults = draftOf(draft.mode, view.defaults);
  const isDefault = JSON.stringify(draft) === JSON.stringify(defaults);
  const dirty = JSON.stringify(values) !== savedKey;
  const per = percentToRatio(values.per, 5, 50);
  const stop = percentToRatio(values.stop, 5, 30);
  const change = (part: Partial<Draft>) => { setDraft({ ...draft, ...part }); setMessage(null); };

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!per || !stop || saving) return;
    setSaving(true);
    const problem = await send("PUT", "settings", {
      mode: draft.mode, per_stock: per, stop_loss: stop, cash_level: values.level, use_kodex: values.kodex, excluded: values.excluded,
    });
    setSaving(false);
    setMessage(problem ? { text: problem, error: true } : { text: "저장했습니다. 다음 계산부터 씁니다.", error: false });
  }

  return (
    <section className="sheet tuning" aria-labelledby="tuning-title">
      <div className="block-head"><h2 id="tuning-title">조정</h2><p>{fixed ? `봇 ${algorithm}는 정해진 값으로만 돕니다.` : "바꾼 값은 다음 계산부터 씁니다."}</p></div>
      <form onSubmit={save}>
        <fieldset className="field">
          <legend>계좌 방식</legend>
          <div className="segmented">
            {MODES.map((mode) => (
              <button key={mode.value} type="button" aria-pressed={draft.mode === mode.value} onClick={() => change({ mode: mode.value })}>{mode.label}</button>
            ))}
          </div>
          <p className="field-note">{MODES.find((mode) => mode.value === draft.mode)!.text} 두 방식의 기록은 따로 남습니다.</p>
        </fieldset>

        {fixed ? <FixedRules algorithm={algorithm} /> : <>
        <div className="field">
          <label htmlFor="per-stock">종목당 비율(%)</label>
          <input id="per-stock" inputMode="decimal" value={draft.per} aria-invalid={!per} onChange={(event) => change({ per: event.target.value })} />
          <p className="field-note">{per ? "평가액 가운데 한 종목에 쓰는 몫입니다." : "5부터 50까지 적을 수 있습니다."}</p>
        </div>

        <div className="field">
          <label htmlFor="stop-loss">손절(산 값보다 몇 % 떨어지면 팔기)</label>
          <input id="stop-loss" inputMode="decimal" value={draft.stop} aria-invalid={!stop} onChange={(event) => change({ stop: event.target.value })} />
          <p className="field-note">{stop ? `산 값보다 ${draft.stop}% 떨어지면 팝니다.` : "5부터 30까지 적을 수 있습니다."}</p>
        </div>

        <fieldset className="field">
          <legend>현금을 남기는 정도</legend>
          <div className="segmented">
            {LEVELS.map((level) => (
              <button key={level.value} type="button" aria-pressed={draft.level === level.value} onClick={() => change({ level: level.value })}>{level.label}</button>
            ))}
          </div>
          <p className="field-note">계좌가 고점에서 떨어질수록 투자를 줄입니다. 안정이 가장 빨리 줄이고 적극이 가장 늦게 줄입니다. 25% 떨어지면 모두 팔고 멈추는 것은 같습니다.</p>
        </fieldset>

        <label className="check-field">
          <input type="checkbox" checked={draft.kodex} onChange={(event) => change({ kodex: event.target.checked })} />
          <span>남는 투자금으로 KODEX 200 사기</span>
        </label>

        <div className="field">
          <span className="field-title">사지 않을 종목</span>
          {draft.excluded.length > 0 && (
            <ul className="excluded">
              {draft.excluded.map((stock) => (
                <li key={stock.code}>{stock.name}
                  <button type="button" aria-label={`${stock.name} 빼기`} onClick={() => change({ excluded: draft.excluded.filter((item) => item.code !== stock.code) })}>
                    <X size={13} aria-hidden="true" />
                  </button>
                </li>
              ))}
            </ul>
          )}
          <StockPicker pin={pin} onPick={(stock) => {
            if (!draft.excluded.some((item) => item.code === stock.code)) change({ excluded: [...draft.excluded, stock] });
          }} />
          <p className="field-note">상위 5종목에 들어도 사지 않고 그 자리를 비워 둡니다. 이미 든 종목은 규칙대로 팝니다.</p>
        </div>

        {!isDefault && (
          <p className="tuning-warning" role="note">기본값과 달라 과거 자료로 시험해 보지 않은 설정입니다.</p>
        )}
        </>}
        <div className="tuning-buttons">
          <button className="primary-button" disabled={!dirty || !per || !stop || saving}>저장</button>
          {!fixed && <button type="button" className="ghost-button" disabled={isDefault} onClick={() => change(defaults)}>검증된 기본값으로</button>}
        </div>
        {message ? <p className={message.error ? "inline-error" : "inline-note"} role={message.error ? "alert" : "status"}>{message.text}</p>
          : dirty && <p className="inline-note">아직 저장하지 않았습니다.</p>}
        {!fixed && <p className="field-note">기본값은 과거 자료로 고르고 같은 자료로 확인한 값이라, 시험 성적은 실제보다 좋게 나왔습니다. 앞으로의 수익을 뜻하지 않습니다.</p>}
      </form>
      <Restart key={view.mode} mode={view.mode} current={view.settings.start_cash[view.mode].replace(/\.\d+$/, "")}
        algorithm={view.settings.algorithm[view.mode]} send={send} />
    </section>
  );
}
