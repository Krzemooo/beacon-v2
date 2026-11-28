"""The task board, for the panel (the human principal only).

The routes are thin: they parse the request, call ``beacon.board.service``
with the logged-in principal, commit, and re-read what the database now
holds. The rules and the audit rows live in the service; ``DomainError``
becomes 404/409/403/400 in the one exception handler in ``main.py``.

Every route needs the login cookie. A machine's ``bm_…`` token is refused
(401) like no credential at all: no reporter credential reaches the board.
"""

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.api.deps import CurrentUser, Db, HumanPrincipal, SettingsDep
from beacon.board import service
from beacon.board.service import TaskPatch, TaskSpec
from beacon.domain.tasks import TaskStatus
from beacon.errors import NotFound
from beacon.models import AgentSession, Assignment, Task

router = APIRouter(prefix="/tasks", tags=["tasks"], dependencies=[CurrentUser])


class AssignmentOut(BaseModel):
    assignment_id: str
    task_id: str
    session_id: str
    machine: str
    claimed_at: datetime
    delivered_at: datetime | None
    released_at: datetime | None
    outcome: str | None
    # Derived, for a live lease only: when the sweep will take the task
    # back if the session stays quiet.
    lease_expires_at: datetime | None


class TaskSummary(BaseModel):
    task_id: str
    title: str
    project_id: str | None
    machine: str | None
    status: TaskStatus
    priority: int
    depends_on: str | None
    attempts: int
    max_attempts: int
    permitted_tools: list[str] | None
    created_at: datetime
    updated_at: datetime
    created_by_kind: str
    created_by_id: str
    # The live lease, if a session holds the task.
    assignment: AssignmentOut | None


class TaskDetail(TaskSummary):
    brief: str
    acceptance: str | None
    # The session's report, or what a human wrote. Untrusted text: the panel
    # shows it as plain text, never as markup.
    result: str | None


class StatusChange(BaseModel):
    status: TaskStatus
    result: str | None = Field(default=None, max_length=service.MAX_RESULT)


class AssignRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=200)


def assignment_out(
    row: Assignment, last_event_received_at: datetime | None, stale_after: timedelta
) -> AssignmentOut:
    expires = None
    if row.released_at is None and last_event_received_at is not None:
        expires = service.lease_expires_at(row.claimed_at, last_event_received_at, stale_after)
    return AssignmentOut(
        assignment_id=row.assignment_id,
        task_id=row.task_id,
        session_id=row.session_id,
        machine=row.machine,
        claimed_at=row.claimed_at,
        delivered_at=row.delivered_at,
        released_at=row.released_at,
        outcome=row.outcome,
        lease_expires_at=expires,
    )


def _summary_fields(task: Task, assignment: AssignmentOut | None) -> dict[str, object]:
    return {
        "task_id": task.task_id,
        "title": task.title,
        "project_id": task.project_id,
        "machine": task.machine,
        "status": task.status,
        "priority": task.priority,
        "depends_on": task.depends_on,
        "attempts": task.attempts,
        "max_attempts": task.max_attempts,
        "permitted_tools": task.permitted_tools,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        "created_by_kind": task.created_by_kind,
        "created_by_id": task.created_by_id,
        "assignment": assignment,
    }


async def _last_seen(db: AsyncSession, session_ids: Sequence[str]) -> dict[str, datetime]:
    rows = await db.execute(
        select(AgentSession.session_id, AgentSession.last_event_received_at).where(
            AgentSession.session_id.in_(session_ids)
        )
    )
    return {session_id: seen for session_id, seen in rows}


async def task_detail(db: AsyncSession, task_id: str, stale_after: timedelta) -> TaskDetail:
    # populate_existing: what the database holds now, not a copy cached
    # earlier in this request.
    task = await db.get(Task, task_id, populate_existing=True)
    if task is None:
        raise NotFound(f"no task {task_id!r}")
    live = await service.live_assignment(db, task_id)
    assignment = None
    if live is not None:
        seen = await _last_seen(db, [live.session_id])
        assignment = assignment_out(live, seen.get(live.session_id), stale_after)
    return TaskDetail(
        **_summary_fields(task, assignment),
        brief=task.brief,
        acceptance=task.acceptance,
        result=task.result,
    )


