"""Cross-process live updates (realtime/bus.py) on a real Postgres.

Each test runs a real ``Listener`` and publishes from a *separate* engine,
as the worker or another API replica would.
"""

import asyncio
import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from beacon import projects
from beacon.auth.principals import Principal
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.hub import Hub, Message
from beacon.realtime.bus import (
    MAX_PAYLOAD_BYTES,
    Listener,
    asyncpg_dsn,
    encode,
    notify,
    rehydrators,
)
from tests.ai_helpers import execute
from tests.conftest import post_event

REMOTE = "github.com/example/demo"


@dataclass
class Bench:
    listener: Listener
    queue: asyncio.Queue[Message]
    publisher: async_sessionmaker[AsyncSession]

    async def next(self, wait: float = 3) -> Message:
        return await asyncio.wait_for(self.queue.get(), wait)


@asynccontextmanager
async def bench(settings: Settings) -> AsyncGenerator[Bench]:
    hub = Hub()
    listener_engine = create_engine(settings.database_url)
    publisher_engine = create_engine(settings.database_url)
    listener = Listener(
        settings.database_url,
        hub,
        create_session_factory(listener_engine),
        settings,
        check_seconds=0.5,
    )
    task = asyncio.create_task(listener.run())
    try:
        await asyncio.wait_for(listener.connected.wait(), timeout=5)
        with hub.subscribe() as queue:
            yield Bench(listener, queue, create_session_factory(publisher_engine))
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await listener_engine.dispose()
        await publisher_engine.dispose()


def run(settings: Settings, scenario: Callable[[Bench], Awaitable[None]]) -> None:
    async def go() -> None:
        async with bench(settings) as b:
            await scenario(b)

    asyncio.run(go())


def test_a_committed_notify_reaches_the_hub(settings: Settings) -> None:
    async def scenario(b: Bench) -> None:
        async with b.publisher() as db:
            await notify(db, "ping", {"n": 1})
            await db.commit()
        assert await b.next() == {"type": "ping", "n": 1}

    run(settings, scenario)


def test_a_rolled_back_notify_is_never_delivered(settings: Settings) -> None:
    async def scenario(b: Bench) -> None:
        async with b.publisher() as db:
            await notify(db, "ping", {"n": "rolled back"})
            await db.rollback()
        async with b.publisher() as db:
            await notify(db, "ping", {"n": "committed"})
            await db.commit()
        # Notifications arrive in commit order, so the first one to arrive
        # would be the rolled-back one if it had been sent.
        assert await b.next() == {"type": "ping", "n": "committed"}

    run(settings, scenario)


def test_a_big_message_travels_as_a_ref_and_is_rehydrated(settings: Settings) -> None:
    async def rebuild(db: AsyncSession, ref: str, _: Settings) -> Message:
        size = await db.scalar(text("SELECT 9000"))
        return {"type": "bulky", "ref_was": ref, "size": size}

    async def scenario(b: Bench) -> None:
        async with b.publisher() as db:
            await notify(db, "bulky", {"blob": "x" * 9000}, ref="row-7")
            await db.commit()
        assert await b.next() == {"type": "bulky", "ref_was": "row-7", "size": 9000}

    rehydrators["bulky"] = rebuild
    try:
        run(settings, scenario)
    finally:
        rehydrators.pop("bulky")


def test_a_big_message_without_a_ref_is_refused() -> None:
    with pytest.raises(ValueError):
        encode("bulky", {"blob": "x" * 9000})
    assert len(encode("small", {"a": 1})) < MAX_PAYLOAD_BYTES


def _json_size(kind: str, payload: dict[str, str]) -> int:
    return len(json.dumps({"type": kind, **payload}, separators=(",", ":")).encode())


def _padded(size: int, filler: str) -> dict[str, str]:
    """A payload whose encoded JSON is exactly ``size`` bytes, padded with
    ``filler`` (non-ASCII is \\u-escaped by json.dumps; 'x' fills the remainder)."""
    blob = ""
    while _json_size("edge", {"blob": blob + filler}) <= size:
        blob += filler
    blob += "x" * (size - _json_size("edge", {"blob": blob}))
    assert _json_size("edge", {"blob": blob}) == size
    return {"blob": blob}


@pytest.mark.parametrize("filler", ["x", "ź", "漢"])
def test_a_payload_of_7999_bytes_stays_inline(filler: str) -> None:
    payload = _padded(7999, filler)
    assert json.loads(encode("edge", payload, ref="r")) == {"type": "edge", **payload}


@pytest.mark.parametrize("filler", ["x", "ź", "漢"])
def test_a_payload_of_8000_bytes_falls_back_to_a_ref(filler: str) -> None:
    payload = _padded(8000, filler)
    assert json.loads(encode("edge", payload, ref="r")) == {"type": "edge", "ref": "r"}


def test_a_payload_at_the_8000_byte_boundary_is_accepted_by_postgres(settings: Settings) -> None:
    async def rebuild(db: AsyncSession, ref: str, _: Settings) -> Message:
        return {"type": "edge", "ref_was": ref}

    async def scenario(b: Bench) -> None:
        async with b.publisher() as db:
            await notify(db, "edge", _padded(7999, "x"), ref="r1")
            await notify(db, "edge", _padded(8000, "ź"), ref="r2")
            await db.commit()
        assert (await b.next())["type"] == "edge"
        assert await b.next() == {"type": "edge", "ref_was": "r2"}

    rehydrators["edge"] = rebuild
    try:
        run(settings, scenario)
    finally:
        rehydrators.pop("edge")


