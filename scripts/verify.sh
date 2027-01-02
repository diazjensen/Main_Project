#!/usr/bin/env bash
# Exits 0 only if every check passes.
# Use --final before delivery: parts that are not built yet then count as failures.
set -uo pipefail
cd "$(dirname "$0")/.."
final="${1:-}"
failed=()

check() {
  local name="$1"; shift
  echo "==> $name"
  if "$@"; then echo "PASS: $name"; else echo "FAIL: $name"; failed+=("$name"); fi
}

in_dir() { ( cd "$1" && shift && "$@" ); }

not_built() {
  echo "NOT BUILT YET: $1"
  if [ "$final" = "--final" ]; then failed+=("$1 is missing"); fi
}

no_cheats() {
  local dirs=() found d
  for d in backend explorer_sandbox frontend; do [ -d "$d" ] && dirs+=("$d"); done
  found=$(grep -rnE --include='*.py' --include='*.ts' --include='*.tsx' \
    --exclude-dir=node_modules --exclude-dir=.venv --exclude-dir=.next \
    'TODO|FIXME|type: ignore|# noqa|@ts-ignore|pytest\.mark\.(skip|xfail)|pytest\.skip|\.(skip|only)\(' \
    "${dirs[@]}")
  if [ -n "$found" ]; then echo "$found"; return 1; fi
}

no_env_file() { ! git ls-files | grep -qE '(^|/)\.env$'; }

check "no shortcuts in code" no_cheats
check ".env is not in Git" no_env_file

check "backend packages" in_dir backend uv sync --locked
check "backend format" in_dir backend uv run ruff format --check .
check "backend lint" in_dir backend uv run ruff check .
check "backend types" in_dir backend uv run mypy .
check "demo apps format" in_dir backend uv run ruff format --check ../demo_apps
check "demo apps lint" in_dir backend uv run ruff check ../demo_apps
check "sandbox format" in_dir backend uv run ruff format --check ../explorer_sandbox
check "sandbox lint" in_dir backend uv run ruff check ../explorer_sandbox

# Three runs, to catch tests that pass only sometimes.
for i in 1 2 3; do
  check "backend tests, run $i of 3" in_dir backend uv run pytest -q -m "not live"
done

if [ -f explorer_sandbox/pyproject.toml ]; then
  check "sandbox packages" in_dir explorer_sandbox uv sync --locked
  check "sandbox tests" in_dir explorer_sandbox uv run pytest -q -m "not live"
else
  not_built "explorer_sandbox"
fi

if [ -f frontend/package.json ]; then
  check "frontend packages" in_dir frontend npm ci
  check "frontend lint" in_dir frontend npm run lint
  check "frontend types" in_dir frontend npm run typecheck
  check "frontend tests" in_dir frontend npm test
  check "frontend build" in_dir frontend npm run build
else
  not_built "frontend"
fi

if [ -f docker-compose.yml ]; then
  check "docker config" docker compose config --quiet
else
  not_built "docker-compose.yml"
fi

echo
if [ "${#failed[@]}" -gt 0 ]; then
  echo "NOT READY. Failed checks:"
  printf ' - %s\n' "${failed[@]}"
  exit 1
fi
echo "ALL CHECKS PASSED"
