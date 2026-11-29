---
name: verify-before-complete
description: >
  Use before ANY completion claim — "done", "fixed", "implemented", "works", "tests pass", or before
  committing / opening a PR. Hard gate: run the relevant checks in this session, read the real
  output, and report exactly what ran and what it said.
---

# verify-before-complete

No claim without fresh evidence from *this* session, after the *last* edit.

## Pick the check

| You changed | Run (cwd) |
|---|---|
| `backend/src/**`, `backend/tests/**` | `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest` (`backend/`); while iterating: the one relevant test file |
| `reporter/**` | `uv run ruff check ../reporter && uv run ruff format --check ../reporter` + `uv run pytest tests/test_reporter.py tests/test_beacon_log.py` (`backend/`); confirm no import beyond stdlib and no 3.9-incompatible syntax |
| `agent/**` | `uv sync --python 3.11 && uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest` (`agent/`); a change to `agent/protocol/` also runs `uv run pytest tests/test_agent_protocol.py` (`backend/`) |
| An API model / route signature | the backend check, then `npm run api:schema && npm run api:types` and `git diff --stat src/api` (`frontend/`) — generated files must be committed |
| `backend/migrations/**` or `models.py` | backend check (includes `test_migrations.py` upgrade/downgrade round trip) |
| `frontend/**` | `npm run lint && npm run typecheck && npm test && npm run build` (`frontend/`) |
| `Dockerfile`, `compose.yaml`, `docker/**`, entrypoint | `docker/smoke-test.sh` |
| Docs only | link/path check by reading; no test run needed |
| `.ai/**` | every path and command it names exists; hooks: `bash -n .ai/hooks/*.sh` (`shellcheck` if installed) and a run with sample JSON on stdin; settings: `jq . .ai/settings/claude.settings.json`; an added or removed file is in `.ai/README.md` and `.ai/index.md` |

## Protocol

1. Identify the command(s) from the table. Do not substitute a narrower one for the final check.
2. Run them now. Not "earlier", not "should pass".
3. Read the whole output: exit code 0, 0 failures, no new warnings introduced.
4. Failure → fix the root cause → rerun the *same* command. Never weaken or delete a test to get green
   without saying why.
5. Report: command, result (counts), anything skipped and why. Pre-existing unrelated failures are
   mentioned, not fixed.

## Red flags — stop and run the check

"should work", "probably fine", "trivial change", "only a comment", "I'm confident", "CI will catch it".
