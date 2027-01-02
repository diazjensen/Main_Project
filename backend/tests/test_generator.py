"""Phase 3: generated steps may use only what the explorer found, on the same site."""

import asyncio
from typing import Any

import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel

from core.generator import GROUP_SIZE, Generated, generate_steps
from core.llm import LLM
from core.models import TestCase
from tests.saved_answers import ADD_CASE, DELETE_CASE, SITE, SavedLLM

GOTO = {"action": "goto", "value": "http://localhost:4001/"}
FILL = {"action": "fill", "element_id": "e1", "value": "Buy milk {{run}}"}
VISIBLE = {"action": "expect_visible", "locator": {"by": "text", "value": "Buy milk {{run}}"}}
DELETE = {"action": "click", "element_id": "e2"}
DELETE_BY_NAME = {
    "action": "click",
    "locator": {"by": "role", "value": "button", "name": "Delete Buy milk"},
}
GOOD: list[dict[str, Any]] = [GOTO, FILL, VISIBLE]
ADD = TestCase.model_validate({"id": "T1", **ADD_CASE})
REMOVE = TestCase.model_validate({"id": "T2", **DELETE_CASE})


def answer(**steps: list[dict[str, Any]]) -> dict[str, Any]:
    return {"tests": [{"test_id": name, "steps": value} for name, value in steps.items()]}


def generate(cases: list[TestCase], *answers: dict[str, Any]) -> tuple[SavedLLM, Generated]:
    llm = SavedLLM(*answers)
    return llm, asyncio.run(generate_steps(llm, cases, SITE))


def test_steps_of_several_tests_need_one_request() -> None:
    llm, made = generate([ADD, REMOVE], answer(T1=GOOD, T2=[GOTO, DELETE, VISIBLE]))
    assert [step.action for step in made.steps["T1"].root] == ["goto", "fill", "expect_visible"]
    assert made.steps["T2"].root[1].element_id == "e2"  # A risky test may use risky elements.
    assert made.problems == {}
    assert len(llm.prompts) == 1
    for needed in (
        "Add a todo with valid text",
        "Remove a todo",
        "T2",
        "e1",
        "New todo",
        "<main></main>",
    ):
        assert needed in llm.prompts[0]


BAD_STEPS: list[tuple[list[dict[str, Any]], str]] = [
    ([GOTO, {**FILL, "element_id": "e99"}, VISIBLE], "e99"),
    ([FILL, VISIBLE], "start with goto"),
    ([GOTO, VISIBLE, FILL], "end with an expect_"),
    ([{"action": "goto", "value": "https://evil.example/"}, VISIBLE], "evil.example"),
    ([GOTO, {"action": "goto", "value": "http://localhost:4002/"}, VISIBLE], "4002"),
    ([GOTO, FILL], "expect_"),
    ([GOTO, {"action": "hover", "element_id": "e1"}, VISIBLE], "action"),
    ([GOTO, {"action": "expect_count", "element_id": "e1", "value": "2"}], "expect_count"),
    (
        [
            GOTO,
            {
                "action": "expect_visible",
                "locator": {"by": "css", "value": "li:nth-child(2):has-text('B')"},
            },
        ],
        "position",
    ),
    (
        [
            GOTO,
            {
                "action": "expect_text",
                "locator": {"by": "role", "value": "checkbox", "name": "Buy milk"},
                "value": "Buy milk",
            },
        ],
        "contains no text",
    ),
    ([GOTO, DELETE, VISIBLE], "risky"),
    ([GOTO, DELETE_BY_NAME, VISIBLE], "risky"),
    ([], "expect_"),
]


@pytest.mark.parametrize(
    ("selector", "allowed"),
    [
        ("li:first-child", False),
        ("li:nth-child(1):has-text('B')", False),
        ("li:nth-child(12)", False),
        ("li:last-of-type", False),
        (":nth-match(li, 1)", False),
        ("li:has-text('A') ~ li:has-text('B')", True),
        ("tr:has-text('A') td:nth-child(2)", True),  # A column does not depend on other items.
    ],
)
def test_position_of_an_item_is_sent_back(selector: str, allowed: bool) -> None:
    step = {"action": "expect_visible", "locator": {"by": "css", "value": selector}}
    llm, made = generate([ADD], answer(T1=[GOTO, step]), answer(T1=GOOD))
    assert set(made.steps) == {"T1"}
    assert len(llm.prompts) == (1 if allowed else 2)


@pytest.mark.parametrize(("bad", "message"), BAD_STEPS)
def test_bad_steps_are_sent_back(bad: list[dict[str, Any]], message: str) -> None:
    llm, made = generate([ADD], answer(T1=bad), answer(T1=GOOD))
    assert len(made.steps["T1"].root) == 3
    assert message in llm.prompts[1]

    llm, made = generate([ADD], *[answer(T1=bad)] * 3)
    assert made.steps == {}
    assert message in made.problems["T1"]
    assert len(llm.prompts) == 3


def test_good_tests_are_kept_when_another_is_bad() -> None:
    fixed: list[dict[str, Any]] = [GOTO, DELETE, VISIBLE]
    llm, made = generate([ADD, REMOVE], answer(T1=GOOD, T2=[GOTO]), answer(T2=fixed))
    assert set(made.steps) == {"T1", "T2"}
    assert "T2" in llm.prompts[1]
    assert "T1" not in llm.prompts[1]

    _, made = generate([ADD, REMOVE], answer(T1=GOOD, T2=[GOTO]), *[answer(T2=[GOTO])] * 2)
    assert set(made.steps) == {"T1"}
    assert set(made.problems) == {"T2"}


def test_missing_and_unknown_tests_are_noticed() -> None:
    llm, made = generate([ADD, REMOVE], answer(T1=GOOD, T9=GOOD), answer(), answer())
    assert set(made.steps) == {"T1"}
    assert "missing" in llm.prompts[1]
    assert "missing" in made.problems["T2"]


def test_large_plan_is_split_into_groups() -> None:
    names = [f"T{number}" for number in range(1, GROUP_SIZE + 3)]
    cases = [TestCase.model_validate({"id": name, **ADD_CASE}) for name in names]
    first, second = names[:GROUP_SIZE], names[GROUP_SIZE:]
    llm, made = generate(
        cases, answer(**dict.fromkeys(first, GOOD)), answer(**dict.fromkeys(second, GOOD))
    )
    assert list(made.steps) == names
    assert len(llm.prompts) == 2


def test_no_more_requests_after_the_provider_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("core.llm.BUSY_WAITS", ())
    calls = []

    def refuse(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        calls.append(1)
        raise ModelHTTPError(429, "saved", None)

    names = [f"T{number}" for number in range(1, GROUP_SIZE + 3)]
    cases = [TestCase.model_validate({"id": name, **ADD_CASE}) for name in names]
    made = asyncio.run(generate_steps(LLM(FunctionModel(refuse)), cases, SITE))
    assert len(calls) == 1
    assert list(made.problems) == names
    assert all("429" in problem for problem in made.problems.values())


def test_no_tests_need_no_request() -> None:
    llm, made = generate([])
    assert (made.steps, made.problems, llm.prompts) == ({}, {}, [])
