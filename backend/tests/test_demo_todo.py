"""Phase 0: todo_good meets its requirements and todo_buggy has exactly the listed bugs.

Each bug test states the right result for todo_good and the wrong one for todo_buggy.
"""

import difflib
import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.conftest import DEMO_APPS

ACTIVE_SEED = "Read the welcome note"
DONE_SEED = "Create an account"


@pytest.fixture(params=["todo_good", "todo_buggy"])
def app(request: pytest.FixtureRequest, page: Page) -> str:
    """Open the app's start page and return the app's name."""
    name = str(request.param)
    page.goto(request.getfixturevalue(name))
    expect(page.get_by_role("listitem")).to_have_count(2)
    return name


def add(page: Page, title: str, priority: str = "Normal") -> None:
    page.get_by_label("Priority").select_option(priority)
    page.get_by_label("New todo").fill(title)
    page.get_by_label("New todo").press("Enter")


# Behaviour that must work in both apps.


@pytest.mark.usefixtures("app")
def test_add_with_enter_or_button_and_keep_after_reload(page: Page) -> None:
    add(page, "Buy milk")
    expect(page.get_by_text("Buy milk")).to_be_visible()
    expect(page.get_by_label("New todo")).to_have_value("")
    page.get_by_label("New todo").fill("Call home")
    page.get_by_role("button", name="Add").click()
    expect(page.get_by_text("Call home")).to_be_visible()
    page.reload()
    expect(page.get_by_text("Buy milk")).to_be_visible()
    expect(page.get_by_text("Call home")).to_be_visible()


@pytest.mark.usefixtures("app")
def test_empty_title_is_rejected(page: Page) -> None:
    add(page, "")
    expect(page.get_by_role("alert")).to_have_text("Enter a title")
    expect(page.get_by_role("listitem")).to_have_count(2)


@pytest.mark.usefixtures("app")
def test_done_is_kept_after_reload(page: Page) -> None:
    box = page.get_by_role("checkbox", name=ACTIVE_SEED)
    with page.expect_response(re.compile("/api/todos/")):
        box.check()
    page.reload()
    expect(box).to_be_checked()


@pytest.mark.usefixtures("app")
def test_active_filter(page: Page) -> None:
    page.get_by_role("link", name="Active").click()
    expect(page).to_have_url(re.compile(r"\?filter=active$"))
    expect(page.get_by_text(ACTIVE_SEED)).to_be_visible()
    expect(page.get_by_text(DONE_SEED)).to_be_hidden()


@pytest.mark.usefixtures("app")
def test_html_in_a_title_is_shown_as_text(page: Page) -> None:
    add(page, "<b>bold</b>")
    expect(page.get_by_text("<b>bold</b>")).to_be_visible()


def test_low_priority_is_listed_last(page: Page, app: str) -> None:
    add(page, "Someday", "Low")
    expect(page.get_by_role("listitem")).to_have_count(3)
    expect(page.get_by_role("listitem").last).to_contain_text("Someday")


# The five planted bugs.


def test_b1_blank_title(page: Page, app: str) -> None:
    add(page, "   ")
    if app == "todo_good":
        expect(page.get_by_role("alert")).to_have_text("Enter a title")
        expect(page.get_by_role("listitem")).to_have_count(2)
    else:
        expect(page.get_by_role("listitem")).to_have_count(3)


def test_b2_high_priority(page: Page, app: str) -> None:
    with page.expect_response(re.compile("/api/todos$")) as response:
        add(page, "Pay rent", "High")
    if app == "todo_good":
        assert response.value.status == 201
        expect(page.get_by_role("listitem").first).to_contain_text("Pay rent")
    else:
        assert response.value.status == 500
        expect(page.get_by_role("alert")).to_have_text("Something went wrong")
        expect(page.get_by_text("Pay rent")).to_be_hidden()


def test_b3_counter(page: Page, app: str) -> None:
    left = "1 left" if app == "todo_good" else "2 left"
    expect(page.get_by_test_id("counter")).to_have_text(left)


def test_b4_delete(page: Page, app: str) -> None:
    page.get_by_role("button", name=f"Delete {ACTIVE_SEED}").click()
    expect(page.get_by_text(ACTIVE_SEED)).to_be_hidden()
    page.reload()
    expect(page.get_by_text(DONE_SEED)).to_be_visible()
    expect(page.get_by_text(ACTIVE_SEED)).to_have_count(0 if app == "todo_good" else 1)


def test_b5_completed_filter(page: Page, app: str) -> None:
    shown, hidden = (DONE_SEED, ACTIVE_SEED) if app == "todo_good" else (ACTIVE_SEED, DONE_SEED)
    page.get_by_role("link", name="Completed").click()
    expect(page).to_have_url(re.compile(r"\?filter=completed$"))
    expect(page.get_by_text(shown)).to_be_visible()
    expect(page.get_by_text(hidden)).to_be_hidden()


# The bug list.


def source_files(app: Path) -> list[str]:
    files = (path for path in app.rglob("*") if path.is_file() and "__pycache__" not in path.parts)
    return sorted(str(path.relative_to(app)) for path in files)


def test_buggy_app_is_a_copy_with_five_changes() -> None:
    good, buggy = DEMO_APPS / "todo_good", DEMO_APPS / "todo_buggy"
    names = source_files(good)
    assert names == source_files(buggy)
    changes = 0
    for name in names:
        before = (good / name).read_text().splitlines()
        after = (buggy / name).read_text().splitlines()
        blocks = difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
        changes += sum(tag != "equal" for tag, *_ in blocks)
    assert changes == 5


def test_every_bug_is_listed_with_a_label() -> None:
    rows = re.findall(r"^\| (B\d) \|.*\| `(\w+)` \|$", (DEMO_APPS / "BUGS.md").read_text(), re.M)
    assert rows == [(f"B{number}", "APP_BUG") for number in range(1, 6)]


def test_buggy_app_does_not_give_the_bugs_away() -> None:
    """Page source goes to the LLM as evidence, so it must not contain hints."""
    app = DEMO_APPS / "todo_buggy"
    names = source_files(app)
    assert "static/app.js" in names
    for name in names:
        assert not re.search(r"bug|planted", (app / name).read_text(), re.I), name
    requirements = (DEMO_APPS / "REQUIREMENTS.md").read_text()
    assert not re.search(r"bug|planted|break", requirements, re.I)
