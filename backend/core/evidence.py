"""Records what the browser does during a test, and removes secrets before saving it."""

import asyncio
import html
import json
import re
from collections.abc import Iterable
from typing import Any
from urllib.parse import quote, quote_plus

from playwright.async_api import BrowserContext, ConsoleMessage, Request, Response, WebError

REMOVED = "[removed]"
SENSITIVE_PARAM = r"[\w-]*(?:password|passwd|pwd|secret|token|api_?key|auth(?!or)|session)[\w-]*"
PATTERNS = [
    (re.compile(rf"([?&;]{SENSITIVE_PARAM}=)[^&#\s\"'<>]+", re.I), rf"\1{REMOVED}"),
    (re.compile(r"(\bbearer\s+)[\w.~+/=-]{8,}", re.I), rf"\1{REMOVED}"),
    (re.compile(r"(\b(?:set-)?cookie:\s*)[^\r\n\"<]+", re.I), rf"\1{REMOVED}"),
    (re.compile(r"(\bauthorization:\s*)[^\r\n\"<]+", re.I), rf"\1{REMOVED}"),
    (re.compile(r"(://)[^/\s:@]+:[^/\s@]+@"), rf"\1{REMOVED}@"),
]
PASSWORD_INPUT = re.compile(r"<input\b[^>]*\btype=[\"']?password\b[^>]*>", re.I)
VALUE = re.compile(r"(\bvalue=)(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.I)


class Redactor:
    """Removes known secrets, and text that looks like one, from anything that is saved."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        self.secrets: set[str] = set()
        for secret in secrets:
            self.add(secret)

    def add(self, secret: str) -> None:
        if secret:
            as_json = json.dumps(secret)[1:-1]
            escaped = html.escape(secret), html.escape(secret, quote=False)
            self.secrets |= {secret, as_json, *escaped, quote(secret, safe=""), quote_plus(secret)}

    def clean(self, text: str) -> str:
        # Longest first, so that a secret inside another does not leave a part behind.
        for secret in sorted(self.secrets, key=len, reverse=True):
            text = text.replace(secret, REMOVED)
        for pattern, replacement in PATTERNS:
            text = pattern.sub(replacement, text)
        return text

    def clean_html(self, text: str) -> str:
        text = PASSWORD_INPUT.sub(lambda tag: VALUE.sub(rf'\1"{REMOVED}"', tag[0]), text)
        return self.clean(text)


class Recorder:
    """Keeps console errors and requests, with the step during which each happened.

    Headers and bodies are never recorded, because they can hold cookies and passwords.
    """

    def __init__(self, context: BrowserContext) -> None:
        self.step = 0
        self.console: list[dict[str, Any]] = []
        self.network: list[dict[str, Any]] = []
        self._requests: dict[Request, dict[str, Any]] = {}
        self._pending: set[Request] = set()
        self._activity = asyncio.Event()
        context.on("console", self._on_console)
        context.on("weberror", self._on_error)
        context.on("request", self._on_request)
        context.on("response", self._on_response)
        context.on("requestfinished", self._on_done)
        context.on("requestfailed", self._on_failed)

    def _on_console(self, message: ConsoleMessage) -> None:
        if message.type in {"error", "warning"}:
            entry = {"step": self.step, "type": message.type, "text": message.text}
            self.console.append(entry)

    def _on_error(self, error: WebError) -> None:
        self.console.append({"step": self.step, "type": "exception", "text": str(error.error)})

    def _on_request(self, request: Request) -> None:
        entry = {
            "step": self.step,
            "method": request.method,
            "url": request.url,
            "resource": request.resource_type,
            "status": None,
            "failure": None,
        }
        self._requests[request] = entry
        self.network.append(entry)
        # An event stream stays open, so waiting for it to finish makes no sense.
        if request.resource_type != "eventsource":
            self._pending.add(request)
        self._activity.set()

    def _on_response(self, response: Response) -> None:
        self._requests[response.request]["status"] = response.status

    def _on_done(self, request: Request) -> None:
        self._pending.discard(request)
        self._activity.set()

    def _on_failed(self, request: Request) -> None:
        self._requests[request]["failure"] = request.failure
        self._on_done(request)

    async def settle(self, quiet: float, limit: float) -> None:
        """Wait until no request is open and none has started for `quiet` seconds.

        Without this, "expect 2 items" could pass before the server adds a wrong third one.
        A page that never goes quiet is given up on after `limit` seconds.
        """
        try:
            async with asyncio.timeout(limit):
                while True:
                    self._activity.clear()
                    try:
                        async with asyncio.timeout(None if self._pending else quiet):
                            await self._activity.wait()
                    except TimeoutError:
                        return
        except TimeoutError:
            return
