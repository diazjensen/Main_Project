"""Phase 2: the basic explorer maps a site without leaving it or changing anything."""

import asyncio
import json
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from pydantic import ValidationError

from core.config import Settings
from core.executor import run_test
from core.explorer import ExploreError, explore, risky_word
from core.models import Element, SiteMap, Steps
from tests.conftest import Site


def settings_for(*urls: str, storage: Path | None = None) -> Settings:
    parts = [urlsplit(url) for url in urls]
    allowed = frozenset((part.hostname or "", part.port or 80) for part in parts)
    settings = Settings(allowed_private_origins=allowed, step_timeout=3, quiet_time=0.1)
    return settings.model_copy(update={"storage_dir": storage}) if storage else settings


def crawl(site: Site, path: str = "/") -> SiteMap:
    return asyncio.run(explore(site.url + path, settings_for(site.url)))


def paths(site_map: SiteMap) -> list[str]:
    return [urlsplit(page.url).path for page in site_map.pages]


def redirect_to(url: str) -> Callable[[BaseHTTPRequestHandler], None]:
    def answer(request: BaseHTTPRequestHandler) -> None:
        request.send_response(302)
        request.send_header("Location", url)
        request.end_headers()

    return answer


def by_name(elements: list[Element]) -> dict[str | None, Element]:
    return {element.name: element for element in elements}


# Pages and elements.


@pytest.fixture(scope="module")
def todo_map(todo_good: str) -> SiteMap:
    return asyncio.run(explore(todo_good, settings_for(todo_good)))


def test_todo_good_is_mapped_as_valid_json(todo_map: SiteMap, todo_good: str) -> None:
    data = json.loads(todo_map.model_dump_json())
    assert SiteMap.model_validate(data) == todo_map
    assert [(page["id"], page["url"], page["depth"]) for page in data["pages"]] == [
        ("p1", f"{todo_good}/", 0),
        ("p2", f"{todo_good}/?filter=active", 1),
        ("p3", f"{todo_good}/?filter=completed", 1),
    ]
    assert data["pages"][0]["title"] == "Todos"
    assert "Read the welcome note" in data["pages"][0]["text"]

    ids = [element["id"] for page in data["pages"] for element in page["elements"]]
    assert ids == [f"e{number}" for number in range(1, len(ids) + 1)]

    found = by_name(todo_map.pages[0].elements)
    assert found["New todo"].role == "textbox"
    assert found["Priority"].options == ["High", "Normal", "Low"]
    assert found["Add"].role == "button"
    assert found["Active"].role == "link"
    assert found["Read the welcome note"].role == "checkbox"
    counter = [e for e in todo_map.pages[0].elements if e.locators[0].by == "test_id"]
    assert [element.locators[0].value for element in counter] == ["counter"]


def test_site_map_rejects_unknown_fields(todo_map: SiteMap) -> None:
    with pytest.raises(ValidationError, match="Extra inputs"):
        SiteMap.model_validate({**todo_map.model_dump(), "notes": "x"})


def test_found_elements_work_in_the_executor(
    todo_map: SiteMap, todo_good: str, tmp_path: Path
) -> None:
    found = by_name(todo_map.pages[0].elements)
    steps = Steps.model_validate(
        [
            {"action": "goto", "value": todo_map.pages[0].url},
            {"action": "fill", "element_id": found["New todo"].id, "value": "Buy milk"},
            {"action": "select", "element_id": found["Priority"].id, "value": "High"},
            {"action": "click", "element_id": found["Add"].id},
            {"action": "expect_visible", "locator": {"by": "text", "value": "Buy milk"}},
            {"action": "check", "element_id": found["Read the welcome note"].id},
            {"action": "click", "element_id": found["Active"].id},
            {"action": "expect_url", "value": "/?filter=active"},
        ]
    )
    result = asyncio.run(
        run_test(
            "T1",
            steps,
            run_id="run1",
            settings=settings_for(todo_good, storage=tmp_path),
            elements=todo_map.pages[0].elements,
        )
    )
    assert result.status == "passed", result.attempts[-1].error


def test_only_locators_that_find_the_element_are_kept(site: Site) -> None:
    site.pages["/"] = """
        <button>Edit</button><button>Edit</button>
        <button data-testid="save: 1">Save: "all" it's</button>
        <input placeholder="Search"><input name="q" aria-label="Query">
        <input type="hidden" name="csrf" value="x"><button style="display:none">Ghost</button>
        <input type="password" value="typed-before">"""
    elements = crawl(site).pages[0].elements
    edits = [element for element in elements if element.name == "Edit"]
    assert [[locator.by for locator in element.locators] for element in edits] == [["css"]] * 2
    assert edits[0].locators != edits[1].locators

    found = by_name(elements)
    save = found['Save: "all" it\'s']
    assert [locator.by for locator in save.locators] == ["test_id", "role", "text", "css"]
    assert [locator.by for locator in found["Search"].locators] == ["role", "placeholder", "css"]
    assert [locator.by for locator in found["Query"].locators] == ["role", "label", "css"]
    assert found["Query"].locators[-1].value == 'input[name="q"]'
    assert "Ghost" not in found
    assert len(elements) == 6
    assert "typed-before" not in str(elements)


