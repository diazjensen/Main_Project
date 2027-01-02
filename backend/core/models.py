"""Data formats shared by every part of the engine. Unknown fields are rejected."""

from typing import Annotated, ClassVar, Literal, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, RootModel, model_validator

Action = Literal[
    "goto",
    "click",
    "fill",
    "press",
    "select",
    "check",
    "expect_visible",
    "expect_hidden",
    "expect_text",
    "expect_url",
    "expect_count",
]
LocatorKind = Literal["test_id", "role", "label", "placeholder", "text", "css"]
LOCATOR_ORDER: tuple[LocatorKind, ...] = (
    "test_id",
    "role",
    "label",
    "placeholder",
    "text",
    "css",
)

NO_TARGET = {"goto", "expect_url"}
NO_VALUE = {"click", "check", "expect_visible", "expect_hidden"}

# IDs become folder names, so they must not contain path characters.
TestId = Annotated[str, Field(pattern=r"^T\d+$")]
RequirementId = Annotated[str, Field(pattern=r"^R\d+$")]
ElementId = Annotated[str, Field(pattern=r"^e\d+$")]
EvidenceId = Annotated[str, Field(pattern=r"^ev\d+$")]
Text = Annotated[str, Field(min_length=1)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Locator(Model):
    by: LocatorKind
    value: Text
    name: Text | None = None

    @model_validator(mode="after")
    def check_name(self) -> Self:
        if (self.by == "role") != (self.name is not None):
            raise ValueError("a role locator needs a name, and no other locator may have one")
        return self


class Element(Model):
    """Something on a page that steps can refer to by ID."""

    id: ElementId
    locators: Annotated[list[Locator], Field(min_length=1)]
    role: str | None = None
    name: str | None = None
    options: list[str] = []  # The choices of a select.

    @model_validator(mode="after")
    def sort_locators(self) -> Self:
        self.locators.sort(key=lambda locator: LOCATOR_ORDER.index(locator.by))
        return self


class SitePage(Model):
    id: Annotated[str, Field(pattern=r"^p\d+$")]
    url: str
    title: str
    depth: int  # Number of links from the start page.
    text: str  # The start of the visible text.
    outline: str  # The visible HTML, without styles, scripts and values, and shortened.
    elements: list[Element]


class SkippedLink(Model):
    url: str
    reason: str


class SiteMap(Model):
    start_url: str
    pages: Annotated[list[SitePage], Field(min_length=1)]
    skipped: list[SkippedLink]
    explorer: Literal["basic", "browser-use"] = "basic"
    explorer_note: str = ""  # Why the AI explorer was not used.


class Step(Model):
    action: Action
    element_id: ElementId | None = None
    locator: Locator | None = None
    value: str | None = None

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        targets = (self.element_id is not None) + (self.locator is not None)
        if targets != (0 if self.action in NO_TARGET else 1):
            needed = "no target" if self.action in NO_TARGET else "one of element_id and locator"
            raise ValueError(f"{self.action} needs {needed}")
        if (self.value is None) != (self.action in NO_VALUE):
            needed = "no value" if self.action in NO_VALUE else "a value"
            raise ValueError(f"{self.action} needs {needed}")
        if self.value == "" and self.action != "fill":
            raise ValueError(f"{self.action} needs a value that is not empty")
        if self.action == "goto":
            url = urlsplit(self.value or "")
            if url.scheme not in {"http", "https"} or not url.hostname:
                raise ValueError("goto needs a full http or https URL")
        if self.action == "expect_count" and not (self.value or "").isdecimal():
            raise ValueError("expect_count needs a whole number")
        return self


class Steps(RootModel[list[Step]]):
    """The steps of one test."""

    @model_validator(mode="after")
    def check_expectation(self) -> Self:
        if not any(step.action.startswith("expect_") for step in self.root):
            raise ValueError("a test needs at least one expect_* step")
        return self


class Requirement(Model):
    id: RequirementId
    text: Text
    testable: bool
    reason: str  # Why it is not testable. Empty if it is.


class TestDraft(Model):
    """A test case as the LLM writes it, before it gets its ID."""

    __test__: ClassVar[bool] = False  # Tells pytest that this is not a test class.

    requirement_ids: Annotated[list[RequirementId], Field(min_length=1)]
    title: Text
    type: Literal["positive", "negative", "edge"]
    actions: Annotated[list[Text], Field(min_length=1)]
    expected: Text
    risky: bool


class TestCase(TestDraft):
    id: TestId


class Diagnosis(Model):
    label: Literal["APP_BUG", "TEST_BUG", "ENVIRONMENT", "UNCLEAR_REQUIREMENT"]
    source: Literal["rule", "llm"]
    confidence: Annotated[float, Field(ge=0, le=1)]
    reason: Text
    evidence_ids: list[EvidenceId]
    suggested_fix: str


class Evidence(Model):
    id: EvidenceId
    kind: Literal["screenshot", "html", "console", "network"]
    path: str  # Relative to the storage folder.


class StepResult(Model):
    action: Action
    status: Literal["passed", "failed"]
    seconds: float


class Attempt(Model):
    number: int
    status: Literal["passed", "failed"]
    run_token: str  # Replaces {{run}} in the steps.
    seconds: float
    steps: list[StepResult]
    failed_step: int | None = None  # Counted from 0. None if the browser did not start.
    error: str | None = None
    crashed: bool = False  # The browser crashed or did not start.
    evidence: list[Evidence] = []
    notes: list[str] = []  # Evidence that could not be saved, and why.


class TestResult(Model):
    __test__: ClassVar[bool] = False

    test_id: TestId
    status: Literal["passed", "failed", "flaky"]  # Flaky: failed first, then passed.
    attempts: Annotated[list[Attempt], Field(min_length=1, max_length=2)]


class TestReport(Model):
    __test__: ClassVar[bool] = False

    case: TestCase
    status: Literal["passed", "failed", "flaky", "not_run", "not_approved"]
    note: str  # Why it was not run. Empty if it was.
    result: TestResult | None
    diagnosis: Diagnosis | None
    diagnosis_problem: str  # Why a failed test has no diagnosis.
    needs_review: bool


RequirementStatus = Literal["Passed", "Failed", "Inconclusive", "Not tested"]


class RequirementReport(Model):
    requirement: Requirement
    status: RequirementStatus
    reason: str
    test_ids: list[TestId]


class Report(Model):
    run_id: str
    url: str
    requirements: list[RequirementReport]
    tests: list[TestReport]
