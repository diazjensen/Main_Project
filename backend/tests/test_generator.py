"""Phase 3: generated steps may use only what the explorer found, on the same site."""

import asyncio
from typing import Any

import pytest

from core.generator import generate_steps
from core.llm import LLMError
from core.models import Steps, TestCase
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


def generate(case: TestCase, *answers: list[dict[str, Any]]) -> tuple[SavedLLM, Steps]:
    llm = SavedLLM(*({"steps": steps} for steps in answers))
    return llm, asyncio.run(generate_steps(llm, case, SITE))


def test_steps_are_returned_and_the_prompt_has_what_is_needed() -> None:
    llm, steps = generate(ADD, GOOD)
    assert [step.action for step in steps.root] == ["goto", "fill", "expect_visible"]
    for needed in ("Add a todo with valid text", "The new todo appears", "e1", "New todo"):
        assert needed in llm.prompts[0]


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ([GOTO, {**FILL, "element_id": "e99"}, VISIBLE], "e99"),
        ([FILL, VISIBLE], "start with goto"),
        ([GOTO, VISIBLE, FILL], "end with an expect_"),
        ([{"action": "goto", "value": "https://evil.example/"}, VISIBLE], "evil.example"),
        ([GOTO, {"action": "goto", "value": "http://localhost:4002/"}, VISIBLE], "4002"),
        ([GOTO, FILL], "expect_"),
        ([GOTO, DELETE, VISIBLE], "risky"),
        ([GOTO, DELETE_BY_NAME, VISIBLE], "risky"),
    ],
)
def test_bad_steps_are_sent_back(bad: list[dict[str, Any]], message: str) -> None:
    llm, steps = generate(ADD, bad, GOOD)
    assert len(steps.root) == 3
    assert message in llm.prompts[1]
    with pytest.raises(LLMError):
        generate(ADD, bad, bad, bad)


def test_risky_test_may_use_risky_elements() -> None:
    _, steps = generate(REMOVE, [GOTO, DELETE, VISIBLE])
    assert steps.root[1].element_id == "e2"
