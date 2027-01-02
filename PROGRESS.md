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
Status: done
Checks (with saved LLM answers):
- [x] Requirements are split into `R1`, `R2` and so on, and vague ones are marked not testable (`test_planner.py`)
- [x] Every test case has a requirement ID and an expected result (`test_planner.py`)
- [x] Steps use only element IDs that exist in the site map (`test_generator.py`)
- [x] One CLI command goes from URL and requirements to test results on `todo_good` (`test_cli.py`)
- [x] All three live tests passed together on commit 24c8b2f with `z-ai/glm-5.3:free`, 15 of 15 on `todo_good` (`test_live.py`)

Earlier live results with `z-ai/glm-5.3:free` on OpenRouter, latest first:
| `todo_good` | Cause of the false alarms |
| --- | --- |
| 13 of 14 passed | fixed position in a list that already holds items |
| 12 of 13 passed | the same |
| 11 of 12 passed | invalid CSS that our own hint suggested |
| 10 of 14 passed | the LLM had to guess how the page is built |

On `todo_buggy` the last run found all 5 planted bugs. The requirements test passed, also with `nvidia/nemotron-3.5-super-vl:free`.
An earlier trial with `gemini-3.6-flash` passed 13 of 14; its failure was the `expect_text` bug below.

Failures fixed:
- Cause: `demo_apps/REQUIREMENTS.md` said that `todo_buggy` has bugs, which would be a hint to the LLM | Fix: moved to `BUGS.md` | Test: `test_buggy_app_does_not_give_the_bugs_away`
- Cause: `expect_text` read raw page text, where neighbouring elements run together ("Urgent taskHigh") | Fix: compare the text that the user sees, ignoring case | Test: `test_expected_text_is_compared_with_what_the_user_sees`
- Cause: a test was marked risky because the typed todo was "Buy groceries" | Fix: example text that is typed does not count | Test: `test_typed_text_does_not_make_a_test_risky`
- Cause: one request per test used up free daily limits | Fix: 5 tests per request; only bad ones are requested again | Test: `test_good_tests_are_kept_when_another_is_bad`
- Cause: a reasoning model thought for 375 seconds about one group | Fix: low reasoning by default (16 seconds), `LLM_THINKING` changes it | Test: `test_thinking_effort_is_passed_on`
- Cause: the LLM did not know how pages are built | Fix: the site map has an outline of each page | Test: `test_outline_shows_how_the_page_is_built`
- Cause: a provider that was busy for a few seconds stopped the run | Fix: ask again after 5, 15 and 30 seconds, but not when a daily limit is reached | Test: `test_busy_provider_is_asked_again_later`
- Cause: the LLM used `expect_count` for a number on the page, and checked fixed list positions | Fix: both are sent back with an explanation | Test: `test_bad_steps_are_sent_back`
- Test corrected: the live requirements test expected exactly 9 testable requirements, but splitting "pressing Enter or clicking Add" into two is valid

Proved by breaking: 27 breaks in separate copies, each caught by a test.

Decisions:
- OpenRouter was added as a third provider, and `BUILD.md` section 2 was changed, both approved by the user.
- An LLM answer that breaks a rule is sent back with the reason, within the same limit of 2 retries. Waiting for a busy provider does not count as a retry.
- Steps may use a locator instead of an element ID for something that is not in the site map, such as a new todo.
- A test is also marked risky if its text has a word such as delete or pay. Steps of other tests may not click such elements.
- The LLM is told that the site may have bugs, so that it does not copy wrong behaviour as the expected result.
- The CLI asks before running the plan, and again for risky tests. `--yes` and `--allow-risky` answer in advance.

Live tests: `cd backend && uv run pytest -m live -n 0`, with `LLM_PROVIDER=openrouter`, `LLM_MODEL=z-ai/glm-5.3:free` and `OPENROUTER_API_KEY` set. Where the key is added by a proxy, `OPENROUTER_API_KEY` can hold any text. All three need about 11 requests; the free limit is 50 per day.

Last verify.sh: exit 0, 2027-01-01, commit "Add OpenRouter and group LLM requests"

## Phase 4: Diagnoser and reporter
Status: done
Checks:
- [x] Each rule has its own test, and so does their order (`test_diagnoser.py`)
- [x] A diagnosis that names missing evidence is rejected (`test_diagnosis_with_missing_evidence_is_rejected`)
- [x] Confidence below 0.6 shows "Needs review" (`test_low_confidence_needs_review`, `test_report_explains_failures`)
- [x] Requirement status follows the order in `BUILD.md` (`test_requirement_status`)
- [x] Live tests pass (`test_live.py`), as listed here

Live results, latest first. The free OpenRouter limit was reached, so the last full runs used Gemini through its OpenAI-compatible address, with a temporary test plugin that is not in the repository:
| Code | LLM | `todo_good` | `todo_buggy` |
| --- | --- | --- | --- |
| final | `gemini-3.6-flash` | 14 of 14 passed, all requirements Passed | 5 of 5 bugs reported, 6 of 6 diagnoses right, nothing else Failed |
| before the reload fix | `z-ai/glm-5.3:free` | 11 of 11 passed, but 3 requirements wrongly marked not testable | not run |
| before the position fix | `z-ai/glm-5.3:free` | 12 of 14 passed, both failures diagnosed as TEST_BUG | 5 of 5 bugs, 9 of 9 diagnoses right |
| before the input fix | `z-ai/glm-5.3:free` | 11 of 13 passed, both failures diagnosed as TEST_BUG | 5 of 5 bugs, 9 of 9 diagnoses right |

