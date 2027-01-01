"""Phase 1: LLM answers are validated, and bad ones are retried at most twice.

The model is replaced by saved answers; validation and retries are the real code.
"""

import asyncio
import json

import pytest
from pydantic import BaseModel, SecretStr
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from core.config import Settings
from core.llm import LLM, LLMError, build_model
from core.models import Diagnosis, Steps
from tests.test_models import DIAGNOSIS, GOTO, VISIBLE

GOOD = json.dumps(DIAGNOSIS)
BAD = json.dumps({**DIAGNOSIS, "label": "NO_IDEA"})


class Answer(BaseModel):
    """An LLM answer must be an object, so a list of steps needs a field."""

    steps: Steps


class SavedAnswers:
    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.calls = 0

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        answer = self.answers[self.calls]
        self.calls += 1
        if answer == "plain text":
            return ModelResponse(parts=[TextPart(answer)])
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, answer)])


def ask(answers: SavedAnswers) -> Diagnosis:
    return asyncio.run(LLM(FunctionModel(answers)).ask(Diagnosis, "Diagnose.", "It failed."))


def test_valid_answer_needs_one_call() -> None:
    answers = SavedAnswers(GOOD, GOOD)
    assert ask(answers).confidence == 0.86
    assert answers.calls == 1


def test_second_retry_can_succeed() -> None:
    answers = SavedAnswers(BAD, "{broken", GOOD)
    assert ask(answers).label == "APP_BUG"
    assert answers.calls == 3


@pytest.mark.parametrize("bad", [BAD, "{broken", "plain text", "{}"])
def test_fails_cleanly_after_two_retries(bad: str) -> None:
    answers = SavedAnswers(bad, bad, bad, GOOD)
    with pytest.raises(LLMError, match="valid answer"):
        ask(answers)
    assert answers.calls == 3


def test_mixed_failures_share_the_same_two_retries() -> None:
    answers = SavedAnswers("plain text", BAD, "{broken", GOOD)
    with pytest.raises(LLMError):
        ask(answers)
    assert answers.calls == 3


def test_steps_are_validated_too() -> None:
    no_expectation = json.dumps({"steps": [GOTO]})
    good = json.dumps({"steps": [GOTO, VISIBLE]})
    answers = SavedAnswers(no_expectation, good)
    answer = asyncio.run(LLM(FunctionModel(answers)).ask(Answer, "Write steps.", "Add a todo"))
    assert [step.action for step in answer.steps.root] == ["goto", "expect_visible"]
    assert answers.calls == 2


def test_provider_error_is_reported_cleanly() -> None:
    def fail(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise ModelHTTPError(503, "saved", None)

    with pytest.raises(LLMError, match="503"):
        asyncio.run(LLM(FunctionModel(fail)).ask(Diagnosis, "Diagnose.", "It failed."))


def test_provider_is_chosen_in_config() -> None:
    ollama = build_model(
        Settings(llm_provider="ollama", llm_model="qwen3", ollama_base_url="http://ollama:11434/v1")
    )
    assert (ollama.system, ollama.model_name) == ("ollama", "qwen3")
    gemini = build_model(
        Settings(llm_provider="gemini", llm_model="gemini-x", gemini_api_key=SecretStr("fake"))
    )
    assert gemini.model_name == "gemini-x"
    assert "google" in gemini.system


@pytest.mark.parametrize(
    ("settings", "missing"),
    [
        (Settings(), "LLM_PROVIDER"),
        (Settings(llm_provider="ollama", ollama_base_url="http://x/v1"), "LLM_MODEL"),
        (Settings(llm_provider="ollama", llm_model="m"), "OLLAMA_BASE_URL"),
        (Settings(llm_provider="gemini", llm_model="m"), "GEMINI_API_KEY"),
    ],
)
def test_missing_setting_is_named(settings: Settings, missing: str) -> None:
    with pytest.raises(LLMError, match=missing):
        build_model(settings)


def test_failed_check_is_sent_back_to_the_llm() -> None:
    seen: list[str] = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(str(messages[-1]))
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, GOOD)])

    def check(diagnosis: Diagnosis) -> None:
        if len(seen) < 2:
            raise ValueError("ev3 does not exist")

    llm = LLM(FunctionModel(answer))
    assert asyncio.run(llm.ask(Diagnosis, "Diagnose.", "It failed.", check)).label == "APP_BUG"
    assert len(seen) == 2
    assert "ev3 does not exist" in seen[1]


def test_check_that_never_passes_fails_after_two_retries() -> None:
    answers = SavedAnswers(GOOD, GOOD, GOOD, GOOD)

    def check(diagnosis: Diagnosis) -> None:
        raise ValueError("no")

    with pytest.raises(LLMError, match="valid answer"):
        asyncio.run(LLM(FunctionModel(answers)).ask(Diagnosis, "Diagnose.", "It failed.", check))
    assert answers.calls == 3
