"""The Board's MCP tools: ``task_list``, ``task_claim`` and ``task_report``.

v1 gave worker sessions no way to talk to the board at all ("workers are
blind"), because a session that could list tasks could also see everyone
else's work. v2 opens exactly as much as is safe and keeps the property that
mattered:

* ``task_list`` and ``task_claim`` show and take only the **queued tasks the
  operator pinned to the caller's own machine** (``tasks.machine``). A task
  pinned to another machine, or to none, is invisible: it is not listed, and
  claiming it answers "no task", the same as for an id that does not exist.
  Work meant for anyone is still handed out by the operator (or the
  orchestrator), not grabbed;
* a task that carries tool grants cannot be claimed: handing out tools is the
  operator's decision alone;
* both tools are offered only when the board is switched on, because a claim
  hands the brief over and briefs exist only then;
* ``task_report`` needs the **session** principal (a machine token plus one
  of that machine's own sessions), derived by the server, never claimed. It
  has **no task argument**: it acts on the caller's own live lease and nothing
  else. A session that lost its lease (released, swept) holds nothing and is
  refused;
* every call is audited (``mcp.<tool>`` plus ``task.claim`` / ``task.report``).
"""

from typing import Annotated, Literal

from pydantic import BaseModel, Field

from beacon.board import directives, service
from beacon.config import Settings
from beacon.domain.tasks import TaskStatus
from beacon.errors import DomainError
from beacon.mcp.server import ToolCall, ToolRefused, tool
from beacon.models import Task
from beacon.retrieval import pack

# How many queued tasks one call lists. The operator pins few tasks to one
# machine; the cap only keeps a runaway board from flooding a session.
MAX_LISTED = 50
# The most a claim hands back: what a hook may inject at most (hookout.compose).
CLAIM_BUDGET = 10_000


def board_is_on(settings: Settings) -> bool:
    return settings.directives_enabled


class TaskReport(BaseModel):
    task_id: str
    # The task's status after the report: `review`, `blocked` or `failed`.
    status: str


class ListedTask(BaseModel):
    task_id: str
    title: str
    priority: int
    project_id: str | None
    # Another task that must be done before this one can start.
    depends_on: str | None
    attempts: int
    max_attempts: int
    # False for a task with tool grants: only the operator can assign it.
    claimable: bool


class TaskList(BaseModel):
    tasks: list[ListedTask]


class ClaimedTask(BaseModel):
    task_id: str
    # The task's status after the claim: `in_progress`.
    status: str
    # The brief, fenced as data and framed like the one a hook delivers.
    instructions: str


@tool("task_list", enabled=board_is_on)
async def task_list(call: ToolCall) -> TaskList:
    """List the queued tasks the operator pinned to this machine, best first.
    Take one with `task_claim`. Tasks pinned to other machines, or to none,
    are not shown."""
    machine = call.principal.machine_name
    if machine is None:
        raise ToolRefused("this credential names no machine")
    tasks, _ = await service.list_tasks(
        call.db, status=TaskStatus.QUEUED, machine=machine, limit=MAX_LISTED
    )
    return TaskList(
        tasks=[
            ListedTask(
                task_id=t.task_id,
                title=t.title,
                priority=t.priority,
                project_id=t.project_id,
                depends_on=t.depends_on,
                attempts=t.attempts,
                max_attempts=t.max_attempts,
                claimable=not t.permitted_tools,
            )
            for t in tasks
        ]
    )


@tool("task_claim", requires="session", enabled=board_is_on)
async def task_claim(
    call: ToolCall,
    task_id: Annotated[
        str,
        Field(
            min_length=1,
            max_length=200,
            description="A task from `task_list`. It becomes yours; its brief is returned.",
        ),
    ],
) -> ClaimedTask:
    """Take a queued task pinned to this machine for this session. You get the
    brief, and must call `task_report` when finished. A session holds one task
    at a time."""
    session_id = call.principal.session_id
    if session_id is None:  # `requires="session"` rules this out; it also narrows the type
        raise ToolRefused("task_claim needs a session")
    # Cheap refusal first, so a task of another machine costs no knowledge
    # lookup. claim_task checks the same again under the task's lock.
    task = await call.db.get(Task, task_id)
    if task is None or task.machine != call.principal.machine_name:
        raise ToolRefused(f"no task {task_id!r} for this machine")
    knowledge = await pack.for_task(call.db, call.settings, task_id, session_id)
    try:
        claimed, directive = await service.claim_task(
            call.db, call.principal, task_id, settings=call.settings, knowledge=knowledge
        )
    except DomainError as exc:
        raise ToolRefused(exc.message) from None
    return ClaimedTask(
        task_id=claimed.task_id,
        status=claimed.status.value,
        instructions=directives.render(directive, CLAIM_BUDGET),
    )


@tool("task_report", requires="session")
async def task_report(
    call: ToolCall,
    outcome: Annotated[
        Literal["done", "blocked", "failed"],
        Field(
            description=(
                "`done`: the work is finished (a human reviews it); `blocked`: you cannot "
                "go on without help; `failed`: you gave up."
            )
        ),
    ],
    result: Annotated[
        str,
        Field(
            description=(
                "What you did and what the reviewer should look at, or why you are blocked. "
                f"Plain text; anything past {service.MAX_RESULT} characters is cut."
            )
        ),
    ],
) -> TaskReport:
    """Report on the Beacon task this session was assigned: done, blocked or
    failed, with a short result. It acts only on this session's own task."""
    try:
        task = await service.report_result(
            call.db, call.principal, outcome, result, settings=call.settings
        )
    except DomainError as exc:
        # ToolRefused: the client gets the message as a tool error, and the
        # audit row says "denied".
        raise ToolRefused(exc.message) from None
    return TaskReport(task_id=task.task_id, status=task.status.value)
