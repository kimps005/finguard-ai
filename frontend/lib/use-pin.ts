"use client";

import { useCallback, useEffect, useState } from "react";
import { LOCKED_MESSAGE, retryAfterSeconds } from "./pin-lockout";

export const PIN_KEY = "finguard-app-pin";
export const PIN_HEADER = "X-App-Pin";

/** 대시보드와 같은 저장 위치를 써서, 한 화면에서 잠금을 풀면 다른 화면도 풀린다. */
export function usePin() {
  const [pin, setPin] = useState("");
  const [checking, setChecking] = useState(true);
  const [error, setError] = useState("");
  const [lockedUntil, setLockedUntil] = useState<number | null>(null);
  const [now, setNow] = useState(() => Date.now());

  const lock = useCallback((message = "", retryAfter?: number) => {
    sessionStorage.removeItem(PIN_KEY);
    setPin("");
    setError(message);
    setLockedUntil(retryAfter ? Date.now() + retryAfter * 1000 : null);
    setChecking(false);
  }, []);

  const unlock = useCallback(async (candidate: string) => {
    setChecking(true);
    setError("");
    try {
      const response = await fetch("/api/account", { method: "HEAD", headers: { [PIN_HEADER]: candidate } });
      const retryAfter = retryAfterSeconds(response);
      if (retryAfter !== null) lock(LOCKED_MESSAGE, retryAfter);
      else if (response.status === 401) lock("접근 PIN을 확인해 주세요.");
      else if (!response.ok) setError("접근을 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.");
      else {
        sessionStorage.setItem(PIN_KEY, candidate);
        setPin(candidate);
      }
    } catch {
      setError("사이트에 연결할 수 없습니다.");
    } finally {
      setChecking(false);
    }
  }, [lock]);

  useEffect(() => {
    const stored = sessionStorage.getItem(PIN_KEY);
    if (stored) void unlock(stored);
    else setChecking(false);
  }, [unlock]);

  useEffect(() => {
    if (lockedUntil === null) return;
    const timer = window.setInterval(() => {
      setNow(Date.now());
      if (Date.now() >= lockedUntil) {
        setLockedUntil(null);
        setError("");
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [lockedUntil]);

  return { pin, checking, error, lockedFor: lockedUntil === null ? null : Math.max(0, lockedUntil - now), lock, unlock };
}
