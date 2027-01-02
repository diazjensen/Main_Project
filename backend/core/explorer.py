"""The basic explorer: opens the pages of a site and lists what is on them.

It only opens addresses found in links. It never clicks, types or submits a form, and it
skips links that look like they change something, such as logout or delete.
"""

import asyncio
import json
import logging
import re
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import pairwise
from typing import Any
from urllib.parse import unquote, urlsplit

from playwright.async_api import BrowserContext, Page, async_playwright
from playwright.async_api import Error as PlaywrightError

from core.browser import SETTLE_LIMIT, clean_message, find, launch, new_context, within
from core.config import PORTS, Settings
from core.evidence import Recorder
from core.guard import FilterProxy
from core.models import Element, Locator, LocatorKind, SiteMap, SitePage, SkippedLink

logger = logging.getLogger(__name__)

MAX_PAGES = 15
MAX_DEPTH = 3
PAGE_LIMIT = 30  # Seconds for one page, including listing its elements.
MAX_ELEMENTS = 150
ELEMENT_WAIT_MS = 1000
MAX_TEXT = 3000
MAX_OUTLINE = 6000
MAX_NAME = 120

RISKY_WORDS = {
    *("logout", "logoff", "signout", "signoff"),
    *("delete", "remove", "destroy", "erase", "deactivate", "unsubscribe"),
    *("pay", "payment", "paypal", "checkout", "buy", "purchase"),
}
WORD = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])")
# The first line of Playwright's accessibility snapshot, for example: - button "Add"
SNAPSHOT = re.compile(r'^- (?P<role>\w+)(?: (?P<name>"(?:[^"\\]|\\.)*"))?')

COLLECT = """
(limits) => {
  const clean = (text) => (text ?? "").replace(/\\s+/g, " ").trim();
  const isOnly = (css, element) => {
    const found = document.querySelectorAll(css);
    return found.length === 1 && found[0] === element;
  };
  const cssFor = (element) => {
    const tag = element.localName;
    if (element.id && isOnly("#" + CSS.escape(element.id), element)) {
      return "#" + CSS.escape(element.id);
    }
    const name = element.getAttribute("name");
    const byName = `${tag}[name=${JSON.stringify(name)}]`;
    if (name && !/["\\\\]/.test(name) && isOnly(byName, element)) return byName;
    const path = [];
    for (let node = element; node.parentElement; node = node.parentElement) {
      const same = [...node.parentElement.children].filter((n) => n.localName === node.localName);
      path.unshift(`${CSS.escape(node.localName)}:nth-of-type(${same.indexOf(node) + 1})`);
    }
    return ["html", ...path].join(" > ");
  };
  const labelFor = (element) => {
    const label = element.labels?.[0];
    if (!label) return clean(element.getAttribute("aria-label"));
    const copy = label.cloneNode(true);
    copy.querySelectorAll("input, select, textarea, button").forEach((node) => node.remove());
    return clean(copy.textContent);
  };
  const wanted = `a[href], button, input:not([type=hidden]), select, textarea, summary, h1, h2, h3,
    [role=button], [role=link], [role=checkbox], [role=radio], [role=switch], [role=tab],
    [role=menuitem], [role=option], [role=combobox], [role=textbox], [role=alert], [role=status],
    [contenteditable=true], [data-testid]`;
  const isVisible = (element) =>
    element.checkVisibility({ visibilityProperty: true }) && element.getClientRects().length > 0;
  const escape = (text) =>
    text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  const shown = ["id", "class", "role", "type", "name", "placeholder", "aria-label", "data-testid"];
  const outline = (node) => {
    if (node.nodeType === Node.TEXT_NODE) return escape(clean(node.data).slice(0, 80));
    if (node.nodeType !== Node.ELEMENT_NODE || !node.checkVisibility()) return "";
    const tag = node.localName;
    if (["script", "style", "noscript", "template"].includes(tag)) return "";
    const attributes = shown
      .filter((name) => node.getAttribute(name))
      .map((name) => ` ${name}="${escape(node.getAttribute(name).slice(0, 80))}"`);
    const start = `<${tag}${attributes.join("")}${node.checked ? " checked" : ""}>`;
    if (["input", "img", "br", "hr"].includes(tag)) return start;
    if (["svg", "canvas", "iframe", "textarea"].includes(tag)) return `${start}</${tag}>`;
    const counts = {};
    const parts = [];
    for (const child of node.childNodes) {
      const name = child.localName;
      if (name) counts[name] = (counts[name] ?? 0) + 1;
      if (!name || counts[name] <= 5) parts.push(outline(child));
    }
    const more = Object.entries(counts)
      .filter(([, count]) => count > 5)
      .map(([name, count]) => `(${count - 5} more ${name})`);
    return `${start}${parts.join("")}${more.join("")}</${tag}>`;
  };
  const isField = (element) => ["input", "select", "textarea"].includes(element.localName);
  return {
    isPage: document.contentType === "text/html" || document.contentType.includes("xhtml"),
    title: clean(document.title),
    text: clean(document.body?.innerText).slice(0, limits.text),
    outline: document.body ? outline(document.body).slice(0, limits.outline) : "",
    links: [...document.querySelectorAll("a[href], area[href]")].map((link) => ({
      url: link.href,
      words: [link.textContent, link.getAttribute("aria-label"), link.title,
        ...[...link.querySelectorAll("img")].map((image) => image.alt)].map(clean).join(" "),
    })),
    elements: [...document.querySelectorAll(wanted)]
      .filter(isVisible)
      .slice(0, limits.elements)
      .map((element) => ({
        css: cssFor(element),
        test_id: element.getAttribute("data-testid") ?? "",
        label: isField(element) ? labelFor(element) : clean(element.getAttribute("aria-label")),
        placeholder: element.getAttribute("placeholder") ?? "",
        text: isField(element) ? "" : clean(element.innerText),
        options: element.localName === "select" ? [...element.options].map((o) => o.label) : [],
      })),
  };
}
"""


