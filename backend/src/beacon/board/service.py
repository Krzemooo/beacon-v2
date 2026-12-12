"""The Board's domain services: every write to tasks and their leases.

The REST routes, the MCP tools (``task_claim``, ``task_report``,
``task_create``), the lease sweep and (in a later package) confirmed chat
actions all call these functions, so each rule lives in exactly one place.
Like ``beacon.projects``, every function:

* takes the acting ``Principal`` and refuses actors that may not do this;
* raises a ``DomainError`` (``NotFound``, ``Conflict``, ``Forbidden``,
  ``Invalid``) instead of an HTTP error, so a caller without HTTP can use it;
* writes one audit row and a ``task`` notification for the panel;
* never commits: the caller owns the transaction, so the change, its audit
  row and the notification commit together or not at all.

**Locking order.** Every writer locks the task row first (``FOR UPDATE``),
then touches its assignment, grants and directives. One order everywhere
means two writers on the same task queue up instead of deadlocking. The
lease sweep never waits at all (``SKIP LOCKED``).
"""

from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit, projects
from beacon.auth.principals import SYSTEM, Principal
from beacon.board import branches, directives, grants, messages
from beacon.clock import utcnow
from beacon.config import Settings
from beacon.domain.directives import DirectiveKind
from beacon.domain.remotes import MAX_LENGTH as MAX_REMOTE
from beacon.domain.status import SessionStatus, is_stale
from beacon.domain.tasks import (
    HELD_TASK_STATUSES,
    OUTCOME_FOR_STATUS,
    TASK_TRANSITIONS,
    TERMINAL_TASK_STATUSES,
    AssignmentOutcome,
    TaskStatus,
)
from beacon.errors import Conflict, Forbidden, Invalid, NotFound, TooManyRequests
from beacon.ids import new_id
from beacon.models import AgentSession, Assignment, Directive, Project, Task, ToolGrant
from beacon.realtime.bus import notify
from beacon.worker import jobs

MAX_TITLE = 200
# A framed brief must fit Claude Code's 10,000-character context budget.
MAX_BRIEF = 6000
MAX_ACCEPTANCE = 2000
MAX_RESULT = 8000
# A session's brief leaves room for the note Beacon appends to it
# (_filed_note): under 300 characters with the longest session id.
MAX_FILED_BRIEF = MAX_BRIEF - 500

# Who may change the board. Machines and sessions may not: a session's only
# writes are reporting on its own task (report_result) and filing a new one
# for the operator to judge (file_task), each with its own narrow rules.
BOARD_ACTORS = frozenset({"human", "orchestrator", "policy", "system"})


def _one_line(value: str) -> str:
    # A title is shown on one line and goes into the session's context, so
    # newlines and runs of whitespace become single spaces.
    return " ".join(value.split())


def _title_not_blank(value: str) -> str:
    value = _one_line(value)
    if not value:
        raise ValueError("title must not be blank")
    return value


def _brief_not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("brief must not be blank")
    return value


# Annotated[type, ...] attaches validation to a type, so TaskSpec and
# TaskPatch share the same rules by sharing the type.
Title = Annotated[str, Field(min_length=1, max_length=MAX_TITLE), AfterValidator(_title_not_blank)]
Brief = Annotated[str, Field(min_length=1, max_length=MAX_BRIEF), AfterValidator(_brief_not_blank)]
FiledBrief = Annotated[
    str, Field(min_length=1, max_length=MAX_FILED_BRIEF), AfterValidator(_brief_not_blank)
]
Acceptance = Annotated[str, Field(max_length=MAX_ACCEPTANCE)]
Priority = Annotated[int, Field(ge=-1000, le=1000)]
MaxAttempts = Annotated[int, Field(ge=1, le=20)]
Tools = Annotated[list[Annotated[str, Field(max_length=200)]], Field(max_length=grants.MAX_TOOLS)]
Ident = Annotated[str, Field(min_length=1, max_length=200)]
# A repository in any spelling ``normalize_remote`` understands, and a branch
# name. These only bound the input; the rules are in ``branches.settle``.
Repo = Annotated[str, Field(min_length=1, max_length=MAX_REMOTE)]
Branch = Annotated[str, Field(min_length=1, max_length=branches.MAX_BRANCH)]


class TaskSpec(BaseModel):
    """A new task. Also the body of ``POST /api/tasks``."""

    title: Title
    brief: Brief
    project_id: Ident | None = None
    machine: Ident | None = None
    priority: Priority = 0
    depends_on: Ident | None = None
    acceptance: Acceptance | None = None
    max_attempts: MaxAttempts = 3
    # Exact tool names the session may be granted while it holds the task.
    permitted_tools: Tools | None = None
    # For a task of a project that owns repositories: which one (needed
    # only when there are several) and the branch the work starts from
    # (default ``main``). See ``branches.py``.
    repo: Repo | None = None
    base_branch: Branch | None = None


