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
from beacon.board import grants, service
from beacon.board.service import TaskPatch, TaskSpec
from beacon.clock import utcnow
from beacon.domain.directives import DirectiveKind
from beacon.domain.reviews import PrState
from beacon.domain.status import effective_stale_after
from beacon.domain.tasks import TaskStatus
from beacon.errors import Conflict, NotFound
from beacon.models import AgentSession, Assignment, Directive, Project, Task, ToolGrant
from beacon.retrieval import pack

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
    # True while the brief waits for a hook that can carry it (an idle
    # session gets it only at its next SessionStart or Stop).
    brief_pending: bool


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
    # Where the work lands (board/branches.py): the repository, the branch it
    # starts from and the task's own branch. All None for a task without a
    # repository.
    repo: str | None
    base_branch: str | None
    work_branch: str | None
    # The pull request of work_branch, as the GitHub App last saw it.
    pr_number: int | None
    pr_url: str | None
    pr_state: PrState | None
    pr_head_sha: str | None


class GrantOut(BaseModel):
    grant_id: str
    tool: str
    granted_at: datetime
    expires_at: datetime
    granted_by_kind: str
    reason: str


class TaskDetail(TaskSummary):
    brief: str
    acceptance: str | None
    # The session's report, or what a human wrote. Untrusted text: the panel
    # shows it as plain text, never as markup.
    result: str | None
    # The live lease's tool grants that would allow a request right now.
    grants: list[GrantOut]


class GrantRequest(BaseModel):
    tool: str = Field(min_length=1, max_length=200)
    # Capped by BEACON_PERMISSION_ANSWER_TTL_SECONDS; omitted means the cap.
    ttl_seconds: int | None = Field(default=None, gt=0)


class StatusChange(BaseModel):
    status: TaskStatus
    result: str | None = Field(default=None, max_length=service.MAX_RESULT)


class AssignRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=200)


async def assignment_outs(
    db: AsyncSession, rows: Sequence[Assignment], default_stale_after: timedelta
) -> list[AssignmentOut]:
    """``rows`` as the API shows them, with the derived fields. Two queries
    for any number of rows: the sessions' last event with their project's
    staleness threshold, and which live leases still have a brief waiting
    to be delivered."""
    live = [row for row in rows if row.released_at is None]
    # session_id -> (last event received, the lease's staleness threshold)
    seen: dict[str, tuple[datetime, timedelta]] = {}
    pending: set[str] = set()
    if live:
        # LEFT JOIN (outerjoin): a session without a project still counts,
        # with NULL for the threshold, which means the server default.
        seen_rows = await db.execute(
            select(
                AgentSession.session_id,
                AgentSession.last_event_received_at,
                Project.stale_after_seconds,
            )
            .outerjoin(Project, Project.project_id == AgentSession.project_id)
            .where(AgentSession.session_id.in_([row.session_id for row in live]))
        )
        seen = {
            session_id: (at, effective_stale_after(seconds, default_stale_after))
            for session_id, at, seconds in seen_rows
        }
        pending_ids = await db.scalars(
            select(Directive.assignment_id).where(
                Directive.assignment_id.in_([row.assignment_id for row in live]),
                Directive.kind == DirectiveKind.ASSIGN_TASK,
                Directive.delivered_at.is_(None),
                Directive.cancelled_at.is_(None),
                Directive.expires_at > utcnow(),
            )
        )
        pending = {a for a in pending_ids if a is not None}
    out = []
    for row in rows:
        session = seen.get(row.session_id)
        expires = None
        if row.released_at is None and session is not None:
            last, stale_after = session
            expires = service.lease_expires_at(row.claimed_at, last, stale_after)
        out.append(
            AssignmentOut(
                assignment_id=row.assignment_id,
                task_id=row.task_id,
                session_id=row.session_id,
                machine=row.machine,
                claimed_at=row.claimed_at,
                delivered_at=row.delivered_at,
                released_at=row.released_at,
                outcome=row.outcome,
                lease_expires_at=expires,
                brief_pending=row.assignment_id in pending,
            )
        )
    return out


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
        "repo": task.repo,
        "base_branch": task.base_branch,
        "work_branch": task.work_branch,
        "pr_number": task.pr_number,
        "pr_url": task.pr_url,
        "pr_state": task.pr_state,
        "pr_head_sha": task.pr_head_sha,
    }


async def task_detail(db: AsyncSession, task_id: str, default_stale_after: timedelta) -> TaskDetail:
    # populate_existing: what the database holds now, not a copy cached
    # earlier in this request.
    task = await db.get(Task, task_id, populate_existing=True)
    if task is None:
        raise NotFound(f"no task {task_id!r}")
    live = await service.live_assignment(db, task_id)
    assignment = None
    active: list[GrantOut] = []
    if live is not None:
        [assignment] = await assignment_outs(db, [live], default_stale_after)
        active = [_grant_out(g) for g in await grants.active(db, live.assignment_id)]
    return TaskDetail(
        **_summary_fields(task, assignment),
        brief=task.brief,
        acceptance=task.acceptance,
        result=task.result,
        grants=active,
    )


def _grant_out(row: ToolGrant) -> GrantOut:
    return GrantOut(
        grant_id=row.grant_id,
        tool=row.tool,
        granted_at=row.granted_at,
        expires_at=row.expires_at,
        granted_by_kind=row.granted_by_kind,
        reason=row.reason,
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
    """Priority descending, then oldest first. Four queries in total,
    however many tasks there are (never one per task)."""
    tasks, live = await service.list_tasks(
        db, status=status, project_id=project_id, machine=machine, session_id=session_id
    )
    outs = {
        a.task_id: a for a in await assignment_outs(db, list(live.values()), settings.stale_after)
    }
    return [TaskSummary(**_summary_fields(task, outs.get(task.task_id))) for task in tasks]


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
    knowledge = await pack.for_task(db, settings, task_id, body.session_id)
    await service.assign_task(
        db, actor, task_id, body.session_id, settings=settings, knowledge=knowledge
    )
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
    return await assignment_outs(db, rows, settings.stale_after)


@router.post("/{task_id}/grants", response_model=GrantOut, status_code=status.HTTP_201_CREATED)
async def grant_tool(
    task_id: str, body: GrantRequest, db: Db, settings: SettingsDep, actor: HumanPrincipal
) -> GrantOut:
    """``answer_permission``: let the session holding this task use one of
    its permitted tools without asking, for a short time. It affects the
    session's next requests, not a prompt already on its screen."""
    lease = await service.live_assignment(db, task_id)
    if lease is None:
        if await db.get(Task, task_id) is None:
            raise NotFound(f"no task {task_id!r}")
        raise Conflict("no session holds this task")
    grant = await service.answer_permission(
        db,
        actor,
        lease.session_id,
        body.tool,
        body.ttl_seconds,
        task_id=task_id,
        settings=settings,
    )
    await db.commit()
    return _grant_out(grant)


@router.delete("/{task_id}/grants/{grant_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_grant(task_id: str, grant_id: str, db: Db, actor: HumanPrincipal) -> None:
    """End a grant now. Idempotent."""
    await service.revoke_grant(db, actor, task_id, grant_id)
    await db.commit()