def test_outline_shows_how_the_page_is_built(site: Site) -> None:
    rows = "".join(f"<tr><td>Order {number}</td><td>Paid</td></tr>" for number in range(1, 9))
    site.pages["/"] = f"""<style>p {{ color: red }}</style><script>var x = "code"</script>
        <table id="orders" onclick="x()"><tbody>{rows}</tbody></table>
        <input type="password" value="typed-before" placeholder="Secret word">
        <input type="checkbox" id="on" checked><input type="checkbox" id="off">
        <p style="display:none">Invisible</p><p>a &lt;b&gt; "c"</p>"""
    outline = crawl(site).pages[0].outline
    assert '<table id="orders"><tbody><tr><td>Order 1</td><td>Paid</td></tr>' in outline
    assert '<input type="password" placeholder="Secret word">' in outline
    assert '<input id="on" type="checkbox" checked><input id="off" type="checkbox">' in outline
    assert "a &lt;b&gt; " in outline
    assert "Order 5" in outline
    assert "Order 6" not in outline
    assert "(3 more tr)" in outline
    for hidden in ("code", "color", "Invisible", "typed-before", "onclick"):
        assert hidden not in outline


def test_outline_of_a_huge_page_is_cut(site: Site) -> None:
    site.pages["/"] = "".join(
        f"<section><h{level}>{'y' * 70}</h{level}><p>{'x' * 70}</p></section>" * 5
        + f"<div id='{level}'>" * 30
        for level in range(1, 7)
    )
    assert len(crawl(site).pages[0].outline) == 6000


def test_elements_added_by_a_script_are_found(site: Site) -> None:
    def slow(request: BaseHTTPRequestHandler) -> None:
        time.sleep(0.5)  # A slow server, so the explorer really has to wait.
        request.send_response(200)
        request.end_headers()
        request.wfile.write(b"Later")

    site.pages["/data"] = slow
    site.pages["/"] = """<script>
        fetch("/data").then((r) => r.text()).then((name) => {
          document.body.innerHTML = `<a href="/next">${name}</a>`;
        });</script>"""
    site.pages["/next"] = "<h1>Next</h1>"
    site_map = crawl(site)
    assert "Later" in by_name(site_map.pages[0].elements)
    assert paths(site_map) == ["/", "/next"]


def test_element_that_disappears_is_left_out(site: Site) -> None:
    site.pages["/"] = """<button id="gone">Banner</button><button>Stays</button><script>
        const all = document.querySelectorAll.bind(document);
        document.querySelectorAll = (css) => {
          setTimeout(() => document.querySelector("#gone")?.remove());
          return all(css);
        };</script>"""
    elements = crawl(site).pages[0].elements
    assert [(element.id, element.name) for element in elements] == [("e1", "Stays")]


# Limits.


def test_stays_on_the_same_origin(site: Site, internal_site: Site) -> None:
    site.pages["/"] = f"""
        <a href="/a#top">A</a><a href="/a#end">A again</a><a href="{internal_site.url}/other">B</a>
        <a href="/leaves">C</a><a href="mailto:a@example.com">D</a><a href="javascript:x()">E</a>"""
    site.pages["/a"] = "<p>A</p>"
    site.pages["/leaves"] = f"<script>location = '{internal_site.url}/script'</script>"
    # Both servers are allowed, so only the explorer's own rule keeps it on the first one.
    site_map = asyncio.run(explore(site.url, settings_for(site.url, internal_site.url)))
    assert paths(site_map) == ["/", "/a"]
    assert site.hits.count("/a") == 1
    assert "/other" not in internal_site.hits
    reasons = {skipped.url: skipped.reason for skipped in site_map.skipped}
    assert reasons[f"{internal_site.url}/other"] == "other site"
    assert reasons[f"{site.url}/leaves"] == "leads to another site"


def test_stops_at_depth_3(site: Site) -> None:
    for number in range(6):
        site.pages[f"/{number}"] = f'<a href="/{number + 1}">Next</a><a href="/0">Start</a>'
    site_map = crawl(site, "/0")
    assert [(urlsplit(page.url).path, page.depth) for page in site_map.pages] == [
        ("/0", 0),
        ("/1", 1),
        ("/2", 2),
        ("/3", 3),
    ]
    assert "/4" not in site.hits


def test_opens_at_most_15_pages(site: Site) -> None:
    site.pages["/"] = "".join(f'<a href="/{number}">{number}</a>' for number in range(40))
    for number in range(40):
        site.pages[f"/{number}"] = f"<h1>{number}</h1>"
    site_map = crawl(site)
    assert len(site_map.pages) == 15
    assert len([hit for hit in site.hits if hit != "/favicon.ico"]) == 15


