"""The Listener's run loop must survive failures after a successful connect.

``asyncpg.connect`` is replaced *inside beacon.realtime.bus only* (SQLAlchemy
also calls ``asyncpg.connect`` and must not be affected). The first
connection is a thin wrapper around a real one that misbehaves in one way.
"""

from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import asyncpg
import pytest
from sqlalchemy import text

from beacon.config import Settings
from beacon.realtime import bus
from beacon.realtime.bus import notify
from tests.test_bus import Bench, run


class FlakyConnection:
    """Delegates to a real connection, except for the methods in ``overrides``."""

    def __init__(
        self, real: asyncpg.Connection, **overrides: Callable[..., Awaitable[Any]]
    ) -> None:
        self._real = real
        self._overrides = overrides

    def __getattr__(self, name: str) -> Any:
        return self._overrides.get(name) or getattr(self._real, name)


def patch_first_connection(
    monkeypatch: pytest.MonkeyPatch, **overrides: Callable[..., Awaitable[Any]]
) -> None:
    real_connect = asyncpg.connect
    calls = 0

    async def connect(dsn: str) -> Any:
        nonlocal calls
        calls += 1
        real = await real_connect(dsn)
        return FlakyConnection(real, **overrides) if calls == 1 else real

    monkeypatch.setattr(bus, "asyncpg", SimpleNamespace(connect=connect))


def test_a_failing_add_listener_is_retried(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken_add_listener(*_: object) -> None:
        raise OSError("connection reset")

    patch_first_connection(monkeypatch, add_listener=broken_add_listener)

    async def scenario(b: Bench) -> None:
        # bench() already waited for the retry to connect; it must deliver.
        async with b.publisher() as db:
            await notify(db, "ping", {"n": 1})
            await db.commit()
        assert await b.next() == {"type": "ping", "n": 1}

    run(settings, scenario)


def test_a_failing_close_does_not_kill_the_task_and_triggers_resync(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken_fetchval(*_: object, **__: object) -> None:
        raise OSError("half-open")  # makes _hold() give up on this connection

    async def broken_close(*_: object, **__: object) -> None:
        raise TimeoutError("graceful close timed out")

    patch_first_connection(monkeypatch, fetchval=broken_fetchval, close=broken_close)

    async def scenario(b: Bench) -> None:
        # check_seconds is 0.5: the health check fails, cleanup runs, and the
        # loop must reconnect and announce a resync rather than die.
        assert await b.next(wait=10) == {"type": "resync"}
        async with b.publisher() as db:
            await db.execute(text("SELECT 1"))
            await notify(db, "ping", {"n": 2})
            await db.commit()
        assert await b.next() == {"type": "ping", "n": 2}

    run(settings, scenario)
