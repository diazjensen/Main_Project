"""LLM answers written by hand for todo_good, so that normal tests always give the same result."""

import json
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from core.llm import LLM
from core.models import Element, SiteMap, SitePage

REQUIREMENTS: dict[str, Any] = {
    "requirements": [
        {"text": "A user can add a todo by pressing Enter.", "testable": True, "reason": ""},
        {"text": "A user can delete a todo.", "testable": True, "reason": ""},
        {"text": "The app is pleasant to use.", "testable": False, "reason": "No clear result."},
    ]
}
ADD_CASE: dict[str, Any] = {
    "requirement_ids": ["R1"],
    "title": "Add a todo with valid text",
    "type": "positive",
    "actions": ["Open the todo page", "Type a todo", "Press Enter"],
    "expected": "The new todo appears in the list",
    "risky": False,
}
DELETE_CASE: dict[str, Any] = {
    "requirement_ids": ["R2"],
    "title": "Remove a todo",
    "type": "positive",
    "actions": ["Open the todo page", "Click Delete next to a todo"],
    "expected": "The todo is gone",
    "risky": True,
}


def page(url: str, *names: str, first_id: int = 1) -> SitePage:
    elements = [
        Element.model_validate(
            {
                "id": f"e{number}",
                "role": "button",
                "name": name,
                "locators": [{"by": "role", "value": "button", "name": name}],
            }
        )
        for number, name in enumerate(names, start=first_id)
    ]
    return SitePage(
        id="p1",
        url=url,
        title="Todos",
        depth=0,
        text="Welcome",
        outline="<main></main>",
        elements=elements,
    )


SITE = SiteMap(
    start_url="http://localhost:4001/",
    pages=[page("http://localhost:4001/", "New todo", "Delete Buy milk")],
    skipped=[],
)


class SavedLLM(LLM):
    """Gives saved answers in order, and keeps the prompts."""

    def __init__(self, *answers: dict[str, Any]) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []
        super().__init__(FunctionModel(self._answer))

    def _answer(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self.prompts.append(str(messages[-1]))
        answer = json.dumps(self.answers[len(self.prompts) - 1])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, answer)])
