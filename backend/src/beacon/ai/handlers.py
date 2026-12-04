"""What each chat action actually does, once approved (or under ``auto``).

Every handler calls the same service the panel's own buttons call, with the
proposal's actor (the approving human, or ``policy``). So a chat action can
never do more than the operator could do by hand, and every rule the board
enforces (a queued task only, a live session only, the task's tool
allowlist...) applies unchanged. A refusal is raised as the service raised
it; the executor stores its message verbatim.

``send_to_session``, ``start_session`` and ``stop_session`` need a process
on the session's machine to reach into the terminal. That is the machine
agent of PLAN-009; until one registers a ``SessionControl`` here, those
actions fail with a clear "no machine agent connected".
"""

from typing import Any, Protocol

from sqlalchemy import select

from beacon.ai import actions
from beacon.ai.executor import ActionContext, ActionFailed, handles
from beacon.board import service as board
from beacon.domain.actions import ActionName, ProposalStatus
from beacon.domain.sessions import acknowledge_session
from beacon.errors import Conflict, NotFound
from beacon.models import Project, Proposal
from beacon.retrieval import pack


@handles(ActionName.CREATE_TASK)
async def create_task(ctx: ActionContext, payload: actions.CreateTask) -> dict[str, Any]:
    project_id = None
    if payload.project is not None:
        # The model knows projects by slug (that is what list_sessions shows).
        project_id = await ctx.db.scalar(
            select(Project.project_id).where(Project.slug == payload.project)
        )
        if project_id is None:
            raise NotFound(f"no project with slug {payload.project!r}")
    spec = board.TaskSpec(
        title=payload.title,
        brief=payload.brief,
        project_id=project_id,
        machine=payload.machine,
        priority=payload.priority,
        acceptance=payload.acceptance,
        # Never set here: granting tools is the operator's call alone.
        permitted_tools=None,
    )
    task = await board.create_task(ctx.db, ctx.actor, spec)
    return {"task_id": task.task_id, "status": task.status.value}


async def _task_from_proposal(ctx: ActionContext, proposal_id: str) -> str:
    """The task an earlier create_task proposal of this conversation made."""
    earlier = await ctx.db.get(Proposal, proposal_id)
    if (
        earlier is None
        or earlier.conversation_id != ctx.proposal.conversation_id
        or earlier.action != ActionName.CREATE_TASK.value
    ):
        raise NotFound(f"no create_task proposal {proposal_id!r} in this conversation")
    if earlier.status != ProposalStatus.EXECUTED.value or not earlier.result:
        raise Conflict(
            f"create_task proposal {proposal_id} has not run (it is {earlier.status}); "
            "approve it first"
        )
    return str(earlier.result["task_id"])


@handles(ActionName.ASSIGN_TASK)
async def assign_task(ctx: ActionContext, payload: actions.AssignTask) -> dict[str, Any]:
    if payload.task_id is not None:
        task_id = payload.task_id
    else:
        assert payload.create_proposal_id is not None  # the payload checks exactly one
        task_id = await _task_from_proposal(ctx, payload.create_proposal_id)
    knowledge = await pack.for_task(ctx.db, ctx.settings, task_id, payload.session_id)
    task = await board.assign_task(
        ctx.db,
        ctx.actor,
        task_id,
        payload.session_id,
        settings=ctx.settings,
        knowledge=knowledge,
    )
    return {"task_id": task.task_id, "session_id": payload.session_id, "status": task.status.value}


@handles(ActionName.ANSWER_PERMISSION)
async def answer_permission(
    ctx: ActionContext, payload: actions.AnswerPermission
) -> dict[str, Any]:
    # The board refuses anyone but a human; the hard floor means this always
    # runs with the operator who clicked Approve.
    grant = await board.answer_permission(
        ctx.db,
        ctx.actor,
        payload.session_id,
        payload.tool_name,
        task_id=payload.task_id,
        settings=ctx.settings,
    )
    return {
        "grant_id": grant.grant_id,
        "tool": grant.tool,
        "expires_at": grant.expires_at.isoformat(),
    }


@handles(ActionName.ACK_SESSION)
async def ack_session(ctx: ActionContext, payload: actions.AckSession) -> dict[str, Any]:
    # Silence what the model had seen when it proposed this, not what came
    # after: a newer event still alerts.
    row = await acknowledge_session(
        ctx.db, payload.session_id, ctx.proposal.created_at, ctx.settings
    )
    acked_at = row.acked_at.isoformat() if row.acked_at is not None else None
    return {"session_id": row.session_id, "acked_at": acked_at}


# --- the machine agent's actions (PLAN-009) ------------------------------------------


class SessionControl(Protocol):
    """Reaches into a running session through its machine's agent.

    A ``Protocol`` is a structural interface: any object with these async
    methods fits, without inheriting from this class. Results are what the
    agent reports, so the executor fences them before the model reads them.
    """

    async def send(self, session_id: str, text: str) -> dict[str, Any]: ...

    async def start(
        self, machine: str, project: str | None, prompt: str | None
    ) -> dict[str, Any]: ...

    async def stop(self, session_id: str) -> dict[str, Any]: ...


# Set by the machine agent's connection code (PLAN-009). None until then.
session_control: SessionControl | None = None

NO_AGENT = (
    "no machine agent connected: Beacon cannot reach into a session's terminal yet "
    "(the machine agent arrives with PLAN-009). Do it on the machine by hand."
)


def _control() -> SessionControl:
    if session_control is None:
        raise ActionFailed(NO_AGENT)
    return session_control


@handles(ActionName.SEND_TO_SESSION)
async def send_to_session(ctx: ActionContext, payload: actions.SendToSession) -> dict[str, Any]:
    return await _control().send(payload.session_id, payload.text)


@handles(ActionName.START_SESSION)
async def start_session(ctx: ActionContext, payload: actions.StartSession) -> dict[str, Any]:
    return await _control().start(payload.machine, payload.project, payload.prompt)


@handles(ActionName.STOP_SESSION)
async def stop_session(ctx: ActionContext, payload: actions.StopSession) -> dict[str, Any]:
    return await _control().stop(payload.session_id)
