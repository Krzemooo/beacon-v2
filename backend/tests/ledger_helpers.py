"""Shared helpers for the ledger tests."""

import itertools
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from beacon import projects
from beacon.auth.principals import OWNER, Principal
from beacon.config import Settings
from beacon.ledger import append
from beacon.ledger.schema import EntryIn, new_ulid
from beacon.models import Project
from tests.board_helpers import add_session, run_db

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
