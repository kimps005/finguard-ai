"""Per-request quality and cost metrics, one JSONL line per chat request.

The record has fixed keys and numbers or fixed vocabulary only: never questions, account numbers, amounts,
warning texts, exception messages, stock names or credentials. The metrics object lives in a ContextVar and is
mutable, so LangGraph nodes and `asyncio.to_thread` calls (which copy the context) all write to the same object.
Once a request is finished the object is closed and late records (background price-card work) are ignored.
This module must not import `backend.timing`: timing imports it.
"""

from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import secrets
from threading import Lock
from time import perf_counter
from zoneinfo import ZoneInfo


logger = logging.getLogger(__name__)
KST = ZoneInfo("Asia/Seoul")
DEFAULT_DIR = Path(__file__).resolve().parents[1] / "data" / "metrics"
SCHEMA_KEYS = (
    "request_id", "started_at", "kind", "status", "intent_type", "target_count", "total_seconds", "stages", "llm",
    "fallback", "fallback_reasons", "local_report", "local_report_reason", "kept_claims", "dropped_claims",
    "dropped_sentences", "dropped_by_reason", "warnings",
)
SENTENCE_REASONS = ("sentence", "foreign")
_write_lock = Lock()


def _llm_entry() -> dict:
    return {"calls": 0, "failures": 0, "seconds": 0.0, "input_tokens": 0, "output_tokens": 0}


@dataclass
class RequestMetrics:
    request_id: str
    started_at: datetime
    closed: bool = False
    kind: str = "chat"
    intent_type: str | None = None
    target_count: int = 0
    total_seconds: float = 0.0
    stages: dict[str, float] = field(default_factory=dict)
    llm: dict[str, dict] = field(default_factory=dict)
    fallback: bool = False
    fallback_reasons: list[str] = field(default_factory=list)
    local_report: bool = False
    local_report_reason: str | None = None
    kept_claims: int = 0
    dropped_claims: int = 0
    dropped_sentences: int = 0
    dropped_by_reason: dict[str, int] = field(default_factory=dict)
    warnings: int = 0
    started_clock: float = field(default_factory=perf_counter, repr=False)

    def record(self, status: str) -> dict:
        return {
            "request_id": self.request_id,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "kind": self.kind,
            "status": status,
            "intent_type": self.intent_type,
            "target_count": self.target_count,
            "total_seconds": round(self.total_seconds, 3),
            "stages": {name: round(seconds, 3) for name, seconds in self.stages.items()},
            "llm": {model: {**entry, "seconds": round(entry["seconds"], 3)} for model, entry in self.llm.items()},
            "fallback": self.fallback,
            "fallback_reasons": list(self.fallback_reasons),
            "local_report": self.local_report,
            "local_report_reason": self.local_report_reason,
            "kept_claims": self.kept_claims,
            "dropped_claims": self.dropped_claims,
            "dropped_sentences": self.dropped_sentences,
            "dropped_by_reason": dict(self.dropped_by_reason),
            "warnings": self.warnings,
        }


_current: ContextVar[RequestMetrics | None] = ContextVar("request_metrics", default=None)


def new_request_id() -> str:
    return secrets.token_hex(6)


def begin(request_id: str | None = None) -> RequestMetrics:
    metrics = RequestMetrics(request_id or new_request_id(), datetime.now(KST))
    _current.set(metrics)
    return metrics


def current() -> RequestMetrics | None:
    metrics = _current.get()
    return None if metrics is None or metrics.closed else metrics


def stage(name: str, seconds: float, status: str, fields: dict) -> None:
    if (metrics := current()) is None:
        return
    if name == "llm":
        model = fields.get("model")
        if not isinstance(model, str):
            return
        entry = metrics.llm.setdefault(model, _llm_entry())
        entry["calls"] += 1
        entry["failures"] += status == "failed"
        entry["seconds"] += seconds
    elif name.startswith("chat.") and name != "chat.total":
        metrics.stages[name] = max(metrics.stages.get(name, 0.0), seconds)


def tokens(model: str, usage: dict[str, dict]) -> None:
    if (metrics := current()) is None:
        return
    entry = metrics.llm.setdefault(model, _llm_entry())
    for item in (usage or {}).values():
        entry["input_tokens"] += int(item.get("input_tokens") or 0)
        entry["output_tokens"] += int(item.get("output_tokens") or 0)


def fallback(kind: str) -> None:
    if (metrics := current()) is None:
        return
    metrics.fallback = True
    if kind not in metrics.fallback_reasons:
        metrics.fallback_reasons.append(kind)


def answer(*, intent: str | None = None, targets: int | None = None, kept: int | None = None,
           dropped: dict[str, int] | None = None, local_reason: str | None = None,
           warnings: int | None = None) -> None:
    if (metrics := current()) is None:
        return
    if intent is not None:
        metrics.intent_type = intent
    if targets is not None:
        metrics.target_count = targets
    if kept is not None:
        metrics.kept_claims = kept
    if dropped is not None:
        counts = {reason: int(count) for reason, count in dropped.items() if count}
        metrics.dropped_by_reason = counts
        metrics.dropped_sentences = sum(count for reason, count in counts.items() if reason in SENTENCE_REASONS)
        metrics.dropped_claims = sum(count for reason, count in counts.items() if reason not in SENTENCE_REASONS)
    if local_reason is not None:
        metrics.local_report = True
        metrics.local_report_reason = local_reason
    if warnings is not None:
        metrics.warnings = warnings


def finish(metrics: RequestMetrics, status: str) -> dict | None:
    if metrics.closed:
        return None
    metrics.closed = True
    metrics.total_seconds = perf_counter() - metrics.started_clock
    record = metrics.record(status)
    write(record)
    return record


def write(record: dict) -> None:
    try:
        directory = Path(os.getenv("METRICS_DIR", "").strip() or DEFAULT_DIR)
        started = datetime.fromisoformat(record["started_at"]).astimezone(KST)
        line = json.dumps(record, ensure_ascii=False)
        with _write_lock:
            directory.mkdir(parents=True, exist_ok=True)
            with open(directory / f"requests-{started:%Y-%m-%d}.jsonl", "a", encoding="utf-8") as file:
                file.write(line + "\n")
    except Exception as exc:
        logger.warning("Request metrics write failed (%s)", type(exc).__name__)