class ExploreError(Exception):
    """The start page cannot be explored."""


class Unusable(Exception):
    """A page that does not belong in the site map. The message says why."""


@dataclass
class Visit:
    page: SitePage
    links: list[dict[str, str]]


def risky_word(text: str) -> str | None:
    """Return the first word that suggests a change, as in "Sign Out" or "deleteItem"."""
    words = [word.lower() for word in WORD.findall(text)]
    pairs = [first + second for first, second in pairwise(words)]
    return next((word for word in [*words, *pairs] if word in RISKY_WORDS), None)


def risky_address(url: str) -> str | None:
    return risky_word(unquote(url.split("/", 3)[-1]))


def origin(url: str) -> tuple[str, str, int] | None:
    """Return the scheme, host and port, or None if this is not a web address."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in PORTS or not parts.hostname:
        return None
    return parts.scheme, parts.hostname, port or PORTS[parts.scheme]


def page_key(url: str) -> str:
    """Drop the part after #, unless the site uses it to choose a page, as in /#/about."""
    base, _, fragment = url.partition("#")
    return url if fragment.startswith(("/", "!")) else base


def is_same_site(asked: str, opened: str) -> bool:
    """Accept a start page that moves to https or to the www name of the same site."""
    first, second = origin(asked), origin(opened)
    if first is None or second is None:
        return False
    if first == second:
        return True
    names = {first[1].removeprefix("www."), second[1].removeprefix("www.")}
    default_ports = all(port == PORTS[scheme] for scheme, _, port in (first, second))
    return len(names) == 1 and default_ports and (first[0], second[0]) != ("https", "http")


async def explore(
    start_url: str,
    settings: Settings,
    *,
    page_limit: float = PAGE_LIMIT,
    extra: Iterable[str] = (),
) -> SiteMap:
    """Open at most MAX_PAGES pages, nearest to the start page first.

    `extra` holds addresses that were found in another way. They are checked like links and come
    right after the start page.
    """
    if origin(start_url) is None:
        raise ExploreError(f"The start page needs a full http or https URL: {start_url!r}")
    async with (
        FilterProxy(settings.allowed_private_origins) as proxy,
        async_playwright() as playwright,
    ):
        browser = await launch(playwright, proxy)
        try:
            context = await new_context(browser, settings.step_timeout * 1000)
            return await Crawl(context, proxy, settings, page_limit).run(start_url, extra)
        finally:
            await end(browser.close())


async def end(work: Any) -> None:
    """Close something without letting a frozen page delay us. Playwright's exit ends the rest."""
    try:
        await within(5, work)
    except (PlaywrightError, TimeoutError):
        return


