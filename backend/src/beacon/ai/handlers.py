"""What each chat action actually does, once approved (or under ``auto``).

Every handler calls the same service the panel's own buttons call, with the
proposal's actor (the approving human, or ``policy``). So a chat action can
never do more than the operator could do by hand, and every rule the board
enforces (a queued task only, a live session only, the task's tool
allowlist...) applies unchanged. A refusal is raised as the service raised
it; the executor stores its message verbatim.

``send_to_session``, ``start_session`` and ``stop_session`` reach into a
terminal through the session's machine agent (PLAN-009): the handler queues
an action for that agent (``agents.dispatch``, the same path
``beacon-agent-dispatch`` takes) and the proposal stays approved until the
agent answers (``executor.finish_agent_action``). With agents off, or no
agent connected for the machine, they fail with ``NO_AGENT``.
"""

from typing import Any

from sqlalchemy import select

from beacon.agents import dispatch as agent_dispatch
from beacon.agents import presence
from beacon.ai import actions
from beacon.ai.executor import ActionContext, ActionFailed, handles
from beacon.board import service as board
from beacon.clock import utcnow
from beacon.domain.actions import ActionName, ProposalStatus
from beacon.domain.agents import AgentActionKind
from beacon.domain.sessions import acknowledge_session
from beacon.errors import Conflict, NotFound
from beacon.models import AgentConnection, AgentSession, Machine, Project, Proposal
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
        repo=payload.repo,
        base_branch=payload.base_branch,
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


NO_AGENT = (
    "no machine agent connected: Beacon cannot reach into the session's terminal. "
    "Do it on the machine by hand."
)


def _require_agents(ctx: ActionContext) -> None:
    if not ctx.settings.agent_enabled:
        raise ActionFailed(NO_AGENT)


async def _connected(ctx: ActionContext, machine_name: str) -> tuple[Machine, AgentConnection]:
    """The live machine of this name and its agent's open connection."""
    machine = await ctx.db.scalar(
        select(Machine).where(Machine.name == machine_name, Machine.revoked_at.is_(None))
    )
    if machine is None:
        raise ActionFailed(NO_AGENT)
    conn = await presence.online_connection(ctx.db, machine.machine_id, utcnow())
    if conn is None:
        raise ActionFailed(NO_AGENT)
    return machine, conn


async def _session_machine(ctx: ActionContext, session_id: str) -> Machine:
    """The machine a session runs on, with its agent connected."""
    machine_name = await ctx.db.scalar(
        select(AgentSession.machine).where(AgentSession.session_id == session_id)
    )
    if machine_name is None:
        raise NotFound(f"no session {session_id!r}")
    machine, _ = await _connected(ctx, machine_name)
    return machine


async def _queue(
    ctx: ActionContext, machine: Machine, kind: AgentActionKind, params: dict[str, Any]
) -> dict[str, Any]:
    """Queue the action for the machine's agent, as the proposal's actor.
    Dispatch checks everything again (the machine's switch, the connection,
    the params) and its refusals reach the operator verbatim."""
    row = await agent_dispatch.dispatch(
        ctx.db,
        machine.machine_id,
        kind,
        params,
        actor=ctx.actor,
        settings=ctx.settings,
        proposal_id=ctx.proposal.proposal_id,
    )
    return {"action_id": row.action_id, "machine": machine.name}


@handles(ActionName.SEND_TO_SESSION)
async def send_to_session(ctx: ActionContext, payload: actions.SendToSession) -> dict[str, Any]:
    _require_agents(ctx)
    machine = await _session_machine(ctx, payload.session_id)
    params = {"session_id": payload.session_id, "text": payload.text}
    return await _queue(ctx, machine, AgentActionKind.SEND_INPUT, params)


@handles(ActionName.START_SESSION)
async def start_session(ctx: ActionContext, payload: actions.StartSession) -> dict[str, Any]:
    _require_agents(ctx)
    if payload.project is None:
        raise ActionFailed(
            "start_session needs a project: the session starts in the folder of that "
            "project's latest session on the machine"
        )
    project_id = await ctx.db.scalar(
        select(Project.project_id).where(Project.slug == payload.project)
    )
    if project_id is None:
        raise NotFound(f"no project with slug {payload.project!r}")
    machine, conn = await _connected(ctx, payload.machine)
    # The folder comes from what the machine itself reported, never from the
    # model: it cannot point a session at a path of its choosing (and the
    # agent still checks it against its allowed roots).
    cwd = await ctx.db.scalar(
        select(AgentSession.cwd)
        .where(
            AgentSession.project_id == project_id,
            AgentSession.machine == machine.name,
            AgentSession.cwd.is_not(None),
        )
        .order_by(AgentSession.last_event_received_at.desc())
        .limit(1)
    )
    if cwd is None:
        raise ActionFailed(
            f"no folder known for project {payload.project!r} on {machine.name}: "
            "start a session there by hand once, then ask again"
        )
    # A session the operator can attach to (tmux) where the agent offers one;
    # otherwise a headless run of the prompt.
    mode = "interactive" if (conn.capabilities or {}).get("interactive") else "headless"
    params: dict[str, Any] = {"mode": mode, "cwd": cwd}
    if payload.prompt is not None:
        params["prompt"] = payload.prompt
    return await _queue(ctx, machine, AgentActionKind.START_SESSION, params)


@handles(ActionName.STOP_SESSION)
async def stop_session(ctx: ActionContext, payload: actions.StopSession) -> dict[str, Any]:
    _require_agents(ctx)
    machine = await _session_machine(ctx, payload.session_id)
    params = {"session_id": payload.session_id}
    return await _queue(ctx, machine, AgentActionKind.STOP_SESSION, params)
