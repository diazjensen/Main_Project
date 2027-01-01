"""Phase 1: the executor runs steps in a real browser and saves evidence of failures."""

import asyncio
import json
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, get_args
from urllib.parse import urlsplit

import pytest

from core.config import Settings
from core.executor import run_test
from core.models import Action, Element, Locator, Steps, TestResult
from tests.conftest import Site

COUNTER = {"by": "test_id", "value": "counter"}
TITLE_FIELD = {"by": "label", "value": "New todo"}
ITEMS = {"by": "css", "value": "#todos li"}


def link(name: str) -> dict[str, str]:
    return {"by": "role", "value": "link", "name": name}


def text(value: str) -> dict[str, str]:
    return {"by": "text", "value": value}


def run(
    storage: Path,
    url: str,
    *steps: dict[str, Any],
    elements: list[Element] | None = None,
    secrets: list[str] | None = None,
    step_timeout: float = 2,
    test_timeout: float = 120,
    evidence_timeout: float = 5,
) -> TestResult:
    """Open url, run the steps and return the result. Only url's origin is allowlisted."""
    parts = urlsplit(url)
    assert parts.hostname and parts.port
    settings = Settings(
        storage_dir=storage,
        allowed_private_origins=frozenset({(parts.hostname, parts.port)}),
        step_timeout=step_timeout,
        test_timeout=test_timeout,
        evidence_timeout=evidence_timeout,
        quiet_time=0.2,
    )
    parsed = Steps.model_validate([{"action": "goto", "value": url}, *steps])
    return asyncio.run(
        run_test(
            "T1", parsed, run_id="run1", settings=settings, elements=elements or [], secrets=secrets
        )
    )


def evidence(storage: Path, result: TestResult, attempt: int = 0) -> dict[str, str]:
    return {
        item.kind: (storage / item.path).read_text()
        for item in result.attempts[attempt].evidence
        if item.kind != "screenshot"
    }


def test_every_action_works_on_todo_good(tmp_path: Path, todo_good: str) -> None:
    title = Element(id="e1", locators=[Locator.model_validate(TITLE_FIELD)])
    steps: list[dict[str, Any]] = [
        {"action": "fill", "element_id": "e1", "value": "Buy milk {{run}}"},
        {"action": "select", "locator": {"by": "label", "value": "Priority"}, "value": "Low"},
        {"action": "press", "element_id": "e1", "value": "Enter"},
        {"action": "expect_visible", "locator": text("Buy milk {{run}}")},
        {"action": "expect_visible", "locator": {"by": "css", "value": "li:has-text('Low')"}},
        {"action": "expect_count", "locator": ITEMS, "value": "3"},
        {"action": "expect_text", "locator": COUNTER, "value": "2 left"},
        {
            "action": "check",
            "locator": {"by": "role", "value": "checkbox", "name": "Buy milk {{run}}"},
        },
        {"action": "expect_text", "locator": COUNTER, "value": "1 left"},
        {"action": "click", "locator": link("Active")},
        {"action": "expect_url", "value": "/?filter=active"},
        {"action": "expect_hidden", "locator": text("Buy milk {{run}}")},
    ]
    assert {"goto", *(step["action"] for step in steps)} == set(get_args(Action))
    result = run(tmp_path, todo_good, *steps, elements=[title])
    assert result.status == "passed", result.attempts[-1].error
    assert len(result.attempts) == 1
    assert [step.status for step in result.attempts[0].steps] == ["passed"] * 13
    assert result.attempts[0].evidence == []


@pytest.mark.parametrize(
    "step",
    [
        {"action": "expect_visible", "locator": text("No such text")},
        {"action": "expect_hidden", "locator": text("Read the welcome note")},
        {"action": "expect_text", "locator": COUNTER, "value": "7 left"},
        {"action": "expect_url", "value": "/?filter=active"},
        {"action": "expect_count", "locator": ITEMS, "value": "1"},
        {"action": "click", "locator": link("Missing")},
        {"action": "click", "element_id": "e99"},
    ],
)
def test_wrong_step_fails(tmp_path: Path, todo_good: str, step: dict[str, Any]) -> None:
    visible = {"action": "expect_visible", "locator": COUNTER}
    result = run(tmp_path, todo_good, visible, step, step_timeout=1)
    assert result.status == "failed"
    assert result.attempts[0].failed_step == 2
    assert [item.status for item in result.attempts[0].steps] == ["passed", "passed", "failed"]
    assert result.attempts[0].error


