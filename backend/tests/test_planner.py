"""Phase 3: requirements are numbered, and every test case belongs to one."""

import asyncio
from typing import Any

import pytest

from core.llm import LLMError
from core.models import Requirement
from core.planner import plan_tests, split_requirements
from tests.saved_answers import ADD_CASE, DELETE_CASE, REQUIREMENTS, SITE, SavedLLM

REQUIRED = [
    Requirement(id="R1", text="Add a todo", testable=True, reason=""),
    Requirement(id="R2", text="Delete a todo", testable=True, reason=""),
    Requirement(id="R3", text="Pleasant", testable=False, reason="Vague"),
]


def plan(*answers: dict[str, Any]) -> tuple[SavedLLM, Any]:
    llm = SavedLLM(*answers)
    return llm, asyncio.run(plan_tests(llm, REQUIRED, SITE, "the original text"))


def test_requirements_are_numbered_and_vague_ones_marked() -> None:
    llm = SavedLLM(REQUIREMENTS)
    found = asyncio.run(split_requirements(llm, "Add with Enter. Delete. Pleasant."))
    assert [(item.id, item.testable) for item in found] == [
        ("R1", True),
        ("R2", True),
        ("R3", False),
    ]
    assert found[2].reason == "No clear result."
    assert "Add with Enter. Delete. Pleasant." in llm.prompts[0]


def test_vague_requirement_needs_a_reason() -> None:
    vague = {"text": "Nice", "testable": False, "reason": ""}
    good = {**vague, "reason": "No clear result."}
    llm = SavedLLM({"requirements": [vague]}, {"requirements": [good]})
    assert asyncio.run(split_requirements(llm, "Nice"))[0].reason == "No clear result."


def test_empty_requirements_are_refused_without_asking_the_llm() -> None:
    llm = SavedLLM()
    with pytest.raises(ValueError, match="empty"):
        asyncio.run(split_requirements(llm, " \n"))
    assert llm.prompts == []


def test_cases_get_ids_and_keep_their_requirement() -> None:
    llm, cases = plan({"tests": [ADD_CASE, DELETE_CASE]})
    assert [(case.id, case.requirement_ids) for case in cases] == [("T1", ["R1"]), ("T2", ["R2"])]
    assert all(case.expected for case in cases)
    assert "the original text" in llm.prompts[0]


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ([ADD_CASE, {**DELETE_CASE, "requirement_ids": ["R9"]}], "R9"),
        ([ADD_CASE, DELETE_CASE, {**ADD_CASE, "requirement_ids": ["R3"]}], "R3"),
        ([ADD_CASE], "R2"),
        ([ADD_CASE, {**DELETE_CASE, "requirement_ids": []}], "requirement_ids"),
        ([ADD_CASE, {**DELETE_CASE, "expected": ""}], "expected"),
    ],
    ids=["unknown", "not testable", "not covered", "no requirement", "no result"],
)
def test_bad_plan_is_sent_back(bad: list[dict[str, Any]], message: str) -> None:
    llm, cases = plan({"tests": bad}, {"tests": [ADD_CASE, DELETE_CASE]})
    assert len(cases) == 2
    assert message in llm.prompts[1]
    with pytest.raises(LLMError):
        plan(*[{"tests": bad}] * 3)


def test_risky_actions_are_marked_even_if_the_llm_does_not() -> None:
    _, cases = plan({"tests": [ADD_CASE, {**DELETE_CASE, "risky": False}]})
    assert [case.risky for case in cases] == [False, True]


@pytest.mark.parametrize(
    ("action", "risky"),
    [
        ("Type 'Buy groceries' into the New todo field", False),
        ('Add a todo named "Pay rent"', False),
        ("Click the 'Delete' button", True),
        ("Type 'x' and click 'Delete'", True),
        ("Buy the first product", True),
    ],
)
def test_typed_text_does_not_make_a_test_risky(action: str, risky: bool) -> None:
    case = {**ADD_CASE, "actions": [action]}
    _, cases = plan({"tests": [case, DELETE_CASE]})
    assert cases[0].risky is risky


def test_nothing_testable_means_no_tests_and_no_llm_call() -> None:
    llm = SavedLLM()
    assert asyncio.run(plan_tests(llm, REQUIRED[2:], SITE, "")) == []
    assert llm.prompts == []
