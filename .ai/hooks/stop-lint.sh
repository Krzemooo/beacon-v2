#!/usr/bin/env bash
# Stop: if modified Python files fail ruff, make the model fix them before finishing.
# stop_hook_active guards against an endless loop (the second stop always passes).
set -euo pipefail

if [ "$(jq -r '.stop_hook_active // false')" = "true" ]; then
  exit 0
fi

root="${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel)}"
cd "$root"

# Changed (modified, added, untracked) Python files under backend/ and reporter/.
files=()
while IFS= read -r f; do
  [ -f "$f" ] && files+=("$root/$f")
done < <(git status --porcelain | awk '{print $NF}' | grep -E '^(backend|reporter)/.*\.py$' || true)
[ "${#files[@]}" -gt 0 ] || exit 0

cd backend
if ! out=$( { uv run --quiet ruff check "${files[@]}" && uv run --quiet ruff format --check "${files[@]}"; } 2>&1 ); then
  printf 'Modified Python files fail ruff. Fix before finishing:\n%s\n' "$out" >&2
  exit 2
fi
exit 0
