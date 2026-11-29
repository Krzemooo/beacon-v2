"""A proposal gets exactly one verdict from the panel user.

The ledger is append-only, so a proposal row can never change to say "decided".
The verdict is a later entry that supersedes it, and the review step has to
look for that entry (under the counter lock, or two requests can both miss
it). Without the check a double click or a retried request appends a second
verdict, and the second *accept* queues a second ADR page in the knowledge base.
"""

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.auth.principals import OWNER, Principal
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.errors import Conflict
from beacon.ledger import append, review
from beacon.models import Project
from tests.board_helpers import fetch
from tests.ledger_helpers import add, agent, body, login, make_project, s_headers, world

URL = "/api/projects/demo/ledger/entries"

Decide = Callable[[AsyncSession, Principal, Project, str], Awaitable[object]]


def _proposal(client: TestClient, token: str) -> str:
    response = client.post(
        URL,
        json=body(type="decision", subject="db/pool", summary="Pool size 8"),
        headers=s_headers(token),
    )
    assert response.status_code == 201, response.text
    entry_id: str = response.json()["id"]
    return entry_id


def _verdict_count(settings: Settings) -> int:
    rows = fetch(settings, "SELECT count(*) FROM ledger WHERE status IN ('accepted', 'rejected')")
    return int(rows[0][0])


@pytest.mark.parametrize(
    ("first", "second"),
    [("accept", "accept"), ("accept", "reject"), ("reject", "accept"), ("reject", "reject")],
)
def test_a_second_verdict_on_the_same_proposal_is_refused(
    client: TestClient, settings: Settings, first: str, second: str
) -> None:
    token = world(client)
    proposal = _proposal(client, token)
    login(client)

    assert client.post(f"{URL}/{proposal}/{first}", json={}).status_code == 200
    again = client.post(f"{URL}/{proposal}/{second}", json={})

    assert again.status_code == 409
    assert "already" in again.json()["detail"]
    assert _verdict_count(settings) == 1


def test_a_refused_second_accept_leaves_one_current_decision(
    client: TestClient, settings: Settings
) -> None:
    token = world(client)
    proposal = _proposal(client, token)
    login(client)
    first = client.post(f"{URL}/{proposal}/accept", json={}).json()

    client.post(f"{URL}/{proposal}/accept", json={})

    row = fetch(settings, "SELECT accepted_entry_id, pending_seq FROM ledger_current")[0]
    assert (row[0], row[1]) == (first["id"], None)


@pytest.mark.parametrize("second", [review.accept, review.reject], ids=["accept", "reject"])
def test_two_concurrent_verdicts_produce_exactly_one(settings: Settings, second: Decide) -> None:
    """Both requests read "no verdict yet"; the counter lock must make the
    loser look again and refuse."""
    project_id = make_project(settings)
    proposal_id = add(
        settings,
        agent(settings, project_id),
        project_id,
        type="decision",
        subject="db/pool",
        summary="Pool size 8",
    ).entry.id

    async def decide(factory: object, fn: Decide) -> str:
        async with factory() as db:  # type: ignore[operator]
            project = await db.get_one(Project, project_id)
            try:
                await fn(db, OWNER, project, proposal_id)
                await db.commit()
            except Conflict:
                await db.rollback()
                return "conflict"
            return "decided"

    async def race() -> list[str]:
        engine = create_engine(settings.database_url)
        try:
            factory = create_session_factory(engine)
            return list(
                await asyncio.gather(decide(factory, review.accept), decide(factory, second))
            )
        finally:
            await engine.dispose()

    assert sorted(asyncio.run(race())) == ["conflict", "decided"]
    assert _verdict_count(settings) == 1


def test_a_proposal_retracted_while_the_accept_waits_for_the_lock_is_not_accepted(
    settings: Settings,
) -> None:
    """The accept reads the proposal, then waits for the counter lock that a
    retraction holds. Everything the decision depends on must be read AFTER the
    lock is granted, or the accept acts on a stale "not retracted"."""
    project_id = make_project(settings)
    proposal_id = add(
        settings,
        agent(settings, project_id),
        project_id,
        type="decision",
        subject="db/pool",
        summary="Pool size 8",
    ).entry.id
    real_lock = append.lock_counter

    async def race() -> str:
        engine = create_engine(settings.database_url)
        factory = create_session_factory(engine)
        accept_is_at_the_lock = asyncio.Event()

        async def signalling_lock(db: AsyncSession, pid: str) -> int:
            accept_is_at_the_lock.set()
            return await real_lock(db, pid)

        try:
            async with factory() as retracting:
                project = await retracting.get_one(Project, project_id)
                await real_lock(retracting, project_id)  # the retraction holds the lock...
                append.lock_counter = signalling_lock  # type: ignore[assignment]
                accepting = asyncio.create_task(_try_accept(factory, project_id, proposal_id))
                await accept_is_at_the_lock.wait()  # ...while the accept comes up to it
                await review.retract(retracting, OWNER, project, proposal_id)
                await retracting.commit()
            return await accepting
        finally:
            append.lock_counter = real_lock  # type: ignore[assignment]
            await engine.dispose()

    assert asyncio.run(race()) == "conflict"
    assert _verdict_count(settings) == 0


async def _try_accept(factory: object, project_id: str, proposal_id: str) -> str:
    async with factory() as db:  # type: ignore[operator]
        project = await db.get_one(Project, project_id)
        try:
            await review.accept(db, OWNER, project, proposal_id)
            await db.commit()
        except Conflict:
            await db.rollback()
            return "conflict"
        return "decided"


def test_a_retracted_verdict_still_counts_as_the_proposals_verdict(
    client: TestClient, settings: Settings
) -> None:
    # Retracting the accepted copy hides it from readers; it must not let the
    # same proposal be accepted again (a second accepted entry would queue a
    # second ADR page).
    token = world(client)
    proposal = _proposal(client, token)
    login(client)
    accepted = client.post(f"{URL}/{proposal}/accept", json={}).json()
    assert client.post(f"{URL}/{accepted['id']}/retract", json={}).status_code == 200

    again = client.post(f"{URL}/{proposal}/accept", json={})

    assert again.status_code == 409
    assert _verdict_count(settings) == 1
