---
description: Run the full backend checks (ruff, format, mypy, pytest) and report real results
argument-hint: "[tests/test_file.py]  (optional: run only this test file instead of the whole suite)"
---

Run the backend checks from `CLAUDE.md` in `backend/` and report the actual output.

1. `cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy`
2. Tests: if `$ARGUMENTS` is given run `uv run pytest $ARGUMENTS -q`, otherwise `uv run pytest -q`
   (needs Docker for the Postgres testcontainer; if Docker is not running, say so and stop).
3. If `reporter/` changed: `uv run ruff check ../reporter && uv run ruff format --check ../reporter`.
   If `agent/` changed: in `agent/`, `uv sync --python 3.11 && uv run ruff check . && uv run ruff
   format --check . && uv run mypy && uv run pytest -q` (tmux tests skip without tmux).
4. Report per step: command, pass/fail, counts. On failure show the first error with file:line, fix the
   root cause, rerun the *same* step. Never weaken or delete a test to get green.