- Hand-written cases with `z-ai/glm-5.3:free`: 7 of 7 diagnoses right (4 website bugs, 3 wrong tests). The diagnoser has not changed since.
- The requirements test passed on the final code with `z-ai/glm-5.3:free`.
- Not done yet: full runs on the final code with `z-ai/glm-5.3:free`.
- "Right" was judged by reading each diagnosis and comparing it with `BUGS.md`.

Failures fixed:
- Cause: the LLM expected a checkbox to contain text, which a field never does | Fix: such a step is sent back | Test: `test_bad_steps_are_sent_back`
- Cause: our own example "the first row" made the LLM look for a new todo at the top of the list | Fix: the example is gone, and every position in a list is sent back, except table columns | Test: `test_position_of_an_item_is_sent_back`
- Cause: the LLM called "stays after a reload" not testable | Fix: the instructions say that the tester can reload | Test: the live test of `todo_good` now also needs every requirement to be Passed

Proved by breaking: 20 breaks in separate copies, each caught by a test. One more break changed nothing that can happen, so a stronger version replaced it.

Decisions:
- Rule 1: the home page counts as not loaded only if it never loaded during the attempt. If it breaks later, the test caused it, so the other rules decide. A 5xx answer counts as not loaded.
- Rule 3: a check makes no requests itself, so requests since the last action count too.
- Rule 4 looks only at the start of the browser's own message, so text on a page cannot trigger it.
- A flaky test, or an approved one that could not be run, makes its requirement Inconclusive.
- The LLM gets up to 4 failures per request, without the screenshot, and may name only evidence that it was given.
- If the LLM gives no valid diagnosis, the report says so and the requirement is Inconclusive.
- Each run saves `report.json` and `report.html`. The page has no scripts, and all text from outside is escaped.

Last verify.sh: exit 0, 2027-01-02, commit "Add diagnoser and reporter"

## Phase 5: browser-use explorer
Status: done
Checks:
- [x] It runs in its own container and returns a typed list of URLs (`test_returns_a_typed_list_of_urls`)
- [x] The sandbox cannot reach the database or a site that is not allowed (`test_cannot_reach_the_database`, `test_cannot_reach_another_site`). The tests run real attacks from inside the sandbox, against a real PostgreSQL.
- [x] If it fails, takes over 5 minutes or finds only the start page, the basic explorer takes over (`test_ai_explorer.py`)
- [x] Live test passes (`test_ai_explorer_finds_the_pages_of_todo_good`)

Live results:
- `todo_good` with `gemini-3.5-flash-lite`: passed twice, in 11 and 14 seconds, with about 9 LLM requests.
- A small shop where pages open only from buttons: the basic explorer found 2 of 5 pages, the AI explorer all 5. Neither opened "Log out".
- Other Gemini models were overloaded or had reached their daily limit. The basic explorer took over each time.
- The LLM was reached through a temporary relay on this computer, because keys are added by a proxy that containers cannot use. The gateway also reached OpenRouter directly over HTTPS, and got the expected 401 for a made-up key. A real key on that direct way is not tested yet.
- Not done yet: the live tests of phases 3 and 4 on this code, because of the daily limits.

Failures fixed:
- Cause: the gateway opened the site for a new job while code of the last job could still run | Fix: it opens only after a clean sandbox answers | Test: `test_nothing_is_open_while_the_sandbox_restarts`
- Cause: code in the sandbox could take over its port and pretend to be the next sandbox | Fix: the port stays taken | Test: `test_has_few_rights`
- Cause: an address such as `/logout` counted as a found page | Fix: risky addresses are removed first | Test: `test_basic_explorer_takes_over_after_a_useless_answer`
- Cause: the LLM guessed the names of browser commands | Fix: the instructions show a first step | Test: the live test

Proved by breaking: 34 breaks in separate copies were caught, 3 of them only after new tests were added. One more break changed nothing that can happen.

Decisions:
- The sandbox has no keys at all, not even the LLM key. A second container, the gateway, is its only way out. It adds the key, chooses the model, limits a job to 40 LLM requests and opens only the site of the job.
- The sandbox handles one job and then starts again, so nothing stays from one site to the next.
- The addresses from the AI are not trusted. The basic explorer checks and opens them, and also follows links, up to 15 pages.
- The AI explorer is off until `GATEWAY_URL` and `GATEWAY_TOKEN` are set.
- Added two checks to `verify.sh`: format and lint of `explorer_sandbox/`. The sandbox tests need Docker.

Known limits:
- The AI is told not to submit forms or change anything, but that is an instruction and not a technical block.
- Files from other hosts, such as a CDN, do not load in the sandbox. A site that needs them may show fewer pages there.

Last verify.sh: exit 0, 2027-01-02, commit "Add browser-use explorer in a sandbox"

## Next
Phase 6: see `BUILD.md`.
