# Beacon v2 — Architecture Map for AI Assistants

Beacon is a control room for AI coding-agent sessions on a local network: machines report Claude
Code hook events; a live board shows status; an optional AI orchestrator answers questions and
proposes actions under a per-action policy. Product docs: `README.md`, `docs/roadmap.md`,
`docs/{board,ledger,kb,ai,agent}.md`.

## Runtime shape

```mermaid
flowchart LR
    M[Machine: reporter hooks + beacon-log] -- HMAC token --> I[/api/events ingest/]
    AG[Machine: beacon-agent] -- machine token, outbound WebSocket --> GW[/api/agent/ws gateway/]
    GW --> DB
    A[Coding agent] -- MCP /mcp --> MCP[MCP server]
    P[Panel SPA - React] -- cookie session --> API[FastAPI app]
    I --> DB[(Postgres + pgvector)]
    API --> DB
    MCP --> DB
    DB -- LISTEN/NOTIFY --> BUS[realtime bus] --> SSE[/api/stream SSE/] --> P
    W[beacon-worker: job queue] --> DB
    API -- OpenAI-compatible --> LLM[(Model endpoint)]
    W --> KB[(Knowledge base)]
```

Two processes from one image: `app` (uvicorn `--factory beacon.main:create_app`, runs Alembic on start)
and `worker` (`beacon-worker`, refuses to run against an older schema).

## Backend layout (`backend/src/beacon/`)

| Path | Responsibility | Layer |
|---|---|---|
| `main.py`, `config.py`, `db.py`, `errors.py`, `limits.py`, `spa.py`, `openapi.py` | App factory + lifespan, `BEACON_*` settings, engine/session factory, `DomainError` family → HTTP, body-limit middleware, SPA fallback (unknown `/api/*` stays 404), the schema dump the panel's types are generated from | composition |
| `security.py`, `secret_scan.py`, `logs.py`, `plugins.py`, `partitions.py` | Origin check + security-header middleware, the one secret scanner, the one logging setup, the list of modules that register jobs/tools/contributors on import, the partition tables Alembic must leave alone | composition |
| `api/` | One router per resource; thin: parse → call service → commit → response model. `deps.py` has `Db`, `SettingsDep`, `require_human` | HTTP |
| `auth/` | Password hashing, signed cookie, login throttle, principals (human / machine / MCP) | security |
| `ingest/` | HMAC ingest tokens (`hmac_tokens.py`); hook text redacted before it is stored (`redaction.py`) and the manual job that redacts rows stored earlier (`redact_job.py`) | security |
| `domain/` | Pure rules: session status, task state machine, action vocabulary, remotes, the machine agent's vocabulary (`agents.py`: action kinds, states, error codes). No I/O, no framework | domain |
| `projects.py`, `machines.py`, `audit.py` | Services: take a session, never commit; write audit row + notify in the caller's transaction | service |
| `board/` | Tasks and leases (`service.py`), tool grants (`grants.py`), lease sweep, directives; its hook-response contributors are in `board/hookout.py` | service |
| `hookout/` | The composer that decides what Beacon answers a hook (the one way into a running session) and its other contributors (`contributors/`: KB, ledger, project notice) | service |
| `ledger/` | Append-only per-project agent ledger: append, queries, digest, review, partitions, jobs | service |
| `kb/` | Knowledge-base adapters (folder, SilverBullet), guard/paths, poller, ADR, rendering | integration |
| `ai/` | OpenAI client, untrusted-text fence, tool loop, typed tools, action policy + executor, handlers, summaries | integration |
| `retrieval/` | Chunking, embedding backlog, hybrid (vector + keyword) search | integration |
| `mcp/` | MCP server + auth + tools exposed to agents | HTTP |
| `agents/` | The machine agent's server side: `gateway.py` (`/api/agent/ws`, auth before the upgrade, one socket per machine), `protocol.py` (Pydantic models of the shared protocol), `registry.py` (this process's sockets), `dispatch.py` (queue, deliver after commit, acks/results, expiry), `listener.py` + `wake.py` (`NOTIFY beacon_agent_dispatch`), `presence.py`, `linking.py` (`started_by_beacon`), `jobs.py`, `cli.py` (`beacon-agent-dispatch`) | integration |
| `realtime/`, `hub.py` | Postgres LISTEN/NOTIFY bus (`realtime/bus.py`); in-process fan-out to the SSE connections, one bounded queue per panel (`hub.py`) | infra |
| `worker/` | Job queue, registry, built-in jobs, presence, shutdown | infra |
| `models.py` | All SQLAlchemy models (1 file; split by aggregate when touched) | persistence |
| `clock.py`, `ids.py` | The one `utcnow()` and the one `new_id()` (16 hex characters); import them, do not redefine | infra |
| `secret_scan.py` | The one secret scanner (entry and outbound rule sets, `scan`, `redact`, `redact_or_withhold`) used by the event ingest, the ledger, the KB writer, retrieval and the fence | security |

