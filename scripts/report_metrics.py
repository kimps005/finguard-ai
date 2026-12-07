r"""Aggregate the per-request metrics JSONL files (data/metrics/requests-YYYY-MM-DD.jsonl).

Usage (Windows; Linux/macOS: ./.venv/bin/python):

  .venv\Scripts\python.exe scripts\report_metrics.py --by day
  .venv\Scripts\python.exe scripts\report_metrics.py --by week --since 2026-12-01 --until 2026-12-31
  .venv\Scripts\python.exe scripts\report_metrics.py --dir D:\metrics --by all

--dir defaults to the METRICS_DIR environment variable, else <repo>/data/metrics. Rates are Decimal
(three decimals); p50/p95 are nearest-rank over each request's total_seconds.
"""

import argparse
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
import json
import math
import os
from pathlib import Path
import re
import sys


DEFAULT_DIR = Path(__file__).resolve().parents[1] / "data" / "metrics"
FILE_PATTERN = re.compile(r"^requests-(\d{4}-\d{2}-\d{2})\.jsonl$")
RATE = Decimal("0.001")


def load(directory: Path, since: date | None, until: date | None) -> tuple[list[dict], int]:
    """Records from the dated files inside [since, until] and the number of unreadable lines."""
    records: list[dict] = []
    broken = 0
    if not directory.is_dir():
        return records, broken
    for path in sorted(directory.iterdir()):
        match = FILE_PATTERN.match(path.name)
        if not match:
            continue
        try:
            day = date.fromisoformat(match.group(1))
        except ValueError:
            continue
        if (since and day < since) or (until and day > until):
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except ValueError:
                broken += 1
                continue
            if isinstance(record, dict):
                records.append(record)
            else:
                broken += 1
    return records, broken


def percentile(values: list[Decimal], q: int) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(Decimal(q) / 100 * len(ordered)))
    return ordered[rank - 1]


def rate(numerator: int, denominator: int) -> Decimal | None:
    if denominator == 0:
        return None
    return (Decimal(numerator) / Decimal(denominator)).quantize(RATE, rounding=ROUND_HALF_UP)


def seconds(values: list[Decimal], q: int) -> Decimal | None:
    value = percentile(values, q)
    return None if value is None else value.quantize(RATE, rounding=ROUND_HALF_UP)


def summarize(records: list[dict]) -> dict:
    llm_requests = [r for r in records if sum(e.get("calls", 0) for e in (r.get("llm") or {}).values()) > 0]
    kept = sum(int(r.get("kept_claims") or 0) for r in records)
    dropped = sum(int(r.get("dropped_claims") or 0) for r in records)
    tokens: dict[str, dict[str, int]] = {}
    for record in records:
        for model, entry in (record.get("llm") or {}).items():
            total = tokens.setdefault(model, {"input": 0, "output": 0})
            total["input"] += int(entry.get("input_tokens") or 0)
            total["output"] += int(entry.get("output_tokens") or 0)
    durations = [Decimal(str(r.get("total_seconds") or 0)) for r in records]
    return {
        "requests": len(records),
        "ok_rate": rate(sum(r.get("status") == "ok" for r in records), len(records)),
        "fallback_rate": rate(sum(bool(r.get("fallback")) for r in llm_requests), len(llm_requests)),
        "local_report_rate": rate(sum(bool(r.get("local_report")) for r in records), len(records)),
        "drop_rate": rate(dropped, dropped + kept),
        "dropped_sentences": sum(int(r.get("dropped_sentences") or 0) for r in records),
        "p50_seconds": seconds(durations, 50),
        "p95_seconds": seconds(durations, 95),
        "tokens": tokens,
    }


def period_key(record: dict, by: str) -> str:
    if by == "all":
        return "전체"
    day = str(record.get("started_at") or "")[:10]
    try:
        parsed = date.fromisoformat(day)
    except ValueError:
        return "날짜 없음"
    if by == "week":
        return (parsed - timedelta(days=parsed.weekday())).isoformat()
    if by == "month":
        return day[:7]
    return day


def show(value: Decimal | None) -> str:
    return "-" if value is None else str(value)


def render(label: str, summary: dict) -> str:
    lines = [
        f"[{label}] 요청 {summary['requests']}건",
        f"  성공 비율 {show(summary['ok_rate'])} · Gemini 대체 비율 {show(summary['fallback_rate'])}"
        f" · 로컬 리포트 비율 {show(summary['local_report_rate'])}",
        f"  Drop 비율 {show(summary['drop_rate'])} · Drop된 문장 {summary['dropped_sentences']}개",
        f"  지연(초) p50 {show(summary['p50_seconds'])} · p95 {show(summary['p95_seconds'])}",
    ]
    for model, total in sorted(summary["tokens"].items()):
        lines.append(f"  토큰 {model}: 입력 {total['input']} · 출력 {total['output']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="요청 지표(JSONL)를 기간별로 집계합니다.")
    parser.add_argument("--dir", type=Path, default=Path(os.environ.get("METRICS_DIR") or DEFAULT_DIR))
    parser.add_argument("--since", type=date.fromisoformat, help="YYYY-MM-DD (포함)")
    parser.add_argument("--until", type=date.fromisoformat, help="YYYY-MM-DD (포함)")
    parser.add_argument("--by", choices=("day", "week", "month", "all"), default="day")
    args = parser.parse_args(argv)

    records, broken = load(args.dir, args.since, args.until)
    if not records:
        print("집계할 요청 지표 기록이 없습니다.")
    groups: dict[str, list[dict]] = defaultdict(list)
    for record in records:
        groups[period_key(record, args.by)].append(record)
    for label in sorted(groups):
        print(render(label, summarize(groups[label])))
    if broken:
        print(f"깨진 줄 {broken}개를 건너뛰었습니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
