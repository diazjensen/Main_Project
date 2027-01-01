"""Runs the steps of one test in a real browser.

A failed test is tried once more in a fresh browser. Each failed attempt saves a screenshot,
the page HTML, console errors and the network log.
"""

import asyncio
import json
import logging
import re
import secrets as random
import time
from collections.abc import Coroutine, Iterable
from pathlib import Path
from typing import Any, cast
from urllib.parse import urljoin

from playwright.async_api import Browser, Page, async_playwright, expect
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator as PageLocator

from core.config import Settings
from core.evidence import Recorder, Redactor
from core.guard import FilterProxy
from core.models import (
    Attempt,
    Element,
    Evidence,
    Locator,
    Step,
    StepResult,
    Steps,
    TestResult,
)

logger = logging.getLogger(__name__)

SETTLE_LIMIT = 3
CLOSE_TIMEOUT = 10
LAUNCH_ARGS = ["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]
RUN_ID = re.compile(r"^[\w-]+$")
COLOR_CODE = re.compile(r"\x1b\[[0-9;]*m")


class StepFailed(Exception):
    """The step could not be done, or its expectation was not met."""


async def within[T](seconds: float, work: Coroutine[Any, Any, T]) -> T:
    """Return the result of a browser operation, or raise TimeoutError when time is up.

    asyncio.timeout is not enough here: a cancelled Playwright call waits for the browser to
    confirm, and a page that hangs never does. So this stops waiting and leaves the cancelled
    call to end when the browser closes.
    """
    task = asyncio.create_task(work)
    try:
        done, _ = await asyncio.wait({task}, timeout=seconds)
        if not done:
            raise TimeoutError
        return task.result()
    finally:
        if not task.done():
            task.cancel()
            task.add_done_callback(log_late_error)


def log_late_error(task: asyncio.Task[Any]) -> None:
    if not task.cancelled() and (error := task.exception()):
        logger.debug("browser operation failed after its time limit: %r", error)


async def run_test(
    test_id: str,
    steps: Steps,
    *,
    run_id: str,
    settings: Settings,
    elements: Iterable[Element] = (),
    secrets: Iterable[str] | None = None,
) -> TestResult:
    """Run a test at most twice and save result.json next to its evidence."""
    if not RUN_ID.match(run_id):
        raise ValueError(f"run ID cannot be used as a folder name: {run_id!r}")
    by_id = {element.id: element for element in elements}
    redactor = Redactor(secrets or ())
    attempts: list[Attempt] = []
    for number in (1, 2):
        folder = Path(run_id, test_id, f"attempt-{number}")
        first_id = sum(len(attempt.evidence) for attempt in attempts) + 1
        runner = AttemptRunner(settings, steps, by_id, redactor, folder, first_id)
        attempts.append(await runner.run(number))
        if attempts[-1].status == "passed":
            break
    if attempts[-1].status == "failed":
        status = "failed"
    else:
        status = "flaky" if len(attempts) == 2 else "passed"
    result = TestResult.model_validate({"test_id": test_id, "status": status, "attempts": attempts})
    target = settings.storage_dir / run_id / test_id / "result.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(result.model_dump_json(indent=2), encoding="utf-8")
    return result


class AttemptRunner:
    """One attempt, in its own browser."""

    def __init__(
        self,
        settings: Settings,
        steps: Steps,
        elements: dict[str, Element],
        redactor: Redactor,
        folder: Path,
        first_evidence_id: int,
    ) -> None:
        self.settings = settings
        self.steps = steps.root
        self.elements = elements
        self.redactor = redactor
        self.folder = folder
        self.next_evidence_id = first_evidence_id
        self.run_token = random.token_hex(4)
        # Slightly shorter than the hard limit, so Playwright can explain what it waited for.
        self.wait_ms = settings.step_timeout * 900
        self.results: list[StepResult] = []
        self.evidence: list[Evidence] = []
        self.notes: list[str] = []
        self.page: Page | None = None
        self.recorder: Recorder | None = None

    async def run(self, number: int) -> Attempt:
        started = time.monotonic()
        browser: Browser | None = None
        error: str | None = None
        failed_step: int | None = None
        async with (
            FilterProxy(self.settings.allowed_private_origins) as proxy,
            async_playwright() as playwright,
        ):
            try:
                async with asyncio.timeout(self.settings.test_timeout):
                    browser = await playwright.chromium.launch(
                        proxy={"server": proxy.url}, args=LAUNCH_ARGS
                    )
                    page, recorder = await self._open_page(browser)
                    for step in self.steps:
                        failed_step = len(self.results)
                        await self._run_step(page, recorder, proxy, step)
                    failed_step = None
            except TimeoutError:
                error = f"Test stopped after {self.settings.test_timeout:g} seconds"
            except (PlaywrightError, StepFailed) as e:
                error = self._clean_error(e)
            seconds = time.monotonic() - started
            if error is not None:
                await self._save_evidence()
            if browser:
                await self._close(browser)
        return Attempt(
            number=number,
            status="failed" if error is not None else "passed",
            run_token=self.run_token,
            seconds=round(seconds, 3),
            steps=self.results,
            failed_step=failed_step,
            error=error,
            evidence=self.evidence,
            notes=self.notes,
        )

    def _clean_error(self, error: Exception) -> str:
        return self.redactor.clean(COLOR_CODE.sub("", str(error))).strip()

    async def _close(self, browser: Browser) -> None:
        try:
            await within(CLOSE_TIMEOUT, browser.close())
        except (PlaywrightError, TimeoutError) as e:
            # Leaving async_playwright ends the browser process in any case.
            self.notes.append(f"The browser did not close normally: {self._clean_error(e)}")

    async def _open_page(self, browser: Browser) -> tuple[Page, Recorder]:
        # Requests made by a service worker would not be recorded.
        context = await browser.new_context(accept_downloads=False, service_workers="block")
        context.set_default_timeout(self.wait_ms)
        self.recorder = Recorder(context)
        self.page = await context.new_page()
        return self.page, self.recorder

    async def _run_step(
        self, page: Page, recorder: Recorder, proxy: FilterProxy, step: Step
    ) -> None:
        recorder.step = len(self.results)
        known_problems = len(proxy.problems)
        limit = self.settings.step_timeout
        started = time.monotonic()
        passed = False
        error = ""
        try:
            if step.action.startswith("expect_"):
                await within(limit, self._expect(page, step))
            else:
                await within(limit, self._act(page, step))
                left = limit - (time.monotonic() - started)
                await recorder.settle(self.settings.quiet_time, min(SETTLE_LIMIT, max(left, 0)))
            passed = True
        except TimeoutError:
            error = f"Step stopped after {limit:g} seconds"
        except (PlaywrightError, AssertionError, StepFailed) as e:
            error = self._clean_error(e)
        finally:
            self.results.append(
                StepResult(
                    action=step.action,
                    status="passed" if passed else "failed",
                    seconds=round(time.monotonic() - started, 3),
                )
            )
        if not passed:
            raise StepFailed("\n".join([error, *proxy.problems[known_problems:]]))

    async def _act(self, page: Page, step: Step) -> None:
        value = self._fill_in(step.value or "")
        if step.action == "goto":
            await page.goto(value)
            return
        target = await self._find_for_action(page, step)
        match step.action:
            case "click":
                await target.click()
            case "fill":
                if await target.get_attribute("type") == "password":
                    self.redactor.add(value)
                await target.fill(value)
            case "press":
                await target.press(value)
            case "select":
                await target.select_option(value)
            case "check":
                await target.check()
            case _:
                raise StepFailed(f"{step.action} is not supported")

    async def _expect(self, page: Page, step: Step) -> None:
        value = self._fill_in(step.value or "")
        if step.action == "expect_url":
            # A path such as "/done" means that path on the current site.
            await expect(page).to_have_url(urljoin(page.url, value), timeout=self.wait_ms)
            return
        # Only the best locator counts here. A fallback could match something else and hide a bug.
        found = find(page, self._fill_in_locator(self._locators(step)[0]))
        visible = found.filter(visible=True)
        match step.action:
            case "expect_visible":
                await expect(visible.first).to_be_visible(timeout=self.wait_ms)
            case "expect_hidden":
                await expect(visible).to_have_count(0, timeout=self.wait_ms)
            case "expect_text":
                await expect(visible).to_contain_text(value, timeout=self.wait_ms)
            case "expect_count":
                await expect(visible).to_have_count(int(value), timeout=self.wait_ms)
            case _:
                raise StepFailed(f"{step.action} is not supported")

    def _locators(self, step: Step) -> list[Locator]:
        if step.locator:
            return [step.locator]
        element = self.elements.get(step.element_id or "")
        if element is None:
            raise StepFailed(f"Unknown element: {step.element_id}")
        return element.locators

    async def _find_for_action(self, page: Page, step: Step) -> PageLocator:
        """Return the first locator, in order of preference, that matches exactly one element."""
        locators = [self._fill_in_locator(locator) for locator in self._locators(step)]
        options = [
            found
            for locator in locators
            for found in (find(page, locator, exact=True), find(page, locator))
        ]
        anything = options[0]
        for option in options[1:]:
            anything = anything.or_(option)
        await anything.first.wait_for(state="attached")
        most = 0
        for option in options:
            for candidate in (option, option.filter(visible=True)):
                count = await candidate.count()
                if count == 1:
                    return candidate
                most = max(most, count)
        wanted = ", ".join(f"{locator.by} {locator.name or locator.value}" for locator in locators)
        raise StepFailed(f"{wanted} matches {most} elements, so it is not clear which one to use")

    def _fill_in(self, text: str) -> str:
        return text.replace("{{run}}", self.run_token)

    def _fill_in_locator(self, locator: Locator) -> Locator:
        name = self._fill_in(locator.name) if locator.name else None
        return Locator(by=locator.by, value=self._fill_in(locator.value), name=name)

    async def _save_evidence(self) -> None:
        if self.page:
            page = self.page
            hidden = [page.locator("input[type=password]")]
            await self._save("screenshot", "png", page.screenshot(mask=hidden))
            await self._save("html", "html", self._html(page))
        if self.recorder:
            self._write("console", "json", self._log(self.recorder.console))
            self._write("network", "json", self._log(self.recorder.network))

    async def _save(self, kind: str, suffix: str, work: Coroutine[Any, Any, bytes]) -> None:
        try:
            data = await within(self.settings.evidence_timeout, work)
        except (PlaywrightError, TimeoutError) as e:
            reason = self._clean_error(e) or "the page did not respond"
            self.notes.append(f"No {kind}: {reason}")
        else:
            self._write(kind, suffix, data)

    async def _html(self, page: Page) -> bytes:
        return self.redactor.clean_html(await page.content()).encode()

    def _log(self, entries: list[dict[str, Any]]) -> bytes:
        cleaned = [
            {
                key: self.redactor.clean(value) if isinstance(value, str) else value
                for key, value in entry.items()
            }
            for entry in entries
        ]
        return json.dumps(cleaned, indent=2).encode()

    def _write(self, kind: str, suffix: str, data: bytes) -> None:
        path = self.folder / f"{kind}.{suffix}"
        target = self.settings.storage_dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        evidence_id = f"ev{self.next_evidence_id}"
        self.next_evidence_id += 1
        self.evidence.append(
            Evidence.model_validate({"id": evidence_id, "kind": kind, "path": path.as_posix()})
        )


def find(page: Page, locator: Locator, *, exact: bool = False) -> PageLocator:
    """Turn our locator into Playwright's. Roles always need the exact name."""
    value = locator.value
    match locator.by:
        case "test_id":
            return page.get_by_test_id(value)
        case "role":
            # Playwright lists every ARIA role in its type; ours is checked by the browser.
            return page.get_by_role(cast(Any, value), name=locator.name, exact=True)
        case "label":
            return page.get_by_label(value, exact=exact)
        case "placeholder":
            return page.get_by_placeholder(value, exact=exact)
        case "text":
            return page.get_by_text(value, exact=exact)
        case "css":
            return page.locator(f"css={value}")
