"""What each action does once approved: the board's own services, with the
approving actor, and their refusals verbatim."""

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.agents import dispatch
from beacon.agents import protocol as proto
from beacon.agents.registry import Connection
from beacon.ai import actions, executor, handlers, jobs
from beacon.auth.principals import OWNER, Principal
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.domain.actions import ActionName, ProposalStatus
from beacon.ids import new_id
from beacon.models import AgentConnection, Machine
from tests.ai_helpers import execute, new_conversation
from tests.board_helpers import add_project, add_session, assign, create, fetch, now, run_db

POLICY = executor.POLICY


@dataclass
class Outcome:
    proposal_id: str
    status: str
    result: dict[str, Any] | None
    error: str | None


def run_action(
    settings: Settings,
    action: ActionName,
    arguments: dict[str, Any],
    *,
    actor: Principal = OWNER,
    conversation_id: str | None = None,
) -> Outcome:
    """Propose, approve as ``actor`` and execute one action."""
    cid = conversation_id or new_conversation(settings)

    async def go(db: AsyncSession) -> Outcome:
        row = await executor.propose(
            db,
            conversation_id=cid,
            message_id=None,
            tool_call_id=None,
            payload=actions.parse(action, arguments),
            read_untrusted=False,
            settings=settings,
        )
        await db.flush()
        row = await executor.claim(db, row.proposal_id, ProposalStatus.APPROVED, actor)
        row = await executor.execute(db, row, actor, settings)
        return Outcome(row.proposal_id, row.status, row.result, row.error)

    return run_db(settings, go)


def test_every_action_has_a_handler() -> None:
    assert set(executor.HANDLERS) == set(ActionName)


def test_create_task(settings: Settings) -> None:
    add_project(settings, "p1", "demo")
    out = run_action(
        settings,
        ActionName.CREATE_TASK,
        {"title": "Fix CI", "brief": "Make the build green.", "project": "demo", "priority": 2},
    )
    assert out.status == "executed", out.error
    assert out.result is not None
    [task] = fetch(settings, "SELECT task_id, project_id, priority, status FROM tasks")
    assert (task.task_id, task.project_id, task.priority, task.status) == (
        out.result["task_id"],
        "p1",
        2,
        "queued",
    )
    # The board audits the write with the approving human.
    [entry] = fetch(settings, "SELECT actor_kind FROM audit WHERE action = 'task.create'")
    assert entry.actor_kind == "human"


def test_create_task_under_auto_is_done_by_the_policy(settings: Settings) -> None:
    out = run_action(settings, ActionName.CREATE_TASK, {"title": "T", "brief": "B"}, actor=POLICY)
    assert out.status == "executed"
    [entry] = fetch(settings, "SELECT actor_kind FROM audit WHERE action = 'task.create'")
    assert entry.actor_kind == "policy"


def test_create_task_with_an_unknown_project_fails(settings: Settings) -> None:
    out = run_action(
        settings, ActionName.CREATE_TASK, {"title": "T", "brief": "B", "project": "nope"}
    )
    assert out.status == "failed"
    assert out.error == "no project with slug 'nope'"
    assert fetch(settings, "SELECT 1 FROM tasks") == []


def test_create_task_names_the_repo_and_base_branch(settings: Settings) -> None:
    add_project(settings, "p1", "demo", repos=["github.com/example/demo", "github.com/example/api"])

    out = run_action(
        settings,
        ActionName.CREATE_TASK,
        {
            "title": "Fix CI",
            "brief": "Make the build green.",
            "project": "demo",
            "repo": "github.com/example/api",
            "base_branch": "develop",
        },
    )

    assert out.status == "executed", out.error
    [task] = fetch(settings, "SELECT task_id, repo, base_branch, work_branch FROM tasks")
    assert (task.repo, task.base_branch, task.work_branch) == (
        "github.com/example/api",
        "develop",
        f"beacon/{task.task_id}",
    )


