"""Enrollment under real concurrency.

``test_machines.py`` simulates the lost-race 409 by raising IntegrityError. The
tests here run the requests truly at the same time: an async client talks to
the app in-process (``ASGITransport``), so every request gets its own database
connection and its own transaction, as with two machines enrolling at once.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.main import create_app
from beacon.models import AuditEntry, Enrollment, Machine
from tests.conftest import PASSWORD, make_event

NAME = "mac-mini"


@asynccontextmanager
async def panel_client(settings: Settings) -> AsyncIterator[tuple[httpx2.AsyncClient, Any]]:
    """A logged-in async client plus the app (for direct database reads).

    ASGITransport does not run the app's lifespan, so enter it by hand: it
    creates the engine and session factory the requests need.
    """
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        # raise_app_exceptions=False: an unhandled error in the app becomes a
        # real 500 response, which is what these tests must be able to see.
        transport = httpx2.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as c:
            login = await c.post("/api/auth/login", json={"password": PASSWORD})
            assert login.status_code == 204
            yield c, app


def run(settings: Settings, scenario: Callable[[httpx2.AsyncClient, Any], Awaitable[None]]) -> None:
    async def go() -> None:
        async with panel_client(settings) as (client, app):
            await scenario(client, app)

    asyncio.run(go())


async def new_enrollment_token(client: httpx2.AsyncClient) -> str:
    response = await client.post("/api/enrollments")
    assert response.status_code == 201
    token: str = response.json()["token"]
    return token


def enroll_body(token: str, name: str = NAME) -> dict[str, str]:
    return {"token": token, "machine": name, "tool": "claude-code"}


async def report_status(client: httpx2.AsyncClient, machine_token: str, name: str = NAME) -> int:
    """POST /events with a machine token and return the status code."""
    response = await client.post(
        "/events",
        json=make_event(machine=name, event_id=str(uuid.uuid4())),
        headers={"Authorization": f"Bearer {machine_token}"},
    )
    return response.status_code


async def all_machines(app: Any) -> list[Machine]:
    async with app.state.session_factory() as db:
        return list(await db.scalars(select(Machine)))


async def audit_targets(app: Any, action: str) -> list[str | None]:
    async with app.state.session_factory() as db:
        return list(await db.scalars(select(AuditEntry.target).where(AuditEntry.action == action)))


def hold_machine_inserts_until_both_arrive(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make two enrollments sit inside their transactions together.

    Without this, one request could finish before the other starts and the
    unique index would never be exercised. Each of the first two sessions that
    is about to INSERT a machine waits at a barrier; when both have arrived (so
    both have already looked for a live machine of that name and found none)
    they insert at once. Later inserts, such as a retry, are not held.
    """
    real_flush = AsyncSession.flush
    barrier = asyncio.Barrier(2)
    arrived: list[None] = []

    async def flush(self: AsyncSession, objects: Any = None) -> None:
        if any(isinstance(o, Machine) for o in self.new) and len(arrived) < 2:
            arrived.append(None)
            # The timeout turns a lost partner into a failure, not a hang.
            async with asyncio.timeout(10):
                await barrier.wait()
        await real_flush(self, objects)

    monkeypatch.setattr(AsyncSession, "flush", flush)


def test_two_tokens_for_one_name_race_to_one_live_machine(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    hold_machine_inserts_until_both_arrive(monkeypatch)

    async def scenario(client: httpx2.AsyncClient, app: Any) -> None:
        tokens = [await new_enrollment_token(client), await new_enrollment_token(client)]

        responses = await asyncio.gather(
            *(client.post("/enroll", json=enroll_body(t)) for t in tokens)
        )

        # Both reached the INSERT together, so exactly one wins; the other
        # gets the clean 409, never a 500.
        assert sorted(r.status_code for r in responses) == [200, 409]
        winner = next(r for r in responses if r.status_code == 200).json()
        pairs = zip(tokens, responses, strict=True)
        loser_token = next(t for t, r in pairs if r.status_code == 409)

        machines = await all_machines(app)
        assert [m.machine_id for m in machines] == [winner["machine_id"]]
        assert machines[0].revoked_at is None
        assert await audit_targets(app, "machine.enroll") == [winner["machine_id"]]
        assert await audit_targets(app, "machine.revoke") == []

        # The loser's transaction rolled back, so its token is not consumed...
        async with app.state.session_factory() as db:
            unused = await db.scalar(
                select(Enrollment.used_at).where(Enrollment.machine_id.is_(None)).limit(1)
            )
            assert unused is None
        assert await report_status(client, winner["token"]) == 204

        # ...and trying again works: it retires the winner and takes the name.
        retry = await client.post("/enroll", json=enroll_body(loser_token))
        assert retry.status_code == 200
        second = retry.json()

        machines = await all_machines(app)
        live = [m for m in machines if m.revoked_at is None]
        assert [m.machine_id for m in live] == [second["machine_id"]]
        assert len(machines) == 2
        assert sorted(await audit_targets(app, "machine.enroll")) == sorted(
            [winner["machine_id"], second["machine_id"]]
        )
        assert await audit_targets(app, "machine.revoke") == [winner["machine_id"]]
        assert await report_status(client, winner["token"]) == 401
        assert await report_status(client, second["token"]) == 204

    run(settings, scenario)


def test_the_same_token_redeemed_twice_at_once_creates_one_machine(settings: Settings) -> None:
    async def scenario(client: httpx2.AsyncClient, app: Any) -> None:
        token = await new_enrollment_token(client)

        # Same token, different names, so the unique name index cannot be what
        # stops the second one: only the atomic claim of the token can.
        responses = await asyncio.gather(
            client.post("/enroll", json=enroll_body(token, "one")),
            client.post("/enroll", json=enroll_body(token, "two")),
        )

        codes = sorted(r.status_code for r in responses)
        assert codes == [200, 401], codes
        winner = next(r for r in responses if r.status_code == 200).json()

        machines = await all_machines(app)
        assert [m.machine_id for m in machines] == [winner["machine_id"]]
        assert await audit_targets(app, "machine.enroll") == [winner["machine_id"]]

    run(settings, scenario)


def test_re_enrolling_a_name_cuts_off_the_old_token(settings: Settings) -> None:
    async def scenario(client: httpx2.AsyncClient, app: Any) -> None:
        first = await client.post("/enroll", json=enroll_body(await new_enrollment_token(client)))
        assert first.status_code == 200
        old = first.json()
        assert await report_status(client, old["token"]) == 204

        second = await client.post("/enroll", json=enroll_body(await new_enrollment_token(client)))
        assert second.status_code == 200
        new = second.json()

        assert await report_status(client, old["token"]) == 401
        assert await report_status(client, new["token"]) == 204
        live = [m for m in await all_machines(app) if m.revoked_at is None]
        assert [m.machine_id for m in live] == [new["machine_id"]]
        assert await audit_targets(app, "machine.revoke") == [old["machine_id"]]

    run(settings, scenario)
