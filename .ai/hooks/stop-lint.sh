#!/usr/bin/env bash
# Stop: if changed Python files fail ruff, or changed panel files fail the type check, make the
# model fix them before finishing.
# stop_hook_active guards against an endless loop (the second stop always passes).
set -euo pipefail

if [ "$(jq -r '.stop_hook_active // false')" = "true" ]; then
  exit 0
fi

root="${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel)}"
cd "$root"

# Changed (modified, added, untracked) files. --untracked-files=all lists the files of a new
# directory one by one; by default git prints only the directory name.
changed=$(git status --porcelain --untracked-files=all | awk '{print $NF}')

# Python under backend/ and reporter/.
files=()
while IFS= read -r f; do
  [ -f "$f" ] && files+=("$root/$f")
done < <(grep -E '^(backend|reporter)/.*\.py$' <<<"$changed" || true)

if [ "${#files[@]}" -gt 0 ]; then
  if ! out=$( { cd backend && uv run --quiet ruff check "${files[@]}" && uv run --quiet ruff format --check "${files[@]}"; } 2>&1 ); then
    printf 'Modified Python files fail ruff. Fix before finishing:\n%s\n' "$out" >&2
    exit 2
  fi
fi

# The panel: tsc is its only static check (incremental, a couple of seconds). Skipped when the
# dependencies are not installed.
if grep -qE '^frontend/(src/.*\.tsx?|tsconfig\.json|vite\.config\.ts)$' <<<"$changed" &&
  [ -x frontend/node_modules/.bin/tsc ]; then
  if ! out=$( { cd frontend && npm run --silent typecheck; } 2>&1 ); then
    printf 'Changed panel files fail the type check (npm run typecheck in frontend/). Fix before finishing:\n%s\n' "$out" >&2
    exit 2
  fi
fi
exit 0
