"""Settings, read from environment variables. See .env.example."""

from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

Thinking = Literal["low", "medium", "high"]

PORTS = {"http": 80, "https": 443}


def parse_origin(origin: str) -> tuple[str, int]:
    """Turn "http://localhost:4001" into ("localhost", 4001)."""
    url = urlsplit(origin)
    if url.scheme not in PORTS or not url.hostname:
        raise ValueError(f"not an http or https origin: {origin!r}")
    return url.hostname, url.port or PORTS[url.scheme]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_ignore_empty=True)

    llm_provider: Literal["ollama", "gemini", "openrouter"] | None = None
    llm_model: str | None = None
    # How long a reasoning model thinks before it answers.
    llm_thinking: Thinking = "low"
    ollama_base_url: str | None = None
    gemini_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None

    # The AI explorer. Without these, only the basic explorer is used.
    gateway_url: str | None = None
    gateway_token: SecretStr | None = None

    # Hosts and ports on private addresses that the browser may still open.
    allowed_private_origins: Annotated[frozenset[tuple[str, int]], NoDecode] = frozenset()
    storage_dir: Path = Path(__file__).resolve().parents[2] / "storage"

    # Limits in seconds.
    step_timeout: float = Field(default=10, gt=0)
    test_timeout: float = Field(default=120, gt=0)
    evidence_timeout: float = Field(default=5, gt=0)
    # After an action, wait until the page has made no request for this long.
    quiet_time: float = Field(default=0.5, gt=0)

    @field_validator("allowed_private_origins", mode="before")
    @classmethod
    def split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return frozenset(
                parse_origin(part.strip()) for part in value.split(",") if part.strip()
            )
        return value
