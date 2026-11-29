---
paths:
  - "backend/**/*.py"
---

# Async, FastAPI and SQLAlchemy Rules

Everything in `backend/` is async: FastAPI + SQLAlchemy 2 `AsyncSession` + asyncpg. The failure modes
below are silent (no exception, wrong behaviour under load), so they are rules, not suggestions.

## Event loop

- No blocking call inside `async def`: `time.sleep`, `requests`, sync file/network I/O, `subprocess.run`,
  CPU-heavy loops, `hashlib.scrypt`/`pbkdf2_hmac` on the request path. Use `await asyncio.sleep`,
  `httpx.AsyncClient` or `asyncio.to_thread(...)` (the login route runs scrypt that way, see
  `api/auth.py`). (`ruff ASYNC` catches the obvious ones.)
- A sync `def` endpoint runs in a threadpool; an `async def` endpoint runs on the loop. Pick `async def`
  only if everything awaited inside is truly async.
- Use `asyncio.TaskGroup` (3.11+) for related concurrent work: if one fails, siblings are cancelled and
  the errors surface together. `asyncio.gather` only when you explicitly want `return_exceptions=True`.
- Never fire-and-forget `asyncio.create_task(...)` without keeping a reference (the loop holds only a
  weak one) and a done-callback / owner that logs its exception. Prefer a `TaskGroup` or the worker's
  job queue.
- Every network or lock wait has a deadline: `async with asyncio.timeout(seconds):` (3.11+) or the
  client's own timeout. No unbounded `await` on external systems.
- Bound concurrency with `asyncio.Semaphore` or a queue with `maxsize`; unbounded `gather` over user
  data is a DoS and an out-of-connections bug.

## Cancellation

- `asyncio.CancelledError` is a `BaseException` and must propagate. Do not catch it without
  re-raising; `except Exception` does not swallow it, `except BaseException` and bare `except:` do.
- Cleanup goes in `finally` (or `async with`) and must itself be quick; shield (`asyncio.shield`) only
  for a short, essential commit/ack, and say why in a comment.
- Shutdown: stop accepting work → cancel tasks → await them → close pools (see `worker/main.py`).
  Anything long-running checks a stop `Event` between units of work.
- Async generators that hold a resource (SSE streams, DB cursors) are closed in `finally`; do not
  `yield` inside a `TaskGroup`/`timeout` scope (PEP 789).

## SQLAlchemy sessions and transactions

- One `AsyncSession` per request/unit of work, created by a dependency or `async with
  session_factory()`, never shared across tasks or stored on a long-lived object (it is not
  concurrency-safe). Concurrent tasks each open their own session.
- **The caller owns the transaction** (an HTTP route, a worker job handler, the AI executor): it
  commits once at the end, so the change, its audit row and its notification commit together or not
  at all. Service functions (`projects.py`, `board/service.py`, ...) take a session, `flush()` when
  they need a generated id, and **never commit**. A new service function that commits is a bug,
  except where an external call (an HTTP write to the KB, a model call) must not sit inside the
  transaction: `kb.writer.write_project` and `ai.summaries.summarize` do that, and each says so in
  its docstring.
- Keep transactions short: no HTTP calls, LLM calls, `sleep` or file I/O between `BEGIN` and `COMMIT`.
  Do the slow work first, then open the transaction to record the result.
- `expire_on_commit=False` is set deliberately; never rely on lazy loading in async code. Load what you
  need with `selectinload`/`joinedload` or a purpose-built `select(...)`; an accidental lazy load
  raises `MissingGreenlet`.
- Queries are SQLAlchemy 2 style (`select()`, `session.execute`, `scalars()`); no `session.query`.
  Bind parameters always; `text()` only with `:params`, never f-strings.
- List endpoints and job scans are paginated/bounded (`.limit()`), ordered deterministically (add a
  unique tiebreaker to `ORDER BY`), and index-backed. Check for N+1: a loop that awaits a query per
  row is a bug.
- Concurrency-sensitive updates (claim a job, take a lease, allocate a number) are one atomic
  statement (`UPDATE ... WHERE state = ... RETURNING`, `INSERT ... ON CONFLICT`,
  `SELECT ... FOR UPDATE SKIP LOCKED`) — never read-then-write in Python.
- Idempotency: anything retried (hook events, job handlers, enrollment) has a natural key and a unique
  constraint so a replay is a no-op.
- LISTEN/NOTIFY payloads stay small (8 kB limit): send ids, not bodies; listeners reconnect and
  resync after a drop (notifications are not durable).

## FastAPI

- Dependencies via `Annotated[T, Depends(...)]` aliases (`Db`, `SettingsDep` in `api/deps.py`); shared
  objects live on `app.state` (set in `create_app`) and are reached through a dependency, never a
  module-level singleton. Tests override dependencies, not monkeypatch globals.
- Every endpoint declares `response_model` (or a return annotation) and a typed request body; never
  return ORM objects or `dict[str, Any]`. Request models set explicit `max_length`/`ge`/`le`, and
  `extra="forbid"` when Beacon owns the shape (panel, MCP); a payload produced by another tool
  (hook events) tolerates unknown fields. Responses never include secrets or hashes.
- Authentication is a dependency on the router (`APIRouter(dependencies=[...])`), so a new endpoint
  is protected by default; public endpoints are the explicit, tested exception.
- Domain errors → HTTP through registered exception handlers; endpoints do not build `HTTPException`
  for business rules. Unknown `/api/*` stays a real 404 (`spa.py`).
- Lifespan (`@asynccontextmanager`) owns startup/shutdown of engine, clients, background tasks.
- Streaming (SSE): bounded per-client queue, drop/close slow consumers, heartbeat, clean exit on
  disconnect.
- After changing an API model: `npm run api:schema && npm run api:types` in `frontend/`.

## Pydantic v2

- New request models: `model_config = ConfigDict(extra="forbid")`, so a misspelt field is a 422
  instead of being silently dropped (the exception is a payload from another tool, see FastAPI
  above). Add `frozen=True` when the object is passed on after validation.
- `Field(min_length=..., max_length=..., pattern=...)` instead of hand-rolled checks;
  `field_validator`/`model_validator(mode="after")` for cross-field rules; `Annotated` aliases for
  reused constraints.
- Secrets are `SecretStr`; read with `.get_secret_value()` at the last moment, never log or `repr`.
- Settings (`pydantic-settings`): everything from `BEACON_*` env; fail closed — a missing/blank secret
  disables the feature, it never falls back to a default credential.
- LLM output and session text are untrusted: parse into a Pydantic model with strict validation and a
  size cap before use; a validation failure is a normal, handled result.
