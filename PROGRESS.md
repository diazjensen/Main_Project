# Progress

## Phase 0: Setup
Status: done
Checks:
- [x] Folder structure, uv project, Ruff, mypy, pytest and Git are ready (`test_setup.py`)
- [x] `scripts/verify.sh` from section 9 runs and exits 0, also on a fresh clone
- [x] `todo_good` works, and `todo_buggy` is a copy with 5 listed bugs (`test_demo_todo.py`)
- [x] Each planted bug is written in `demo_apps/BUGS.md` with its correct diagnosis label

Failures fixed:
- Cause: the copy test and the "no hints" test did not look inside `static/`, so the tests themselves were wrong | Fix: both now list files recursively | Test added: the "no hints" test asserts that `static/app.js` is covered

Proved by breaking (each made at least one test fail, then undone): 6 breaks in `todo_good`, 2 bugs repaired in `todo_buggy`, a forbidden import in `core/`, a check removed from `verify.sh`, `.env` removed from `.gitignore`.

Decisions:
- Added two checks to `verify.sh`: format and lint of `demo_apps/`. None were removed.
- Not built yet: `docker-compose.yml`, `frontend/`, `explorer_sandbox/` and `demo_apps/login_app/` belong to later phases. `verify.sh` reports the first three as "NOT BUILT YET".
- Each visitor to a todo app gets a separate list, so repeated runs start from the same state.
- `demo_apps/BUGS.md` is the answer key. Never send it to the LLM.

Setup on a new machine: `cd backend && uv sync && uv run playwright install chromium`

Last verify.sh: exit 0, 2026-12-31, commit dbf46a1

## Phase 1: Models, LLM wrapper and executor
Status: done
Checks:
- [x] Every allowed action works on `todo_good` (`test_executor.py`)
- [x] Bad JSON, unknown actions and tests with no `expect_*` step are rejected (`test_models.py`)
- [x] A failed step saves a screenshot, page HTML, console errors and network logs
- [x] A failed test is tried once more in a fresh browser, and both attempts are saved
- [x] A step stops after 10 seconds and a test after 120 seconds (`test_config.py` checks the values, `test_executor.py` checks with shorter limits that they are enforced)
- [x] Invalid LLM output is retried at most 2 more times, then fails cleanly (`test_llm.py`)
- [x] The same hand-written test passes on `todo_good` and fails on `todo_buggy`, for each of the 5 bugs

Failures fixed:
- Cause: a cancelled Playwright call waits for the browser to confirm, so a frozen page ignored the step limit | Fix: `within()` in `executor.py` stops waiting when time is up | Test: `test_step_stops_at_its_limit_even_if_the_page_hangs`
- Cause: a step that was cut off by the test limit was recorded as passed | Fix: a step counts as passed only after it finishes | Test: status check added to `test_test_stops_at_its_limit`
- Cause: two redaction patterns also matched ordinary text, such as `author=` | Fix: narrower patterns | Test: `test_ordinary_text_is_kept`
- Test corrected: the evidence test had its secrets written in the page source, which is itself evidence
- Test corrected: Pydantic AI needs an object as the answer, so a list of steps must be a field of one. The Phase 3 generator must do the same.

Proved by breaking: 14 breaks in separate copies, each caught by a test.

Decisions:
- All browser traffic goes through a local filtering proxy (`core/guard.py`), because Playwright's request interception does not see redirects.
- After each action the executor waits until the page makes no requests. Without this, bug B1 was missed.
- Failed first and passed second is saved as `flaky`. The 120-second limit is per attempt.
- Actions may fall back to an element's next locator. `expect_*` steps may not.
- Headers and bodies are never recorded. Passwords typed into password fields are removed from saved text.
- Tests run in 4 parallel processes (`pytest-xdist`).

Known limits:
- Steps stay on the first tab. A link that opens a new tab is not followed.
- Only password fields are covered in screenshots. A secret that the page shows as text is still visible there.
- HTTPS is tested only at the proxy, not with a real HTTPS site. No real LLM has been called yet.

