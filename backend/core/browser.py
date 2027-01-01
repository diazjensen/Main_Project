"""Browser helpers shared by the explorer and the executor."""

import asyncio
import logging
import re
from collections.abc import Coroutine
from typing import Any, cast

from playwright.async_api import Browser, BrowserContext, Page, Playwright
from playwright.async_api import Locator as PageLocator

from core.guard import FilterProxy
from core.models import Locator

logger = logging.getLogger(__name__)

# The longest wait for a page to stop making requests.
SETTLE_LIMIT = 3
LAUNCH_ARGS = ["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"]
COLOR_CODE = re.compile(r"\x1b\[[0-9;]*m")


async def launch(playwright: Playwright, proxy: FilterProxy) -> Browser:
    """Start a browser that can reach the network only through the proxy."""
    return await playwright.chromium.launch(proxy={"server": proxy.url}, args=LAUNCH_ARGS)


async def new_context(browser: Browser, wait_ms: float) -> BrowserContext:
    # Requests made by a service worker would not be recorded.
    context = await browser.new_context(accept_downloads=False, service_workers="block")
    context.set_default_timeout(wait_ms)
    return context


def clean_message(error: Exception) -> str:
    return COLOR_CODE.sub("", str(error)).strip()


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
