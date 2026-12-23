import Link from "next/link";
import { LockKeyhole, ShieldCheck } from "lucide-react";

export default function Topbar({ page, onLock }: { page: "dashboard" | "bot"; onLock?: () => void }) {
  return (
    <header className="topbar">
      <div className="shell topbar-inner">
        <span className="brand">
          <span className="brand-mark" aria-hidden="true"><ShieldCheck size={16} strokeWidth={2.4} /></span>
          FinGuard
        </span>
        <nav className="topbar-nav" aria-label="화면">
          <Link href="/" aria-current={page === "dashboard" ? "page" : undefined}>대시보드</Link>
          <Link href="/bot" aria-current={page === "bot" ? "page" : undefined}>봇</Link>
        </nav>
        {onLock && <button type="button" className="ghost-button" onClick={onLock}>
          <LockKeyhole size={14} aria-hidden="true" /> 잠그기
        </button>}
      </div>
    </header>
  );
}
