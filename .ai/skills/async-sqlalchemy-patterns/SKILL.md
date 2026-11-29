---
name: async-sqlalchemy-patterns
description: >
  Use when writing or reviewing async Python that touches the database, concurrency, background
  jobs, streaming or cancellation: sessions/transactions, claim/lease queries, retries, TaskGroup,
  timeouts, LISTEN/NOTIFY, SSE, worker shutdown. Gives copy-ready patterns for the races and
  silent-failure modes of asyncio + SQLAlchemy 2 + asyncpg.
---

# async-sqlalchemy-patterns

Rules: `.ai/rules/python-async.md`. Patterns below are the "how".

## 1. Caller owns the transaction

```python
# route
@router.post("/tasks", status_code=201)
async def create(body: TaskCreate, db: Db, who: HumanPrincipal) -> TaskOut:
    task = await board.create_task(db, who, body)   # service: no commit
    await db.commit()                                # the only commit
    return TaskOut.model_validate(task, from_attributes=True)
```

Slow work (HTTP/LLM) happens **before** the transaction opens; then one short transaction records the
result. Never hold a transaction (or a row lock) across an `await` on the network.

## 2. Atomic claim instead of read-then-write

```python
# claim one due job; other workers skip locked rows
stmt = (
    select(Job)
    .where(Job.state == "queued", Job.run_at <= now)
    .order_by(Job.run_at, Job.job_id)      # deterministic tiebreaker
    .limit(1)
    .with_for_update(skip_locked=True)
)
job = (await db.execute(stmt)).scalar_one_or_none()
```

Or one statement: `UPDATE ... SET state='running', locked_by=:w WHERE job_id = (SELECT ... FOR UPDATE
SKIP LOCKED LIMIT 1) RETURNING *`. Lease/uniqueness invariants belong in the database (partial unique
index) *and* are handled in code by catching `IntegrityError` → `Conflict`.

## 3. Idempotent write (replays are no-ops)

```python
stmt = (
    pg_insert(Event).values(event_id=eid, ...)
    .on_conflict_do_nothing(index_elements=[Event.event_id])
    .returning(Event.event_id)
)
inserted = (await db.execute(stmt)).scalar_one_or_none() is not None
```

## 4. Structured concurrency with a deadline and bounded fan-out

```python
async def fetch_all(urls: Sequence[str]) -> list[Page]:
    sem = asyncio.Semaphore(8)
    async def one(u: str) -> Page:
        async with sem:
            return await client.get_page(u)
    async with asyncio.timeout(30):
        async with asyncio.TaskGroup() as tg:
            tasks = [tg.create_task(one(u)) for u in urls]
    return [t.result() for t in tasks]
```

Errors arrive as an `ExceptionGroup` — handle with `except* SomeError`. Each task that needs the DB
opens **its own** session.

## 5. Cancellation-safe loop and shutdown

```python
async def run(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await process_one()
        except asyncio.CancelledError:
            raise                                   # never swallow
        except Exception:
            log.exception("job loop error")        # boundary: log and keep serving
            await _sleep_or_stop(stop, backoff.next())
```

`_sleep_or_stop` = `with suppress(TimeoutError): await asyncio.wait_for(stop.wait(), delay)`.
Shutdown order: set `stop` → cancel/await tasks → finish in-flight commit → `engine.dispose()`.

## 6. Retry with jitter (one shared helper)

```python
delay = min(cap, base * 2**attempt) * random.uniform(0.5, 1.0)   # not for secrets; jitter only
```
Retry only idempotent operations and only on transient errors (connection reset, 429/5xx), never on
4xx validation errors. Always bounded by attempts *and* total time.

## 7. LISTEN/NOTIFY and SSE

- Payload = ids, < 8 kB. Notify **inside** the transaction (delivered on commit).
- The listener owns a dedicated connection; on any error it reconnects with backoff and tells
  subscribers to **resync** (notifications sent while down are lost).
- Per-client queue with `maxsize`; if full, close that client (it reconnects and refetches) instead of
  growing memory. Heartbeat comments keep proxies from closing idle streams. `finally:` unregisters.

## 8. Avoiding lazy-load and N+1

```python
stmt = select(Task).options(selectinload(Task.assignments)).where(Task.project_id == pid).limit(100)
```
One query per collection, not per row. For counts per parent use a grouped subquery/`func.count` join.

## 9. Testing async code here

Tests are sync; drive coroutines through the helpers (`in_db(settings, fn)`, `asyncio.run(go())`) or
`TestClient`. Race tests: `await asyncio.gather(*(op() for _ in range(N)))`, each with its own session,
then assert the invariant in a fresh session.

## Debug checklist for "works locally, hangs/flaky in prod"

1. Blocking call on the loop? (`asyncio` debug mode: `PYTHONASYNCIODEBUG=1` logs slow callbacks.)
2. Connection pool exhausted by un-closed sessions or by transactions held across slow awaits?
3. Swallowed `CancelledError` / orphan task with unlogged exception?
4. Missing timeout on an external call?
5. Read-then-write race that needs an atomic statement or a unique index?
