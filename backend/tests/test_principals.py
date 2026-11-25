"""Who a credential resolves to (auth/principals.py)."""

import asyncio
import dataclasses
import time
from collections.abc import Awaitable, Callable

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.auth.principals import (
    Principal,
    SessionNotOnMachine,
    authenticate_ingest,
    authenticate_machine,
    session_principal,
)
from beacon.db import create_engine, create_session_factory
from beacon.ingest.hmac_tokens import mint_token
from tests.conftest import INGEST_SECRET, enroll_machine, make_event


def with_db[T](url: str, work: Callable[[AsyncSession], Awaitable[T]]) -> T:
    """Run ``work(db)`` on a fresh database session. The tests are sync, so
    this is the one place that starts an event loop.

    ``[T]`` after the name is Python 3.12's type-parameter syntax: whatever
    ``work`` returns, ``with_db`` returns the same type.
    """

    async def run() -> T:
        engine = create_engine(url)
        try:
            async with create_session_factory(engine)() as db:
                return await work(db)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _ingest(
    token: str, machine: str = "mac-mini", session_id: str = "s-1"
) -> Callable[[AsyncSession], Awaitable[Principal]]:
    """A ``work`` function that authenticates one ingest request."""

    async def work(db: AsyncSession) -> Principal:
        return await authenticate_ingest(
            db,
            f"Bearer {token}",
            machine=machine,
            session_id=session_id,
            ingest_secret=INGEST_SECRET,
        )

    return work


def _machine(token: str) -> Callable[[AsyncSession], Awaitable[Principal | None]]:
    async def work(db: AsyncSession) -> Principal | None:
        return await authenticate_machine(db, token)

    return work


def _session(token: str, session_id: str) -> Callable[[AsyncSession], Awaitable[Principal]]:
    async def work(db: AsyncSession) -> Principal:
        machine = await authenticate_machine(db, token)
        assert machine is not None
        return await session_principal(db, machine, session_id)

    return work


def _report(client: TestClient, token: str, machine: str, session_id: str) -> None:
    event = make_event(machine=machine, session_id=session_id)
    response = client.post("/events", json=event, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 204, response.text


def test_a_v1_hmac_token_is_a_machine_without_an_enrollment(database_url: str) -> None:
    token = mint_token("mac-mini", "s-1", int(time.time()) + 60, INGEST_SECRET)
    principal = with_db(database_url, _ingest(token))
    assert principal == Principal(kind="machine", id="hmac:mac-mini", machine_name="mac-mini")


def test_a_v1_hmac_token_opens_nothing_but_ingest(database_url: str) -> None:
    token = mint_token("mac-mini", "s-1", int(time.time()) + 60, INGEST_SECRET)
    assert with_db(database_url, _machine(token)) is None


def test_a_machine_token_resolves_to_its_machine(
    user_client: TestClient, database_url: str
) -> None:
    token = enroll_machine(user_client, "studio")
    principal = with_db(database_url, _machine(token))
    assert principal is not None
    assert principal.kind == "machine"
    assert principal.machine_name == "studio"
    assert principal.id == principal.machine_id


def test_a_revoked_token_is_rejected_on_ingest(user_client: TestClient, database_url: str) -> None:
    token = enroll_machine(user_client)
    machine_id = user_client.get("/api/machines").json()[0]["machine_id"]
    user_client.post(f"/api/machines/{machine_id}/revoke")

    with pytest.raises(HTTPException) as caught:
        with_db(database_url, _ingest(token))
    assert caught.value.status_code == 401


def test_a_session_principal_needs_the_machine_that_reported_it(
    user_client: TestClient, database_url: str
) -> None:
    mine = enroll_machine(user_client, "mac-mini")
    other = enroll_machine(user_client, "studio")
    _report(user_client, mine, "mac-mini", "s-mine")
    _report(user_client, other, "studio", "s-other")

    session = with_db(database_url, _session(mine, "s-mine"))
    assert (session.kind, session.session_id, session.machine_name) == (
        "session",
        "s-mine",
        "mac-mini",
    )

    with pytest.raises(SessionNotOnMachine):
        with_db(database_url, _session(mine, "s-other"))
    with pytest.raises(SessionNotOnMachine):
        with_db(database_url, _session(mine, "never-seen"))


def test_a_principal_cannot_be_changed() -> None:
    principal = Principal(kind="human", id="owner")
    with pytest.raises(dataclasses.FrozenInstanceError):
        principal.kind = "orchestrator"  # type: ignore[misc]
