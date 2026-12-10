"""The write actions' payloads: one Pydantic model per action (ADR-034).

Every payload refuses unknown fields (``extra="forbid"``) and bounds every
string, so a model cannot smuggle anything in beside the fields an action
defines. The tool the model is offered for each action is generated from
its payload model, so the schema it sees and the validation it gets are
the same thing.

``ActionRequest`` is a *discriminated union*: one type that is "any one of
these payloads", where the ``action`` field says which. Pydantic reads
``action`` first and validates the rest against exactly that model, so a
``stop_session`` payload can never be mistaken for another action's.
"""

import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from beacon.board.service import Acceptance, Branch, Brief, Priority, Repo, Title
from beacon.domain.actions import HARD_FLOOR, ActionName

Ident = Annotated[str, Field(min_length=1, max_length=200)]
Slug = Annotated[str, Field(min_length=1, max_length=100)]
Text = Annotated[str, Field(min_length=1, max_length=2000)]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateTask(Payload):
    action: Literal[ActionName.CREATE_TASK] = ActionName.CREATE_TASK
    title: Title
    brief: Brief = Field(description="The whole instruction for the agent; it must stand alone.")
    project: Slug | None = Field(default=None, description="Project slug (list_sessions shows it).")
    machine: Ident | None = Field(default=None, description="Only sessions on this machine.")
    priority: Priority = 0
    acceptance: Acceptance | None = Field(default=None, description="What 'done' means.")
    repo: Repo | None = Field(
        default=None,
        description=(
            "One of the project's repositories (host/owner/name). Only needed when the "
            "project has several."
        ),
    )
    base_branch: Branch | None = Field(
        default=None,
        description=(
            "The branch the task's own branch is cut from and its pull request targets "
            "(default main). Only for a project that has a repository."
        ),
    )


class AssignTask(Payload):
    action: Literal[ActionName.ASSIGN_TASK] = ActionName.ASSIGN_TASK
    task_id: Ident | None = Field(default=None, description="An existing task (list_tasks).")
    create_proposal_id: Ident | None = Field(
        default=None,
        description=(
            "Instead of task_id: the proposal_id of a create_task proposal from this "
            "conversation; the task it creates is assigned once that proposal has run."
        ),
    )
    session_id: Ident

    @model_validator(mode="after")
    def one_task(self) -> "AssignTask":
        if (self.task_id is None) == (self.create_proposal_id is None):
            raise ValueError("give exactly one of task_id and create_proposal_id")
        return self


class AnswerPermission(Payload):
    action: Literal[ActionName.ANSWER_PERMISSION] = ActionName.ANSWER_PERMISSION
    session_id: Ident
    tool_name: Ident = Field(description="The exact tool name the session asks permission for.")
    task_id: Ident | None = Field(default=None, description="The task the session holds.")


class SendToSession(Payload):
    action: Literal[ActionName.SEND_TO_SESSION] = ActionName.SEND_TO_SESSION
    session_id: Ident
    text: Text


class StartSession(Payload):
    action: Literal[ActionName.START_SESSION] = ActionName.START_SESSION
    machine: Ident
    project: Slug | None = None
    prompt: Text | None = None


class StopSession(Payload):
    action: Literal[ActionName.STOP_SESSION] = ActionName.STOP_SESSION
    session_id: Ident


class AckSession(Payload):
    action: Literal[ActionName.ACK_SESSION] = ActionName.ACK_SESSION
    session_id: Ident


ActionRequest = Annotated[
    CreateTask
    | AssignTask
    | AnswerPermission
    | SendToSession
    | StartSession
    | StopSession
    | AckSession,
    Field(discriminator="action"),
]
_adapter: TypeAdapter[ActionRequest] = TypeAdapter(ActionRequest)

PAYLOADS: dict[ActionName, type[Payload]] = {
    ActionName.CREATE_TASK: CreateTask,
    ActionName.ASSIGN_TASK: AssignTask,
    ActionName.ANSWER_PERMISSION: AnswerPermission,
    ActionName.SEND_TO_SESSION: SendToSession,
    ActionName.START_SESSION: StartSession,
    ActionName.STOP_SESSION: StopSession,
    ActionName.ACK_SESSION: AckSession,
}

DESCRIPTIONS: dict[ActionName, str] = {
    ActionName.CREATE_TASK: "Propose a new task on the board (queued for a session).",
    ActionName.ASSIGN_TASK: "Propose giving a queued task to a live session that holds none.",
    ActionName.ANSWER_PERMISSION: (
        "Propose letting a session use one tool from its task's allowlist for a short time "
        "(never auto: always the operator's click)."
    ),
    ActionName.SEND_TO_SESSION: "Propose sending a message into a running session.",
    ActionName.START_SESSION: "Propose starting a new coding-agent session on a machine.",
    ActionName.STOP_SESSION: "Propose stopping a running session.",
    ActionName.ACK_SESSION: "Propose acknowledging a session's alert (until its next event).",
}


def parse(action: ActionName, arguments: str | dict[str, Any] | None) -> ActionRequest:
    """The model's arguments for ``action`` as its payload model, or
    ValidationError. ``action`` comes from the tool name, never from the
    arguments: a model cannot call stop_session with a create_task body."""
    raw: Any = arguments if isinstance(arguments, dict) else json.loads(arguments or "{}")
    if not isinstance(raw, dict):
        raise ValueError("the arguments must be a JSON object")
    return _adapter.validate_python({**raw, "action": action.value})


def stored(payload: Payload) -> dict[str, Any]:
    """What goes in ``proposals.payload``: the fields, without the tag."""
    return payload.model_dump(mode="json", exclude={"action"})


def tool_schema(action: ActionName) -> dict[str, Any]:
    parameters = PAYLOADS[action].model_json_schema()
    parameters.pop("title", None)
    # The tag is set from the tool name; the model never sends it.
    parameters.get("properties", {}).pop("action", None)
    floor = " Never runs without the operator's click." if action in HARD_FLOOR else ""
    return {
        "type": "function",
        "function": {
            "name": action.value,
            "description": DESCRIPTIONS[action]
            + " Creates a proposal: depending on the operator's policy it runs now, waits "
            "for their click, or is denied; the result says which." + floor,
            "parameters": parameters,
        },
    }
