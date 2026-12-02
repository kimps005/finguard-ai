import asyncio
import json

from scripts import verify_answers as verify


def test_calibrate_saves_each_finished_label(tmp_path, monkeypatch):
    cases = verify.load_cases(verify.CASES)
    labels = json.loads(verify.LABELS.read_text("utf-8"))["labels"][:2]
    path = tmp_path / "calibration.json"
    seen = []

    async def claim(self, claim, context):
        if path.exists():
            seen.append(len(json.loads(path.read_text("utf-8"))["labels"]))
        return {"verdict": "supported", "issues": [], "sentences": [], "error": None}

    monkeypatch.setattr(verify.Judge, "claim", claim)
    monkeypatch.setattr(verify.Judge, "__init__", lambda self: None)
    rows = asyncio.run(verify.calibrate(labels, cases, {"kind": "calibration"}, path))
    saved = json.loads(path.read_text("utf-8"))
    assert [row["id"] for row in rows] == [row["id"] for row in labels]
    assert len(saved["labels"]) == 2 and saved["complete"] is False
    assert seen == [1]  # the first label was on disk before the second was judged