class TaskPatch(BaseModel):
    """Only the fields present change; ``null`` clears an optional field
    (for ``repo`` and ``base_branch``: back to the default).

    There is no ``status`` here on purpose: a transition has rules and side
    effects that a title edit must never trigger by accident. Unknown fields
    are refused (422), so ``{"status": "done"}`` fails loudly instead of
    being silently ignored.
    """

    model_config = ConfigDict(extra="forbid")

    title: Title | None = None
    brief: Brief | None = None
    project_id: Ident | None = None
    machine: Ident | None = None
    priority: Priority | None = None
    depends_on: Ident | None = None
    acceptance: Acceptance | None = None
    max_attempts: MaxAttempts | None = None
    permitted_tools: Tools | None = None
    # Only while the task is queued: once a session has the brief, the
    # branch it was told to work on must stay the task's branch.
    repo: Repo | None = None
    base_branch: Branch | None = None


class FiledTask(BaseModel):
    """What a session says about a task it files (MCP ``task_create``). Only
    the content: who runs it, where and with what is decided in ``file_task``,
    not by the session."""

    model_config = ConfigDict(extra="forbid")

    title: Title
    brief: FiledBrief
    acceptance: Acceptance | None = None


# Fields that may not be cleared with null.
_REQUIRED = frozenset({"title", "brief", "priority", "max_attempts"})
# Fields that are not set as they come: together with the project they
# decide the task's branch (_branch_changes).
_BRANCH_FIELDS = frozenset({"repo", "base_branch"})

ReportOutcome = Literal["done", "blocked", "failed"]
# done goes to review, always: a human (or a confirmed action) judges the
# result against the task's acceptance criteria.
REPORT_STATUS: dict[str, TaskStatus] = {
    "done": TaskStatus.REVIEW,
    "blocked": TaskStatus.BLOCKED,
    "failed": TaskStatus.FAILED,
}


def lease_expires_at(
    claimed_at: datetime, last_event_received_at: datetime, stale_after: timedelta
) -> datetime:
    """When a live lease runs out. Not stored: every event the session sends
    pushes it further, so a session that keeps working keeps its task. It is
    the board's own staleness rule, so "gone dark" has one definition:
    ``stale_after`` is the session's project's threshold (else the server
    default), the same one its ``stale`` flag uses."""
    return max(claimed_at, last_event_received_at) + stale_after


def _check_actor(actor: Principal) -> None:
    if actor.kind not in BOARD_ACTORS:
        raise Forbidden(f"a {actor.kind} cannot change the board")


def _check_tools_actor(actor: Principal, tools: list[str] | None) -> None:
    """Granting tools is the operator's decision alone. An orchestrator that
    could do it would turn "decide what runs next" into "decide what runs
    next, with whatever tools it likes". ``None`` grants nothing, so it passes."""
    if tools is not None and actor.kind != "human":
        raise Forbidden("only a human can set permitted_tools")


async def announce(db: AsyncSession, task: Task) -> None:
    """Tell open panels a task changed, once the transaction commits. Small
    on purpose: the panel re-reads the task list on a ``task`` frame."""
    await notify(db, "task", {"task_id": task.task_id, "status": task.status.value})


