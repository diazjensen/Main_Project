"""Shared fixtures: running demo apps and a real browser."""

import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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


# Module scope: the sync API keeps an event loop running, which would block asyncio.run elsewhere.
@pytest.fixture(scope="module")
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


class Site:
    """A tiny web server for tests. Pages are HTML text or functions that answer the request."""

    def __init__(self) -> None:
        self.pages: dict[str, str | Callable[[BaseHTTPRequestHandler], None]] = {}
        self.hits: list[str] = []
        self.cookies: list[str | None] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                path = self.path.split("?")[0]
                site.hits.append(path)
                site.cookies.append(self.headers.get("Cookie"))
                page = site.pages.get(path)
                if callable(page):
                    page(self)
                else:
                    self.send_response(200 if page is not None else 404)
                    self.send_header("Content-Type", "text/html")
                    self.end_headers()
                    self.wfile.write((page or "").encode())

            def do_POST(self) -> None:
                site.hits.append(f"POST {self.path}")
                self.send_response(204)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                """Keep test output quiet."""

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def site() -> Iterator[Site]:
    site = Site()
    yield site
    site.close()


@pytest.fixture
def internal_site() -> Iterator[Site]:
    """A second server, for tests that must never reach it."""
    site = Site()
    yield site
    site.close()
