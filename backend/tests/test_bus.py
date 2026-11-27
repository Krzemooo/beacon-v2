"""Cross-process live updates (realtime/bus.py) on a real Postgres.

Each test runs a real ``Listener`` and publishes from a *separate* engine,
as the worker or another API replica would.
"""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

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
from tests.conftest import post_event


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
