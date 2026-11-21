# Beacon

**A control room for AI coding-agent sessions on your local network.**

Beacon sees every Claude Code session on every machine you connect, tells you the moment one needs
you (waiting for input, asking for a permission, errored, finished), and lets you manage them by
talking to an AI orchestrator in a chat on the Beacon page. The orchestrator answers questions about
your sessions and proposes actions — assign work, answer a permission prompt, start or stop a
session — which run according to a per-action policy (`auto` / `confirm` / `deny`, default
`confirm`).

The AI runs on any OpenAI-compatible endpoint (a local model behind LiteLLM, llama.cpp, Ollama, or
a hosted one). Without a model configured, everything except the chat still works.

> **Status: Phase 1 — aggregation (in progress).** Machines report Claude Code hook events; the
> panel shows every session live, with staleness, alerts and acknowledgement, behind a password.
> See [`docs/roadmap.md`](docs/roadmap.md).

## Run it

Requires Docker with Compose.

```bash
cp .env.example .env                           # set POSTGRES_PASSWORD, BEACON_SECRET_KEY,
                                               # BEACON_INGEST_SECRET (openssl rand -hex 32)
docker compose build
docker compose run --rm app beacon-hash-password   # paste into BEACON_PANEL_PASSWORD_HASH
docker compose up -d
curl http://localhost:8000/api/health
```

Open `http://localhost:8000` and log in. Migrations run automatically on start. Without a
password hash and secret key the panel stays locked (fail closed); without an ingest secret no
machine can report.

Machines report through the Claude Code hook reporter from Beacon v1 for now: point its
`BEACON_URL` at this server and give it the same `BEACON_INGEST_SECRET`. A one-line enrollment
command is coming later in Phase 1.

## Develop

| Part | Stack | Directory |
|---|---|---|
| Backend | Python 3.12, FastAPI, SQLAlchemy 2 (async), Alembic, Postgres + pgvector | `backend/` |
| Panel | React, TypeScript, Vite, Vitest | `frontend/` |

Tooling: [uv](https://docs.astral.sh/uv/) for Python, npm for the panel, Docker for the database
and the test containers.

```bash
# database for local development
docker compose up -d db

# backend — http://localhost:8000
cd backend
uv sync
BEACON_DATABASE_URL=postgresql+asyncpg://beacon:<password>@localhost:5432/beacon \
  uv run alembic upgrade head
BEACON_DATABASE_URL=... uv run uvicorn --factory beacon.main:create_app --reload

# panel — http://localhost:5173, proxies /api to the backend
cd frontend
npm install
npm run dev
```

> In development the `db` service has no published port; add `ports: ["5432:5432"]` under `db` in a
> `compose.override.yaml` (git-ignored by convention) to reach it from the host.

Checks (the same ones CI runs):

```bash
cd backend  && uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
cd frontend && npm run typecheck && npm test && npm run build
docker/smoke-test.sh        # the real image, in its own throwaway compose project
```

After changing an API model, regenerate the panel's types (CI fails if they are stale):

```bash
cd frontend && npm run api:schema && npm run api:types
```

Backend tests start a throwaway Postgres + pgvector container through
[testcontainers](https://testcontainers.com/), so Docker must be running.

## Layout

```
backend/
  src/beacon/
    main.py        app factory, lifespan, router wiring
    config.py      settings from BEACON_* environment variables
    db.py          async engine, session factory, declarative base, health ping
    models.py      ORM tables (sessions, events)
    domain/        plain-Python rules: hook -> status, stale, alerting
    ingest/        HMAC ingest tokens (compatible with the v1 reporter)
    auth/          password hashing, login cookie, login throttle
    hub.py         in-process fan-out for live updates
    spa.py         serves the built panel with a client-side-routing fallback
    api/           HTTP routes
  migrations/      Alembic
  tests/
frontend/          React panel
docker/            container entrypoint, image smoke test
compose.yaml       app + Postgres
```

## License

[MIT](LICENSE)
