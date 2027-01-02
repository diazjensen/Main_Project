"""Phase 4: the report says which requirements passed, and why others did not."""

from typing import Any

import pytest

from core.models import Diagnosis, Report, Requirement, TestCase, TestResult
from core.reporter import build_report, to_html

LABELS = ["APP_BUG", "TEST_BUG", "ENVIRONMENT", "UNCLEAR_REQUIREMENT"]


def result(test_id: str, status: str) -> TestResult:
    attempt: dict[str, Any] = {"number": 1, "run_token": "a", "seconds": 1, "steps": []}
    shot = {"id": "ev1", "kind": "screenshot", "path": f"run1/{test_id}/attempt-1/screenshot.png"}
    failed = {
        **attempt,
        "status": "failed",
        "failed_step": 0,
        "error": "<b>Not</b> found\nmore",
        "evidence": [shot],
    }
    passed = {**attempt, "status": "passed"}
    attempts = {
        "passed": [passed],
        "failed": [failed, {**failed, "number": 2}],
        "flaky": [failed, {**passed, "number": 2}],
    }[status]
    return TestResult.model_validate({"test_id": test_id, "status": status, "attempts": attempts})


def report(
    *outcomes: str, testable: bool = True, confidence: float = 0.9, label_reason: str = "Because"
) -> Report:
    """Build a report of one requirement. An outcome is a status or a diagnosis label."""
    cases, approved, results, diagnoses, problems = [], set(), {}, {}, {}
    for number, outcome in enumerate(outcomes, start=1):
        name = f"T{number}"
        case = {
            "id": name,
            "requirement_ids": ["R1"],
            "title": f"Test {number}",
            "type": "positive",
            "actions": ["Look"],
            "expected": "It works",
            "risky": False,
        }
        cases.append(TestCase.model_validate(case))
        if outcome == "not approved":
            continue
        approved.add(name)
        if outcome == "not run":
            problems[name] = "no steps"
        elif outcome in LABELS:
            results[name] = result(name, "failed")
            diagnoses[name] = Diagnosis.model_validate(
                {
                    "label": outcome,
                    "source": "llm",
                    "confidence": confidence,
                    "reason": label_reason,
                    "evidence_ids": ["ev1"],
                    "suggested_fix": "Fix it",
                }
            )
        else:
            results[name] = result(name, outcome)
    requirement = Requirement(
        id="R1", text="It <works>", testable=testable, reason="" if testable else "Too vague"
    )
    return build_report(
        run_id="run1",
        url="http://localhost:4001/",
        requirements=[requirement],
        cases=cases,
        approved=approved,
        problems=problems,
        results=results,
        diagnoses=diagnoses,
        diagnosis_problems={},
    )


@pytest.mark.parametrize(
    ("outcomes", "status"),
    [
        ([], "Not tested"),
        (["not approved"], "Not tested"),
        (["passed"], "Passed"),
        (["passed", "not approved"], "Passed"),
        (["passed", "APP_BUG"], "Failed"),
        (["TEST_BUG", "APP_BUG", "ENVIRONMENT"], "Failed"),
        (["passed", "TEST_BUG"], "Inconclusive"),
        (["ENVIRONMENT"], "Inconclusive"),
        (["UNCLEAR_REQUIREMENT"], "Inconclusive"),
        (["failed"], "Inconclusive"),  # There is no diagnosis.
        (["passed", "flaky"], "Inconclusive"),
        (["passed", "not run"], "Inconclusive"),
    ],
)
def test_requirement_status(outcomes: list[str], status: str) -> None:
    assert report(*outcomes).requirements[0].status == status


def test_requirement_that_is_not_testable_is_not_tested() -> None:
    """This is checked first, even if a test of it found a bug."""
    found = report("APP_BUG", testable=False).requirements[0]
    assert found.status == "Not tested"
    assert found.reason == "Too vague"


@pytest.mark.parametrize(("confidence", "expected"), [(0.59, True), (0.6, False), (1, False)])
def test_low_confidence_needs_review(confidence: float, expected: bool) -> None:
    made = report("APP_BUG", confidence=confidence)
    assert made.tests[0].needs_review is expected
    assert ("Needs review" in to_html(made)) is expected


def test_html_shows_everything_and_runs_nothing() -> None:
    page = to_html(
        report("APP_BUG", "flaky", "not run", "not approved", label_reason="<script>x</script>")
    )
    for text in (
        "Failed",
        "APP_BUG",
        "90%",
        "Fix it",
        "no steps",
        "not approved",
        'src="T1/attempt-1/screenshot.png"',
        "It &lt;works&gt;",
        "&lt;script&gt;x",
        "&lt;b&gt;Not",
    ):
        assert text in page
    assert "<script" not in page
    assert "<b>Not" not in page
