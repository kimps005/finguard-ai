import json

from tests.test_verify_answers import Model, calibrated, offline, results, reviewed, truth  # noqa: F401
from scripts import verify_answers as verify


def test_a_failed_calibration_runs_only_when_named_and_accepted(reviewed, tmp_path, monkeypatch, capsys):
    assert calibrated(monkeypatch, Model()) == 1
    (path,) = sorted((tmp_path / "out").glob("calibration-*.json"))
    assert verify.main(["--run", "--yes", "--calibration", str(path)]) == 2
    assert verify.main(["--run", "--yes", "--accept-calibration"]) == 2
    assert "--calibration" in capsys.readouterr().out
    monkeypatch.setattr(verify.llm, "invoke", Model())
    assert verify.main(["--run", "--yes", "--limit", "1", "--calibration", str(path), "--accept-calibration"]) == 3
    (run,) = results(tmp_path, "run")
    assert run["calibration"] == path.name
    assert run["calibration_accepted"]["passed"] is False and run["calibration_accepted"]["criteria"]


def test_accepting_still_needs_the_same_judge(reviewed, tmp_path, monkeypatch):
    assert calibrated(monkeypatch, Model()) == 1
    (path,) = sorted((tmp_path / "out").glob("calibration-*.json"))
    monkeypatch.setenv("JUDGE_MODEL", "gemini-other")
    assert verify.main(["--run", "--yes", "--calibration", str(path), "--accept-calibration"]) == 2


def test_a_passed_run_records_no_acceptance(reviewed, tmp_path, monkeypatch):
    assert calibrated(monkeypatch, Model(verdict=truth)) == 0
    monkeypatch.setattr(verify.llm, "invoke", Model())
    assert verify.main(["--run", "--yes", "--limit", "1"]) == 3
    (run,) = results(tmp_path, "run")
    assert run["calibration_accepted"] is None
    json.dumps(run)