@router.get("", response_model=list[TaskSummary])
async def list_tasks(
    db: Db,
    settings: SettingsDep,
    status: Annotated[TaskStatus | None, Query()] = None,
    project_id: Annotated[str | None, Query(max_length=200)] = None,
    machine: Annotated[str | None, Query(max_length=200)] = None,
    session_id: Annotated[str | None, Query(max_length=200)] = None,
) -> list[TaskSummary]:
    """Priority descending, then oldest first. Three queries in total,
    however many tasks there are (never one per task)."""
    tasks, live = await service.list_tasks(
        db, status=status, project_id=project_id, machine=machine, session_id=session_id
    )
    seen = await _last_seen(db, [a.session_id for a in live.values()])
    out = []
    for task in tasks:
        lease = live.get(task.task_id)
        assignment = (
            assignment_out(lease, seen.get(lease.session_id), settings.stale_after)
            if lease is not None
            else None
        )
        out.append(TaskSummary(**_summary_fields(task, assignment)))
    return out


@router.post("", response_model=TaskDetail, status_code=status.HTTP_201_CREATED)
async def create_task(
    body: TaskSpec, db: Db, settings: SettingsDep, actor: HumanPrincipal
) -> TaskDetail:
    task = await service.create_task(db, actor, body)
    await db.commit()
    return await task_detail(db, task.task_id, settings.stale_after)


@router.get("/{task_id}", response_model=TaskDetail)
async def get_task(task_id: str, db: Db, settings: SettingsDep) -> TaskDetail:
    return await task_detail(db, task_id, settings.stale_after)


@router.patch("/{task_id}", response_model=TaskDetail)
async def update_task(
    task_id: str, body: TaskPatch, db: Db, settings: SettingsDep, actor: HumanPrincipal
) -> TaskDetail:
    await service.update_task(db, actor, task_id, body)
    await db.commit()
    return await task_detail(db, task_id, settings.stale_after)


@router.post("/{task_id}/status", response_model=TaskDetail)
async def set_status(
    task_id: str, body: StatusChange, db: Db, settings: SettingsDep, actor: HumanPrincipal
) -> TaskDetail:
    await service.set_task_status(db, actor, task_id, body.status, body.result, settings=settings)
    await db.commit()
    return await task_detail(db, task_id, settings.stale_after)


@router.post("/{task_id}/assign", response_model=TaskDetail)
async def assign_task(
    task_id: str, body: AssignRequest, db: Db, settings: SettingsDep, actor: HumanPrincipal
) -> TaskDetail:
    await service.assign_task(db, actor, task_id, body.session_id, settings=settings)
    await db.commit()
    return await task_detail(db, task_id, settings.stale_after)


@router.post("/{task_id}/release", response_model=TaskDetail)
async def release_task(
    task_id: str, db: Db, settings: SettingsDep, actor: HumanPrincipal
) -> TaskDetail:
    await service.release_task(db, actor, task_id, settings=settings)
    await db.commit()
    return await task_detail(db, task_id, settings.stale_after)


@router.get("/{task_id}/assignments", response_model=list[AssignmentOut])
async def list_assignments(task_id: str, db: Db, settings: SettingsDep) -> list[AssignmentOut]:
    """Every attempt, newest first: which session tried, and how it ended."""
    if await db.get(Task, task_id) is None:
        raise NotFound(f"no task {task_id!r}")
    rows = (
        await db.scalars(
            select(Assignment)
            .where(Assignment.task_id == task_id)
            .order_by(Assignment.claimed_at.desc())
        )
    ).all()
    seen = await _last_seen(db, [a.session_id for a in rows if a.released_at is None])
    return [assignment_out(a, seen.get(a.session_id), settings.stale_after) for a in rows]
