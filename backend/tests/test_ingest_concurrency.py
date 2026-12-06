"""POST /events running truly concurrently with itself and with project changes.

The tests in test_events.py simulate a race by writing to the database from a
side thread in the middle of one request. Here the requests really overlap:
an async client talks to the ASGI app in-process, so every request gets its
own transaction on its own database connection.

To make the interleaving the same on every run, a test holds the ingest
requests at one well-defined point (just before they write the session row,
after they have read everything they need) and lets them go together, or
lets another request finish first. Nothing sleeps; the order is decided by
``asyncio`` events, and Postgres itself resolves what happens after that.
"""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.dml import Insert

from beacon.config import Settings
from beacon.main import create_app
from beacon.models import AgentSession
from tests.conftest import PASSWORD, auth_for, make_event

# Only reached when a test is stuck: every step below finishes in milliseconds.
TIMEOUT = 30
HEADER = {"X-Beacon-Hook-Output": "context"}
REMOTE_URL = "https://github.com/ex/demo.git"
REMOTE = "github.com/ex/demo"  # the same remote, normalised
SESSION_ID = "session-1"  # make_event's default


@dataclass
class Running:
    """A running app: an HTTP client for it and a way to look at the database."""

    client: httpx2.AsyncClient
    factory: async_sessionmaker[AsyncSession]

    async def fetch(self, sql: str, **params: Any) -> list[tuple[Any, ...]]:
        async with self.factory() as db:
            return [tuple(row) for row in (await db.execute(text(sql), params)).all()]

    async def project_of_session(self) -> str | None:
        rows = await self.fetch(
            "SELECT project_id FROM sessions WHERE session_id = :id", id=SESSION_ID
        )
        assert len(rows) == 1
        project_id: str | None = rows[0][0]
        return project_id


@asynccontextmanager
async def running_app(settings: Settings) -> AsyncIterator[Running]:
    app = create_app(settings)
    # httpx's ASGI transport does not run the app's lifespan (the TestClient
    # does), and the lifespan is what creates the database engine.
    async with app.router.lifespan_context(app):
        # raise_app_exceptions=False: a request that crashes is answered with
        # a 500 the test can assert on, instead of an exception in the test.
        transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as client:
            yield Running(client, app.state.session_factory)


def run(settings: Settings, scenario: Callable[[Running], Awaitable[None]]) -> None:
    """Run ``scenario`` against a fresh app. A sync test calling ``asyncio.run``
    is how the other async tests here work too (there is no async plugin)."""

    async def go() -> None:
        async with running_app(settings) as app:
            await asyncio.wait_for(scenario(app), TIMEOUT)

    asyncio.run(go())


class UpsertGate:
    """Holds ingest requests just before they write their session row, until
    ``release()``.

    By then a request has already read what it needs (who owns the session),
    so what it holds is a view of the database that others can still change.
    ``parties`` is how many requests are expected to arrive at the gate.
    """

    def __init__(self, parties: int) -> None:
        self._parties = parties
        self._arrived = 0
        self._all_arrived = asyncio.Event()
        self._released = asyncio.Event()

    async def hold(self) -> None:
        self._arrived += 1
        if self._arrived == self._parties:
            self._all_arrived.set()
        await self._released.wait()

    def release(self) -> None:
        self._released.set()

    async def wait_until_held(self, requests: Sequence["asyncio.Task[httpx2.Response]"]) -> None:
        """Wait until every expected request is at the gate. A request that
        ends instead (an error before the gate) fails the test right away,
        not after the timeout."""
        arrived = asyncio.ensure_future(self._all_arrived.wait())
        await asyncio.wait({arrived, *requests}, return_when=asyncio.FIRST_COMPLETED)
        if not arrived.done():
            arrived.cancel()
            statuses = [task.result().status_code for task in requests if task.done()]
            raise AssertionError(f"a request ended before the session upsert: {statuses}")