def test_create_task_with_a_repo_outside_the_project_fails(settings: Settings) -> None:
    add_project(settings, "p1", "demo", repos=["github.com/example/demo"])

    out = run_action(
        settings,
        ActionName.CREATE_TASK,
        {"title": "T", "brief": "B", "project": "demo", "repo": "github.com/example/other"},
    )

    assert out.status == "failed"
    assert out.error is not None and "not a repository of the task's project" in out.error
    assert fetch(settings, "SELECT 1 FROM tasks") == []


def test_create_task_bounds_the_base_branch() -> None:
    with pytest.raises(ValueError):
        actions.parse(
            ActionName.CREATE_TASK, {"title": "T", "brief": "B", "base_branch": "b" * 201}
        )


def test_assign_task(settings: Settings) -> None:
    add_session(settings, "s1")
    task_id = create(settings)
    out = run_action(settings, ActionName.ASSIGN_TASK, {"task_id": task_id, "session_id": "s1"})
    assert out.status == "executed", out.error
    assert fetch(settings, "SELECT status FROM tasks")[0].status == "assigned"


def test_assign_task_refusals_are_verbatim(settings: Settings) -> None:
    task_id = create(settings)
    out = run_action(settings, ActionName.ASSIGN_TASK, {"task_id": task_id, "session_id": "gone"})
    assert (out.status, out.error) == ("failed", "no session 'gone'")


def test_assign_the_task_an_earlier_proposal_creates(settings: Settings) -> None:
    add_session(settings, "s1")
    cid = new_conversation(settings)
    made = run_action(
        settings, ActionName.CREATE_TASK, {"title": "T", "brief": "B"}, conversation_id=cid
    )
    out = run_action(
        settings,
        ActionName.ASSIGN_TASK,
        {"create_proposal_id": made.proposal_id, "session_id": "s1"},
        conversation_id=cid,
    )
    assert out.status == "executed", out.error
    assert out.result is not None and made.result is not None
    assert out.result["task_id"] == made.result["task_id"]


def test_assign_refuses_a_create_proposal_that_has_not_run(settings: Settings) -> None:
    add_session(settings, "s1")
    cid = new_conversation(settings)

    async def pending(db: AsyncSession) -> str:
        row = await executor.propose(
            db,
            conversation_id=cid,
            message_id=None,
            tool_call_id=None,
            payload=actions.parse(ActionName.CREATE_TASK, {"title": "T", "brief": "B"}),
            read_untrusted=False,
            settings=settings,
        )
        return row.proposal_id

    proposal_id = run_db(settings, pending)
    out = run_action(
        settings,
        ActionName.ASSIGN_TASK,
        {"create_proposal_id": proposal_id, "session_id": "s1"},
        conversation_id=cid,
    )
    assert out.status == "failed"
    assert out.error is not None and "has not run (it is pending)" in out.error
    # Another conversation's proposal is not visible at all.
    other = run_action(
        settings, ActionName.ASSIGN_TASK, {"create_proposal_id": proposal_id, "session_id": "s1"}
    )
    assert other.error is not None and "no create_task proposal" in other.error


@pytest.fixture
def grants_on(settings: Settings) -> Settings:
    return settings.model_copy(update={"permissions_enabled": True})


def test_answer_permission_as_the_operator(grants_on: Settings) -> None:
    add_session(grants_on, "s1")
    task_id = create(grants_on, permitted_tools=["Bash"])
    assign(grants_on, task_id, "s1")
    out = run_action(
        grants_on, ActionName.ANSWER_PERMISSION, {"session_id": "s1", "tool_name": "Bash"}
    )
    assert out.status == "executed", out.error
    assert out.result is not None and out.result["tool"] == "Bash"
    [grant] = fetch(
        grants_on, "SELECT granted_by_kind FROM tool_grants WHERE reason = 'answer_permission'"
    )
    assert grant.granted_by_kind == "human"


def test_answer_permission_refuses_anyone_but_a_human(grants_on: Settings) -> None:
    add_session(grants_on, "s1")
    task_id = create(grants_on, permitted_tools=["Bash"])
    assign(grants_on, task_id, "s1")
    out = run_action(
        grants_on,
        ActionName.ANSWER_PERMISSION,
        {"session_id": "s1", "tool_name": "Bash"},
        actor=POLICY,
    )
    assert (out.status, out.error) == ("failed", "only a human can answer a permission request")
    assert fetch(grants_on, "SELECT 1 FROM tool_grants WHERE reason = 'answer_permission'") == []