ADD_BLANK = [
    {"action": "fill", "locator": TITLE_FIELD, "value": "   "},
    {"action": "press", "locator": TITLE_FIELD, "value": "Enter"},
    {"action": "expect_count", "locator": ITEMS, "value": "2"},
]
ADD_HIGH = [
    {"action": "fill", "locator": TITLE_FIELD, "value": "Pay rent {{run}}"},
    {"action": "select", "locator": {"by": "label", "value": "Priority"}, "value": "High"},
    {"action": "click", "locator": {"by": "role", "value": "button", "name": "Add"}},
    {"action": "expect_visible", "locator": text("Pay rent {{run}}")},
]
COUNT_LEFT = [{"action": "expect_text", "locator": COUNTER, "value": "1 left"}]
DELETE = [
    {
        "action": "click",
        "locator": {"by": "role", "value": "button", "name": "Delete Read the welcome note"},
    },
    {"action": "click", "locator": link("All")},
    {"action": "expect_hidden", "locator": text("Read the welcome note")},
]
COMPLETED = [
    {"action": "click", "locator": link("Completed")},
    {"action": "expect_visible", "locator": text("Create an account")},
]


@pytest.mark.parametrize(
    "steps",
    [ADD_BLANK, ADD_HIGH, COUNT_LEFT, DELETE, COMPLETED],
    ids=["B1", "B2", "B3", "B4", "B5"],
)
def test_same_test_passes_on_good_and_fails_on_buggy(
    tmp_path: Path, todo_good: str, todo_buggy: str, steps: list[dict[str, Any]]
) -> None:
    good = run(tmp_path / "good", todo_good, *steps)
    assert good.status == "passed", good.attempts[-1].error
    buggy = run(tmp_path / "buggy", todo_buggy, *steps, step_timeout=1)
    assert buggy.status == "failed"
    assert [attempt.failed_step for attempt in buggy.attempts] == [len(steps)] * 2


def server_error(request: BaseHTTPRequestHandler) -> None:
    request.send_response(500)
    request.send_header("Set-Cookie", "session=cookie-secret")
    request.end_headers()


def test_failure_evidence_is_complete_and_has_no_secrets(tmp_path: Path, site: Site) -> None:
    site.pages["/save"] = server_error
    site.pages["/"] = """
        <h1>Sign in</h1>
        <label>Password <input type="password" value="prefilled-secret"></label>
        <label>Code <input></label>
        <button onclick="save()">Save</button>
        <script>
          // Split, because the page source itself is evidence too.
          const hidden = "-" + "secret";
          document.cookie = "id=cookie" + hidden;
          async function save() {
            const typed = document.querySelector("input").value;
            document.body.append("You typed " + typed);
            console.error("save failed for " + typed);
            console.error("Authorization: Bearer token" + hidden);
            console.error("Cookie: " + document.cookie);
            const query = "?password=query" + hidden + "&q=1&typed=" + encodeURIComponent(typed);
            await fetch("/save" + query);
            throw new Error("boom");
          }
        </script>"""
    result = run(
        tmp_path,
        site.url,
        {"action": "fill", "locator": {"by": "label", "value": "Password"}, "value": "p&ss secret"},
        {
            "action": "fill",
            "locator": {"by": "label", "value": "Code"},
            "value": "saved-login-secret",
        },
        {"action": "click", "locator": {"by": "role", "value": "button", "name": "Save"}},
        {"action": "expect_visible", "locator": text("Saved p&ss secret")},
        secrets=["saved-login-secret"],
        step_timeout=1,
    )
    assert result.status == "failed"
    for number, attempt in enumerate(result.attempts):
        kinds = [item.kind for item in attempt.evidence]
        assert kinds == ["screenshot", "html", "console", "network"]
        screenshot = tmp_path / attempt.evidence[0].path
        assert screenshot.read_bytes().startswith(b"\x89PNG")
        files = evidence(tmp_path, result, number)
        assert "<h1>Sign in</h1>" in files["html"]
        messages = [entry["text"] for entry in json.loads(files["console"])]
        assert any("save failed for" in message for message in messages)
        assert any("boom" in message for message in messages)
        saves = [entry for entry in json.loads(files["network"]) if "/save" in entry["url"]]
        assert [(entry["status"], entry["step"], entry["method"]) for entry in saves] == [
            (500, 3, "GET")
        ]
        assert "q=1" in saves[0]["url"]
    ids = [item.id for attempt in result.attempts for item in attempt.evidence]
    assert ids == [f"ev{number}" for number in range(1, 9)]

    saved = [path for path in tmp_path.rglob("*") if path.is_file()]
    assert len(saved) == 9
    for path in saved:
        content = path.read_bytes()
        for leak in (b"-secret", b"p&ss", b"p&amp;ss", b"p%26ss"):
            assert leak not in content, f"{leak!r} in {path.name}"