def test_pages_that_cannot_be_used_are_reported(site: Site) -> None:
    def download(request: BaseHTTPRequestHandler) -> None:
        request.send_response(200)
        request.send_header("Content-Type", "application/zip")
        request.send_header("Content-Disposition", "attachment; filename=a.zip")
        request.end_headers()

    def image(request: BaseHTTPRequestHandler) -> None:
        request.send_response(200)
        request.send_header("Content-Type", "image/svg+xml")
        request.end_headers()
        request.wfile.write(b'<svg xmlns="http://www.w3.org/2000/svg"/>')

    site.pages["/"] = """<a href="/missing">1</a><a href="/zip">2</a><a href="/image">3</a>
        <a href="/again">4</a><a href="/hangs">5</a><a href="/ok">6</a>"""
    site.pages["/zip"] = download
    site.pages["/image"] = image
    site.pages["/again"] = redirect_to("/")
    site.pages["/hangs"] = "<p>x</p><script>setTimeout(() => { while (true) {} }, 20)</script>"
    site.pages["/ok"] = "<h1>Fine</h1>"
    site_map = asyncio.run(explore(site.url, settings_for(site.url), page_limit=4))
    assert paths(site_map) == ["/", "/ok"]
    reasons = {urlsplit(item.url).path: item.reason for item in site_map.skipped}
    assert reasons["/missing"] == "answered 404"
    assert "ownload" in reasons["/zip"]
    assert reasons["/image"] == "not a web page"
    assert reasons["/hangs"] == "did not respond in time"
    assert "/again" not in reasons


# Safety.


def test_never_submits_a_form_or_clicks(site: Site) -> None:
    site.pages["/"] = """
        <form action="/search"><input name="q"><button>Search</button></form>
        <form action="/save" method="post"><input name="a"><input type="submit" value="Save"></form>
        <button onclick="fetch('/clicked')">Click</button>
        <a href="/page" onclick="fetch('/link-clicked')">Page</a>"""
    site.pages["/page"] = "<h1>Page</h1>"
    site_map = crawl(site)
    assert {"Search", "Save", "Click"} <= set(by_name(site_map.pages[0].elements))
    assert set(site.hits) - {"/favicon.ico"} == {"/", "/page"}


def test_skips_links_that_could_change_something(site: Site) -> None:
    risky = {
        "/logout": "Bye",
        "/a": "Log out",
        "/b": "Sign Out",
        "/user/signOut": "Leave",
        "/c": "Delete account",
        "/items/5/delete": "x",
        "/deleteItem": "x",
        "/items?action=remove": "x",
        "/d": "Pay now",
        "/checkout": "Next",
    }
    safe = {"/display": "Display", "/payload": "Payload", "/blog/outlook": "Outlook"}
    links = "".join(f'<a href="{path}">{text}</a>' for path, text in {**risky, **safe}.items())
    site.pages["/"] = (
        links + '<a href="/icon" aria-label="Delete">x</a><a href="/t" title="Pay">y</a>'
    )
    for path in [*risky, *safe, "/icon", "/t"]:
        site.pages[path.split("?")[0]] = "<h1>Opened</h1>"
    site_map = crawl(site)
    assert paths(site_map) == ["/", *safe]
    assert set(site.hits) - {"/favicon.ico"} == {"/", *safe}
    assert len([item for item in site_map.skipped if item.reason.startswith("risky")]) == 12


@pytest.mark.parametrize("text", ["Log-out", "LOGOUT", "log_out", "Unsubscribe", "PayPal"])
def test_risky_word_is_found_in_any_spelling(text: str) -> None:
    assert risky_word(text)


def test_internal_address_is_blocked_even_after_a_redirect(site: Site, internal_site: Site) -> None:
    site.pages["/"] = '<a href="/jump">Jump</a>'
    site.pages["/jump"] = redirect_to(f"{internal_site.url}/redirected")
    site_map = crawl(site)
    assert paths(site_map) == ["/"]
    assert "Blocked internal address" in site_map.skipped[0].reason

    with pytest.raises(ExploreError, match="Blocked internal address"):
        crawl(site, "/jump")
    with pytest.raises(ExploreError, match="Blocked internal address"):
        asyncio.run(explore(internal_site.url, settings_for(site.url)))
    assert internal_site.hits == []


@pytest.mark.parametrize("url", ["file:///etc/passwd", "example.com", "javascript:alert(1)", ""])
def test_start_url_must_be_http(url: str) -> None:
    with pytest.raises(ExploreError, match="http"):
        asyncio.run(explore(url, Settings()))


def test_start_page_on_another_site_is_refused(site: Site, internal_site: Site) -> None:
    site.pages["/"] = redirect_to(f"{internal_site.url}/sso")
    internal_site.pages["/sso"] = '<a href="/more">More</a>'
    with pytest.raises(ExploreError, match="another site"):
        asyncio.run(explore(site.url, settings_for(site.url, internal_site.url)))
    assert "/more" not in internal_site.hits
