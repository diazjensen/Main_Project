"""Asks the chosen LLM for an answer in a given format."""

from collections.abc import Callable

from pydantic_ai import Agent, ModelRetry
from pydantic_ai.exceptions import AgentRunError, UnexpectedModelBehavior, UsageLimitExceeded
from pydantic_ai.models import Model
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.ollama import OllamaModel
from pydantic_ai.providers.google import GoogleProvider
from pydantic_ai.providers.ollama import OllamaProvider
from pydantic_ai.settings import ModelSettings
from pydantic_ai.usage import UsageLimits

from core.config import Settings

MAX_RETRIES = 2
REQUEST_TIMEOUT = 180


class LLMError(Exception):
    """The LLM is not set up, did not respond or gave no valid answer."""


class LLM:
    def __init__(self, model: Model) -> None:
        self.model = model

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
            model_settings=ModelSettings(request_timeout=REQUEST_TIMEOUT),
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
            raise LLMError(f"The LLM gave no valid answer: {e}") from e
        except AgentRunError as e:
            raise LLMError(f"The LLM request failed: {e}") from e
        return result.output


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
    if settings.gemini_api_key is None:
        raise LLMError("GEMINI_API_KEY is not set")
    return GoogleModel(settings.llm_model, provider=GoogleProvider(api_key=settings.gemini_api_key))
