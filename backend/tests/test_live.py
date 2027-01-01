"""Tests that call the real LLM. Run with: uv run pytest -m live -n 0

They need LLM_PROVIDER, LLM_MODEL and the provider's own setting.
"""

import asyncio
import json
from pathlib import Path

import pytest

from cli import FileSettings, main
from core.llm import LLM, build_model
from core.planner import split_requirements
from tests.conftest import DEMO_APPS

pytestmark = pytest.mark.live

REQUIREMENTS = DEMO_APPS / "REQUIREMENTS.md"


def test_requirements_are_split_and_vague_ones_marked() -> None:
    text = REQUIREMENTS.read_text().replace(
        "\nEach new visitor", "10. The app is modern and pleasant to use.\n\nEach new visitor"
    )
    found = asyncio.run(split_requirements(LLM(build_model(FileSettings())), text))
    # The LLM may split "pressing Enter or clicking Add" into two requirements.
    assert len(found) >= 10
    assert [item.text for item in found if not item.testable] == [found[-1].text]
    assert "pleasant" in found[-1].text


def run(url: str, storage: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[int, dict[str, str]]:
    """Run the whole command and return its exit code and each test's status."""
    monkeypatch.setenv("ALLOWED_PRIVATE_ORIGINS", url)
    monkeypatch.setenv("STORAGE_DIR", str(storage))
    code = main([url, str(REQUIREMENTS), "--yes", "--allow-risky", "--run-id", "live"])
    plan = json.loads((storage / "live/plan.json").read_text())
    results = {
        path.parent.name: json.loads(path.read_text()) for path in storage.rglob("result.json")
    }
    assert set(results) == {test["id"] for test in plan["tests"]}
    return code, {name: result["status"] for name, result in results.items()}


def test_full_run_on_todo_good_passes(
    todo_good: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, statuses = run(todo_good, tmp_path, monkeypatch)
    assert set(statuses.values()) == {"passed"}
    assert code == 0


def test_full_run_on_todo_buggy_finds_failures(
    todo_buggy: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, statuses = run(todo_buggy, tmp_path, monkeypatch)
    assert code == 1
    assert "failed" in statuses.values()
    assert "passed" in statuses.values()