def hold_session_upserts(monkeypatch: pytest.MonkeyPatch, parties: int) -> UpsertGate:
    """Make every INSERT into ``sessions`` (the ingest upsert) wait at a gate.

    The statement is recognised by what it is, not by the code around it, so
    the gate stays just before the write wherever ingest resolves the project.
    Both ``execute`` and ``scalar`` are wrapped: ingest may use either.
    """
    gate = UpsertGate(parties)

    def holding(real: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        async def wrapper(self: AsyncSession, statement: Any, *args: Any, **kwargs: Any) -> Any:
            # By table name: the ORM hands over an annotated copy of the
            # table, so comparing with AgentSession.__table__ would fail.
            if isinstance(statement, Insert) and statement.table.name == AgentSession.__tablename__:
                await gate.hold()
            return await real(self, statement, *args, **kwargs)

        return wrapper

    for name in ("execute", "scalar"):
        monkeypatch.setattr(AsyncSession, name, holding(getattr(AsyncSession, name)))
    return gate


async def login(app: Running) -> None:
    response = await app.client.post("/api/auth/login", json={"password": PASSWORD})
    assert response.status_code == 204, response.text


async def post_event(app: Running, event: dict[str, Any], **headers: str) -> httpx2.Response:
    return await app.client.post("/events", json=event, headers={**auth_for(event), **headers})


async def create_project(app: Running) -> str:
    response = await app.client.post("/api/projects", json={"slug": "demo", "name": "Demo"})
    assert response.status_code == 201, response.text
    project_id: str = response.json()["project_id"]
    return project_id


async def map_repo(app: Running) -> None:
    response = await app.client.post("/api/projects/demo/repos", json={"remote_url": REMOTE_URL})
    assert response.status_code == 200, response.text


async def unmap_repo(app: Running) -> None:
    response = await app.client.delete("/api/projects/demo/repos", params={"remote": REMOTE_URL})
    assert response.status_code == 200, response.text


async def delete_project(app: Running) -> None:
    response = await app.client.delete("/api/projects/demo", params={"confirm": "demo"})
    assert response.status_code == 204, response.text


# 1. Two machines, the first event of one session ----------------------------


def test_two_machines_posting_the_first_event_of_a_session_one_wins(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(app: Running) -> None:
        # Everything that differs between the machines is told apart in the
        # stored row: status (from the hook), cwd and message. The timestamp
        # is the same, so whichever machine loses is not stopped by the
        # "older event" rule, only by the ownership rule.
        timestamp = datetime.now(UTC).isoformat()
        events = {
            "alpha": make_event(
                machine="alpha",
                hook_event_name="UserPromptSubmit",
                status="working",
                cwd="/home/alpha/repo",
                message="from alpha",
                timestamp=timestamp,
            ),
            "beta": make_event(
                machine="beta",
                hook_event_name="Stop",
                status="idle",
                cwd="/home/beta/repo",
                message="from beta",
                timestamp=timestamp,
            ),
        }
        expected_status = {"alpha": "working", "beta": "idle"}

        # Both requests read "no such session yet" and are then held until
        # both have, so neither can see the other's row at its owner check.
        gate = hold_session_upserts(monkeypatch, parties=2)
        tasks = {name: asyncio.create_task(post_event(app, e)) for name, e in events.items()}
        await gate.wait_until_held(list(tasks.values()))
        gate.release()
        responses = dict(zip(tasks, await asyncio.gather(*tasks.values()), strict=True))

        # Which machine wins is up to Postgres; that there is exactly one is not.
        won = [name for name, response in responses.items() if response.status_code == 204]
        lost = [name for name, response in responses.items() if response.status_code == 403]
        assert len(won) == 1 and len(lost) == 1, {n: r.status_code for n, r in responses.items()}
        winner = won[0]
        assert responses[lost[0]].json()["detail"] == "session belongs to another machine"

        # One session row, and it is entirely the winner's, nothing of the loser's.
        sessions = await app.fetch("SELECT machine, status, cwd, last_message FROM sessions")
        assert sessions == [
            (winner, expected_status[winner], f"/home/{winner}/repo", f"from {winner}")
        ]
        # Only the winner's event was stored.
        stored = await app.fetch("SELECT event_id, machine FROM events")
        assert stored == [(events[winner]["event_id"], winner)]

    run(settings, scenario)


# 2. The same event_id twice at once -----------------------------------------


@pytest.mark.parametrize("answered", [True, False], ids=["with an answer", "without an answer"])
def test_the_same_event_posted_twice_at_once_is_stored_once_and_answered_alike(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, answered: bool
) -> None:
    # The project notice is the contributor that gives SessionStart an answer.
    configured = settings.model_copy(update={"hook_project_notice": True})

    async def scenario(app: Running) -> None:
        event = make_event(hook_event_name="SessionStart", status="idle")
        headers = HEADER if answered else {}

        # Both requests are in the middle of their transaction with nothing
        # stored yet; the second one then has to notice that the first won.
        gate = hold_session_upserts(monkeypatch, parties=2)
        tasks = [asyncio.create_task(post_event(app, event, **headers)) for _ in range(2)]
        await gate.wait_until_held(tasks)
        gate.release()
        first, second = await asyncio.gather(*tasks)

        expected = 200 if answered else 204
        assert (first.status_code, second.status_code) == (expected, expected), (
            first.text,
            second.text,
        )
        # The answer the loser replays is byte-for-byte the winner's.
        assert first.content == second.content
        if answered:
            context = first.json()["hook_output"]["hookSpecificOutput"]["additionalContext"]
            assert f"'{SESSION_ID}'" in context

        [(events,)] = await app.fetch(
            "SELECT count(*) FROM events WHERE event_id = :id", id=event["event_id"]
        )
        [(outputs,)] = await app.fetch("SELECT count(*) FROM hook_outputs")
        [(sessions,)] = await app.fetch("SELECT count(*) FROM sessions")
        assert (events, outputs, sessions) == (1, 1 if answered else 0, 1)

    run(configured, scenario)


# 3. Ingest racing a change to the project's repositories --------------------


async def ingest_while(
    app: Running, monkeypatch: pytest.MonkeyPatch, change: Callable[[], Awaitable[None]]
) -> httpx2.Response:
    """POST an event from the repo, held just before its session write, while
    ``change`` runs to completion (its own request, its own transaction);
    then let the event go on. Returns the answer to the event."""
    gate = hold_session_upserts(monkeypatch, parties=1)
    ingest = asyncio.create_task(post_event(app, make_event(git_remote=REMOTE_URL)))
    await gate.wait_until_held([ingest])
    await change()
    gate.release()
    return await ingest


async def ingest_first_event(app: Running) -> None:
    """An earlier event of the session, so that it is a known one by the time
    the event under test arrives. The repo must be mapped for it to be kept."""
    first = await post_event(app, make_event(git_remote=REMOTE_URL))
    assert first.status_code == 204, first.text
    assert await app.fetch("SELECT count(*) FROM sessions") == [(1,)]


KNOWN_SESSION = pytest.mark.parametrize(
    "known_session", [False, True], ids=["new session", "known session"]
)


@KNOWN_SESSION
def test_a_repo_added_while_an_event_is_in_flight_still_reaches_the_session(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, known_session: bool
) -> None:
    async def scenario(app: Running) -> None:
        await login(app)
        project_id = await create_project(app)
        if known_session:
            # A session whose repo was let go: it exists, in no project.
            await map_repo(app)
            await ingest_first_event(app)
            await unmap_repo(app)
            assert await app.project_of_session() is None

        response = await ingest_while(app, monkeypatch, lambda: map_repo(app))

        assert response.status_code == 204, response.text
        assert await app.project_of_session() == project_id

    run(settings, scenario)


@KNOWN_SESSION
def test_a_repo_removed_while_an_event_is_in_flight_does_not_keep_the_session(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, known_session: bool
) -> None:
    async def scenario(app: Running) -> None:
        await login(app)
        project_id = await create_project(app)
        await map_repo(app)
        if known_session:
            await ingest_first_event(app)
            assert await app.project_of_session() == project_id

        response = await ingest_while(app, monkeypatch, lambda: unmap_repo(app))

        assert response.status_code == 204, response.text
        assert await app.fetch("SELECT count(*) FROM project_repos") == [(0,)]
        if known_session:
            # Still updated, but it belongs to no project any more.
            assert await app.project_of_session() is None
        else:
            # By the time the event was written the repo had no project: the
            # first event of a session of no project is not stored.
            assert await app.fetch("SELECT count(*) FROM sessions") == [(0,)]
            assert await app.fetch("SELECT count(*) FROM events") == [(0,)]
        # Either way the repo is offered to a project again. A known session's
        # earlier event was counted when the repo was removed, the in-flight one after.
        assert await app.fetch("SELECT remote_url_normalized, event_count FROM seen_remotes") == [
            (REMOTE, 2 if known_session else 1)
        ]

    run(settings, scenario)


@KNOWN_SESSION
def test_a_project_deleted_while_an_event_is_in_flight_is_not_a_server_error(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, known_session: bool
) -> None:
    async def scenario(app: Running) -> None:
        await login(app)
        project_id = await create_project(app)
        await map_repo(app)
        if known_session:
            await ingest_first_event(app)
            assert await app.project_of_session() == project_id

        response = await ingest_while(app, monkeypatch, lambda: delete_project(app))

        # Not a 500 from the foreign key on sessions.project_id: the event is
        # stored if its session exists, and the session simply belongs to no
        # project any more. A new session of no project is not stored.
        assert response.status_code == 204, response.text
        assert await app.fetch("SELECT count(*) FROM projects") == [(0,)]
        if known_session:
            assert await app.project_of_session() is None
            assert await app.fetch("SELECT count(*) FROM events") == [(2,)]
        else:
            assert await app.fetch("SELECT count(*) FROM sessions") == [(0,)]
            assert await app.fetch("SELECT count(*) FROM events") == [(0,)]

    run(settings, scenario)


# 4. Two turns of one session at once -----------------------------------------


def test_two_turns_of_a_session_at_once_leave_the_newer_one_whole(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(app: Running) -> None:
        now = datetime.now(UTC)
        first = await post_event(app, make_event(message="first prompt", timestamp=now.isoformat()))
        assert first.status_code == 204, first.text
        older = make_event(
            message="second prompt", timestamp=(now + timedelta(seconds=1)).isoformat()
        )
        newer = make_event(
            hook_event_name="Stop",
            status="idle",
            message="the answer",
            timestamp=(now + timedelta(seconds=2)).isoformat(),
        )

        # Both read the session with only the first prompt, then write at
        # once: whichever Postgres lets through first, the newer turn wins.
        gate = hold_session_upserts(monkeypatch, parties=2)
        tasks = [asyncio.create_task(post_event(app, e)) for e in (older, newer)]
        await gate.wait_until_held(tasks)
        gate.release()
        responses = await asyncio.gather(*tasks)

        assert [r.status_code for r in responses] == [204, 204], [r.text for r in responses]
        # The three columns come from one event, never a mix of the two.
        [(kind, message, at)] = await app.fetch(
            "SELECT last_turn_kind, last_turn_message, last_turn_at FROM sessions"
        )
        assert (kind, message, at) == ("finished", "the answer", now + timedelta(seconds=2))

    run(settings, scenario)


# 5. First events of a session that belongs to no project, at once ------------


def test_first_events_of_a_session_of_no_project_at_once_store_nothing_and_all_count(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(app: Running) -> None:
        # Nobody owns the repo. Two different events of one new session reach
        # the session write together: both find nothing to create, neither fails.
        events = [make_event(git_remote=REMOTE_URL) for _ in range(2)]
        gate = hold_session_upserts(monkeypatch, parties=2)
        tasks = [asyncio.create_task(post_event(app, e)) for e in events]
        await gate.wait_until_held(tasks)
        gate.release()
        responses = await asyncio.gather(*tasks)

        assert [r.status_code for r in responses] == [204, 204], [r.text for r in responses]
        assert await app.fetch("SELECT count(*) FROM sessions") == [(0,)]
        assert await app.fetch("SELECT count(*) FROM events") == [(0,)]
        # Both upserts of the repo's row ran at once, and neither overwrote the other.
        assert await app.fetch("SELECT remote_url_normalized, event_count FROM seen_remotes") == [
            (REMOTE, 2)
        ]

    run(settings, scenario)
