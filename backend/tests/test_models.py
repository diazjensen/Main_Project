"""Phase 1: data formats accept the examples in BUILD.md and reject everything else."""

import json
from typing import Any

import pytest
from pydantic import ValidationError

from core.models import Diagnosis, Element, Locator, Steps, TestCase

GOTO = {"action": "goto", "value": "http://localhost:4001/"}
VISIBLE = {"action": "expect_visible", "locator": {"by": "text", "value": "Buy milk {{run}}"}}
CASE = {
    "id": "T1",
    "requirement_ids": ["R1"],
    "title": "Add a todo with valid text",
    "type": "positive",
    "actions": ["Open the todo page", "Type a todo", "Press Enter"],
    "expected": "The new todo appears in the list",
    "risky": False,
}
DIAGNOSIS = {
    "label": "APP_BUG",
    "source": "llm",
    "confidence": 0.86,
    "reason": "The save request returned 500 and the todo never appeared.",
    "evidence_ids": ["ev3", "ev5"],
    "suggested_fix": "Check the server error in the create-todo request.",
}


def parse(*steps: dict[str, Any]) -> Steps:
    return Steps.model_validate_json(json.dumps(steps))


def test_examples_from_the_spec_are_valid() -> None:
    steps = parse(
        GOTO,
        {"action": "fill", "element_id": "e1", "value": "Buy milk {{run}}"},
        {"action": "press", "element_id": "e1", "value": "Enter"},
        VISIBLE,
    )
    assert [step.action for step in steps.root] == ["goto", "fill", "press", "expect_visible"]
    assert TestCase.model_validate(CASE).id == "T1"
    assert Diagnosis.model_validate(DIAGNOSIS).label == "APP_BUG"


@pytest.mark.parametrize("text", ["", "not json", "[{", "{}", "null", '[{"action": "goto"'])
def test_bad_json_is_rejected(text: str) -> None:
    with pytest.raises(ValidationError):
        Steps.model_validate_json(text)


@pytest.mark.parametrize("action", ["hover", "evaluate", "GOTO", ""])
def test_unknown_action_is_rejected(action: str) -> None:
    with pytest.raises(ValidationError, match="action"):
        parse(GOTO, {"action": action, "element_id": "e1"}, VISIBLE)


def test_steps_without_an_expectation_are_rejected() -> None:
    with pytest.raises(ValidationError, match="at least one expect_"):
        parse(GOTO, {"action": "click", "element_id": "e1"})
    with pytest.raises(ValidationError, match="at least one expect_"):
        parse()


@pytest.mark.parametrize(
    "step",
    [
        {"action": "click"},
        {"action": "click", "element_id": "e1", "locator": {"by": "text", "value": "Add"}},
        {"action": "click", "element_id": "e1", "value": "x"},
        {"action": "fill", "element_id": "e1"},
        {"action": "goto"},
        {"action": "goto", "element_id": "e1", "value": "http://localhost/"},
        {"action": "goto", "value": "file:///etc/passwd"},
        {"action": "goto", "value": "javascript:alert(1)"},
        {"action": "goto", "value": "http://"},
        {"action": "expect_url"},
        {"action": "expect_count", "element_id": "e1", "value": "many"},
        {"action": "expect_count", "element_id": "e1", "value": "-1"},
        {"action": "expect_text", "element_id": "e1", "value": ""},
        {"action": "click", "element_id": "e1", "script": "alert(1)"},
        {"action": "click", "locator": {"by": "xpath", "value": "//a"}},
        {"action": "click", "locator": {"by": "role", "value": "button"}},
        {"action": "click", "locator": {"by": "text", "value": "Add", "name": "Add"}},
    ],
)
def test_malformed_step_is_rejected(step: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        parse(GOTO, step, VISIBLE)


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError, match="Extra inputs"):
        TestCase.model_validate({**CASE, "notes": "x"})
    with pytest.raises(ValidationError, match="Extra inputs"):
        Diagnosis.model_validate({**DIAGNOSIS, "notes": "x"})


def test_ids_cannot_be_used_as_paths() -> None:
    with pytest.raises(ValidationError):
        TestCase.model_validate({**CASE, "id": "../T1"})


def test_element_locators_are_kept_in_the_specified_order() -> None:
    element = Element(
        id="e1",
        locators=[
            Locator(by="css", value="button"),
            Locator(by="text", value="Add"),
            Locator(by="placeholder", value="Add"),
            Locator(by="label", value="Add"),
            Locator(by="role", value="button", name="Add"),
            Locator(by="test_id", value="add"),
        ],
    )
    order = [locator.by for locator in element.locators]
    assert order == ["test_id", "role", "label", "placeholder", "text", "css"]
