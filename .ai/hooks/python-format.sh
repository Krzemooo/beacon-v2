#!/usr/bin/env bash
# PostToolUse (Edit|Write): format edited Python files with ruff, then lint them.
# Formatting is applied silently; lint errors are fed back to the model (exit 2).
set -euo pipefail

file=$(jq -r '.tool_input.file_path // empty')
case "$file" in
  *.py) ;;
  *) exit 0 ;;
esac
[ -f "$file" ] || exit 0

root="${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel)}"
cd "$root/backend"

# ruff picks the nearest config: reporter/ruff.toml for reporter files, pyproject.toml otherwise.
uv run --quiet ruff format --quiet "$file" >/dev/null 2>&1 || true
if ! out=$(uv run --quiet ruff check --no-fix "$file" 2>&1); then
  printf 'ruff found problems in %s:\n%s\n' "$file" "$out" >&2
  exit 2
fi
exit 0
