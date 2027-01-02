"""Turns test results and diagnoses into a report per requirement."""

import html
from collections.abc import Collection, Mapping
from pathlib import PurePosixPath

from core.models import (
    Diagnosis,
    Report,
    Requirement,
    RequirementReport,
    RequirementStatus,
    TestCase,
    TestReport,
    TestResult,
)

REVIEW_BELOW = 0.6

STYLE = """\
body { font: 16px/1.5 system-ui, sans-serif; max-width: 60rem; margin: 2rem auto; padding: 0 1rem }
table { border-collapse: collapse; width: 100% }
th, td { text-align: left; vertical-align: top; padding: .5rem; border-bottom: 1px solid #ccc }
section { border: 1px solid #ccc; border-radius: .5rem; padding: 0 1rem; margin: 1rem 0 }
pre { white-space: pre-wrap; overflow-wrap: anywhere }
img { max-width: 100%; border: 1px solid #ccc }
"""


def build_report(
    *,
    run_id: str,
    url: str,
    requirements: list[Requirement],
    cases: list[TestCase],
    approved: Collection[str],
    problems: Mapping[str, str],
    results: Mapping[str, TestResult],
    diagnoses: Mapping[str, Diagnosis],
    diagnosis_problems: Mapping[str, str],
) -> Report:
    """`problems` says why an approved test has no result."""
    tests = []
    for case in cases:
        result = results.get(case.id)
        diagnosis = diagnoses.get(case.id)
        note = ""
        if case.id not in approved:
            note = "It was not approved."
        elif result is None:
            note = problems.get(case.id, "It was not run.")
        tests.append(
            TestReport(
                case=case,
                status=(
                    "not_approved"
                    if case.id not in approved
                    else result.status
                    if result
                    else "not_run"
                ),
                note=note,
                result=result,
                diagnosis=diagnosis,
                diagnosis_problem=diagnosis_problems.get(case.id, ""),
                needs_review=diagnosis is not None and diagnosis.confidence < REVIEW_BELOW,
            )
        )
    return Report(
        run_id=run_id,
        url=url,
        requirements=[report_requirement(item, tests) for item in requirements],
        tests=tests,
    )


def report_requirement(requirement: Requirement, tests: list[TestReport]) -> RequirementReport:
    used = [
        test
        for test in tests
        if requirement.id in test.case.requirement_ids and test.status != "not_approved"
    ]
    status, reason = judge(requirement, used)
    return RequirementReport(
        requirement=requirement,
        status=status,
        reason=reason,
        test_ids=[test.case.id for test in used],
    )


def judge(requirement: Requirement, tests: list[TestReport]) -> tuple[RequirementStatus, str]:
    """The order of these checks matters."""
    if not requirement.testable:
        return "Not tested", requirement.reason
    if not tests:
        return "Not tested", "It has no approved test."
    if bugs := [
        test.case.id for test in tests if test.diagnosis and test.diagnosis.label == "APP_BUG"
    ]:
        return "Failed", f"The website has a bug, found by {', '.join(bugs)}."
    if unsure := [test.case.id for test in tests if test.status != "passed"]:
        return "Inconclusive", f"No clear result from {', '.join(unsure)}."
    return "Passed", ""


def to_html(report: Report) -> str:
    """Write the report as a page without scripts. Everything from outside is escaped."""
    rows = "".join(
        f"<tr><td>{item.requirement.id}</td><td>{html.escape(item.requirement.text)}</td>"
        f"<td><strong>{item.status}</strong><br>{html.escape(item.reason)}</td>"
        f"<td>{', '.join(item.test_ids)}</td></tr>"
        for item in report.requirements
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        f"<title>Test report</title><style>{STYLE}</style></head><body>"
        f"<h1>Test report</h1><p>{html.escape(report.url)}, run {html.escape(report.run_id)}</p>"
        "<h2>Requirements</h2><table><tr><th>ID</th><th>Requirement</th><th>Result</th>"
        f"<th>Tests</th></tr>{rows}</table>"
        f"<h2>Tests</h2>{''.join(show_test(test) for test in report.tests)}</body></html>\n"
    )


def show_test(test: TestReport) -> str:
    case = test.case
    parts = [
        f"<h3>{case.id}: {html.escape(case.title)}</h3>",
        f"<p><strong>{test.status.replace('_', ' ')}</strong> {html.escape(test.note)}</p>",
        f"<p>Requirements: {', '.join(case.requirement_ids)}</p>",
        f"<ol>{''.join(f'<li>{html.escape(action)}</li>' for action in case.actions)}</ol>",
        f"<p>Expected: {html.escape(case.expected)}</p>",
    ]
    if found := test.diagnosis:
        review = " <strong>Needs review</strong>" if test.needs_review else ""
        parts.append(
            f"<p><strong>{found.label}</strong>, confidence {found.confidence:.0%}{review}<br>"
            f"{html.escape(found.reason)}<br>Suggested fix: {html.escape(found.suggested_fix)}<br>"
            f"Evidence: {', '.join(found.evidence_ids)}</p>"
        )
    if test.diagnosis_problem:
        parts.append(f"<p>No diagnosis: {html.escape(test.diagnosis_problem)}</p>")
    failed = (
        [item for item in test.result.attempts if item.status == "failed"] if test.result else []
    )
    if failed:
        parts.append(f"<pre>{html.escape(failed[-1].error or '')}</pre><ul>")
        for item in failed[-1].evidence:
            # The report is in the run's folder, and paths start with that folder.
            path = html.escape(PurePosixPath(*PurePosixPath(item.path).parts[1:]).as_posix())
            shown = f'<br><img src="{path}" alt="The page when the test failed">'
            parts.append(f"<li>{item.id}: {path}{shown if item.kind == 'screenshot' else ''}</li>")
        parts.append("</ul>")
    return f"<section>{''.join(parts)}</section>"