Last verify.sh: exit 0, 2027-01-01, commit "Phase 1: models, LLM wrapper and executor"

## Phase 2: Basic explorer
Status: done
Checks (`test_explorer.py`):
- [x] A Playwright crawl returns pages and elements as valid JSON
- [x] It stays on the same origin, and within 15 pages and depth 3
- [x] It never submits a form and skips logout, delete and pay links
- [x] Internal addresses are blocked, including after a redirect

Failures fixed:
- Cause: an element that disappeared while it was being described made the whole page unusable, and shifted the CSS path of its siblings | Fix: list the page once more, then leave out what is still missing | Test: `test_element_that_disappears_is_left_out`
- Test corrected: the test for late content passed without waiting, because the test server answered at once. The server is now slow.

Proved by breaking: 14 breaks in separate copies, each caught by a test. The `no-settle` break was repeated after the test correction.

Decisions:
- The explorer only opens addresses found in links. It never clicks.
- Every locator in the site map was checked to find exactly that element. The CSS path is always kept as the last choice.
- A page that fails to open also counts towards the 15, so the site never gets more than 15 page visits.
- Skipped links are listed in the site map with the reason.
- Browser helpers used by both the explorer and the executor moved to `core/browser.py`.

Known limits:
- Pages that open only through a button, without a link, are not found. Elements inside frames and shadow DOM are not listed.
- Risky words are English only. A harmless-looking link that redirects to a logout page is still opened.

Last verify.sh: exit 0, 2027-01-01, commit "Phase 2: basic explorer"

## Phase 3: Planner and generator
Status: in progress. Everything is built, but the live tests have not all passed yet with the normal Gemini connection.
Checks (with saved LLM answers):
- [x] Requirements are split into `R1`, `R2` and so on, and vague ones are marked not testable (`test_planner.py`)
- [x] Every test case has a requirement ID and an expected result (`test_planner.py`)
- [x] Steps use only element IDs that exist in the site map (`test_generator.py`)
- [x] One CLI command goes from URL and requirements to test results on `todo_good` (`test_cli.py`)
- [ ] The live tests pass (`test_live.py`)

Failures fixed:
- Cause: `demo_apps/REQUIREMENTS.md` said that `todo_buggy` has bugs, which would be a hint to the LLM | Fix: moved to `BUGS.md` | Test: `test_buggy_app_does_not_give_the_bugs_away` also reads the requirements
- Cause: `expect_text` read raw page text, where neighbouring elements run together ("Urgent taskHigh") | Fix: compare the text that the user sees, ignoring case | Test: `test_expected_text_is_compared_with_what_the_user_sees`
- Cause: a test was marked risky because the typed todo was "Buy groceries" | Fix: example text that is typed does not count | Test: `test_typed_text_does_not_make_a_test_risky`
- Test corrected: the live requirements test expected exactly 9 testable requirements, but splitting "pressing Enter or clicking Add" into two is valid

First live trial (`gemini-3.6-flash`, through Google's OpenAI-compatible address): 14 tests planned for `todo_good`, 13 passed. The failure was the `expect_text` bug above.

Proved by breaking: 13 breaks in separate copies, each caught by a test.

Decisions:
- An LLM answer that breaks a rule is sent back with the reason, within the same limit of 2 retries.
- Steps may use a locator instead of an element ID only for something that appears during the test, such as a new todo.
- A test is also marked risky if its text has a word such as delete or pay. Steps of other tests may not click such elements.
- The LLM is told that the site may have bugs, so that it does not copy wrong behaviour as the expected result.
- The CLI asks before running the plan, and again for risky tests. `--yes` and `--allow-risky` answer in advance.

Live tests: `cd backend && uv run pytest -m live -n 0`, with `LLM_PROVIDER=gemini`, `LLM_MODEL` and `GEMINI_API_KEY` set. Where the key is added by a proxy, `GEMINI_API_KEY` can hold any text.

Last verify.sh: exit 0, 2027-01-01, commit "Phase 3: planner, generator and CLI"

## Next
Run the live tests of Phase 3, then start Phase 4: Diagnoser and reporter.