Dependency direction: `api → services → domain`; `domain` imports nothing from the rest;
integrations (`ai`, `kb`, `retrieval`) are called by services/worker, never import `api`.

## Other components

- `reporter/` — stdlib-only, Python 3.9 hook reporter and `beacon-log` CLI (own `ruff.toml`).
- `agent/` — `beacon-agent`, the machine agent: its own Python 3.11+ project (`pyproject.toml`,
  `uv.lock`, one runtime dependency: `websockets`; no pydantic). `protocol.py` validates by hand,
  `connection.py` (outbound socket, reconnects, idempotency via `actionlog.py`), `executor.py` +
  `actions/` (headless runs, tmux, the agent's own guards), `procs.py`. `agent/protocol/{examples,
  invalid}/` are the shared protocol fixtures both test suites load. Docs: `docs/agent.md`.
- `frontend/` — React + Vite + TypeScript panel (layout below); API types generated from the
  backend's OpenAPI (`api:schema`, `api:types`); Vitest tests.
- `backend/migrations/` — Alembic (`test_migrations.py` round-trips upgrade/downgrade).
- `docker/` — entrypoint and the image smoke test used by CI's `image` job.

## Frontend layout (`frontend/src/`)

| Path | Responsibility |
|---|---|
| `main.tsx`, `App.tsx` | Entry; login state and the one `QueryClient` (a 401 from any request returns to the login screen) |
| `routes.tsx`, `PanelLayout.tsx` | Route table shared with the tests; header plus the single `EventSource` on `/api/stream`, which updates or invalidates the query cache |
| `api/` | `client.ts` (`request`, `ApiError`, the `api` object), `kb.ts` / `ledger.ts` / `chat.ts` (per-feature calls), `sse.ts` (streamed POST answers); `openapi.json` and `schema.d.ts` are generated |
| `queries.ts`, `tasks.ts`, `ledger.ts`, `kb.ts`, `chat.ts`, `sessions.ts` | Query keys and hooks per feature, and pure helpers |
| `views/`, `components/` | One page per view, tests next to them; shared pieces |
| `test/` | `setup.ts` (jest-dom matchers), `fakes.ts` (`renderWithProviders`, `routeFetch`, `FakeEventSource`, payload factories) |

## Commands

| What | Command (cwd) |
|---|---|
| Backend full check | `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest` (`backend/`) |
| Reporter lint | `uv run ruff check ../reporter && uv run ruff format --check ../reporter` (`backend/`) |
| Machine agent check | `uv sync --python 3.11 && uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest` (`agent/`) |
| Panel check | `npm run lint && npm run typecheck && npm test && npm run build` (`frontend/`) |
| API sync | `npm run api:schema && npm run api:types` (`frontend/`) |
| Image smoke | `docker/smoke-test.sh` (repo root) |
| New migration | `uv run alembic revision -m "..."` (`backend/`), then write up **and** down |
| One test file | `uv run pytest tests/test_x.py -q` (`backend/`); `npx vitest run src/views/X.test.tsx` (`frontend/`) |
| Dev servers | `uv run uvicorn --factory beacon.main:create_app --reload` (`backend/`); `npm run dev` (`frontend/`, proxies `/api` to port 8000) |

CI (`.github/workflows/ci.yml`) runs four jobs: `agent` (the agent's ruff, mypy and pytest on Linux,
macOS and Windows with Python 3.11), `backend` (ruff, reporter ruff, mypy, pytest, then
a diff of `python -m beacon.openapi` against the committed `openapi.json`), `frontend` (`npm ci`,
regenerates `schema.d.ts` and fails on a diff, typecheck, test, build) and, after both, `image`
(`docker/smoke-test.sh`).

## Conventions that are easy to miss

- Tests run on a real Postgres (testcontainers), are sync functions, and drive async code via helpers.
- Services never commit; the caller does.
- Every status/enum-like string belongs to a `StrEnum` in `domain/`.
- Everything environment-specific is a `BEACON_*` setting; `.env` is git-ignored; this is a public repo.