def test_answer_permission_off_tool_list(grants_on: Settings) -> None:
    add_session(grants_on, "s1")
    task_id = create(grants_on, permitted_tools=["Bash"])
    assign(grants_on, task_id, "s1")
    out = run_action(
        grants_on, ActionName.ANSWER_PERMISSION, {"session_id": "s1", "tool_name": "Write"}
    )
    assert (out.status, out.error) == ("failed", "Write is not one of this task's permitted tools")


def test_ack_session_silences_what_the_model_saw(settings: Settings) -> None:
    add_session(settings, "s1")
    out = run_action(settings, ActionName.ACK_SESSION, {"session_id": "s1"})
    assert out.status == "executed", out.error
    [row] = fetch(
        settings,
        "SELECT s.acked_at, p.created_at FROM sessions s, proposals p WHERE p.proposal_id = :p",
        p=out.proposal_id,
    )
    assert row.acked_at == row.created_at
    missing = run_action(settings, ActionName.ACK_SESSION, {"session_id": "nope"})
    assert (missing.status, missing.error) == ("failed", "unknown session")


@pytest.mark.parametrize(
    ("action", "arguments"),
    [
        (ActionName.SEND_TO_SESSION, {"session_id": "s1", "text": "hi"}),
        (ActionName.START_SESSION, {"machine": "mac-mini"}),
        (ActionName.STOP_SESSION, {"session_id": "s1"}),
    ],
)
def test_machine_agent_actions_need_agents_switched_on(
    settings: Settings, action: ActionName, arguments: dict[str, Any]
) -> None:
    out = run_action(settings, action, arguments)
    assert (out.status, out.error) == ("failed", handlers.NO_AGENT)


# --- the machine agent's actions, with agents on -----------------------------------

SESSION = "3f0c2a8e-5b7d-4c1e-9a6f-0d1e2f3a4b5c"
BOTH_MODES = {"headless": True, "interactive": True, "resume": True}
HEADLESS_ONLY = {"headless": True, "interactive": False, "resume": True}


@pytest.fixture
def agent_on(settings: Settings) -> Settings:
    return settings.model_copy(update={"agent_enabled": True})


def add_agent(
    settings: Settings,
    name: str = "mac-mini",
    *,
    connected: bool = True,
    capabilities: dict[str, Any] = BOTH_MODES,
) -> str:
    """An enrolled machine with its agent switched on (and connected)."""
    machine_id = new_id()

    async def go(db: AsyncSession) -> None:
        at = now()
        db.add(
            Machine(
                machine_id=machine_id,
                name=name,
                token_hash=f"test-{machine_id}",
                enrolled_at=at,
                agent_enabled=True,
            )
        )
        await db.flush()
        if connected:
            db.add(
                AgentConnection(
                    machine_id=machine_id,
                    conn_id="c-1",
                    connected_at=at,
                    last_heartbeat_at=at,
                    agent_version="0.1.0",
                    protocol_version=1,
                    platform="linux",
                    capabilities=capabilities,
                )
            )

    run_db(settings, go)
    return machine_id


def sent_actions(settings: Settings) -> list[Any]:
    return fetch(
        settings,
        "SELECT action_id, machine_id, kind, params, proposal_id, actor_kind, state "
        "FROM agent_actions ORDER BY created_at",
    )


def agent_answers(
    settings: Settings,
    machine_id: str,
    *,
    result: dict[str, Any] | None = None,
    error: dict[str, str] | None = None,
) -> None:
    """The machine's agent reports the outcome of its (only) action."""
    [action] = sent_actions(settings)
    conn = Connection(
        machine_id=machine_id,
        machine_name="mac-mini",
        conn_id="c-1",
        websocket=None,  # type: ignore[arg-type]  # apply_result never writes to it
        platform="linux",
        capabilities={},
    )
    message = proto.ActionResult.model_validate(
        {"action_id": action.action_id, "ok": error is None, "result": result, "error": error}
    )

    async def go() -> None:
        engine = create_engine(settings.database_url)
        try:
            await dispatch.apply_result(create_session_factory(engine), conn, message)
        finally:
            await engine.dispose()

    asyncio.run(go())


