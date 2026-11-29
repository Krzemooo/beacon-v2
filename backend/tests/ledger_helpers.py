"""Shared helpers for the ledger tests."""

import itertools
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import projects
from beacon.auth.principals import OWNER, Principal
from beacon.config import Settings
from beacon.ledger import append
from beacon.ledger.schema import EntryIn, new_ulid
from beacon.models import Project
from tests.board_helpers import add_session, run_db
from tests.conftest import PASSWORD, enroll_machine, make_event, post_event

_counter = itertools.count(1)


def make_project(settings: Settings, slug: str = "demo") -> str:
    """A project created through the service (so its partitions exist)."""

    async def go(db: AsyncSession) -> str:
        project = await projects.create_project(db, OWNER, slug=slug, name=slug.title())
        return project.project_id

    return run_db(settings, go)


def agent(
    settings: Settings,
    project_id: str | None,
    session_id: str = "s1",
    *,
    machine: str = "mac-mini",
    machine_id: str = "m1",
    add: bool = True,
) -> Principal:
    """A session principal (and its sessions row) in ``project_id``."""
    if add:
        add_session(settings, session_id, machine=machine, project_id=project_id)
    return Principal(
        kind="session",
        id=session_id,
        machine_id=machine_id,
        machine_name=machine,
        session_id=session_id,
        project_id=project_id,
    )


def entry(**fields: Any) -> EntryIn:
    fields.setdefault("id", new_ulid())
    fields.setdefault("type", "finding")
    fields.setdefault("summary", f"finding number {next(_counter)}")
    return EntryIn.model_validate(fields)


def add(
    settings: Settings,
    principal: Principal,
    project_id: str,
    item: EntryIn | None = None,
    **fields: Any,
) -> append.Appended:
    item = item or entry(**fields)

    async def go(db: AsyncSession) -> append.Appended:
        project = await db.get_one(Project, project_id)
        return await append.append_entry(db, principal, project, item, settings=settings)

    return run_db(settings, go)


# --- HTTP helpers: a project with a mapped repo and an enrolled machine ---------

REMOTE = "https://github.com/example/demo.git"


def login(client: TestClient) -> None:
    response = client.post("/api/auth/login", json={"password": PASSWORD})
    assert response.status_code == 204


def logout(client: TestClient) -> None:
    # The ledger prefers the cookie over a token; S requests send none.
    client.cookies.clear()


def world(
    client: TestClient, *, slug: str = "demo", remote: str = REMOTE, audience: str = "cloud"
) -> str:
    """Log in, enroll `mac-mini`, create the project with one repository,
    report session `s-1` from it, log out. Returns the machine token."""
    login(client)
    token = enroll_machine(client, audience=audience)
    assert client.post("/api/projects", json={"slug": slug, "name": slug}).status_code == 201
    response = client.post(f"/api/projects/{slug}/repos", json={"remote_url": remote})
    assert response.status_code == 200
    post_event(client, session_id="s-1", hook_event_name="SessionStart", git_remote=remote)
    logout(client)
    return token


def s_headers(token: str, session: str = "s-1") -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-Beacon-Session": session}


def body(**fields: Any) -> dict[str, Any]:
    fields.setdefault("id", new_ulid())
    fields.setdefault("type", "finding")
    fields.setdefault("summary", f"finding number {next(_counter)}")
    return fields


def lan_machine(client: TestClient, *, remote: str = REMOTE) -> str:
    """A second machine, `lan-box`, enrolled for the lan audience (it runs a
    model on your own network), with session `s-local` in the project.
    Returns its token. Leaves the client logged out."""
    login(client)
    token = enroll_machine(client, "lan-box", audience="lan")
    logout(client)
    event = make_event(machine="lan-box", session_id="s-local", tool="local-llm", git_remote=remote)
    response = client.post("/events", json=event, headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 204, response.text
    return token