async def lock_task(db: AsyncSession, task_id: str) -> Task:
    """The task, locked until the transaction ends (``SELECT ... FOR UPDATE``).

    ``populate_existing`` re-reads the row even if this session already holds
    a copy: after waiting for another writer's lock, the old copy is stale.
    """
    task = await db.scalar(
        select(Task)
        .where(Task.task_id == task_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if task is None:
        raise NotFound(f"no task {task_id!r}")
    return task


async def _check_project(db: AsyncSession, project_id: str | None) -> None:
    if project_id is None:
        return
    archived = await db.execute(select(Project.archived_at).where(Project.project_id == project_id))
    row = archived.one_or_none()
    if row is None:
        raise NotFound(f"no project {project_id!r}")
    if row.archived_at is not None:
        raise Conflict("that project is archived")


async def _check_dependency(db: AsyncSession, task_id: str | None, depends_on: str) -> None:
    """``depends_on`` exists and following the chain never comes back to
    ``task_id`` (a cycle would make both tasks unassignable forever)."""
    if await db.scalar(select(Task.task_id).where(Task.task_id == depends_on)) is None:
        raise NotFound(f"no task {depends_on!r} to depend on")
    seen: set[str] = set()
    current: str | None = depends_on
    # `seen` stops the walk on an older cycle, which is not this edit's doing.
    while current is not None and current not in seen:
        if current == task_id:
            raise Invalid("a task cannot depend on itself, directly or through others")
        seen.add(current)
        current = await db.scalar(select(Task.depends_on).where(Task.task_id == current))


async def create_task(db: AsyncSession, actor: Principal, spec: TaskSpec) -> Task:
    """Queue a new task.

    ``depends_on`` is checked for existence here and for completion at
    assign time: a plan is written before its first step runs, so queueing
    B before A is done is normal; starting B early is the error.
    """
    _check_actor(actor)
    _check_tools_actor(actor, spec.permitted_tools)
    task = await _insert_task(db, actor, spec)
    audit.record(db, actor, "task.create", target=task.task_id, payload=spec.model_dump())
    await announce(db, task)
    return task


async def file_task(
    db: AsyncSession, session: Principal, filed: FiledTask, *, settings: Settings
) -> Task:
    """A session files a task for work it found outside its own (MCP
    ``task_create``): a bug next to the code it changes, a missing test.

    The session chooses only what the task says. Who runs it, and with what,
    stays with the operator: the task is queued in the session's own project
    and repository, pinned to no machine (only pinned tasks can be claimed,
    so no session can take it), with no tool grants and the default
    priority. A human or the orchestrator reads it on the board, then
    assigns or cancels it. The brief ends with a note naming the session
    and the task it held, if any.

    Raises:
        Forbidden: not a session, or a session that belongs to no project.
        TooManyRequests: this session filed ``task_create_per_hour`` tasks
            in the last hour.
    """
    if session.kind != "session" or session.session_id is None:
        raise Forbidden("only a session can file a task")
    if session.project_id is None:
        raise Forbidden("this session belongs to no Beacon project (map its repository first)")
    # FOR UPDATE on the session's row: concurrent calls of one session queue
    # up here, so they cannot all pass the limit below at once. No task row
    # is locked in this transaction, so this cannot deadlock with a writer
    # that locks a task first.
    remote = await db.scalar(
        select(AgentSession.git_remote)
        .where(AgentSession.session_id == session.session_id)
        .with_for_update()
    )
    filed_last_hour = await db.scalar(
        select(func.count())
        .select_from(Task)
        .where(
            Task.created_by_kind == "session",
            Task.created_by_id == session.session_id,
            Task.created_at > utcnow() - timedelta(hours=1),
        )
    )
    limit = settings.task_create_per_hour
    if filed_last_hour is not None and filed_last_hour >= limit:
        raise TooManyRequests(
            f"over {limit} tasks an hour from one session; "
            "note the rest in your report or the ledger"
        )
    origin = await db.scalar(
        select(Assignment.task_id).where(
            Assignment.session_id == session.session_id, Assignment.released_at.is_(None)
        )
    )
    spec = TaskSpec(
        title=filed.title,
        brief=filed.brief + _filed_note(session.session_id, origin),
        acceptance=filed.acceptance,
        project_id=session.project_id,
        # The session's project owns this repository (that is how the
        # session got its project), so the task's branch starts there.
        repo=remote,
    )
    task = await _insert_task(db, session, spec)
    audit.record(
        db,
        session,
        "task.create",
        target=task.task_id,
        payload={**spec.model_dump(), "origin_task_id": origin},
    )
    await announce(db, task)
    return task


def _filed_note(session_id: str, origin: str | None) -> str:
    doing = f"while working on task {origin}" if origin else "while holding no task"
    return f"\n\n---\nFiled by Beacon session {session_id} {doing}."


async def _insert_task(db: AsyncSession, actor: Principal, spec: TaskSpec) -> Task:
    """Add ``spec`` as a queued task created by ``actor``. The caller has
    already decided that ``actor`` may; this checks what the spec names."""
    tools = grants.normalise_tools(spec.permitted_tools)
    await _check_project(db, spec.project_id)
    if spec.depends_on is not None:
        await _check_dependency(db, None, spec.depends_on)

    task_id = new_id()
    branch = await branches.settle(
        db,
        task_id=task_id,
        project_id=spec.project_id,
        repo=spec.repo,
        base_branch=spec.base_branch,
    )
    now = utcnow()
    task = Task(
        task_id=task_id,
        title=spec.title,
        brief=spec.brief,
        project_id=spec.project_id,
        machine=spec.machine,
        status=TaskStatus.QUEUED,
        priority=spec.priority,
        depends_on=spec.depends_on,
        acceptance=spec.acceptance,
        attempts=0,
        max_attempts=spec.max_attempts,
        permitted_tools=tools,
        created_at=now,
        updated_at=now,
        created_by_kind=actor.kind,
        created_by_id=actor.id,
        **branches.columns(branch),
    )
    db.add(task)
    await db.flush()
    return task


async def _branch_changes(db: AsyncSession, task: Task, patch: TaskPatch) -> dict[str, Any]:
    """What an edit does to the task's branch, as column changes.

    The branch is settled again, by the rules of a new task, whenever the
    edit names a repo or base branch or moves the task to another project.

    Raises:
        Conflict: the branch would change and the task is no longer queued.
    """
    sent = patch.model_fields_set
    project_id = patch.project_id if "project_id" in sent else task.project_id
    moved = project_id != task.project_id
    if not moved and not sent & _BRANCH_FIELDS:
        return {}
    # A field left out keeps its value, but only within the same project:
    # another project has other repositories and other branches.
    kept = None if moved else branches.of(task)
    repo = kept.repo if kept else None
    base_branch = kept.base_branch if kept else None
    if "repo" in sent:
        repo = patch.repo
    if "base_branch" in sent:
        base_branch = patch.base_branch
    settled = await branches.settle(
        db, task_id=task.task_id, project_id=project_id, repo=repo, base_branch=base_branch
    )
    changes = {
        name: value
        for name, value in branches.columns(settled).items()
        if getattr(task, name) != value
    }
    if changes and task.status is not TaskStatus.QUEUED:
        raise Conflict(
            "the repository and base branch can change only while the task is queued "
            f"(this one is {task.status.value})"
        )
    return changes


async def update_task(db: AsyncSession, actor: Principal, task_id: str, patch: TaskPatch) -> Task:
    """Edit a task. Editing a held task changes the next attempt only: the
    brief a session already received was a snapshot. Its branch is the
    exception: it can change only while the task is queued."""
    _check_actor(actor)
    sent = patch.model_fields_set
    for name in sent & _REQUIRED:
        if getattr(patch, name) is None:
            raise Invalid(f"{name} cannot be cleared")
    if "permitted_tools" in sent:
        _check_tools_actor(actor, patch.permitted_tools)

    task = await lock_task(db, task_id)
    changes: dict[str, Any] = {}
    for name in sorted(sent - _BRANCH_FIELDS):
        value = getattr(patch, name)
        if name == "permitted_tools":
            value = grants.normalise_tools(value)
        elif name == "project_id":
            await _check_project(db, value)
        elif name == "depends_on" and value is not None:
            await _check_dependency(db, task_id, value)
        if getattr(task, name) != value:
            changes[name] = value
    changes.update(await _branch_changes(db, task, patch))
    if not changes:
        return task  # an empty or no-op PATCH changes nothing and audits nothing

    for name, value in changes.items():
        setattr(task, name, value)
    task.updated_at = utcnow()
    await db.flush()
    audit.record(db, actor, "task.update", target=task_id, payload=changes)
    await announce(db, task)
    return task


async def live_assignment(db: AsyncSession, task_id: str) -> Assignment | None:
    return await db.scalar(
        select(Assignment).where(Assignment.task_id == task_id, Assignment.released_at.is_(None))
    )


async def assign_task(
    db: AsyncSession,
    actor: Principal,
    task_id: str,
    session_id: str,
    *,
    settings: Settings,
    knowledge: str | None = None,
) -> Task:
    """Lease a queued task to one session, on behalf of the operator or the
    orchestrator (``_assign`` has the checks)."""
    _check_actor(actor)
    task, _ = await _assign(db, actor, task_id, session_id, settings=settings, knowledge=knowledge)
    return task


async def claim_task(
    db: AsyncSession,
    session: Principal,
    task_id: str,
    *,
    settings: Settings,
    knowledge: str | None = None,
) -> tuple[Task, Directive]:
    """A session takes a queued task for itself (MCP ``task_claim``).

    The session may take only a task pinned to its own machine, and only one
    without tool grants: handing out tools is the operator's decision alone
    (``_check_tools_actor``). Everything else ``assign_task`` checks applies
    too. The brief is delivered at once, as the returned directive, because
    the session asked for it. Needs the board switched on: without briefs
    there would be nothing to hand over.
    """
    if session.kind != "session" or session.session_id is None:
        raise Forbidden("only a session can claim a task")
    if not settings.directives_enabled:
        raise Conflict("the board is switched off on this server")
    task, directive = await _assign(
        db,
        session,
        task_id,
        session.session_id,
        settings=settings,
        knowledge=knowledge,
        claimed_by_session=True,
    )
    if directive is None:  # not reachable with directives on; keeps the type honest
        raise Conflict("the brief could not be queued")
    return task, directive


async def _assign(
    db: AsyncSession,
    actor: Principal,
    task_id: str,
    session_id: str,
    *,
    settings: Settings,
    knowledge: str | None = None,
    claimed_by_session: bool = False,
) -> tuple[Task, Directive | None]:
    """Lease a queued task to one session.

    ``knowledge`` is text the caller chose to go with the brief (the pack of
    ``retrieval/pack.py``). The board only carries it: it imports nothing
    from the AI side, so whoever may reach the embedder builds it.

    Checks, each a different way the assignment would be wrong: the task is
    queued; the session exists, is not done and not stale; the machine and
    project match; a dependency is done; attempts remain; the session holds
    no other task. The claim itself is a conditional UPDATE (``WHERE status =
    'queued'``) that must return one row, backed by two partial unique
    indexes, so of two concurrent assigns exactly one wins.
    """
    task = await lock_task(db, task_id)
    if claimed_by_session and (task.machine is None or task.machine != actor.machine_name):
        # Not "wrong machine": work pinned elsewhere, or to nobody, is simply
        # not visible to this session, so nothing can be learned about it.
        raise NotFound(f"no task {task_id!r} for this machine")
    if claimed_by_session and task.permitted_tools:
        raise Forbidden("this task carries tool grants: the operator assigns it")
    if task.status is not TaskStatus.QUEUED:
        raise Conflict(f"only a queued task can be assigned (this one is {task.status.value})")

    session = await db.get(AgentSession, session_id, populate_existing=True)
    if session is None:
        raise NotFound(f"no session {session_id!r}")
    now = utcnow()
    if session.status is SessionStatus.DONE:
        raise Conflict("that session has ended")
    stale_after = await projects.stale_after_for(db, session.project_id, settings.stale_after)
    if is_stale(session.status, session.last_event_received_at, now, stale_after):
        raise Conflict("that session is stale (it has not reported recently)")
    if task.machine is not None and task.machine != session.machine:
        raise Conflict(
            f"task is pinned to machine {task.machine!r}, session is on {session.machine!r}"
        )
    if task.project_id is not None and task.project_id != session.project_id:
        raise Conflict("the session belongs to a different project than the task")
    if task.depends_on is not None:
        parent = await db.scalar(select(Task.status).where(Task.task_id == task.depends_on))
        if parent is not TaskStatus.DONE:
            shown = parent.value if parent is not None else "missing"
            raise Conflict(f"depends on task {task.depends_on}, which is {shown}, not done")
    if task.attempts >= task.max_attempts:
        raise Conflict(
            f"already attempted {task.attempts} times (max_attempts={task.max_attempts})"
        )
    held = await db.scalar(
        select(Assignment.task_id).where(
            Assignment.session_id == session_id, Assignment.released_at.is_(None)
        )
    )
    if held is not None:
        raise Conflict(f"that session already holds task {held}")

    # A SAVEPOINT around every write: if the insert below loses a race on a
    # unique index, the task's UPDATE is undone with it, even for a caller
    # that catches the Conflict and commits something else.
    try:
        async with db.begin_nested():
            claimed = await db.scalar(
                update(Task)
                .where(Task.task_id == task_id, Task.status == TaskStatus.QUEUED)
                .values(status=TaskStatus.ASSIGNED, attempts=Task.attempts + 1, updated_at=now)
                .returning(Task.task_id)
            )
            if claimed is None:
                raise Conflict("the task was claimed by someone else")
            assignment = Assignment(
                assignment_id=new_id(),
                task_id=task_id,
                session_id=session_id,
                machine=session.machine,
                claimed_at=now,
            )
            db.add(assignment)
            await db.flush()
            directive = await _on_assigned(
                db, actor, task, assignment, settings=settings, now=now, knowledge=knowledge
            )
    except IntegrityError:
        raise Conflict("the task or the session was assigned at the same moment") from None

    await db.refresh(task)
    if claimed_by_session and directive is not None:
        await _deliver_now(db, task, assignment, directive, now)
    audit.record(
        db,
        actor,
        "task.claim" if claimed_by_session else "task.assign",
        target=task_id,
        payload={"session_id": session_id},
    )
    await announce(db, task)
    return task, directive


async def _deliver_now(
    db: AsyncSession, task: Task, assignment: Assignment, directive: Directive, now: datetime
) -> None:
    """Count the brief as delivered: a claiming session gets it in its own
    tool result, so no hook has to carry it, and a hook that did would hand
    the same brief over twice."""
    await directives.claim(db, directive.directive_id, None, now)
    assignment.delivered_at = now
    task.status = TaskStatus.IN_PROGRESS
    task.updated_at = now
    await db.flush()


async def _on_assigned(
    db: AsyncSession,
    actor: Principal,
    task: Task,
    assignment: Assignment,
    *,
    settings: Settings,
    now: datetime,
    knowledge: str | None,
) -> Directive | None:
    """What else an assignment creates: the brief to deliver (when
    directives are on; it is returned) and the tool grants (when the task has
    an allowlist)."""
    # A withdrawal still waiting from an earlier attempt of this task on this
    # session would now contradict the new brief.
    await directives.cancel(
        db,
        now=now,
        task_id=task.task_id,
        session_id=assignment.session_id,
        kinds=[DirectiveKind.WITHDRAW_TASK],
    )
    branch = branches.of(task)
    directive = await directives.queue(
        db,
        actor,
        DirectiveKind.ASSIGN_TASK,
        {
            "task_id": task.task_id,
            "title": task.title,
            "brief": task.brief,
            "acceptance": task.acceptance,
            "knowledge": knowledge,
            "branch": asdict(branch) if branch is not None else None,
        },
        session_id=assignment.session_id,
        task_id=task.task_id,
        assignment_id=assignment.assignment_id,
        settings=settings,
        now=now,
    )
    # Grants only when permissions are on: like briefs, nothing is stored
    # while the switch is off, so turning it on never activates old grants.
    if settings.permissions_enabled:
        for tool in grants.parse_tools(task.permitted_tools):
            db.add(
                grants.new_grant(
                    assignment.assignment_id,
                    tool,
                    actor,
                    reason="assignment",
                    now=now,
                    ttl=timedelta(seconds=settings.tool_grant_ttl_seconds),
                )
            )
        await db.flush()
    return directive


async def end_attempt(
    db: AsyncSession,
    actor: Principal,
    task: Task,
    outcome: AssignmentOutcome,
    *,
    tell_session: bool,
    settings: Settings,
) -> Assignment | None:
    """Release the task's live lease, if any, recording why. Idempotent.

    Also ends everything that hangs off the lease: its tool grants, and any
    brief not yet delivered. ``tell_session``: if the brief *was* delivered,
    queue a ``withdraw_task`` so the session learns the work is no longer its
    own (not when the session itself reported, or has ended).
    """
    now = utcnow()
    # RETURNING an entity: SQLAlchemy builds the Assignment object from the
    # row the UPDATE changed, in the same round trip.
    released: Assignment | None = await db.scalar(
        update(Assignment)
        .where(Assignment.task_id == task.task_id, Assignment.released_at.is_(None))
        .values(released_at=now, outcome=outcome.value)
        .returning(Assignment)
        .execution_options(populate_existing=True)
    )
    if released is None:
        return None
    await _on_released(db, actor, task, released, tell_session=tell_session, settings=settings)
    return released


async def _on_released(
    db: AsyncSession,
    actor: Principal,
    task: Task,
    assignment: Assignment,
    *,
    tell_session: bool,
    settings: Settings,
) -> None:
    """End what hung off the lease: a brief not yet delivered is cancelled;
    one already delivered gets a ``withdraw_task`` when ``tell_session``."""
    now = assignment.released_at or utcnow()
    await grants.revoke_for_assignment(db, assignment.assignment_id, now)
    await directives.cancel(
        db, now=now, assignment_id=assignment.assignment_id, kinds=[DirectiveKind.ASSIGN_TASK]
    )
    if tell_session and assignment.delivered_at is not None:
        await directives.queue(
            db,
            actor,
            DirectiveKind.WITHDRAW_TASK,
            {"task_id": task.task_id, "title": task.title, "reason": assignment.outcome},
            session_id=assignment.session_id,
            task_id=task.task_id,
            assignment_id=assignment.assignment_id,
            settings=settings,
            now=now,
        )


async def release_task(
    db: AsyncSession, actor: Principal, task_id: str, *, settings: Settings
) -> Task:
    """Take the work back from its session and put it back in the queue.

    ``attempts`` is kept: the session did get a go, and refunding it would
    let a task be released around its retry bound forever.
    """
    _check_actor(actor)
    task = await lock_task(db, task_id)
    if task.status not in HELD_TASK_STATUSES:
        raise Conflict(f"a {task.status.value} task is not held by any session")
    await end_attempt(
        db, actor, task, AssignmentOutcome.RELEASED, tell_session=True, settings=settings
    )
    task.status = TaskStatus.QUEUED
    task.updated_at = utcnow()
    await db.flush()
    audit.record(db, actor, "task.release", target=task_id)
    await announce(db, task)
    return task


def _check_result(result: str | None) -> None:
    if result is not None and len(result) > MAX_RESULT:
        raise Invalid(f"result is longer than {MAX_RESULT} characters")


def _allowed(current: TaskStatus) -> str:
    return ", ".join(sorted(s.value for s in TASK_TRANSITIONS[current])) or "nothing"


async def _move(
    db: AsyncSession,
    actor: Principal,
    task: Task,
    target: TaskStatus,
    result: str | None,
    *,
    tell_session: bool,
    settings: Settings,
) -> bool:
    """Move ``task`` to ``target`` (already locked). False when it was
    already there (idempotent: only the result is updated)."""
    current = task.status
    if target is current:
        if result is not None:
            task.result = result
            task.updated_at = utcnow()
        return False
    if target not in TASK_TRANSITIONS[current]:
        raise Conflict(
            f"cannot move a {current.value} task to {target.value} (allowed: {_allowed(current)})"
        )
    if current in HELD_TASK_STATUSES and target not in HELD_TASK_STATUSES:
        await end_attempt(
            db,
            actor,
            task,
            OUTCOME_FOR_STATUS[target],
            tell_session=tell_session,
            settings=settings,
        )
    task.status = target
    if result is not None:
        task.result = result
    task.updated_at = utcnow()
    return True


async def set_task_status(
    db: AsyncSession,
    actor: Principal,
    task_id: str,
    status: TaskStatus,
    result: str | None = None,
    *,
    settings: Settings,
) -> Task:
    """Move a task through its lifecycle (``domain/tasks.TASK_TRANSITIONS``).

    An illegal move is a ``Conflict`` naming the allowed ones; re-asserting
    the current status is idempotent. Leaving a held state ends the attempt,
    with the new status as the assignment's outcome.
    """
    _check_actor(actor)
    _check_result(result)
    if status is TaskStatus.ASSIGNED:
        raise Invalid("assign a task to a session with the assign action, not by status")
    task = await lock_task(db, task_id)
    previous = task.status
    moved = await _move(db, actor, task, status, result, tell_session=True, settings=settings)
    await db.flush()
    if moved or result is not None:
        audit.record(
            db,
            actor,
            "task.status",
            target=task_id,
            payload={"from": previous.value, "to": status.value, "result": result},
        )
        await announce(db, task)
    return task


async def report_result(
    db: AsyncSession,
    session: Principal,
    outcome: ReportOutcome,
    result: str,
    *,
    settings: Settings,
) -> Task:
    """A worker session reports on the task it holds (MCP ``task_report``).

    There is no task id argument: the session acts on its own live lease
    and nothing else, so it can enumerate nothing. A session that lost its
    lease (released, swept) holds nothing and is refused. ``result`` is
    truncated, not refused: losing a long report would be worse.
    """
    if session.kind != "session" or session.session_id is None:
        raise Forbidden("only a session can report on its task")
    target = REPORT_STATUS[outcome]
    result = result[:MAX_RESULT]

    held = await db.scalar(
        select(Assignment.task_id).where(
            Assignment.session_id == session.session_id, Assignment.released_at.is_(None)
        )
    )
    if held is None:
        raise NotFound("this session holds no task")
    task = await lock_task(db, held)
    # Re-checked under the task's lock: the lease may have been released
    # between the lookup above and the lock.
    lease = await db.scalar(
        select(Assignment)
        .where(
            Assignment.task_id == task.task_id,
            Assignment.session_id == session.session_id,
            Assignment.released_at.is_(None),
        )
        .execution_options(populate_existing=True)
    )
    if lease is None or task.status not in HELD_TASK_STATUSES:
        raise Conflict("this session no longer holds that task")
    if session.machine_name is not None and lease.machine != session.machine_name:
        raise Forbidden("the lease belongs to another machine")

    previous = task.status
    await _move(db, session, task, target, result, tell_session=False, settings=settings)
    if outcome == "done" and task.work_branch is not None and settings.github_enabled:
        # The work is pushed (or should be): find the branch's pull request,
        # or open it. In this transaction, so no report is left without it.
        await jobs.enqueue(db, branches.PR_LINK_JOB, {"task_id": task.task_id})
    await db.flush()
    audit.record(
        db,
        session,
        "task.report",
        target=task.task_id,
        payload={"from": previous.value, "outcome": outcome, "result": result},
    )
    await announce(db, task)
    return task


async def list_tasks(
    db: AsyncSession,
    *,
    status: TaskStatus | None = None,
    project_id: str | None = None,
    machine: str | None = None,
    session_id: str | None = None,
    limit: int = 500,
) -> tuple[Sequence[Task], dict[str, Assignment]]:
    """The board: live work before finished work, then best first (priority
    descending, then FIFO). Two queries (tasks, then their live leases),
    however many tasks there are.

    The list is capped, and finished tasks never leave the table, so they
    sort last: otherwise enough old ones would push live work off the board.
    """
    query = select(Task)
    finished = Task.status.in_(TERMINAL_TASK_STATUSES)
    if status is not None:
        query = query.where(Task.status == status)
    if project_id is not None:
        query = query.where(Task.project_id == project_id)
    if machine is not None:
        query = query.where(Task.machine == machine)
    if session_id is not None:
        query = query.where(
            Task.task_id.in_(
                select(Assignment.task_id).where(
                    Assignment.session_id == session_id, Assignment.released_at.is_(None)
                )
            )
        )
    tasks = (
        await db.scalars(
            query.order_by(
                finished,
                # Live work: best first. Finished work: newest first, so a cap
                # keeps what happened lately, not what happened first.
                case((finished, 0), else_=Task.priority).desc(),
                case((finished, Task.updated_at)).desc().nulls_last(),
                Task.created_at,
            ).limit(limit)
        )
    ).all()
    ids = [task.task_id for task in tasks]
    live = await db.scalars(
        select(Assignment).where(Assignment.task_id.in_(ids), Assignment.released_at.is_(None))
    )
    return tasks, {a.task_id: a for a in live}


async def deliver_next_directive(
    db: AsyncSession, session_id: str, hook: str, event_id: str
) -> Directive | None:
    """Claim the next directive ``hook`` can carry to this session, or None.

    Called by the directives contributor, inside the event's transaction. A
    brief is delivered only while its lease is live (checked under the
    task's lock, like every other write). Delivering it records
    ``assignments.delivered_at`` and moves the task ``assigned ->
    in_progress``, with ``system`` as the actor. An operator's reply belongs
    to no task: claiming it is the whole delivery (``messages``).
    """
    now = utcnow()
    directive = await directives.next_for(db, session_id, hook, now)
    if directive is None:
        return None
    task = lease = None
    if directive.kind == DirectiveKind.ASSIGN_TASK:
        if directive.task_id is None or directive.assignment_id is None:
            return None
        task = await lock_task(db, directive.task_id)
        lease = await db.scalar(
            select(Assignment)
            .where(
                Assignment.assignment_id == directive.assignment_id,
                Assignment.session_id == session_id,
                Assignment.released_at.is_(None),
            )
            .execution_options(populate_existing=True)
        )
        if lease is None or task.status not in HELD_TASK_STATUSES:
            return None  # the lease ended meanwhile; nothing to deliver
    if not await directives.claim(db, directive.directive_id, event_id, now):
        return None
    if task is not None and lease is not None:
        lease.delivered_at = now
        if task.status is TaskStatus.ASSIGNED:
            task.status = TaskStatus.IN_PROGRESS
        task.updated_at = now
        await db.flush()
        audit.record(
            db,
            SYSTEM,
            "task.deliver",
            target=task.task_id,
            payload={"session_id": session_id, "event_id": event_id},
        )
        await announce(db, task)
    if directive.kind == DirectiveKind.OPERATOR_MESSAGE:
        await messages.record_delivery(db, directive, event_id)
    return directive


async def answer_permission(
    db: AsyncSession,
    actor: Principal,
    session_id: str,
    tool_name: str,
    ttl_seconds: int | None = None,
    *,
    task_id: str | None = None,
    settings: Settings,
) -> ToolGrant:
    """Let this session's next requests for ``tool_name`` through, briefly.

    Only a human may do this (ADR-037 forbids setting ``answer_permission``
    to ``auto``, so a confirmed chat action passes the approving human). The
    tool must be on the allowlist of the task the session holds right now.
    It cannot answer the prompt already on screen: that hook returned within
    seconds. ``task_id``, when given, must be the task the session holds.
    """
    if actor.kind != "human":
        raise Forbidden("only a human can answer a permission request")
    if not settings.permissions_enabled:
        raise Conflict("tool grants are switched off (BEACON_PERMISSIONS_ENABLED)")
    tool = grants.check_tool(tool_name)
    cap = settings.permission_answer_ttl_seconds
    if ttl_seconds is not None and ttl_seconds <= 0:
        raise Invalid("ttl_seconds must be positive")
    ttl = timedelta(seconds=min(ttl_seconds or cap, cap))

    held = await db.scalar(
        select(Assignment.task_id).where(
            Assignment.session_id == session_id, Assignment.released_at.is_(None)
        )
    )
    if held is None:
        raise NotFound("that session holds no task")
    if task_id is not None and held != task_id:
        raise Conflict("that task is not held by a session")
    task = await lock_task(db, held)
    lease = await db.scalar(
        select(Assignment)
        .where(
            Assignment.task_id == held,
            Assignment.session_id == session_id,
            Assignment.released_at.is_(None),
        )
        .execution_options(populate_existing=True)
    )
    if lease is None or task.status not in HELD_TASK_STATUSES:
        raise Conflict("the session no longer holds that task")
    if tool not in grants.parse_tools(task.permitted_tools):
        raise Forbidden(f"{tool} is not one of this task's permitted tools")

    grant = grants.new_grant(
        lease.assignment_id, tool, actor, reason="answer_permission", now=utcnow(), ttl=ttl
    )
    db.add(grant)
    await db.flush()
    audit.record(
        db,
        actor,
        "task.grant",
        target=task.task_id,
        payload={"session_id": session_id, "tool": tool, "ttl_seconds": ttl.total_seconds()},
    )
    await announce(db, task)
    return grant


async def revoke_grant(db: AsyncSession, actor: Principal, task_id: str, grant_id: str) -> None:
    """End one grant now. Idempotent: revoking a revoked grant changes nothing."""
    _check_actor(actor)
    task = await lock_task(db, task_id)
    grant = await db.scalar(
        select(ToolGrant)
        .join(Assignment, Assignment.assignment_id == ToolGrant.assignment_id)
        .where(ToolGrant.grant_id == grant_id, Assignment.task_id == task_id)
    )
    if grant is None:
        raise NotFound(f"no grant {grant_id!r} on task {task_id!r}")
    if grant.revoked_at is not None:
        return
    grant.revoked_at = utcnow()
    await db.flush()
    audit.record(db, actor, "task.grant_revoke", target=task_id, payload={"grant_id": grant_id})
    await announce(db, task)