def proposal(settings: Settings, proposal_id: str) -> Any:
    return fetch(
        settings,
        "SELECT status, result, error FROM proposals WHERE proposal_id = :p",
        p=proposal_id,
    )[0]


def notices(settings: Settings, conversation_id: str) -> list[Any]:
    return fetch(
        settings,
        "SELECT content, untrusted FROM messages "
        "WHERE conversation_id = :c AND role = 'action_result' ORDER BY seq",
        c=conversation_id,
    )


@pytest.mark.parametrize(
    ("action", "arguments"),
    [
        (ActionName.SEND_TO_SESSION, {"session_id": SESSION, "text": "hi"}),
        (ActionName.START_SESSION, {"machine": "mac-mini", "project": "demo", "prompt": "hi"}),
        (ActionName.STOP_SESSION, {"session_id": SESSION}),
    ],
)
def test_machine_agent_actions_without_a_connected_agent(
    agent_on: Settings, action: ActionName, arguments: dict[str, Any]
) -> None:
    add_agent(agent_on, connected=False)
    add_project(agent_on)
    add_session(agent_on, SESSION, project_id="p1", cwd="/home/me/src/app")
    out = run_action(agent_on, action, arguments)
    assert (out.status, out.error) == ("failed", handlers.NO_AGENT)
    assert sent_actions(agent_on) == []


def test_send_to_session_reaches_the_agent_and_records_its_outcome(agent_on: Settings) -> None:
    machine_id = add_agent(agent_on)
    add_session(agent_on, SESSION)
    cid = new_conversation(agent_on)
    out = run_action(
        agent_on,
        ActionName.SEND_TO_SESSION,
        {"session_id": SESSION, "text": "Run the tests"},
        conversation_id=cid,
    )
    [action] = sent_actions(agent_on)
    # Running until the agent answers: approved, naming the queued action.
    assert (out.status, out.result, out.error) == (
        "approved",
        {"action_id": action.action_id, "machine": "mac-mini"},
        None,
    )
    assert (action.machine_id, action.kind, action.proposal_id, action.actor_kind) == (
        machine_id,
        "send_input",
        out.proposal_id,
        "human",
    )
    assert action.params == {"session_id": SESSION, "text": "Run the tests", "submit": True}

    agent_answers(agent_on, machine_id, result={"session_id": SESSION, "delivered": True})
    row = proposal(agent_on, out.proposal_id)
    assert (row.status, row.result, row.error) == (
        "executed",
        {"session_id": SESSION, "delivered": True},
        None,
    )
    # The model hears of it in the conversation, fenced: it can carry session text.
    [notice] = notices(agent_on, cid)
    assert out.proposal_id in notice.content
    assert "UNTRUSTED:action-result" in notice.content
    assert notice.untrusted


def test_an_agent_refusal_fails_the_proposal(agent_on: Settings) -> None:
    machine_id = add_agent(agent_on)
    add_session(agent_on, SESSION)
    cid = new_conversation(agent_on)
    out = run_action(
        agent_on, ActionName.STOP_SESSION, {"session_id": SESSION}, conversation_id=cid
    )
    [action] = sent_actions(agent_on)
    assert (action.kind, action.params) == ("stop_session", {"session_id": SESSION, "grace_s": 10})

    agent_answers(
        agent_on, machine_id, error={"code": "not_managed", "message": "not started by me"}
    )
    row = proposal(agent_on, out.proposal_id)
    assert row.status == "failed"
    assert "not_managed" in row.error and "not started by me" in row.error
    [notice] = notices(agent_on, cid)
    assert notice.untrusted  # the agent's own words


