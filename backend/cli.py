"""Test a website from the command line.

Example: uv run python cli.py http://localhost:4001 ../demo_apps/REQUIREMENTS.md
"""

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from pydantic_settings import SettingsConfigDict

from core.ai_explorer import explore_site
from core.config import Settings
from core.diagnoser import Failure, diagnose
from core.executor import check_run_id, run_test
from core.explorer import ExploreError
from core.generator import generate_steps
from core.llm import LLM, LLMError, build_model
from core.models import Report, Requirement, SiteMap, Steps, TestCase, TestResult
from core.planner import plan_tests, split_requirements
from core.reporter import build_report, to_html


class FileSettings(Settings):
    """Settings that can also come from .env in the project folder."""

    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[1] / ".env", extra="ignore"
    )


def main(argv: list[str] | None = None, llm: LLM | None = None) -> int:
    """Return 0 if every test passed, 1 if one did not pass or run, and 2 if the run stopped."""
    parser = argparse.ArgumentParser(description="Explore a website, plan tests and run them")
    parser.add_argument("url", help="start page, for example http://localhost:4001")
    parser.add_argument("requirements", type=Path, help="text file with the requirements")
    parser.add_argument("--yes", action="store_true", help="approve the plan without asking")
    parser.add_argument("--allow-risky", action="store_true", help="also approve risky tests")
    parser.add_argument("--run-id", default=f"{datetime.now(UTC):%Y%m%d-%H%M%S}")
    args = parser.parse_args(argv)
    try:
        check_run_id(args.run_id)
        settings = FileSettings()
        text = args.requirements.read_text(encoding="utf-8")
        run = Run(args, settings, llm or LLM(build_model(settings), settings.llm_thinking))
        return asyncio.run(run.start(text))
    except (ExploreError, LLMError, OSError, ValueError) as e:
        print(f"Stopped: {e}", file=sys.stderr)
        return 2


class Run:
    def __init__(self, args: argparse.Namespace, settings: Settings, llm: LLM) -> None:
        self.args = args
        self.settings = settings
        self.llm = llm
        self.folder = settings.storage_dir / args.run_id

    async def start(self, text: str) -> int:
        print(f"Exploring {self.args.url}")
        requirements = await split_requirements(self.llm, text)
        site_map = await explore_site(self.args.url, self.settings)
        print(f"Explorer: {site_map.explorer}. {site_map.explorer_note}".strip())
        self._save("site_map.json", site_map.model_dump_json(indent=2))
        print(f"Found {len(site_map.pages)} pages. Planning tests")
        cases = await plan_tests(self.llm, requirements, site_map, text)
        plan = {
            "requirements": [item.model_dump() for item in requirements],
            "tests": [case.model_dump() for case in cases],
        }
        self._save("plan.json", json.dumps(plan, indent=2, ensure_ascii=False))
        show_plan(requirements, cases)
        if not cases:
            print("There is nothing to test")
            return 2
        if not self._approve(cases):
            print("Nothing was run")
            return 2

        allowed = [case for case in cases if self.args.allow_risky or not case.risky]
        print(f"Writing the steps of {len(allowed)} tests")
        made = await generate_steps(self.llm, allowed, site_map)
        results: dict[str, TestResult] = {}
        for case in cases:
            if case not in allowed:
                print(f"{case.id}: not run, because it is risky and was not approved")
            elif case.id in made.problems:
                print(f"{case.id}: not run, because {made.problems[case.id][:300]}")
            else:
                results[case.id] = await self._run_case(case, made.steps[case.id], site_map)

        elements = {element.id: element for page in site_map.pages for element in page.elements}
        failures = [
            Failure(case, made.steps[case.id], results[case.id], elements)
            for case in cases
            if case.id in results and results[case.id].status != "passed"
        ]
        if failures:
            print(f"\nExplaining {len(failures)} failures")
        explained = await diagnose(
            self.llm,
            failures,
            requirements=requirements,
            background=text,
            start_url=site_map.start_url,
            storage=self.settings.storage_dir,
        )
        report = build_report(
            run_id=self.args.run_id,
            url=self.args.url,
            requirements=requirements,
            cases=cases,
            approved={case.id for case in allowed},
            problems=made.problems,
            results=results,
            diagnoses=explained.results,
            diagnosis_problems=explained.problems,
        )
        self._save("report.json", report.model_dump_json(indent=2))
        self._save("report.html", to_html(report))
        show_report(report)
        passed = sum(result.status == "passed" for result in results.values())
        print(f"\n{passed} of {len(cases)} tests passed. Report: {self.folder / 'report.html'}")
        return 0 if passed == len(cases) else 1

    def _approve(self, cases: list[TestCase]) -> bool:
        if not self.args.yes:
            if not ask("Run these tests?"):
                return False
            if not self.args.allow_risky and any(case.risky for case in cases):
                self.args.allow_risky = ask("Also run the RISKY tests? They can change real data.")
        return True

    async def _run_case(self, case: TestCase, steps: Steps, site_map: SiteMap) -> TestResult:
        self._save(f"{case.id}/steps.json", steps.model_dump_json(indent=2, exclude_none=True))
        result = await run_test(
            case.id,
            steps,
            run_id=self.args.run_id,
            settings=self.settings,
            elements=[element for page in site_map.pages for element in page.elements],
        )
        print(f"{case.id}: {result.status}  {case.title}")
        last = result.attempts[-1]
        if last.error:
            where = "" if last.failed_step is None else f"{steps.root[last.failed_step].action}: "
            print(f"    {where}{last.error.splitlines()[0]}")
        return result

    def _save(self, name: str, content: str) -> None:
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def ask(question: str) -> bool:
    return input(f"{question} [y/N] ").strip().lower() in {"y", "yes"}


def show_plan(requirements: list[Requirement], cases: list[TestCase]) -> None:
    print("\nRequirements")
    for item in requirements:
        note = "" if item.testable else f"  (not testable: {item.reason})"
        print(f"  {item.id}  {item.text}{note}")
    print("\nTests")
    for case in cases:
        risky = "  RISKY" if case.risky else ""
        print(f"  {case.id}  [{', '.join(case.requirement_ids)}] {case.title}{risky}")
        for action in case.actions:
            print(f"        - {action}")
        print(f"        Expected: {case.expected}")
    print()


def show_report(report: Report) -> None:
    for test in report.tests:
        if found := test.diagnosis:
            review = "  Needs review" if test.needs_review else ""
            print(f"{test.case.id}: {found.label} ({found.confidence:.0%}){review}")
            print(f"    {found.reason}")
            print(f"    Suggested fix: {found.suggested_fix}")
        elif test.diagnosis_problem:
            print(f"{test.case.id}: no diagnosis, because {test.diagnosis_problem[:300]}")
    print("\nResults")
    for item in report.requirements:
        reason = f"  ({item.reason})" if item.reason else ""
        print(f"  {item.requirement.id}  {item.status}{reason}")


if __name__ == "__main__":
    sys.exit(main())
