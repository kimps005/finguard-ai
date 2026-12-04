"""--repeat sets the answers per case; fewer than three is a reduced run with no verdict, like --limit."""

import pytest

from tests.test_verify_answers import CASES, Model, calibrated, offline, results, reviewed  # noqa: F401
from scripts import verify_answers as verify


def test_one_answer_per_case_is_a_reduced_run(reviewed, tmp_path, monkeypatch, capsys):
    assert calibrated(monkeypatch) == 0
    model = Model()
    monkeypatch.setattr(verify.llm, "invoke", model)
    assert verify.main(["--run", "--yes", "--repeat", "1"]) == 3
    (data,) = results(tmp_path, "run")
    assert data["repeat"] == 1 and data["reduced"] is True and data["passed"] is None
    assert len(data["runs"]) == len(CASES) and data["complete"] is True
    assert sum(call[0] == "answer" for call in model.calls) == len(CASES)
    assert data["criteria"]["이 모델 몫의 실행이 모두 있음"]["value"] == f"{len(CASES)}/{len(CASES)}"
    assert "축소 실행" in capsys.readouterr().out


def test_the_default_is_three_and_gives_a_verdict(reviewed, tmp_path, monkeypatch):
    assert calibrated(monkeypatch) == 0
    monkeypatch.setattr(verify.llm, "invoke", Model())
    assert verify.main(["--run", "--yes"]) == 0
    (data,) = results(tmp_path, "run")
    assert data["repeat"] == 3 and data["reduced"] is False and data["passed"] is True


def test_more_than_three_still_gives_a_verdict(reviewed, tmp_path, monkeypatch):
    assert calibrated(monkeypatch) == 0
    monkeypatch.setattr(verify.llm, "invoke", Model())
    assert verify.main(["--run", "--yes", "--repeat", "4", "--limit", "1"]) == 3  # --limit still reduces
    (data,) = results(tmp_path, "run")
    assert data["repeat"] == 4 and [run["repeat"] for run in data["runs"]] == [1, 2, 3, 4]


def test_the_announcement_counts_the_chosen_repeats(reviewed, monkeypatch, capsys):
    assert calibrated(monkeypatch) == 0
    capsys.readouterr()
    assert verify.main(["--run", "--repeat", "1"]) == 2
    out = capsys.readouterr().out
    assert f"{len(CASES)}회" in out and f"{len(CASES) * 2}회" in out and "--yes" in out


@pytest.mark.parametrize("argv", [["--calibrate", "--yes", "--repeat", "1"], ["--run", "--repeat", "0"]])
def test_repeat_is_for_run_only_and_positive(reviewed, argv, capsys):
    try:
        assert verify.main(argv) == 2
    except SystemExit as exit:  # argparse rejects 0
        assert exit.code == 2
