"""What each action does once approved: the board's own services, with the
approving actor, and their refusals verbatim."""

from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.ai import actions, executor, handlers
from beacon.auth.principals import OWNER, Principal
from beacon.config import Settings
from beacon.domain.actions import ActionName, ProposalStatus
from tests.ai_helpers import new_conversation
from tests.board_helpers import add_project, add_session, assign, create, fetch, run_db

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
def test_machine_agent_actions_need_an_agent(
    settings: Settings, action: ActionName, arguments: dict[str, Any]
) -> None:
    out = run_action(settings, action, arguments)
    assert out.status == "failed"
    assert out.error is not None and out.error.startswith("no machine agent connected")


def test_machine_agent_actions_use_the_registered_control(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Control:
        async def send(self, session_id: str, text: str) -> dict[str, Any]:
            return {"sent": session_id, "echo": text}

        async def start(
            self, machine: str, project: str | None, prompt: str | None
        ) -> dict[str, Any]:
            return {"started": machine}

        async def stop(self, session_id: str) -> dict[str, Any]:
            return {"stopped": session_id}

    monkeypatch.setattr(handlers, "session_control", Control())
    out = run_action(settings, ActionName.STOP_SESSION, {"session_id": "s1"})
    assert (out.status, out.result) == ("executed", {"stopped": "s1"})

    # Its result can carry session text, so the model reads it fenced.
    async def text(db: AsyncSession) -> str:
        from beacon.models import Proposal

        row = await db.get_one(Proposal, out.proposal_id)
        return executor.outcome_text(row)

    assert "UNTRUSTED:action-result" in run_db(settings, text)
