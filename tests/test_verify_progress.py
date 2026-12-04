import asyncio
import json

from scripts import verify_answers as verify


def test_calibrate_saves_each_finished_case(tmp_path, monkeypatch):
    cases = verify.load_cases(verify.CASES)
    rows = json.loads(verify.LABELS.read_text("utf-8"))["labels"]
    first, second = rows[0]["case"], next(row["case"] for row in rows if row["case"] != rows[0]["case"])
    labels = [row for row in rows if row["case"] in (first, second)]
    path = tmp_path / "calibration.json"
    seen = []

    async def claims(self, claims, context):
        if path.exists():
            seen.append(len(json.loads(path.read_text("utf-8"))["labels"]))
        return [{"verdict": "supported", "issues": [], "sentences": [], "error": None} for _ in claims]

    monkeypatch.setattr(verify.Judge, "claims", claims)
    monkeypatch.setattr(verify.Judge, "__init__", lambda self: None)
    rows = asyncio.run(verify.calibrate(labels, cases, {"kind": "calibration"}, path))
    saved = json.loads(path.read_text("utf-8"))
    assert [row["id"] for row in rows] == [row["id"] for row in labels]
    assert len(saved["labels"]) == len(labels) and saved["complete"] is False
    # The first case's labels were on disk before the second case was judged.
    assert seen == [sum(row["case"] == first for row in labels)]
