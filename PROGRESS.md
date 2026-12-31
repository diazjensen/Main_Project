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

## Next
Phase 1: Models, LLM wrapper and executor. Not started.
