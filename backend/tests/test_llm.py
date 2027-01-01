"""Phase 1: LLM answers are validated, and bad ones are retried at most twice.

The model is replaced by saved answers; validation and retries are the real code.
"""

import asyncio
import json

import pytest
from pydantic import BaseModel, SecretStr
from pydantic_ai import ModelProfile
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


def test_thinking_effort_is_passed_on() -> None:
    """Without a limit, reasoning models can think for minutes about a simple answer."""
    seen = []

    def answer(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(info.model_request_parameters.thinking)
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, GOOD)])

    model = FunctionModel(answer, profile=ModelProfile(supports_thinking=True))
    asyncio.run(LLM(model).ask(Diagnosis, "Diagnose.", "It failed."))
    asyncio.run(LLM(model, "high").ask(Diagnosis, "Diagnose.", "It failed."))
    assert seen == ["low", "high"]
    assert Settings().llm_thinking == "low"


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


class Busy:
    """Fails a number of times, then answers."""

    def __init__(self, failures: int, status: int = 429, retry_after: float | None = None) -> None:
        self.failures = failures
        self.error = ModelHTTPError(status, "saved", None, retry_after=retry_after)
        self.calls = 0

    def __call__(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        self.calls += 1
        if self.calls <= self.failures:
            raise self.error
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, GOOD)])


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record how long the code would wait, without waiting."""
    waited: list[float] = []

    async def note(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr("core.llm.wait", note)
    return waited


@pytest.mark.parametrize("status", [429, 503])
def test_busy_provider_is_asked_again_later(waits: list[float], status: int) -> None:
    busy = Busy(3, status)
    answer = asyncio.run(LLM(FunctionModel(busy)).ask(Diagnosis, "Diagnose.", "It failed."))
    assert answer.label == "APP_BUG"
    assert waits == [5, 15, 30]


def test_provider_that_stays_busy_is_reported_cleanly(waits: list[float]) -> None:
    busy = Busy(99, 503)
    with pytest.raises(LLMError, match="503"):
        asyncio.run(LLM(FunctionModel(busy)).ask(Diagnosis, "Diagnose.", "It failed."))
    assert busy.calls == 4


def test_wait_follows_the_provider_unless_it_is_long(waits: list[float]) -> None:
    asyncio.run(
        LLM(FunctionModel(Busy(1, retry_after=20))).ask(Diagnosis, "Diagnose.", "It failed.")
    )
    assert waits == [20]
    with pytest.raises(LLMError, match="429"):  # For example a daily limit.
        asyncio.run(
            LLM(FunctionModel(Busy(1, retry_after=7200))).ask(Diagnosis, "Diagnose.", "It failed.")
        )
    assert waits == [20]


def test_wrong_key_is_reported_at_once(waits: list[float]) -> None:
    with pytest.raises(LLMError, match="401"):
        asyncio.run(LLM(FunctionModel(Busy(1, 401))).ask(Diagnosis, "Diagnose.", "It failed."))
    assert waits == []


def test_provider_is_chosen_in_config() -> None:
    ollama = build_model(
        Settings(llm_provider="ollama", llm_model="qwen3", ollama_base_url="http://ollama:11434/v1")
    )
    assert (ollama.system, ollama.model_name) == ("ollama", "qwen3")
    gemini = build_model(
        Settings(llm_provider="gemini", llm_model="gemini-x", gemini_api_key=SecretStr("fake"))
    )
    openrouter = build_model(
        Settings(
            llm_provider="openrouter", llm_model="z-ai/x:free", openrouter_api_key=SecretStr("fake")
        )
    )
    assert (openrouter.system, openrouter.model_name) == ("openrouter", "z-ai/x:free")
    assert gemini.model_name == "gemini-x"
    assert "google" in gemini.system


@pytest.mark.parametrize(
    ("settings", "missing"),
    [
        (Settings(), "LLM_PROVIDER"),
        (Settings(llm_provider="ollama", ollama_base_url="http://x/v1"), "LLM_MODEL"),
        (Settings(llm_provider="ollama", llm_model="m"), "OLLAMA_BASE_URL"),
        (Settings(llm_provider="gemini", llm_model="m"), "GEMINI_API_KEY"),
        (Settings(llm_provider="openrouter", llm_model="m"), "OPENROUTER_API_KEY"),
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
