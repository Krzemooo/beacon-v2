"""What the worker knows how to do: job handlers and periodic jobs.

Packages register here with decorators, at import time (see
``beacon/plugins.py``):

    @handler("send_digest")
    async def send_digest(db, payload): ...

    @periodic("lease_sweep", every=60, timeout=30)
    async def lease_sweep(db, payload): ...

``timeout`` is how many seconds one attempt of that kind may run. It is
optional, and a job enqueued with its own ``timeout_seconds`` overrides it.

A handler gets a database session and the job's JSON payload. It must not
commit: the worker commits the handler's writes together with marking the
job finished, so a job either happened completely or will be retried.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from beacon.worker.jobs import check_timeout

Handler = Callable[[AsyncSession, dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class Periodic:
    name: str
    every_seconds: float


handlers: dict[str, Handler] = {}
schedule: dict[str, Periodic] = {}
# Only the kinds that set their own timeout.
timeouts: dict[str, float] = {}


def handler(kind: str, *, timeout: float | None = None) -> Callable[[Handler], Handler]:
    def decorator(fn: Handler) -> Handler:
        if kind in handlers:
            raise ValueError(f"job kind {kind!r} registered twice")
        if timeout is not None:
            timeouts[kind] = check_timeout(timeout)
        handlers[kind] = fn
        return fn

    return decorator


def periodic(
    name: str, every: float, *, timeout: float | None = None
) -> Callable[[Handler], Handler]:
    """A handler that the worker also enqueues every ``every`` seconds."""

    def decorator(fn: Handler) -> Handler:
        handler(name, timeout=timeout)(fn)
        schedule[name] = Periodic(name=name, every_seconds=every)
        return fn

    return decorator
