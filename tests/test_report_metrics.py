from datetime import date
from decimal import Decimal
import json

from scripts import report_metrics as report


def rec(day="2026-12-05", *, status="ok", seconds=1.0, calls=1, fallback=False, local=False,
        kept=0, dropped=0, sentences=0, tokens=None, model="q"):
    llm = {model: {"calls": calls, "failures": 0, "seconds": 1.0, **(tokens or {"input_tokens": 0, "output_tokens": 0})}} if calls else {}
    return {"request_id": "a" * 12, "started_at": f"{day}T10:00:00+09:00", "kind": "chat", "status": status,
            "total_seconds": seconds, "llm": llm, "fallback": fallback, "local_report": local,
            "kept_claims": kept, "dropped_claims": dropped, "dropped_sentences": sentences}


def test_percentile_nearest_rank():
    values = [Decimal(n) for n in range(1, 11)]
    assert report.percentile(values, 50) == Decimal(5)
    assert report.percentile(values, 95) == Decimal(10)
    assert report.percentile([], 50) is None


def test_summarize_rates_and_tokens():
    records = [
        rec(seconds=2, kept=4, dropped=1, tokens={"input_tokens": 100, "output_tokens": 10}),
        rec(seconds=4, fallback=True, kept=2, dropped=1, sentences=2,
            tokens={"input_tokens": 50, "output_tokens": 5}, model="g"),
        rec(seconds=6, local=True, status="failed", tokens={"input_tokens": 10, "output_tokens": 1}),
        rec(seconds=1, calls=0),
    ]
    summary = report.summarize(records)
    assert summary["requests"] == 4
    assert summary["ok_rate"] == Decimal("0.750")
    assert summary["fallback_rate"] == Decimal("0.333")
    assert summary["local_report_rate"] == Decimal("0.250")
    assert summary["drop_rate"] == Decimal("0.250")
    assert summary["dropped_sentences"] == 2
    assert summary["p50_seconds"] == Decimal("2.000") and summary["p95_seconds"] == Decimal("6.000")
    assert summary["tokens"] == {"q": {"input": 110, "output": 11}, "g": {"input": 50, "output": 5}}
    empty = report.summarize([])
    assert empty["requests"] == 0 and empty["fallback_rate"] is None and empty["p95_seconds"] is None


def test_load_skips_broken_lines_and_filters_dates(tmp_path):
    (tmp_path / "requests-2026-12-04.jsonl").write_text(json.dumps(rec("2026-12-04")) + "\n", encoding="utf-8")
    (tmp_path / "requests-2026-12-05.jsonl").write_text(
        json.dumps(rec("2026-12-05")) + "\n{broken\n\n" + json.dumps(rec("2026-12-05")) + "\n", encoding="utf-8")
    (tmp_path / "requests-2026-12-06.jsonl").write_text(json.dumps(rec("2026-12-06")) + "\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    records, broken = report.load(tmp_path, date(2026, 12, 5), date(2026, 12, 5))
    assert len(records) == 2 and broken == 1
    records, broken = report.load(tmp_path, None, None)
    assert len(records) == 4 and broken == 1
    assert report.load(tmp_path / "missing", None, None) == ([], 0)


def test_main_prints_period_blocks(tmp_path, capsys):
    for day in ("2026-12-04", "2026-12-05"):
        (tmp_path / f"requests-{day}.jsonl").write_text(json.dumps(rec(day)) + "\n{x\n", encoding="utf-8")
    assert report.main(["--dir", str(tmp_path), "--by", "day"]) == 0
    out = capsys.readouterr().out
    assert "2026-12-04" in out and "2026-12-05" in out and "p95" in out
    assert "깨진 줄 2개를 건너뛰었습니다." in out
    assert report.main(["--dir", str(tmp_path), "--by", "all"]) == 0
    assert "전체" in capsys.readouterr().out


def test_main_week_groups_by_iso_monday(tmp_path, capsys):
    for day in ("2026-12-03", "2026-12-06", "2026-12-07"):
        (tmp_path / f"requests-{day}.jsonl").write_text(json.dumps(rec(day)) + "\n", encoding="utf-8")
    assert report.main(["--dir", str(tmp_path), "--by", "week"]) == 0
    out = capsys.readouterr().out
    assert "2026-11-30" in out and "2026-12-07" in out


def test_main_without_records_says_so(tmp_path, capsys):
    assert report.main(["--dir", str(tmp_path)]) == 0
    assert "기록이 없습니다" in capsys.readouterr().out
