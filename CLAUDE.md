# Notes for AI assistants working in this repo

- **Public repository.** Never commit addresses, hostnames, internal domain names, usernames,
  e-mails or secrets of any particular deployment. Everything environment-specific is configuration
  (`BEACON_*` env vars, `.env`, which is git-ignored).
- **English** for code, comments, docs and commit messages.
- The owner is **learning Python on this project**: prefer clear, idiomatic code with a short comment
  where the *why* is not obvious over clever code. Explain non-obvious language features in the PR
  description rather than hiding them.
- Backend checks before any commit: `uv run ruff check . && uv run ruff format --check . && uv run
  mypy && uv run pytest` in `backend/`. Panel: `npm run lint && npm run typecheck && npm test && npm run build` in
  `frontend/`. Reporter: `uv run ruff check ../reporter && uv run ruff format --check ../reporter`
  from `backend/`; it must stay stdlib-only and Python 3.9 compatible. Machine agent: `uv sync
  --python 3.11 && uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run
  pytest` in `agent/`; its only runtime dependency is `websockets`. Image: `docker/smoke-test.sh`.
- After changing an API model: `npm run api:schema && npm run api:types` in `frontend/` (CI fails
  on a stale generated schema).
- Every schema change is an Alembic migration with a working `downgrade()` (a round-trip test
  enforces it).
- Unknown `/api/*` paths must stay real 404s — see `backend/src/beacon/spa.py`.
- Roadmap and principles: `docs/roadmap.md`.
- AI context lives in `.ai/` (`.claude/` is symlinks into it): start with `.ai/rules/constitution.md`
  and `.ai/index.md`; rules, skills, agents, commands and hooks are described in `.ai/README.md`.
  Recurring audit findings are codified in `.ai/rules/audit-lessons.md`.
- Panel conventions (API types, server state, effects, accessibility, tests): `.ai/rules/frontend.md`.
