#!/usr/bin/env bash
# SessionStart: stdout becomes context for the model. Keep it short and factual.
set -euo pipefail
root="${CLAUDE_PROJECT_DIR:-$(git rev-parse --show-toplevel)}"
cd "$root"

branch=$(git branch --show-current 2>/dev/null || echo "?")
dirty=$(git status --short 2>/dev/null | wc -l | tr -d ' ')
cat <<MSG
Beacon v2 — branch: ${branch}, uncommitted files: ${dirty}.
Read first: CLAUDE.md, .ai/rules/constitution.md. Map: .ai/context/architecture.md.
Gates: design before non-trivial code (brainstorming) · test first (tdd-workflow) · evidence before "done"
(verify-before-complete) · services never commit · public repo: nothing environment-specific.
Backend check: cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
Panel check:   cd frontend && npm run typecheck && npm test && npm run build
MSG
