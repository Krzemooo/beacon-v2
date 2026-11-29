#!/usr/bin/env bash
# PostToolUse (Edit|Write): sort imports and format edited Python files with ruff, then lint them.
# The mechanical fixes are applied silently; lint errors are fed back to the model (exit 2).
set -euo pipefail

file=$(jq -r '.tool_input.file_path // empty')
case "$file" in
  *.py) ;;
  *) exit 0 ;;
esac
[ -f "$file" ] || exit 0

root="${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel)}"
# Only this repository's files: never reformat a script somewhere else on the machine.
case "$file" in
  "$root"/*) ;;
  *) exit 0 ;;
esac
cd "$root/backend"

# ruff picks the nearest config: reporter/ruff.toml for reporter files, pyproject.toml otherwise.
# The formatter does not sort imports; the fix for rule I does.
uv run --quiet ruff check --quiet --select I --fix "$file" >/dev/null 2>&1 || true
uv run --quiet ruff format --quiet "$file" >/dev/null 2>&1 || true
# An unused import or variable (F401, F841) is normal halfway through a change: the import is added
# in one edit and used in the next. stop-lint.sh still reports them before the turn ends.
if ! out=$(uv run --quiet ruff check --no-fix --extend-ignore F401,F841 "$file" 2>&1); then
  printf 'ruff found problems in %s:\n%s\n' "$file" "$out" >&2
  exit 2
fi
exit 0
