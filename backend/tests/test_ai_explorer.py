"""Phase 5: the AI explorer adds pages, and the basic explorer takes over if it cannot."""

import asyncio
import json
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import urlsplit

import pytest

from core.ai_explorer import explore_site
from core.config import Settings
from core.explorer import ExploreError
from core.models import SiteMap
from tests.conftest import Site
from tests.test_gateway import Server

KEY = "secret-llm-key"
Answer = Callable[[dict[str, Any]], dict[str, Any]]


class Gateway:
    """Stands in for the gateway container, and gives the answer of the test."""

    def __init__(self) -> None:
        self.answer: Answer = lambda job: {"urls": []}
        self.server = Server(lambda path, body: self.answer(body))

    def settings(self, url: str, **changes: Any) -> Settings:
        parts = urlsplit(url)
        values: dict[str, Any] = {
            "allowed_private_origins": frozenset({(parts.hostname, parts.port)}),
            "quiet_time": 0.1,
            "step_timeout": 3,
            "gateway_url": f"http://127.0.0.1:{self.server.address[1]}",
            "gateway_token": "gateway-token",
            "llm_provider": "openrouter",
            "llm_model": "some-model",
            "openrouter_api_key": KEY,
        }
        return Settings(**{**values, **changes})


@pytest.fixture
def gateway() -> Iterator[Gateway]:
    gateway = Gateway()
    yield gateway
    gateway.server.close()


@pytest.fixture
def shop(site: Site) -> Site:
    """The page /hidden opens only from a button, so no link leads to it."""
    site.pages["/"] = "<a href='/a'>A</a><button onclick=\"location='/hidden'\">More</button>"
    site.pages["/a"] = "A"
    site.pages["/hidden"] = "<a href='/hidden/deeper'>Deeper</a>"
    site.pages["/hidden/deeper"] = "Deeper"
    return site


def explore(url: str, settings: Settings, **limits: float) -> SiteMap:
    return asyncio.run(explore_site(url, settings, **limits))


def paths(site_map: SiteMap) -> list[str]:
    return [urlsplit(page.url).path for page in site_map.pages]


def test_pages_found_by_the_ai_are_added(shop: Site, gateway: Gateway) -> None:
    gateway.answer = lambda job: {"urls": [f"{shop.url}/", f"{shop.url}/hidden"]}
    found = explore(shop.url, gateway.settings(shop.url))
    assert paths(found) == ["/", "/hidden", "/a", "/hidden/deeper"]
    assert (found.explorer, found.explorer_note) == ("browser-use", "")
    assert [page.depth for page in found.pages] == [0, 1, 1, 2]


def test_job_has_what_the_gateway_needs(shop: Site, gateway: Gateway) -> None:
    explore(shop.url, gateway.settings(shop.url))
    [(path, job, headers)] = gateway.server.requests
    assert path == "/explore"
    assert headers["Authorization"] == "Bearer gateway-token"
    assert job == {
        "url": shop.url,
        "allow_private": True,
        "seconds": 300,
        "llm_url": "https://openrouter.ai/api/v1",
        "llm_key": KEY,
        "llm_model": "some-model",
        "llm_thinking": "low",
    }


@pytest.mark.parametrize(
    ("changes", "url", "key"),
    [
        (
            {"llm_provider": "gemini", "gemini_api_key": "g"},
            "https://generativelanguage.googleapis.com/v1beta/openai",
            "g",
        ),
        (
            {"llm_provider": "ollama", "ollama_base_url": "http://localhost:11434/v1"},
            "http://localhost:11434/v1",
            "ollama",
        ),
    ],
)
def test_every_provider_is_supported(
    shop: Site, gateway: Gateway, changes: dict[str, Any], url: str, key: str
) -> None:
    explore(shop.url, gateway.settings(shop.url, **changes))
    [(_, job, _)] = gateway.server.requests
    assert (job["llm_url"], job["llm_key"]) == (url, key)


