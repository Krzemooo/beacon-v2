# Constitution — Non-Negotiable Principles

One page indexing the rules that must not be bypassed. Details live in the linked rule/skill files;
this table only states the rule. A conflict with anything below is resolved explicitly (an ADR in
the knowledge base, or a roadmap change by the owner) — never silently worked around.

## Process gates

| Gate | Rule | Enforced by |
|------|------|-------------|
| Design before code | Non-trivial change (new module, schema change, new endpoint family, new dependency): state the approach and get a yes before writing code | skill `brainstorming` |
| Test before code | Behaviour change or bug fix starts with a failing test (RED → GREEN → REFACTOR) | skill `tdd-workflow`, `rules/testing.md` |
| Evidence before "done" | No completion claim without the check's fresh output from this session | skill `verify-before-complete` |
| All checks green before commit | `ruff check`, `ruff format --check`, `mypy`, `pytest` (backend); `lint`, `typecheck`, `test`, `build` (frontend); the reporter lint when `reporter/` changed; the agent's ruff, mypy and pytest (in `agent/`) when `agent/` changed; `docker/smoke-test.sh` when the image changed | `CLAUDE.md`, commands `/check`, `/check-frontend` |
| Migration discipline | Every schema change is an Alembic migration with a working `downgrade()`; `models.py` and migrations change in the same commit | skill `add-migration`, `test_migrations.py` |
| API contract sync | After changing an API model run `npm run api:schema && npm run api:types`; commit both generated files | skill `add-endpoint`, command `/api-sync` |
| Characterise before refactor | Refactor starts with tests pinning current behaviour; structure and behaviour changes are separate commits | skill `python-clean-code` |
| Review before merge | Non-trivial PR gets `python-reviewer` (Python) and `frontend-reviewer` (panel), each when its part of the tree changed; anything touching auth, tokens, ingest, KB fetching, MCP or AI actions also gets `security-reviewer` | `agents/README.md`, command `/review` |
| Audit results stay out of the repo | The repository is public. Audit and review reports, lists of open findings and exploit details go to the knowledge base (KB), never to a file, a commit message or a PR description in the repo. The repo gets the *fix*, the *test* and, for patterns, a rule in `rules/audit-lessons.md` | skill `code-audit` |
| Model fits the task | Delegated work gets a model and effort chosen for *that task's* difficulty (Haiku mechanical, Sonnet scoped, Opus design-bearing and review), not the agent type's default; risky reviews are never downgraded for cost. Fable agents run only when the owner asks for Fable for that task; without that request use the established tiers | `rules/model-selection.md` |
| Docs in the same commit | A user-visible or structural change updates `README.md` / `docs/*.md` / `.ai/context/` in the same commit | skill `update-docs` |
| Commits say what and why | One logical change per commit. The subject is a plain English sentence in the imperative that says what changes for the reader (no `feat:`-style prefix; see `git log`); the body says why. The PR description adds "Python notes" for non-obvious language features | `CLAUDE.md`, skill `python-clean-code` |

## Architectural invariants

| Invariant | Detail | Source |
|-----------|--------|--------|
| Works without AI | The board, ledger and alerts never depend on a model being reachable; AI code paths degrade to "off", never to an error page | `docs/roadmap.md` |
| Fail closed | Unconfigured auth / AI / integration = disabled, never open; no default credentials | `rules/security.md` |
| Two status axes | Session status (what the process does, from hooks) and task status (how the work goes, chosen) are never merged | `docs/board.md` |
| Session text is untrusted | Session/transcript/ledger/KB text reaching a model is fenced data; the action vocabulary is closed and typed; no arbitrary shell; policy enforced in code | `rules/security.md`, `ai/fence.py` |
| Services never commit | The caller (route / job handler / executor) owns the transaction. The two exceptions end their own transactions because an external call must not sit inside one, and say so in their docstrings: `kb.writer.write_project` (commits after each external page write) and `ai.summaries.summarize` (a model call between a read-only plan and a short write) | `rules/python-async.md` |
| Domain stays pure | `domain/` has no FastAPI, SQLAlchemy, httpx or Pydantic imports and no I/O | `rules/python-style.md` |
| Unknown `/api/*` is a real 404 | The SPA fallback must not swallow API paths | `backend/src/beacon/spa.py` |
| Reporter stays stdlib-only, Python 3.9 | It runs inside users' agent hooks on whatever Python the machine has and must never break or block the agent | `reporter/ruff.toml` |
| Public repository | Nothing environment-specific is committed (hosts, IPs, e-mails, users, secrets); everything is `BEACON_*` config | `CLAUDE.md`, hook `guard-public-repo` |
| English only | Code, comments, docs, commit messages — whatever language the conversation is in | `CLAUDE.md` |
| Learner-friendly code | Prefer the clear idiomatic form; explain non-obvious language features in the PR description | `CLAUDE.md` |

## Where the substantive rules live

- Python style and typing → `rules/python-style.md`
- Async, FastAPI, SQLAlchemy, Pydantic → `rules/python-async.md`
- Security → `rules/security.md`
- Panel (React, TypeScript) → `rules/frontend.md`
- Testing and coverage → `rules/testing.md`
- Which model runs which task → `rules/model-selection.md`
- Module map and data flow → `context/architecture.md`
- Recurring problems found by audits → `rules/audit-lessons.md` (patterns only; the reports live in the KB)

## Amending this document

Loosening or removing a gate or invariant needs the owner's explicit approval recorded in the PR.
