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

> **Status: pre-release (v2.0 in development).** On `main`: aggregation (machines report Claude
> Code hook events; the panel shows every session live, with staleness, alerts and acknowledgement,
> behind a password, and adds a machine with one command), the task board, the agent ledger, the
> knowledge-base link, the AI chat with actions and the machine agent (off by default). Not built
> yet: notifications and adapters, and packaged deployment. See [`docs/roadmap.md`](docs/roadmap.md).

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
`BEACON_URL` points at this server. Each event carries one line of text (the command, the file
path, the notification; see [what each hook says](reporter/README.md#what-each-hook-says)). Beacon
redacts credential-shaped text in it, in transcript turns and in the tmux capture before storing
it: the board, the live stream, the AI chat and the digests see `[withheld: possible secret]` in
its place. Events stored before that (by an older Beacon, or before a scanner rule existed) are
redacted by a job you run by hand, as often as you like:
`docker compose exec worker beacon-worker enqueue redact_stored_events`.
It works through sessions and events in batches of 200 rows (append `'{"batch_size": 500}'` to
change that, at most 1000), rewrites only rows whose text changes, and writes one audit row per
batch with its counts.

Behind a reverse proxy, set `BEACON_PUBLIC_URL` to the address the panel is opened at. Machines use
it in the install command, and the panel's POSTs are accepted only from that origin or from the
request's own `Host`: a proxy that rewrites `Host` makes every panel POST (login included) fail with
403 until it is set.

Coding agents can call Beacon's MCP tools at `/mcp` (Streamable HTTP, JSON responses). It is on by
default and every call needs an enrolled machine's token, optionally narrowed to one of that
machine's sessions (`X-Beacon-Session` header or a `session_id` tool argument); requests carrying an
`Origin` header (browsers) are refused. `BEACON_MCP_ENABLED=false` turns it off, and `/mcp` is then a
plain 404. How to add it to Claude Code: [`reporter/README.md`](reporter/README.md#beacons-mcp-server).

A live session that has not reported for `BEACON_STALE_AFTER_SECONDS` (900) is shown as **stale**.
That is the server default; a project can set its own threshold, between 60 s and 7 days (604800 s),
for example a longer one for sessions that run long silent builds. `null` goes back to the default,
which `/api/health` shows as `stale_after_seconds`:

```bash
curl -X PATCH http://localhost:8000/api/projects/<slug> -b <cookie-jar> \
  -H 'Content-Type: application/json' -d '{"stale_after_seconds": 3600}'
```

### The task board

**Tasks** in the panel queues work and leases each task to one running session. Out of the box
nothing reaches a session: the board only records who is working on what. Two server switches, both
off by default, each matched by a switch on the machine (`~/.beacon/env`), turn on the rest:

| Server (`.env`) | Machine (`~/.beacon/env`) | What it does |
|---|---|---|
| `BEACON_DIRECTIVES_ENABLED=true` | `BEACON_DIRECTIVES=1` | Assigning a task sends its brief to the session at its next `SessionStart` or `Stop`; taking a delivered task back tells the session at its next prompt. |
| `BEACON_PERMISSIONS_ENABLED=true` | `BEACON_PERMISSIONS=1` | While a session holds a task, its permission prompts for the task's *permitted tools* (exact names) are allowed for a short time: 30 min from the assignment (`BEACON_TOOL_GRANT_TTL_SECONDS`), or up to 10 min when you click **Allow** (`BEACON_PERMISSION_ANSWER_TTL_SECONDS`). |

A session reports back with the MCP tool `task_report` (`done` lands in **review** for you to
judge). The worker takes a task back from a session that ended or stayed quiet for its project's
staleness threshold (see above; checked every `BEACON_LEASE_SWEEP_INTERVAL_SECONDS`), and a brief
nobody picked up within `BEACON_DIRECTIVE_TTL_SECONDS` is refunded. Design and safety notes:
[`docs/board.md`](docs/board.md).

### The agent ledger

Each project has an append-only **ledger** where agents of any vendor leave findings, proposed
decisions, open questions and handoffs, and read a short digest of what others left. Agents write
with `~/.beacon/beacon-log.sh` (installed with the reporter, see
[`reporter/README.md`](reporter/README.md)) or the MCP tools `ledger_append`, `ledger_digest` and
`ledger_search`; both need the session's Beacon id and write only to that session's project. An
agent's decision stays a proposal until you accept it under **Review** in the panel. Text that
looks like a secret is refused before it is stored.

| Setting (`.env`) | Default | What it does |
|---|---|---|
| `BEACON_LEDGER_DIGEST_ENABLED` | `false` | Put the digest in the `SessionStart` hook answer (machines that opted into hook output). |
| `BEACON_LEDGER_NUDGE_ENABLED` | `false` | Remind a session once, at `Stop`, that it can log what it found... |
| `BEACON_LEDGER_NUDGE_MIN_EVENTS` | `20` | ...after this many events with no entry. |
| `BEACON_LEDGER_APPEND_PER_MIN` | `30` | Appends a minute per session before `429`. |
| `BEACON_LEDGER_STATUS_TTL_DAYS` | `7` | Status entries older than this leave the digest. |
| `BEACON_LEDGER_EPHEMERAL_RETENTION_DAYS` | `30` | Status entries are deleted after this. |
| `BEACON_LEDGER_CHECKPOINT_EVERY` | `200` | New entries before the worker writes a checkpoint (also daily when anything changed). |

On a machine, `BEACON_LOG_TIMEOUT` (seconds, default 10) bounds each `beacon-log` request. Design
and safety notes: [`docs/ledger.md`](docs/ledger.md).

### Optional: knowledge base

Beacon can link each project to a space in a markdown knowledge base: a
[SilverBullet](https://silverbullet.md) server (its `/.fs` API) or a plain folder of `.md` files.
It reads the project's ADRs and canonical pages, writes a digest and daily logs of the ledger into
the project's `80-Agents/` folder, and creates an ADR page when you accept a decision. It never
overwrites a page someone else edited: it stops and asks in the project's **KB** tab. Everything is
off until `BEACON_KB_URL` is set, and Beacon writes nothing until `BEACON_KB_WRITE_URL` is set too.

| Setting (`.env`) | Default | What it does |
|---|---|---|
| `BEACON_KB_URL` | unset (off) | Where Beacon lists and reads pages: `http://kb.example:3000/.fs` or `file:///kb`. |
| `BEACON_KB_WRITE_URL` | unset (read-only) | Where it writes (normally the same as `BEACON_KB_URL`). |
| `BEACON_KB_BROWSE_URL` | unset | The KB's web UI, so the panel can link to pages (`https://kb.example`). |
| `BEACON_KB_SEARCH_URL` | unset | A semantic search API (`GET /search?q=&n=`); offers agents the MCP tool `kb_search`. |
| `BEACON_KB_SEARCH_TOKEN` | unset | Its bearer token. |
| `BEACON_KB_POINTERS_ENABLED` | `false` | Add "Project knowledge" (accepted ADRs, canonical pages) to the `SessionStart` hook answer. |
| `TZ` | `UTC` | Where a daily log's day starts and ends. |

Then set a project's **KB path** (for example `projects/demo`) on its Overview tab; **Check** shows
what the KB has there first. A folder KB has to be mounted into both the `app` and the `worker`
containers at the path the URL names, for example in a `compose.override.yaml`:

```yaml
services:
  app:
    volumes: ["/srv/notes:/kb"]
  worker:
    volumes: ["/srv/notes:/kb"]
```

with `BEACON_KB_URL=file:///kb` and `BEACON_KB_WRITE_URL=file:///kb`. The **Settings** page shows
how the last poll went. Design and safety notes: [`docs/kb.md`](docs/kb.md).

### Optional: AI chat

With an OpenAI-compatible model endpoint (LiteLLM, llama.cpp, Ollama, vLLM or a hosted API), the
**Chat** page answers questions about your sessions, tasks and ledger, and proposes changes
(create or assign a task, acknowledge an alert, answer a permission request) that run only under the
per-action policy you set in **Settings → Actions**: `auto`, `confirm` (a card with Approve /
Reject; the default) or `deny`. Starting a session, sending input to one and answering a permission
prompt can never be `auto`: they always wait for your click.
Text that sessions wrote is treated as data, never as instructions, and a turn that read any of it
never runs anything without your click. Without `BEACON_AI_BASE_URL` nothing changes: every other
feature works, and the chat page says AI is off.

| Setting (`.env`) | Default | What it does |
|---|---|---|
| `BEACON_AI_BASE_URL` | unset (off) | The endpoint, ending in `/v1`: `http://llm.example:4000/v1`. |
| `BEACON_AI_API_KEY` | unset | Its key, if it needs one. Never shown in the panel or logged. |
| `BEACON_AI_MODEL` | required with the URL | The chat model. Never an "abliterated" (refusal-removed) model. |
| `BEACON_AI_MODELS` | unset | More models offered in each conversation's model switch (comma-separated). |
| `BEACON_AI_FAST_MODEL` | `BEACON_AI_MODEL` | Alert one-liners and summaries of old chat messages. |
| `BEACON_AI_EMBED_MODEL` | unset (full-text only) | Embeddings for `search_history`. **Must return 1024 dimensions** (below). |
| `BEACON_AI_EMBED_QUERY_PREFIX` | empty | An instruction some embedders want before search queries (never added to documents). |
| `BEACON_AI_CONTEXT_TOKENS` | `32768` | The chat model's context; history is trimmed and summarised to fit. |
| `BEACON_AI_FAST_CONTEXT_TOKENS` | `16384` | The fast model's context. |
| `BEACON_AI_PROPOSAL_TTL_SECONDS` | `86400` | How long a proposal waits for Approve / Reject. |
| `BEACON_AI_LEDGER_AUDIENCE` | `cloud` | Ledger entries the chat may read: `cloud` (shared only) or `lan` (also lan-only; only if every model behind the URL runs on your network). |

**Embeddings are 1024-dimensional.** Qwen3-Embedding-0.6B and bge-m3 return 1024 natively. Models
that can shorten their output (OpenAI's `text-embedding-3-*` and others) need `dimensions: 1024`
sent with each request: set it in your proxy's entry for the model name you give Beacon. A model
with a fixed other size does not work; Beacon refuses its vectors with a clear error and keeps
searching by full text. For Qwen3-Embedding, set the query prefix too, for example
`BEACON_AI_EMBED_QUERY_PREFIX="Instruct: Given a question about past coding-agent work, retrieve
passages that answer it\nQuery: "`.

To try the chat without a model, run the fake server the tests use (from `backend/`):
`uv run python -m tests.fakes.openai_server --port 9999` and set
`BEACON_AI_BASE_URL=http://localhost:9999/v1`, `BEACON_AI_MODEL=fake`. Design and safety notes:
[`docs/ai.md`](docs/ai.md).

### Optional: machine agent

`beacon-agent` ([`agent/`](agent/README.md)) runs on a connected machine, opens one outbound
WebSocket to Beacon and, when Beacon asks, lists, starts, feeds and stops Claude Code sessions there
(headless with `claude -p`, or interactive in tmux). It is off three times over: Beacon's
`BEACON_AGENT_ENABLED`, each machine's own agent switch (`PATCH /api/machines/{id}/agent`, panel
login only, audited) and the agent's `allowed_roots` on the machine must all allow it. The agent
checks every action again on the machine (allowed directories, the tool rules its own
`allowed_tools` lists, a concurrency limit, three permission modes, only sessions it started, never
typing into an open Claude Code dialog) and runs nothing through a shell. In this release actions are sent
by the operator with `docker compose exec app beacon-agent-dispatch <machine> <kind> '<json>'`;
the panel and the chat are not wired to it yet. Design, protocol and safety notes:
[`docs/agent.md`](docs/agent.md).

| Setting (`.env`) | Default | What it does |
|---|---|---|
| `BEACON_AGENT_ENABLED` | `false` | Accept machine agents at all. Off: every agent is refused and nothing is dispatched. |
| `BEACON_AGENT_ACTION_TTL_SECONDS` | `60` | How long a start, send or stop may wait to be delivered and acknowledged; it is never run later. |
| `BEACON_AGENT_LIST_TTL_SECONDS` | `15` | The same for `list_sessions`. |

## Develop

| Part | Stack | Directory |
|---|---|---|
| Backend | Python 3.12, FastAPI, SQLAlchemy 2 (async), Alembic, Postgres + pgvector | `backend/` |
| Panel | React, TypeScript, Vite, Vitest | `frontend/` |
| Machine agent | Python 3.11+, `websockets` only | `agent/` |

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
cd backend  && uv run ruff check ../reporter && uv run ruff format --check ../reporter
cd agent    && uv sync --python 3.11 && uv run ruff check . && uv run ruff format --check . \
            && uv run mypy && uv run pytest
cd frontend && npm run lint && npm run typecheck && npm test && npm run build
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
    domain/        plain-Python rules: hook -> status, stale, alerting, git remotes, agent vocabulary
    auth/principals.py  who a request is from (human, machine, session)
    audit.py       the append-only audit log
    projects.py    projects, their repositories, lifecycle listeners
    board/         tasks, leases, briefs (directives), tool grants, lease sweep, task_report
    hookout/       what Beacon answers a hook: composer, renderers, contributors
    worker/        the background worker: jobs queue, registry, built-in jobs
    mcp/           the /mcp endpoint: auth wrapper, tool registry, tools
    ingest/        HMAC ingest tokens (compatible with the v1 reporter), hook text redaction
    auth/          password hashing, login cookie, login throttle
    machines.py    enrollment and per-machine tokens
    agents/        the machine agent's gateway (/api/agent/ws), presence, dispatch, CLI
    hub.py         in-process fan-out for live updates
    spa.py         serves the built panel with a client-side-routing fallback
    api/           HTTP routes
  migrations/      Alembic
  tests/
reporter/          the hook script machines run (stdlib only, Python 3.9+)
agent/             beacon-agent, the machine agent (its own Python project), protocol fixtures
frontend/          React panel
docker/            container entrypoint, image smoke test
compose.yaml       app, worker and Postgres
```

## License

[MIT](LICENSE)