def test_site_on_a_private_address_is_allowed_only_from_the_list(
    shop: Site, gateway: Gateway
) -> None:
    """The gateway gets no permission for a site that the allowlist does not name."""
    settings = gateway.settings(shop.url)
    explore(shop.url, settings)
    with pytest.raises(ExploreError):
        explore("http://example.invalid/", settings)
    assert [job["allow_private"] for _, job, _ in gateway.server.requests] == [True, False]


@pytest.mark.parametrize(
    ("answer", "note"),
    [
        ({"urls": []}, "only the start page"),
        ({"urls": ["START", "START/", "START/#top"]}, "only the start page"),
        ({"urls": ["https://evil.example/", "http://localhost:1/"]}, "only the start page"),
        ({"urls": ["javascript:alert(1)", "nonsense", "START/logout"]}, "only the start page"),
        ({"urls": "START/hidden"}, "not valid"),
        ({"pages": []}, "not valid"),
        ({"urls": [5]}, "not valid"),
        ({"error": "It broke"}, "not valid"),
    ],
)
def test_basic_explorer_takes_over_after_a_useless_answer(
    shop: Site, gateway: Gateway, answer: dict[str, Any], note: str
) -> None:
    text = json.dumps(answer).replace("START", shop.url)
    gateway.answer = lambda job: json.loads(text)
    found = explore(shop.url, gateway.settings(shop.url))
    assert paths(found) == ["/", "/a"]
    assert found.explorer == "basic"
    assert note in found.explorer_note
    assert "/logout" not in shop.hits


def test_basic_explorer_takes_over_after_five_minutes(shop: Site, gateway: Gateway) -> None:
    def slow(job: dict[str, Any]) -> dict[str, Any]:
        time.sleep(4)
        return {"urls": [f"{shop.url}/hidden"]}

    gateway.answer = slow
    started = time.monotonic()
    found = explore(shop.url, gateway.settings(shop.url), limit=1)
    assert time.monotonic() - started < 4
    assert paths(found) == ["/", "/a"]
    assert found.explorer_note == "The AI explorer took more than 1 seconds"


def test_answer_that_trickles_in_cannot_pass_the_limit(shop: Site, gateway: Gateway) -> None:
    gateway.answer = lambda job: {"urls": [f"{shop.url}/hidden"]}
    gateway.server.piece, gateway.server.pause = 1, 0.1
    found = explore(shop.url, gateway.settings(shop.url), limit=1)
    assert paths(found) == ["/", "/a"]
    assert found.explorer_note == "The AI explorer took more than 1 seconds"


def test_basic_explorer_takes_over_if_the_gateway_is_away(shop: Site, gateway: Gateway) -> None:
    found = explore(shop.url, gateway.settings(shop.url, gateway_url="http://127.0.0.1:9"))
    assert paths(found) == ["/", "/a"]
    assert "could not be reached" in found.explorer_note


def test_error_of_the_gateway_is_shown(shop: Site, gateway: Gateway) -> None:
    broken = Site()

    def refuse(request: BaseHTTPRequestHandler) -> None:
        request.send_response(401)
        request.end_headers()
        request.wfile.write(b'{"error": "The token is wrong"}')

    broken.posts = refuse
    found = explore(shop.url, gateway.settings(shop.url, gateway_url=broken.url))
    broken.close()
    assert found.explorer == "basic"
    assert "The token is wrong" in found.explorer_note


@pytest.mark.parametrize("missing", ["gateway_url", "gateway_token"])
def test_ai_explorer_is_off_without_a_gateway(shop: Site, gateway: Gateway, missing: str) -> None:
    found = explore(shop.url, gateway.settings(shop.url, **{missing: None}))
    assert paths(found) == ["/", "/a"]
    assert (found.explorer, found.explorer_note) == ("basic", "The AI explorer is not set up")
    assert gateway.server.requests == []


def test_many_pages_of_the_ai_stay_within_the_limit(site: Site, gateway: Gateway) -> None:
    names = [f"/p{number}" for number in range(40)]
    for name in names:
        site.pages[name] = name
    site.pages["/"] = "Start"
    gateway.answer = lambda job: {"urls": [site.url + name for name in names]}
    found = explore(site.url, gateway.settings(site.url))
    assert paths(found) == ["/", *names[:14]]
