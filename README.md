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

> **Status: Phase 1 — aggregation.** Machines report Claude Code hook events; the panel shows
> every session live, with staleness, alerts and acknowledgement, behind a password, and adds a
> machine with one command.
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

Open `http://localhost:8000` and log in. Migrations run automatically when the `app` service
starts. A second service, `worker`, runs background jobs from the same image (`beacon-worker`);
it waits for the app and refuses to run against an older schema. `/api/health` shows when it was
last seen (`worker_seen_at`); `docker compose exec worker beacon-worker enqueue noop` checks it. A job
attempt is cancelled after `BEACON_JOB_TIMEOUT_SECONDS` (300) unless the job or its kind sets its own
limit (`enqueue ... --timeout 30`). Without a
password hash and secret key the panel stays locked (fail closed); without an ingest secret no
machine can report.

To connect a machine, open **Machines → Add machine** in the panel and run the command it shows
on that machine (needs `curl` and `python3`). See [`reporter/README.md`](reporter/README.md).
Machines wired to Beacon v1 with the shared `BEACON_INGEST_SECRET` report here unchanged once their
`BEACON_URL` points at this server.

Behind a reverse proxy, set `BEACON_PUBLIC_URL` if the address the panel is opened at is not the
one machines should use.

Coding agents can call Beacon's MCP tools at `/mcp` (Streamable HTTP, JSON responses). It is on by
default and every call needs an enrolled machine's token, optionally narrowed to one of that
machine's sessions (`X-Beacon-Session` header or a `session_id` tool argument); requests carrying an
`Origin` header (browsers) are refused. `BEACON_MCP_ENABLED=false` turns it off, and `/mcp` is then a
plain 404. How to add it to Claude Code: [`reporter/README.md`](reporter/README.md#beacons-mcp-server).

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
BEACON_DATABASE_URL=... uv run beacon-worker              # background jobs, in another shell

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
    models.py      ORM tables
    plugins.py     the modules that register contributors, jobs and tools
    domain/        plain-Python rules: hook -> status, stale, alerting, git remotes
    auth/principals.py  who a request is from (human, machine, session)
    audit.py       the append-only audit log
    projects.py    projects, their repositories, lifecycle listeners
    hookout/       what Beacon answers a hook: composer, renderers, contributors
    worker/        the background worker: jobs queue, registry, built-in jobs
    mcp/           the /mcp endpoint: auth wrapper, tool registry, tools
    ingest/        HMAC ingest tokens (compatible with the v1 reporter)
    auth/          password hashing, login cookie, login throttle
    machines.py    enrollment and per-machine tokens
    hub.py         in-process fan-out for live updates
    spa.py         serves the built panel with a client-side-routing fallback
    api/           HTTP routes
  migrations/      Alembic
  tests/
reporter/          the hook script machines run (stdlib only, Python 3.9+)
frontend/          React panel
docker/            container entrypoint, image smoke test
compose.yaml       app, worker and Postgres
```

## License

[MIT](LICENSE)
