"""Asks the chosen LLM for an answer in a given format."""

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from pydantic_ai import Agent, ModelRetry
from pydantic_ai.exceptions import (
    AgentRunError,
    ModelHTTPError,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
)
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.ollama import OllamaModel
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.providers.ollama import OllamaProvider
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import UsageLimits

from core.config import Settings, Thinking

MAX_RETRIES = 2
REQUEST_TIMEOUT = 180
# Seconds to wait before asking a busy provider again. Free models are often busy for a moment.
BUSY_WAITS: tuple[float, ...] = (5, 15, 30)
LONGEST_WAIT = 60
BUSY_STATUS = {429, 502, 503, 529}


class LLMError(Exception):
    """The LLM is not set up, did not respond or gave no valid answer."""


class InvalidAnswer(LLMError):
    """The LLM answered, but not in the right format, even after the retries."""


async def wait(seconds: float) -> None:
    await asyncio.sleep(seconds)


class PatientModel(WrapperModel):
    """Asks again later if the provider is busy, which does not count as a bad answer."""

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        for pause in BUSY_WAITS:
            try:
                return await super().request(messages, model_settings, model_request_parameters)
            except ModelHTTPError as e:
                seconds = pause if e.retry_after is None else max(e.retry_after, 1)
                # A long wait means that a daily limit is reached, so waiting does not help.
                if e.status_code not in BUSY_STATUS or seconds > LONGEST_WAIT:
                    raise
                await wait(seconds)
        return await super().request(messages, model_settings, model_request_parameters)


class LLM:
    def __init__(self, model: Model, thinking: Thinking = "low") -> None:
        self.model = PatientModel(model)
        self.thinking = thinking

    async def ask[T](
        self,
        output_type: type[T],
        instructions: str,
        prompt: str,
        check: Callable[[T], None] | None = None,
    ) -> T:
        """Return a validated answer. An invalid one is sent back at most MAX_RETRIES times.

        The output type must be a JSON object, not a list. `check` can reject an answer by
        raising ValueError, and the LLM is told the message.
        """
        agent = Agent(
            self.model,
            output_type=output_type,
            instructions=instructions,
            retries=MAX_RETRIES,
            model_settings=ModelSettings(request_timeout=REQUEST_TIMEOUT, thinking=self.thinking),
        )

        @agent.output_validator
        def run_check(output: T) -> T:
            if check:
                try:
                    check(output)
                except ValueError as e:
                    raise ModelRetry(str(e)) from e
            return output

        # Pydantic AI counts some kinds of retry separately. This caps them all together.
        limits = UsageLimits(request_limit=MAX_RETRIES + 1)
        try:
            result = await agent.run(prompt, usage_limits=limits)
        except (UnexpectedModelBehavior, UsageLimitExceeded) as e:
            raise InvalidAnswer(f"The LLM gave no valid answer: {e}") from e
        except AgentRunError as e:
            raise LLMError(f"The LLM request failed: {e}") from e
        return result.output


@dataclass
class Problem:
    """Why an answer about one item cannot be used."""

    reason: str


@dataclass
class Answers[R]:
    results: dict[str, R] = field(default_factory=dict)
    problems: dict[str, str] = field(default_factory=dict)  # Why an item has no result.


async def ask_in_groups[Item, A, R](
    llm: LLM,
    output_type: type[A],
    instructions: str,
    items: dict[str, Item],
    size: int,
    *,
    make_prompt: Callable[[list[Item]], str],
    read: Callable[[A], Iterable[tuple[str, R | Problem]]],
    wanted: str,
) -> Answers[R]:
    """Ask about several items per request. Only those with a problem are requested again."""
    answers: Answers[R] = Answers()
    ids = list(items)
    for start in range(0, len(ids), size):
        waiting = dict.fromkeys(ids[start : start + size], f"the {wanted} are missing")

        def check(answer: A, waiting: dict[str, str] = waiting) -> None:
            for name in waiting:
                waiting[name] = f"the {wanted} are missing"
            for name, found in read(answer):
                if name not in waiting:
                    continue
                if isinstance(found, Problem):
                    waiting[name] = found.reason
                else:
                    answers.results[name] = found
                    del waiting[name]
            if waiting:
                listed = "\n".join(f"- {name}: {reason}" for name, reason in waiting.items())
                raise ValueError(f"Send only these tests again, corrected:\n{listed}")

        try:
            prompt = make_prompt([items[name] for name in waiting])
            await llm.ask(output_type, instructions, prompt, check)
        except InvalidAnswer:
            answers.problems |= {
                name: f"no valid {wanted} were generated: {reason}"
                for name, reason in waiting.items()
            }
        except LLMError as e:
            # The provider does not answer, for example because a daily limit is reached.
            answers.problems |= {
                name: str(e) for name in ids[start:] if name not in answers.results
            }
            break
    return answers


def build_model(settings: Settings) -> Model:
    """Create the model that is chosen in the settings."""
    if settings.llm_provider is None:
        raise LLMError("LLM_PROVIDER is not set")
    if settings.llm_model is None:
        raise LLMError("LLM_MODEL is not set")
    if settings.llm_provider == "ollama":
        if settings.ollama_base_url is None:
            raise LLMError("OLLAMA_BASE_URL is not set")
        return OllamaModel(
            settings.llm_model, provider=OllamaProvider(base_url=settings.ollama_base_url)
        )
    if settings.llm_provider == "openrouter":
        if settings.openrouter_api_key is None:
            raise LLMError("OPENROUTER_API_KEY is not set")
        return OpenRouterModel(
            settings.llm_model, provider=OpenRouterProvider(api_key=settings.openrouter_api_key)
        )
    if settings.gemini_api_key is None:
        raise LLMError("GEMINI_API_KEY is not set")
    return GoogleModel(settings.llm_model, provider=GoogleProvider(api_key=settings.gemini_api_key))