def test_after_a_lost_connection_it_reconnects_and_sends_resync(settings: Settings) -> None:
    async def scenario(b: Bench) -> None:
        assert b.listener.connection is not None
        pid = b.listener.connection.get_server_pid()
        async with b.publisher() as db:
            await db.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
            await db.commit()
        assert await b.next(wait=10) == {"type": "resync"}
        # And it listens again on the new connection.
        async with b.publisher() as db:
            await notify(db, "ping", {"after": "reconnect"})
            await db.commit()
        assert await b.next() == {"type": "ping", "after": "reconnect"}

    run(settings, scenario)


def test_the_dsn_is_one_asyncpg_accepts() -> None:
    dsn = asyncpg_dsn("postgresql+asyncpg://u:p%40ss@db:5432/beacon")
    assert dsn == "postgresql://u:p%40ss@db:5432/beacon"


def test_an_ingested_event_is_announced_to_every_listener(
    client: TestClient, settings: Settings
) -> None:
    """The real path: POST /events -> NOTIFY in its transaction -> a
    listener in another "process" (here: another event loop)."""

    async def scenario(b: Bench) -> None:
        await asyncio.to_thread(post_event, client, session_id="s-live")
        message = await b.next()
        assert message["type"] == "session"
        assert message["session"]["session_id"] == "s-live"

    run(settings, scenario)


def test_a_failing_rehydrator_is_logged_and_the_listener_keeps_working(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    async def boom(db: AsyncSession, ref: str, _: Settings) -> Message:
        raise RuntimeError("rehydrator exploded")

    async def scenario(b: Bench) -> None:
        async with b.publisher() as db:
            await notify(db, "boom_kind", {"blob": "x" * 9000}, ref="r1")
            await notify(db, "after", {"n": 1})
            await db.commit()
        assert await b.next() == {"type": "after", "n": 1}  # still alive

    rehydrators["boom_kind"] = boom
    try:
        with caplog.at_level("ERROR"):
            run(settings, scenario)
    finally:
        rehydrators.pop("boom_kind")
    assert any("cannot rehydrate a boom_kind" in r.getMessage() for r in caplog.records)


def _assign(client: TestClient, remote: str) -> None:
    client.post("/api/projects", json={"slug": "demo", "name": "Demo"})
    assert client.post("/api/projects/demo/repos", json={"remote_url": remote}).status_code == 200


def _unassigned_sessions(client: TestClient, *session_ids: str) -> None:
    """Sessions of ``REMOTE`` that belong to no project. Ingest keeps only the
    sessions of a project, so they report while the repo has an owner, and then
    the owner lets go of it."""
    _assign(client, REMOTE)
    for session_id in session_ids:
        post_event(client, session_id=session_id, git_remote=REMOTE)
    response = client.delete("/api/projects/demo/repos", params={"remote": REMOTE})
    assert response.status_code == 200


def test_assigning_and_unassigning_a_repo_announces_each_session(
    client: TestClient, user_client: TestClient, settings: Settings
) -> None:
    _unassigned_sessions(user_client, "s-a", "s-b")

    async def scenario(b: Bench) -> None:
        await asyncio.to_thread(_assign, user_client, "github.com/example/demo")
        frames = [await b.next(), await b.next()]
        assert {f["session"]["session_id"] for f in frames} == {"s-a", "s-b"}
        assert all(f["type"] == "session" and f["session"]["project_id"] for f in frames)

        await asyncio.to_thread(
            user_client.delete,
            "/api/projects/demo/repos",
            params={"remote": "github.com/example/demo"},
        )
        frames = [await b.next(), await b.next()]
        assert all(f["session"]["project_id"] is None for f in frames)

    run(settings, scenario)


def test_a_big_reassignment_sends_one_resync(
    user_client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("beacon.projects.FRAME_LIMIT", 1)
    _unassigned_sessions(user_client, "s-a", "s-b")

    async def scenario(b: Bench) -> None:
        await asyncio.to_thread(_assign, user_client, "github.com/example/demo")
        assert await b.next() == {"type": "resync"}

    run(settings, scenario)


def test_a_rolled_back_assignment_announces_nothing(
    user_client: TestClient, settings: Settings
) -> None:
    _unassigned_sessions(user_client, "s-a")
    actor = Principal(kind="human", id="tester")

    async def scenario(b: Bench) -> None:
        async with b.publisher() as db:
            await projects.add_repo(db, actor, "demo", "github.com/example/demo")
            await db.rollback()
        async with b.publisher() as db:
            await notify(db, "ping", {"n": "marker"})
            await db.commit()
        # The marker is the first frame: the rolled-back change sent none.
        assert await b.next() == {"type": "ping", "n": "marker"}

    run(settings, scenario)


def test_changing_the_threshold_announces_the_projects_sessions(
    user_client: TestClient, settings: Settings
) -> None:
    _assign(user_client, REMOTE)
    post_event(user_client, session_id="s-a", git_remote=REMOTE)
    # Quiet for ten minutes: live under the 15-minute default.
    execute(
        settings,
        "UPDATE sessions SET last_event_received_at = now() - interval '10 minutes'",
    )

    async def scenario(b: Bench) -> None:
        await asyncio.to_thread(
            user_client.patch, "/api/projects/demo", json={"stale_after_seconds": 60}
        )
        frame = await b.next()
        assert frame["type"] == "session"
        assert (frame["session"]["session_id"], frame["session"]["stale"]) == ("s-a", True)

    run(settings, scenario)
