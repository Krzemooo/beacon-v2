#!/usr/bin/env bash
# PreToolUse (Edit|Write): refuse to hand-edit files that are secrets or generated.
# Exit 2 = block the tool call and show stderr to the model.
set -euo pipefail

file=$(jq -r '.tool_input.file_path // empty')
[ -n "$file" ] || exit 0
# The patterns below start with "*/": make a bare relative name (".env") match them too.
case "$file" in
  /*) ;;
  *) file="./$file" ;;
esac

case "$file" in
  */.env | */.env.local)
    echo "Blocked: $file holds deployment secrets and is git-ignored. Edit .env.example for new settings instead." >&2
    exit 2
    ;;
  */uv.lock | */package-lock.json)
    echo "Blocked: $file is a lock file. Change dependencies with 'uv add/remove' or 'npm install/uninstall'." >&2
    exit 2
    ;;
  */frontend/src/api/openapi.json | */frontend/src/api/schema.d.ts)
    echo "Blocked: $file is generated. Run 'npm run api:schema && npm run api:types' in frontend/ (or /api-sync)." >&2
    exit 2
    ;;
esac
exit 0
