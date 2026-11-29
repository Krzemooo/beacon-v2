# Beacon v2 — Architecture Map for AI Assistants

Beacon is a control room for AI coding-agent sessions on a local network: machines report Claude
Code hook events; a live board shows status; an optional AI orchestrator answers questions and
proposes actions under a per-action policy. Product docs: `README.md`, `docs/roadmap.md`,
`docs/{board,ledger,kb,ai}.md`.

## Runtime shape

```mermaid
flowchart LR
    M[Machine: reporter hooks + beacon-log] -- HMAC token --> I[/api/events ingest/]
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
| `main.py`, `config.py`, `db.py`, `errors.py`, `limits.py`, `spa.py`, `openapi.py` | App factory + lifespan, `BEACON_*` settings, engine/session factory, `DomainError` family → HTTP, body-limit middleware, SPA fallback (unknown `/api/*` stays 404) | composition |
| `api/` | One router per resource; thin: parse → call service → commit → response model. `deps.py` has `Db`, `SettingsDep`, `require_human` | HTTP |
| `auth/` | Password hashing, signed cookie, login throttle, principals (human / machine / MCP) | security |
| `ingest/` | HMAC ingest tokens (`hmac_tokens.py`) | security |
| `domain/` | Pure rules: session status, task state machine, action vocabulary, remotes. No I/O, no framework | domain |
| `projects.py`, `machines.py`, `audit.py`, `board/` | Services: take a session, never commit; write audit row + notify in the caller's transaction | service |
| `board/` | Tasks, leases (`grants.py`), sweep, directives handed back through the hook response (`hookout/`) | service |
| `ledger/` | Append-only per-project agent ledger: append, queries, digest, review, partitions, jobs | service |
| `kb/` | Knowledge-base adapters (folder, SilverBullet), guard/paths/secrets, poller, ADR, rendering | integration |
| `ai/` | OpenAI client, untrusted-text fence, tool loop, typed tools, action policy + executor, handlers, summaries | integration |
| `retrieval/` | Chunking, embedding backlog, hybrid (vector + keyword) search | integration |
| `mcp/` | MCP server + auth + tools exposed to agents | HTTP |
| `realtime/` | Postgres LISTEN/NOTIFY bus, SSE fan-out (`hub.py`) | infra |
| `worker/` | Job queue, registry, built-in jobs, presence, shutdown | infra |
| `models.py` | All SQLAlchemy models (1 file; split by aggregate when touched) | persistence |

Dependency direction: `api → services → domain`; `domain` imports nothing from the rest;
integrations (`ai`, `kb`, `retrieval`) are called by services/worker, never import `api`.

## Other components

- `reporter/` — stdlib-only, Python 3.9 hook reporter and `beacon-log` CLI (own `ruff.toml`).
- `frontend/` — React + Vite + TypeScript panel; API types generated from the backend's OpenAPI
  (`api:schema`, `api:types`); Vitest tests.
- `backend/migrations/` — Alembic (`test_migrations.py` round-trips upgrade/downgrade).
- `docker/` — entrypoint and the image smoke test used by CI's `image` job.

## Commands

| What | Command (cwd) |
|---|---|
| Backend full check | `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest` (`backend/`) |
| Reporter lint | `uv run ruff check ../reporter && uv run ruff format --check ../reporter` (`backend/`) |
| Panel check | `npm run typecheck && npm test && npm run build` (`frontend/`) |
| API sync | `npm run api:schema && npm run api:types` (`frontend/`) |
| Image smoke | `docker/smoke-test.sh` (repo root) |
| New migration | `uv run alembic revision -m "..."` (`backend/`), then write up **and** down |

## Conventions that are easy to miss

- Tests run on a real Postgres (testcontainers), are sync functions, and drive async code via helpers.
- Services never commit; the caller does.
- Every status/enum-like string belongs to a `StrEnum` in `domain/`.
- Everything environment-specific is a `BEACON_*` setting; `.env` is git-ignored; this is a public repo.
