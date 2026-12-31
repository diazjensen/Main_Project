"""Shared fixtures: running demo apps and a real browser."""

import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
DEMO_APPS = ROOT / "demo_apps"


def serve(app: str) -> Iterator[str]:
    """Run a demo app on a free port and yield its base URL."""
    server = DEMO_APPS / app / "server.py"
    with subprocess.Popen(
        [sys.executable, str(server), "--port", "0"], stdout=subprocess.PIPE, text=True
    ) as process:
        try:
            assert process.stdout is not None
            line = process.stdout.readline().strip()
            assert line.startswith("Serving on http://"), f"{app} did not start: {line!r}"
            yield line.removeprefix("Serving on ")
        finally:
            process.terminate()


@pytest.fixture(scope="session")
def todo_good() -> Iterator[str]:
    yield from serve("todo_good")


@pytest.fixture(scope="session")
def todo_buggy() -> Iterator[str]:
    yield from serve("todo_buggy")


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def page(browser: Browser) -> Iterator[Page]:
    """A page in its own browser context, so no cookies are shared between tests."""
    context = browser.new_context()
    context.set_default_timeout(5_000)
    yield context.new_page()
    context.close()
