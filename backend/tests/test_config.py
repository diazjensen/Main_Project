"""Phase 1: settings come from the environment and have the limits from BUILD.md."""

import pytest
from pydantic import ValidationError

from core.config import Settings


def test_default_limits() -> None:
    settings = Settings()
    assert (settings.step_timeout, settings.test_timeout) == (10, 120)
    assert settings.allowed_private_origins == frozenset()


def test_allowlist_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "ALLOWED_PRIVATE_ORIGINS", "http://localhost:4001, http://Demo.local,https://[::1]/"
    )
    assert Settings().allowed_private_origins == {
        ("localhost", 4001),
        ("demo.local", 80),
        ("::1", 443),
    }


@pytest.mark.parametrize("value", ["localhost:4001", "*", "ftp://localhost", "http://"])
def test_bad_allowlist_is_rejected(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("ALLOWED_PRIVATE_ORIGINS", value)
    with pytest.raises(ValidationError):
        Settings()


def test_key_is_not_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    assert "not-a-real-key" not in repr(Settings())
