"""Phase 0: project structure and rules that must hold in every phase."""

import ast
import os
import re
import subprocess

import pytest

from tests.conftest import ROOT

FOLDERS = [
    "backend/core",
    "backend/api",
    "backend/db",
    "backend/worker",
    "backend/tests",
    "explorer_sandbox",
    "frontend",
    "demo_apps/todo_good",
    "demo_apps/todo_buggy",
    "demo_apps/login_app",
    "storage",
]


def is_ignored(path: str) -> bool:
    result = subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT, check=False)
    return result.returncode == 0


@pytest.mark.parametrize("folder", FOLDERS)
def test_folder_exists(folder: str) -> None:
    assert (ROOT / folder).is_dir()


def test_verify_script_keeps_every_line_of_the_spec() -> None:
    script = ROOT / "scripts/verify.sh"
    match = re.search(r"```bash\n(.*?)```", (ROOT / "BUILD.md").read_text(), re.DOTALL)
    assert match is not None
    remaining = iter(script.read_text().splitlines())
    missing = [line for line in match[1].splitlines() if line not in remaining]
    assert missing == []
    assert os.access(script, os.X_OK)


def test_secrets_and_evidence_are_ignored_by_git() -> None:
    assert is_ignored(".env")
    assert is_ignored("backend/.env")
    assert is_ignored("storage/run1/screenshot.png")
    assert not is_ignored(".env.example")


def test_env_example_has_names_only() -> None:
    lines = (ROOT / ".env.example").read_text().splitlines()
    settings = [line for line in lines if line and not line.startswith("#")]
    assert settings
    assert [line for line in settings if not re.fullmatch(r"[A-Z_]+=", line)] == []


def test_core_does_not_import_outer_layers() -> None:
    offenders = []
    for path in (ROOT / "backend/core").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                # "from ..api import x" and "from .. import api" are also caught.
                names = [node.module or "", *(alias.name for alias in node.names if node.level)]
            offenders += [
                f"{path.name}: {name}"
                for name in names
                if name.split(".")[0] in {"api", "db", "worker"}
            ]
    assert offenders == []
