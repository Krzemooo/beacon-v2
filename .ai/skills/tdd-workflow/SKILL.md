---
name: tdd-workflow
description: >
  Use before writing production code for any behaviour change: new feature, endpoint, service
  function, domain rule, job handler, or bug fix. Also when the user says "add a test", "write
  tests for X" or "fix bug Y". Enforces RED → GREEN → REFACTOR with pytest (backend/reporter) and
  Vitest (frontend); a failing test must exist before the code that satisfies it.
---

# tdd-workflow

**Iron law: no behaviour change without a failing test first.** Tests written afterwards describe
what the code does, not what it should do.

## Cycle

1. **RED** — write the smallest test of the new behaviour through the *public* entry point. Run only
   that test: `cd backend && uv run pytest tests/test_x.py -k name -x -q` (panel: `cd frontend &&
   npx vitest run src/views/X.test.tsx -t "name"`). It must fail *for the right reason* (assertion
   about behaviour, not ImportError/typo). Show the failure.
2. **GREEN** — the least code that passes. No extras, no "while I'm here".
3. **REFACTOR** — with the suite green, remove duplication/improve names (skill `python-clean-code`).
   Re-run the test file, then `uv run mypy` (panel: `npm run typecheck`).
4. Repeat. Finish with the full check (skill `verify-before-complete`).

## Where to start (cheapest layer that can express the rule)

| Change | First test | Needs DB? |
|---|---|---|
| Business rule / state transition (`domain/`) | pure function test | no |
| Parser, normaliser, token, path guard | pure, `parametrize` over hostile and boundary inputs | no |
| Query / constraint / claim / lease / idempotency | service test on Postgres via helpers (`board_helpers`, `ledger_helpers`) | yes |
| Endpoint behaviour, auth, status codes | `TestClient` test (`client`, `user_client` fixtures) | yes |
| Concurrency invariant | race N tasks with `asyncio.gather`, assert invariant | yes |
| Reporter / CLI | subprocess or direct call with a fake server | no |
| Panel behaviour | Vitest: `renderWithProviders` + `routeFetch` (`src/test/fakes.ts`), query by role | no |

## Bug fix protocol

1. Reproduce with a failing test named for the symptom (`test_sweep_does_not_release_renewed_lease`).
2. Fix at the root cause, not at the symptom.
3. Look for siblings of the bug (same pattern elsewhere) and add a test per sibling you fix.

## Test-quality gate (before you call a test done)

- Would it fail if the feature were deleted? (Temporarily break the code and watch it go red.)
- Does it assert an observable outcome rather than a mock call?
- Are error paths covered: 401/403/404/409/422, empty, max size, duplicate, replay?
- Deterministic: no sleeps, no wall-clock dependence, no ordering dependence?

## Exemptions (still run the checks)

Pure refactors protected by existing tests, docs, config, dependency bumps, generated files.
For a refactor with *no* protecting tests, write characterisation tests first.

See `.ai/rules/testing.md` for style, fixtures and coverage policy.