class Crawl:
    def __init__(
        self, context: BrowserContext, proxy: FilterProxy, settings: Settings, page_limit: float
    ) -> None:
        self.context = context
        self.proxy = proxy
        self.settings = settings
        self.page_limit = page_limit
        self.recorder = Recorder(context)
        self.pages: list[SitePage] = []
        self.skipped: dict[str, str] = {}
        self.element_count = 0

    async def run(self, start_url: str, extra: Iterable[str]) -> SiteMap:
        queue = deque([(start_url, 0)])
        seen = {page_key(start_url)}
        opened = 0
        site: tuple[str, str, int] | None = None
        while queue and opened < MAX_PAGES:
            url, depth = queue.popleft()
            opened += 1
            try:
                visit = await self._visit(url, depth, site)
            except Unusable as e:
                if site is None:
                    raise ExploreError(f"The start page cannot be explored: {e}") from e
                self.skipped[url] = str(e)
                continue
            key = page_key(visit.page.url)
            if key != page_key(url) and key in seen:
                continue  # A redirect to a page that is already known or waiting.
            seen.add(key)
            site = site or origin(visit.page.url)
            self.pages.append(visit.page)
            self.element_count += len(visit.page.elements)
            found = [{"url": address, "words": ""} for address in extra] if depth == 0 else []
            for link in [*found, *visit.links]:
                target = page_key(link["url"])
                if target in seen or origin(target) is None:
                    continue
                seen.add(target)
                if origin(target) != site:
                    self.skipped[target] = "other site"
                elif word := risky_address(target) or risky_word(link["words"]):
                    self.skipped[target] = f"risky link: {word}"
                elif depth == MAX_DEPTH:
                    self.skipped[target] = "too deep"
                else:
                    queue.append((target, depth + 1))
        for url, _ in queue:
            self.skipped[url] = "page limit reached"
        skipped = [SkippedLink(url=url, reason=reason) for url, reason in self.skipped.items()]
        return SiteMap(start_url=start_url, pages=self.pages, skipped=skipped)

    async def _visit(self, url: str, depth: int, site: tuple[str, str, int] | None) -> Visit:
        known_problems = len(self.proxy.problems)
        # A new tab each time, so that a frozen page cannot affect the next one.
        page = await self.context.new_page()
        try:
            return await within(self.page_limit, self._read(page, url, depth, site))
        except TimeoutError as e:
            raise Unusable("did not respond in time") from e
        except PlaywrightError as e:
            reason = clean_message(e).split("\n")[0]
            raise Unusable("; ".join([reason, *self.proxy.problems[known_problems:]])) from e
        finally:
            await end(page.close())

    async def _read(
        self, page: Page, url: str, depth: int, site: tuple[str, str, int] | None
    ) -> Visit:
        response = await page.goto(url, wait_until="domcontentloaded")
        await self.recorder.settle(self.settings.quiet_time, SETTLE_LIMIT)
        if not (origin(page.url) == site if site else is_same_site(url, page.url)):
            raise Unusable("leads to another site")
        if response and response.status >= 400:
            raise Unusable(f"answered {response.status}")
        found, elements, missing = await self._list_elements(page)
        if missing:
            # The page changed meanwhile, which can also shift the position of other elements.
            found, elements, missing = await self._list_elements(page)
        if missing:
            logger.info("left out %d changing elements on %s", missing, url)
        site_page = SitePage(
            id=f"p{len(self.pages) + 1}",
            url=page.url,
            title=found["title"],
            depth=depth,
            text=found["text"],
            outline=found["outline"],
            elements=elements,
        )
        return Visit(site_page, found["links"])

    async def _list_elements(self, page: Page) -> tuple[dict[str, Any], list[Element], int]:
        """Return what the page holds, its elements, and how many elements disappeared."""
        found = await page.evaluate(
            COLLECT, {"elements": MAX_ELEMENTS, "text": MAX_TEXT, "outline": MAX_OUTLINE}
        )
        if not found["isPage"]:
            raise Unusable("not a web page")
        elements: list[Element] = []
        for item in found["elements"]:
            element_id = f"e{self.element_count + len(elements) + 1}"
            try:
                elements.append(await self._describe(page, item, element_id))
            except PlaywrightError as e:
                logger.debug("%s disappeared: %s", item["css"], clean_message(e))
        return found, elements, len(found["elements"]) - len(elements)

    async def _describe(self, page: Page, item: dict[str, Any], element_id: str) -> Element:
        """Name the element as a screen reader would, and keep the locators that find only it."""
        css = Locator(by="css", value=item["css"])
        role, name = read_snapshot(await find(page, css).aria_snapshot(timeout=ELEMENT_WAIT_MS))
        options: list[Locator] = []
        if role and name and len(name) <= MAX_NAME:
            options.append(Locator(by="role", value=role, name=name))
        kinds: tuple[LocatorKind, ...] = ("test_id", "label", "placeholder", "text")
        for kind in kinds:
            if 0 < len(item[kind]) <= MAX_NAME:
                options.append(Locator(by=kind, value=item[kind]))
        good = [option for option in options if await finds_only(page, option, css)]
        return Element(
            id=element_id,
            locators=[*good, css],
            role=role,
            name=(name or item["label"] or item["text"])[:MAX_NAME] or None,
            options=item["options"],
        )


def read_snapshot(snapshot: str) -> tuple[str | None, str]:
    """Return the role and the accessible name. Plain text has no role."""
    line = snapshot.split("\n")[0]
    if line.startswith("- '"):  # YAML quotes lines with special characters.
        line = "- " + line[3:].replace("''", "'")
    match = SNAPSHOT.match(line)
    if not match or match["role"] == "text":
        return None, ""
    return match["role"], json.loads(match["name"]) if match["name"] else ""


async def finds_only(page: Page, option: Locator, css: Locator) -> bool:
    """Check that the locator leads to this element, in the way the executor looks it up."""
    for exact in (True, False):
        found = find(page, option, exact=exact)
        count, match = await asyncio.gather(found.count(), found.and_(find(page, css)).count())
        if count:
            return bool(count == 1 and match == 1)
    return False