def test_an_action_the_agent_never_ran_fails_its_proposal(agent_on: Settings) -> None:
    add_agent(agent_on)
    add_session(agent_on, SESSION)
    cid = new_conversation(agent_on)
    out = run_action(
        agent_on,
        ActionName.SEND_TO_SESSION,
        {"session_id": SESSION, "text": "hi"},
        conversation_id=cid,
    )
    # Proposals approved long ago are the stranded sweep's, unless the agent
    # still has their action: that one ends them.
    execute(
        agent_on,
        "UPDATE proposals SET decided_at = now() - interval '1 hour' WHERE proposal_id = :p",
        p=out.proposal_id,
    )

    async def sweep(db: AsyncSession) -> None:
        await jobs.proposal_expiry(db, {})

    run_db(agent_on, sweep)
    assert proposal(agent_on, out.proposal_id).status == "approved"

    async def expire(db: AsyncSession) -> None:
        await dispatch.expire_due(db, now() + timedelta(hours=1))

    run_db(agent_on, expire)
    row = proposal(agent_on, out.proposal_id)
    assert row.status == "failed"
    assert "never delivered in time" in row.error
    [notice] = notices(agent_on, cid)
    assert not notice.untrusted  # Beacon's own words: later auto actions stay possible


def test_start_session_runs_in_the_projects_latest_folder_on_that_machine(
    agent_on: Settings,
) -> None:
    add_agent(agent_on)
    add_agent(agent_on, "studio")
    add_project(agent_on)
    add_session(agent_on, "a", project_id="p1", cwd="/srv/old", seen_ago=timedelta(hours=2))
    add_session(agent_on, "b", project_id="p1", cwd="/srv/app", seen_ago=timedelta(hours=1))
    # Newer, but on another machine, in another project, or without a folder.
    add_session(agent_on, "c", machine="studio", project_id="p1", cwd="/Users/me/app")
    add_session(agent_on, "d", cwd="/srv/elsewhere")
    add_session(agent_on, "e", project_id="p1")
    out = run_action(
        agent_on,
        ActionName.START_SESSION,
        {"machine": "mac-mini", "project": "demo", "prompt": "Run the tests"},
    )
    assert (out.status, out.error) == ("approved", None)
    [action] = sent_actions(agent_on)
    assert action.kind == "start_session"
    assert action.params == {
        "mode": "interactive",
        "cwd": "/srv/app",
        "prompt": "Run the tests",
        "permission_mode": "default",
        "allowed_tools": [],
    }


def test_start_session_is_headless_where_the_agent_has_no_tmux(agent_on: Settings) -> None:
    add_agent(agent_on, capabilities=HEADLESS_ONLY)
    add_project(agent_on)
    add_session(agent_on, "a", project_id="p1", cwd="/srv/app")
    out = run_action(
        agent_on,
        ActionName.START_SESSION,
        {"machine": "mac-mini", "project": "demo", "prompt": "Go"},
    )
    assert out.status == "approved"
    assert sent_actions(agent_on)[0].params["mode"] == "headless"

    # Headless runs one prompt: without one there is nothing to run.
    out = run_action(agent_on, ActionName.START_SESSION, {"machine": "mac-mini", "project": "demo"})
    assert out.status == "failed"
    assert out.error is not None and "needs a prompt" in out.error


@pytest.mark.parametrize(
    ("arguments", "error"),
    [
        ({"machine": "mac-mini"}, "start_session needs a project"),
        ({"machine": "mac-mini", "project": "nope"}, "no project with slug 'nope'"),
        ({"machine": "mac-mini", "project": "other"}, "no folder known for project 'other'"),
    ],
)
def test_start_session_needs_a_known_project_folder(
    agent_on: Settings, arguments: dict[str, Any], error: str
) -> None:
    add_agent(agent_on)
    add_project(agent_on)
    add_project(agent_on, "p2", "other")
    add_session(agent_on, "a", project_id="p1", cwd="/srv/app")
    out = run_action(agent_on, ActionName.START_SESSION, arguments)
    assert out.status == "failed"
    assert out.error is not None and out.error.startswith(error)
    assert sent_actions(agent_on) == []
