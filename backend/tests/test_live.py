"""Tests that call the real LLM. Run with: uv run pytest -m live -n 0

They need LLM_PROVIDER, LLM_MODEL and the provider's own setting.
"""

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest

from cli import FileSettings, main
from core.ai_explorer import explore_site
from core.config import parse_origin
from core.diagnoser import Failure, diagnose
from core.executor import run_test
from core.llm import LLM, build_model
from core.models import Diagnosis, Report, Requirement, Steps, TestCase
from core.planner import split_requirements
from tests.conftest import DEMO_APPS, serve
from tests.test_executor import ADD_BLANK, COMPLETED, COUNT_LEFT, COUNTER, DELETE

pytestmark = pytest.mark.live

REQUIREMENTS = DEMO_APPS / "REQUIREMENTS.md"


def test_requirements_are_split_and_vague_ones_marked() -> None:
    text = REQUIREMENTS.read_text().replace(
        "\nEach new visitor", "10. The app is modern and pleasant to use.\n\nEach new visitor"
    )
    found = asyncio.run(split_requirements(LLM(build_model(FileSettings())), text))
    # The LLM may split "pressing Enter or clicking Add" into two requirements.
    assert len(found) >= 10
    assert [item.text for item in found if not item.testable] == [found[-1].text]
    assert "pleasant" in found[-1].text


def run(url: str, storage: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[int, dict[str, str]]:
    """Run the whole command and return its exit code and each test's status."""
    monkeypatch.setenv("ALLOWED_PRIVATE_ORIGINS", url)
    monkeypatch.setenv("STORAGE_DIR", str(storage))
    code = main([url, str(REQUIREMENTS), "--yes", "--allow-risky", "--run-id", "live"])
    plan = json.loads((storage / "live/plan.json").read_text())
    results = {
        path.parent.name: json.loads(path.read_text()) for path in storage.rglob("result.json")
    }
    assert set(results) == {test["id"] for test in plan["tests"]}
    return code, {name: result["status"] for name, result in results.items()}


def requirement_statuses(storage: Path) -> dict[str, str]:
    report = Report.model_validate_json((storage / "live/report.json").read_text())
    return {item.requirement.text: item.status for item in report.requirements}


def test_full_run_on_todo_good_passes(
    todo_good: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, statuses = run(todo_good, tmp_path, monkeypatch)
    assert set(statuses.values()) == {"passed"}
    assert code == 0
    assert set(requirement_statuses(tmp_path).values()) == {"Passed"}


def test_full_run_on_todo_buggy_finds_failures(
    todo_buggy: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, statuses = run(todo_buggy, tmp_path, monkeypatch)
    assert code == 1
    assert "failed" in statuses.values()
    assert "passed" in statuses.values()
    found = requirement_statuses(tmp_path)
    # A word of the requirement that each planted bug breaks. See BUGS.md.
    bugs = {"B1": "spaces", "B2": "High", "B3": "counter", "B4": "delete", "B5": "Completed"}
    reported = [
        bug
        for bug, word in bugs.items()
        if any(word in text and status == "Failed" for text, status in found.items())
    ]
    print(f"Planted bugs reported: {reported}")
    assert len(reported) >= 4, found
    assert "Passed" in found.values()


def case(number: int, requirement: str, title: str, expected: str) -> TestCase:
    return TestCase(
        id=f"T{number}",
        requirement_ids=[requirement],
        title=title,
        type="positive",
        actions=[title],
        expected=expected,
        risky=False,
    )


WELCOME = {"by": "text", "value": "Read the welcome note"}
# Steps that are right, run on todo_buggy. B2 is left out, because a rule explains it.
BUGS = [
    (case(1, "R2", "Add a title of only spaces", "No todo is added"), ADD_BLANK),
    (case(2, "R4", "Look at the counter on the start page", "It shows 1 left"), COUNT_LEFT),
    (case(3, "R6", "Delete a todo and reload", "The todo stays deleted"), DELETE),
    (case(4, "R8", "Open the Completed filter", "The done todo is shown"), COMPLETED),
]
# Steps that are wrong, run on todo_good.
MISTAKES: list[tuple[TestCase, list[dict[str, Any]]]] = [
    (
        case(5, "R4", "Look at the counter on the start page", "It counts all todos"),
        [{"action": "expect_text", "locator": COUNTER, "value": "2 left"}],
    ),
    (
        case(6, "R8", "Open the Completed filter", "The welcome note is shown"),
        [COMPLETED[0], {"action": "expect_visible", "locator": WELCOME}],
    ),
    (
        case(7, "R5", "Mark a todo as done", "The done todo is ticked"),
        [
            {"action": "check", "locator": {"by": "css", "value": "#todos li:first-child input"}},
            {"action": "expect_visible", "locator": {"by": "css", "value": ".ticked-todo"}},
        ],
    ),
]


def test_diagnoses_tell_bugs_from_wrong_tests(
    todo_good: str, todo_buggy: str, tmp_path: Path
) -> None:
    text = REQUIREMENTS.read_text()
    requirements = [
        Requirement(id=f"R{number}", text=line, testable=True, reason="")
        for number, line in re.findall(r"^(\d+)\. (.+)$", text, re.M)
    ]
    found: dict[str, Diagnosis] = {}
    for url, tests in ((todo_buggy, BUGS), (todo_good, MISTAKES)):
        settings = FileSettings(
            storage_dir=tmp_path,
            allowed_private_origins=frozenset({parse_origin(url)}),
            step_timeout=3,
        )
        failures = []
        for test, parts in tests:
            steps = Steps.model_validate([{"action": "goto", "value": url}, *parts])
            result = asyncio.run(run_test(test.id, steps, run_id="live", settings=settings))
            assert result.status == "failed"
            failures.append(Failure(test, steps, result, {}))
        answers = asyncio.run(
            diagnose(
                LLM(build_model(settings), settings.llm_thinking),
                failures,
                requirements=requirements,
                background=text,
                start_url=url,
                storage=tmp_path,
            )
        )
        assert answers.problems == {}
        found |= answers.results
    for name, diagnosis in found.items():
        print(name, diagnosis.label, diagnosis.confidence, diagnosis.reason)
    assert {name: diagnosis.label for name, diagnosis in found.items()} == {
        **{test.id: "APP_BUG" for test, _ in BUGS},
        **{test.id: "TEST_BUG" for test, _ in MISTAKES},
    }


def test_ai_explorer_finds_the_pages_of_todo_good() -> None:
    """Needs the containers of docker-compose.yml, with GATEWAY_URL and GATEWAY_TOKEN set."""
    with serve("todo_good", host="0.0.0.0") as url:
        settings = FileSettings(allowed_private_origins=frozenset({parse_origin(url)}))
        found = asyncio.run(explore_site(url, settings))
    assert (found.explorer, found.explorer_note) == ("browser-use", "")
    pages = {page.url.removeprefix(url).lstrip("/") for page in found.pages}
    assert pages == {"", "?filter=active", "?filter=completed"}
