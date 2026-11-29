---
paths:
  - "backend/tests/**"
  - "reporter/**"
  - "frontend/src/**/*.test.*"
  - "frontend/src/test/**"
---

# Testing Rules

Stack: `pytest` 9, `testcontainers` (real Postgres + pgvector, no SQLite, no DB mocks),
`fastapi.testclient`, fake HTTP servers in `tests/fakes/` for external systems (OpenAI-compatible
endpoint, KB), Vitest + Testing Library in `frontend/`, `docker/smoke-test.sh` for the image.

## Policy

- **Test-first for behaviour changes** (skill `tdd-workflow`): a failing test exists before the code
  that makes it pass. Bug fix = a test that reproduces it first.
- **Pyramid:** many fast pure tests (domain: `domain/`, `kb/paths`, `ai/loop` pieces — no DB), a solid
  layer of DB-backed service/API tests, few end-to-end ones (image smoke). New business rules get a
  pure test first; reach for the DB only when the rule *is* a query or a constraint.
- **What a test asserts is behaviour a consumer can observe** (HTTP status + body, DB rows, emitted
  events, returned value) — not that a mock was called, not source text, not the default of a field.
- **Error and boundary paths are first-class:** for every new endpoint/handler write at least:
  happy path, unauthenticated (401), wrong principal/tenant scope (403/404), invalid input (422),
  and the conflict/limit case (409/413/429) if the code has one.
- **Security-critical code** (auth, HMAC tokens, ingest, grants, KB guard/paths/secrets, action
  policy) requires negative tests: expired, tampered, replayed, wrong-scope, oversized, malformed.
- **Concurrency-critical code** (enrollment, ingest, leases, job claim, ledger append) requires a test
  that actually races N tasks against Postgres and asserts the invariant (see
  `test_enroll_concurrency.py`, `test_ingest_concurrency.py`).

## Style

- Name: a sentence about the behaviour, as in the existing tests
  (`test_only_the_current_claim_renews_a_lease`, `test_wrong_secret_is_401`); one behaviour per
  test; Arrange–Act–Assert with blank lines between the phases. Prefer plain `assert` with a
  readable expected value.
- Parametrize (`@pytest.mark.parametrize` with `ids=`) over copy-pasted tests; use `pytest.param(...,
  marks=...)` for known-failing cases.
- Fixtures: narrowest scope that is fast enough. The Postgres container is session-scoped; isolation
  is per test (truncate or a fresh schema/transaction), never ordering. A fixture returns/yields
  something and cleans up; no autouse fixtures that hide setup the test depends on.
- Builders/helpers live in `*_helpers.py` modules (`board_helpers.py`, `ledger_helpers.py`) — extend
  them instead of repeating setup. Do not share mutable module-level state between tests.
- Determinism: inject the clock (pass `now`) or freeze it; no `time.sleep` to wait for a condition —
  poll with a deadline helper or await an event; no real network (fake servers on `127.0.0.1:0`); no
  dependence on dict/set ordering or on test order. Random inputs use a fixed seed.
- `pytest.raises(SomeError, match="...")` always with the specific type. This project has no
  pytest-asyncio: tests are plain sync functions that drive async code through the existing helpers
  (`run_db(settings, fn)` in `board_helpers.py`, which is `asyncio.run` around the async `in_db`) or
  through `TestClient`. Follow that convention; do not introduce a second async-test mechanism
  without an ADR.
- Tests are fully annotated like the existing ones, although `mypy` only checks `src/beacon`
  (`packages = ["beacon"]`): the annotations are for the reader.
- Parsers, serializers, path/URL normalisers, token encode/decode round-trips, digest budgeting and
  anything with "for all inputs" in its contract: a `parametrize` table of hostile and boundary
  inputs. Property-based tests are the better tool, but `hypothesis` is not a dev dependency;
  adding it is the owner's decision (new dependency), so propose it instead of importing it.
- Do not test: wiring, trivial getters, framework behaviour, private helpers directly (test through
  the public function), exact log text.

## Coverage

- CI does not measure coverage. Target: add `pytest-cov`
  (`--cov=beacon --cov-branch --cov-report=term-missing`), start the floor at the measured value and
  ratchet it up; aim for security/domain/ledger/board ≥ 90%, rest ≥ 80%. A drop in a PR needs a reason
  in the description. In place already: `pytest-timeout` (120 s per test) and `--strict-markers`. Still a
  target: `filterwarnings = error`.
- Coverage finds *untested lines*, not *untested behaviour*: review the uncovered branches of the
  files you touch and decide deliberately.
- Mutation testing (`mutmut`/`cosmic-ray`) is the periodic audit tool for the pure core (`domain/`,
  `kb/paths.py`, `ingest/hmac_tokens.py`), not a per-PR gate.

## Frontend

Vitest + Testing Library (`globals: true`, jsdom; the panel's other rules are in
`rules/frontend.md`).

- Render the real routes with `renderWithProviders(path)` and stub the network at `fetch` with
  `routeFetch({"GET /api/tasks": () => json(200, [])})`, both from `src/test/fakes.ts`; a route
  that is not listed answers 404. The live stream is `FakeEventSource` (`emit(type, data)`). No
  `vi.mock` of the panel's own modules.
- Build payloads with the factories in `fakes.ts` (`session()`, `task()`, `project()`,
  `ledgerEntry()`): they are typed by the generated schema, so an API change breaks the test at
  compile time.
- Find by role, label or text (what the user sees), act with `userEvent`, wait with `findBy…`. No
  snapshots, no `data-testid`, no sleeping.
- Every view has its loading, error, empty and populated states covered by a test file next to
  it; pure helpers (`sessions.ts`) get a plain test without rendering. Test names are sentences
  (`"an empty log says so"`).

## Required test shapes

- Every new route: an unauthenticated test. `tests/test_route_auth.py` walks every route and
  enforces it; a deliberately public route is added to its `PUBLIC_PATHS`, with the reason.
- Every credential/parser input: hostile values (non-ASCII, NUL, oversized, empty, wrong type) → 4xx,
  never 500.
- Every "decided once" action: replay, conflicting action, concurrent pair.
- Every fail-open component (reporter): failure matrix asserting exit 0 and empty stdout.
- Every `@handler` / `@periodic` job: a test that runs the registered function, not only its inner one.

## Running

```bash
cd backend && uv run pytest tests/test_x.py -q          # one file while iterating
cd backend && uv run pytest -q                           # full, before commit
cd backend && uv run pytest -k name -x --lf              # last failed, stop at first
cd frontend && npx vitest run src/views/TasksView.test.tsx   # one panel test file
cd frontend && npm test                                  # all panel tests
```
