import type { FormEvent } from "react";
import { ArrowRight, LoaderCircle } from "lucide-react";
import { LOCKED_MESSAGE, formatRemaining } from "../lib/pin-lockout";

export default function LockCard({ title, reason, value, onChange, onSubmit, checking, error, lockedFor }: {
  title: string;
  reason: string;
  value: string;
  onChange: (value: string) => void;
  onSubmit: (event: FormEvent<HTMLFormElement>) => void;
  checking: boolean;
  error: string;
  lockedFor: number | null;
}) {
  const locked = lockedFor !== null;
  return (
    <main className="lock-page">
      <form className="lock-card" onSubmit={onSubmit}>
        <h1>{title}</h1>
        <p>{reason}</p>
        <label htmlFor="pin">접근 PIN</label>
        <input id="pin" type="password" value={value} onChange={(event) => onChange(event.target.value)}
          autoComplete="off" maxLength={128} required autoFocus disabled={locked}
          aria-describedby={error || locked ? "pin-error" : undefined} />
        {locked ? (
          <p id="pin-error" className="inline-error" role="alert">
            {LOCKED_MESSAGE} {formatRemaining(lockedFor)} 후 다시 시도해 주세요.
          </p>
        ) : error && <p id="pin-error" className="inline-error" role="alert">{error}</p>}
        <button className="primary-button" disabled={checking || locked || !value.trim()}>
          {checking ? <><LoaderCircle size={16} className="animate-spin motion-reduce:animate-none" aria-hidden="true" /> 확인 중</>
            : <>잠금 해제 <ArrowRight size={16} aria-hidden="true" /></>}
        </button>
      </form>
    </main>
  );
}
