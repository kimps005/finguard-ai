"use client";

import { useState, type FormEvent } from "react";
import type { Send } from "./bot-screen";

const today = () => new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Seoul" }).format(new Date());

/** 증권사 앱에서 실제로 사고판 내용을 적는 칸. 나눠 체결됐으면 여러 번 적는다. */
export default function FillForm({ side, code, name, quantity, price, since, send, onDone }: {
  side: "buy" | "sell";
  code: string;
  name: string;
  quantity: number | null;
  price: string | null;
  since: string;
  send: Send;
  onDone: () => void;
}) {
  const [form, setForm] = useState({
    trade_date: today(), quantity: quantity ? String(quantity) : "", price: price ? price.replace(/\.0+$/, "") : "", fee: "",
  });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const set = (key: keyof typeof form) => (event: { target: { value: string } }) => setForm({ ...form, [key]: event.target.value });

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (saving) return;
    setSaving(true);
    const problem = await send("POST", "fills", {
      trade_date: form.trade_date, side, stock_code: code, quantity: Number(form.quantity),
      price: form.price, fee: form.fee || "0",
    });
    setSaving(false);
    if (problem) setError(problem);
    else onDone();
  }

  return (
    <form className="fill-form" onSubmit={submit} aria-label={`${name} ${side === "buy" ? "산" : "판"} 기록`}>
      <label>{side === "buy" ? "산 날" : "판 날"}<input type="date" value={form.trade_date} min={since} max={today()} onChange={set("trade_date")} required /></label>
      <label>수량(주)<input inputMode="numeric" pattern="[0-9]+" title="1 이상의 정수" value={form.quantity} onChange={set("quantity")} required /></label>
      <label>1주 가격(원)<input inputMode="decimal" pattern="[0-9]+(\.[0-9]{1,2})?" title="숫자만 적어 주세요" value={form.price} onChange={set("price")} required /></label>
      <label>수수료와 세금(원)<input inputMode="decimal" pattern="[0-9]+(\.[0-9]{1,2})?" title="숫자만 적어 주세요" placeholder="0" value={form.fee} onChange={set("fee")} /></label>
      <div className="fill-form-buttons">
        <button className="primary-button" disabled={saving}>{side === "buy" ? "산 기록 저장" : "판 기록 저장"}</button>
        <button type="button" className="ghost-button" onClick={onDone}>닫기</button>
      </div>
      {error && <p className="inline-error" role="alert">{error}</p>}
    </form>
  );
}