def test_result_with_both_attempts_is_saved(tmp_path: Path, site: Site) -> None:
    site.pages["/"] = "<p>Hello</p>"
    missing = {"action": "expect_visible", "locator": text("Bye")}
    result = run(tmp_path, site.url, missing, step_timeout=1)
    saved = TestResult.model_validate_json((tmp_path / "run1/T1/result.json").read_text())
    assert saved == result
    assert [attempt.number for attempt in saved.attempts] == [1, 2]
    assert saved.attempts[0].run_token != saved.attempts[1].run_token


def test_second_attempt_uses_a_fresh_browser_and_can_pass(tmp_path: Path, site: Site) -> None:
    def page(request: BaseHTTPRequestHandler) -> None:
        request.send_response(200)
        request.send_header("Content-Type", "text/html")
        request.send_header("Set-Cookie", "seen=1")
        request.end_headers()
        request.wfile.write(b"Ready" if site.hits.count("/") > 1 else b"Loading")

    site.pages["/"] = page
    ready = {"action": "expect_visible", "locator": text("Ready")}
    result = run(tmp_path, site.url, ready, step_timeout=1)
    assert result.status == "flaky"
    assert [attempt.status for attempt in result.attempts] == ["failed", "passed"]
    assert len(result.attempts[0].evidence) == 4
    assert site.hits.count("/") == 2
    assert site.cookies[site.hits.index("/", 1)] is None


def test_step_stops_at_its_limit_even_if_the_page_hangs(tmp_path: Path, site: Site) -> None:
    site.pages["/"] = "<button onclick='setTimeout(() => { while (true) {} })'>Hang</button>"
    started = time.monotonic()
    result = run(
        tmp_path,
        site.url,
        {"action": "click", "locator": {"by": "role", "value": "button", "name": "Hang"}},
        {"action": "expect_visible", "locator": text("Hang")},
        step_timeout=1,
        evidence_timeout=1,
    )
    assert result.status == "failed"
    assert time.monotonic() - started < 15
    for attempt in result.attempts:
        assert attempt.steps[-1].seconds == pytest.approx(1, abs=0.4)
        assert attempt.steps[-1].status == "failed"
        # A hung page cannot be captured, and the result says so.
        assert [item.kind for item in attempt.evidence] == ["console", "network"]
        assert len(attempt.notes) == 2


def test_test_stops_at_its_limit(tmp_path: Path, site: Site) -> None:
    site.pages["/"] = "<p>Hello</p>"
    missing = {"action": "expect_visible", "locator": text("Bye")}
    result = run(tmp_path, site.url, missing, step_timeout=30, test_timeout=2)
    for attempt in result.attempts:
        assert attempt.seconds == pytest.approx(2, abs=0.5)
        assert attempt.error == "Test stopped after 2 seconds"
        assert attempt.failed_step == 1
        assert attempt.steps[-1].status == "failed"
        assert [item.kind for item in attempt.evidence][:2] == ["screenshot", "html"]


