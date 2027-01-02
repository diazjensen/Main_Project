"""Phase 3: one command goes from a URL and requirements to test results."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from cli import main
from core.models import Report, SiteMap, TestResult
from tests.saved_answers import ADD_CASE, DELETE_CASE, REQUIREMENTS, SavedLLM

ADD: list[dict[str, Any]] = [
    {"action": "fill", "element_id": "NEW", "value": "Buy milk {{run}}"},
    {"action": "press", "element_id": "NEW", "value": "Enter"},
    {"action": "expect_visible", "locator": {"by": "text", "value": "Buy milk {{run}}"}},
]
DELETE: list[dict[str, Any]] = [
    {"action": "click", "element_id": "DELETE"},
    {"action": "expect_hidden", "locator": {"by": "text", "value": "Read the welcome note"}},
]
PLAN = {"tests": [ADD_CASE, DELETE_CASE]}


def written(**steps: list[dict[str, Any]]) -> dict[str, Any]:
    return {"tests": [{"test_id": name, "steps": value} for name, value in steps.items()]}


Run = Callable[..., tuple[int, Path]]


@pytest.fixture
def run(
    todo_good: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Run:
    monkeypatch.setenv("ALLOWED_PRIVATE_ORIGINS", todo_good)
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("STEP_TIMEOUT", "2")
    monkeypatch.setenv("QUIET_TIME", "0.2")
    requirements = tmp_path / "requirements.md"
    requirements.write_text("Add with Enter. Delete. Pleasant.")

    def steps(*parts: dict[str, Any]) -> list[dict[str, Any]]:
        # IDs on the first page of todo_good, in page order.
        ids = {"NEW": "e2", "DELETE": "e10"}
        filled = [
            {**part, "element_id": ids[part["element_id"]]} if "element_id" in part else part
            for part in parts
        ]
        return [{"action": "goto", "value": todo_good}, *filled]

    def start(
        *flags: str, answers: list[Any] | None = None, llm: SavedLLM | None = None
    ) -> tuple[int, Path]:
        generated = {"T1": steps(*ADD), "T2": steps(*DELETE)}
        if "--yes" in flags and "--allow-risky" not in flags:
            del generated["T2"]
        saved = answers if answers is not None else [REQUIREMENTS, PLAN, written(**generated)]
        llm = llm or SavedLLM(*saved)
        args = [todo_good, str(requirements), "--run-id", "run1", *flags]
        return main(args, llm), tmp_path / "storage" / "run1"

    return start


def test_full_run_on_todo_good(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    code, folder = run("--yes", "--allow-risky")
    output = capsys.readouterr().out
    assert code == 0, output
    assert "R1  Passed" in output
    for text in ("R3", "not testable", "No clear result.", "T1", "passed", "2 of 2 tests passed"):
        assert text in output
    assert "The AI explorer is not set up" in output
    assert SiteMap.model_validate_json((folder / "site_map.json").read_text()).pages
    plan = json.loads((folder / "plan.json").read_text())
    assert [item["id"] for item in plan["requirements"]] == ["R1", "R2", "R3"]
    assert [item["id"] for item in plan["tests"]] == ["T1", "T2"]
    for test_id in ("T1", "T2"):
        result = TestResult.model_validate_json((folder / test_id / "result.json").read_text())
        assert result.status == "passed"
        assert json.loads((folder / test_id / "steps.json").read_text())[0]["action"] == "goto"


def test_nothing_runs_without_approval(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("builtins.input", lambda _: "n")
    llm = SavedLLM(REQUIREMENTS, PLAN)
    code, folder = run(llm=llm)
    assert code == 2
    assert len(llm.prompts) == 2
    assert not (folder / "T1").exists()


def test_risky_test_needs_its_own_approval(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    code, folder = run("--yes")
    assert code == 1
    assert (folder / "T1/result.json").exists()
    assert not (folder / "T2").exists()
    assert "T2: not run, because it is risky" in capsys.readouterr().out


def test_one_bad_test_does_not_stop_the_others(
    run: Run, todo_good: str, capsys: pytest.CaptureFixture[str]
) -> None:
    visible = {"action": "expect_visible", "locator": {"by": "test_id", "value": "counter"}}
    good: list[dict[str, Any]] = [{"action": "goto", "value": todo_good}, visible]
    code, folder = run(
        "--yes",
        "--allow-risky",
        answers=[REQUIREMENTS, PLAN, written(T1=[], T2=good), *[written(T1=[])] * 2],
    )
    assert code == 1
    assert "T1: not run, because no valid steps were generated" in capsys.readouterr().out
    assert (folder / "T2/result.json").exists()


def test_failed_test_shows_its_error(
    run: Run, todo_good: str, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = {"action": "expect_visible", "locator": {"by": "text", "value": "No such text"}}
    failing = written(T1=[{"action": "goto", "value": todo_good}, missing])
    code, _ = run("--yes", answers=[REQUIREMENTS, PLAN, failing, diagnosis()])
    assert code == 1
    output = capsys.readouterr().out
    assert "T1: failed" in output
    assert "expect_visible" in output


def diagnosis(**changes: Any) -> dict[str, Any]:
    found = {
        "test_id": "T1",
        "label": "APP_BUG",
        "confidence": 0.5,
        "reason": "The text is missing.",
        "evidence_ids": ["ev6"],
        "suggested_fix": "Show the text.",
    }
    return {"diagnoses": [{**found, **changes}]}


def test_report_explains_failures(
    run: Run, todo_good: str, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = {"action": "expect_visible", "locator": {"by": "text", "value": "No such text"}}
    failing = written(T1=[{"action": "goto", "value": todo_good}, missing])
    _, folder = run("--yes", answers=[REQUIREMENTS, PLAN, failing, diagnosis()])
    output = capsys.readouterr().out
    for text in ("T1: APP_BUG", "50%", "Needs review", "The text is missing.", "R1  Failed"):
        assert text in output
    assert "R2  Not tested" in output  # Its only test is risky and was not approved.
    assert "R3  Not tested" in output
    report = Report.model_validate_json((folder / "report.json").read_text())
    assert [item.status for item in report.requirements] == ["Failed", "Not tested", "Not tested"]
    assert "The text is missing." in (folder / "report.html").read_text()


def test_report_is_written_without_a_diagnosis(
    run: Run, todo_good: str, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = {"action": "expect_visible", "locator": {"by": "text", "value": "No such text"}}
    failing = written(T1=[{"action": "goto", "value": todo_good}, missing])
    wrong = diagnosis(evidence_ids=["ev99"])
    code, folder = run("--yes", answers=[REQUIREMENTS, PLAN, failing, *[wrong] * 3])
    assert code == 1
    assert "T1: no diagnosis, because" in capsys.readouterr().out
    report = Report.model_validate_json((folder / "report.json").read_text())
    assert report.requirements[0].status == "Inconclusive"


def test_problems_are_reported_without_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STORAGE_DIR", str(tmp_path))
    requirements = tmp_path / "requirements.md"
    assert main(["http://localhost:49999/", str(requirements)], SavedLLM()) == 2
    assert "requirements.md" in capsys.readouterr().err
    requirements.write_text("Add")
    assert main(["http://localhost:49999/", str(requirements)], SavedLLM(REQUIREMENTS)) == 2
    assert "Blocked internal address" in capsys.readouterr().err
    assert main(["http://localhost:49999/", str(requirements), "--run-id", "../x"], SavedLLM()) == 2
    assert "run ID" in capsys.readouterr().err