def test_browser_that_cannot_start_is_a_failed_attempt(
    tmp_path: Path, site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "none"))
    hello = {"action": "expect_visible", "locator": text("Hello")}
    result = run(tmp_path, site.url, hello)
    assert result.status == "failed"
    assert result.attempts[0].failed_step is None
    assert "Executable doesn't exist" in (result.attempts[0].error or "")


def test_internal_address_is_never_reached(tmp_path: Path, site: Site, internal_site: Site) -> None:
    def redirect(request: BaseHTTPRequestHandler) -> None:
        request.send_response(302)
        request.send_header("Location", f"{internal_site.url}/redirected")
        request.end_headers()

    site.pages["/redirect"] = redirect
    site.pages["/"] = f"""
        <p>Hello</p><img src="{internal_site.url}/image">
        <script>
          fetch("{internal_site.url}/fetch", {{mode: "no-cors"}}).catch(() => {{}});
          new WebSocket("{internal_site.url.replace("http", "ws")}/socket");
        </script>"""
    hello = {"action": "expect_visible", "locator": text("Hello")}
    assert run(tmp_path, site.url, hello).status == "passed"

    result = run(tmp_path, f"{site.url}/redirect", hello)
    assert result.status == "failed"
    assert result.attempts[0].failed_step == 0
    assert "Blocked internal address" in (result.attempts[0].error or "")
    assert internal_site.hits == []


def test_action_falls_back_to_the_next_locator(tmp_path: Path, site: Site) -> None:
    site.pages["/"] = """
        <button>Add</button><button>Add</button>
        <button id="save" onclick="document.body.append('Done')">Save</button>"""
    element = Element(
        id="e1",
        locators=[
            Locator(by="test_id", value="gone"),
            Locator(by="role", value="button", name="Add"),
            Locator(by="css", value="#save"),
        ],
    )
    result = run(
        tmp_path,
        site.url,
        {"action": "click", "element_id": "e1"},
        {"action": "expect_visible", "locator": text("Done")},
        elements=[element],
    )
    assert result.status == "passed", result.attempts[-1].error


def test_expected_text_is_compared_with_what_the_user_sees(tmp_path: Path, site: Site) -> None:
    site.pages[
        "/"
    ] = """<ul><li style="display: flex; gap: 1rem"><b>Pay rent</b><i>High</i></li></ul>
        <p>Total<span style="display: none">hidden</span> <span>5</span></p>
        <button style="text-transform: uppercase">Save</button>"""
    expected = [("li", "Pay rent High"), ("p", "Total 5"), ("button", "Save")]
    steps = [
        {"action": "expect_text", "locator": {"by": "css", "value": css}, "value": value}
        for css, value in expected
    ]
    result = run(tmp_path, site.url, *steps, step_timeout=1)
    assert result.status == "passed", result.attempts[-1].error


def test_expectation_does_not_fall_back(tmp_path: Path, site: Site) -> None:
    """Otherwise a missing element could pass by matching something else."""
    site.pages["/"] = "<p>Hello</p>"
    locators = [Locator(by="test_id", value="gone"), Locator(by="css", value="p")]
    result = run(
        tmp_path,
        site.url,
        {"action": "expect_visible", "element_id": "e1"},
        elements=[Element(id="e1", locators=locators)],
        step_timeout=1,
    )
    assert result.status == "failed"


def test_ambiguous_action_is_not_guessed(tmp_path: Path, site: Site) -> None:
    site.pages["/"] = "<button>Add</button><button>Add</button>"
    result = run(
        tmp_path,
        site.url,
        {"action": "click", "locator": {"by": "role", "value": "button", "name": "Add"}},
        {"action": "expect_visible", "locator": text("Add")},
    )
    assert result.status == "failed"
    assert "matches 2 elements" in (result.attempts[0].error or "")
