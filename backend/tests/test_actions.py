"""The write actions' payloads and the tools generated from them (ADR-034)."""

import json
from typing import Any

import pytest
from pydantic import ValidationError

from beacon.ai import actions
from beacon.domain.actions import HARD_FLOOR, ActionName

# One valid set of arguments per action.
VALID: dict[ActionName, dict[str, Any]] = {
    ActionName.CREATE_TASK: {"title": "Fix the build", "brief": "Make CI green again."},
    ActionName.ASSIGN_TASK: {"task_id": "t1", "session_id": "s1"},
    ActionName.ANSWER_PERMISSION: {"session_id": "s1", "tool_name": "Bash"},
    ActionName.SEND_TO_SESSION: {"session_id": "s1", "text": "please run the tests"},
    ActionName.START_SESSION: {"machine": "mac-mini"},
    ActionName.STOP_SESSION: {"session_id": "s1"},
    ActionName.ACK_SESSION: {"session_id": "s1"},
}


def test_every_action_has_a_payload_and_a_description() -> None:
    assert set(VALID) == set(ActionName)
    assert set(actions.PAYLOADS) == set(ActionName)
    assert set(actions.DESCRIPTIONS) == set(ActionName)


@pytest.mark.parametrize("action", list(ActionName))
def test_valid_arguments_parse(action: ActionName) -> None:
    payload = actions.parse(action, json.dumps(VALID[action]))
    assert isinstance(payload, actions.PAYLOADS[action])
    stored = actions.stored(payload)
    assert "action" not in stored
    for key, value in VALID[action].items():
        assert stored[key] == value


@pytest.mark.parametrize("action", list(ActionName))
def test_every_payload_refuses_extra_fields(action: ActionName) -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        actions.parse(action, {**VALID[action], "shell": "rm -rf /"})


@pytest.mark.parametrize("action", list(ActionName))
def test_the_action_comes_from_the_tool_name(action: ActionName) -> None:
    # A body claiming to be another action is still validated as this one.
    other = ActionName.STOP_SESSION if action is not ActionName.STOP_SESSION else "ack_session"
    payload = actions.parse(action, {**VALID[action], "action": other})
    assert isinstance(payload, actions.PAYLOADS[action])


def test_bad_json_and_non_objects_are_refused() -> None:
    with pytest.raises(ValueError):
        actions.parse(ActionName.ACK_SESSION, "{not json")
    with pytest.raises(ValueError, match="JSON object"):
        actions.parse(ActionName.ACK_SESSION, "[1, 2]")
    with pytest.raises(ValidationError):
        actions.parse(ActionName.ACK_SESSION, "{}")


def test_strings_are_bounded() -> None:
    with pytest.raises(ValidationError):
        actions.parse(ActionName.SEND_TO_SESSION, {"session_id": "s1", "text": "x" * 2001})
    with pytest.raises(ValidationError):
        actions.parse(ActionName.STOP_SESSION, {"session_id": ""})


def test_assign_task_needs_exactly_one_task_reference() -> None:
    with pytest.raises(ValidationError, match="exactly one"):
        actions.parse(ActionName.ASSIGN_TASK, {"session_id": "s1"})
    with pytest.raises(ValidationError, match="exactly one"):
        actions.parse(
            ActionName.ASSIGN_TASK,
            {"session_id": "s1", "task_id": "t1", "create_proposal_id": "p1"},
        )
    payload = actions.parse(ActionName.ASSIGN_TASK, {"session_id": "s1", "create_proposal_id": "p"})
    assert isinstance(payload, actions.AssignTask)


@pytest.mark.parametrize("action", list(ActionName))
def test_tool_schema(action: ActionName) -> None:
    schema = actions.tool_schema(action)
    function = schema["function"]
    assert function["name"] == action.value
    parameters = function["parameters"]
    # The model never sends the tag, and may send nothing beside the fields.
    assert "action" not in parameters["properties"]
    assert parameters["additionalProperties"] is False
    assert ("Never runs without the operator's click" in function["description"]) == (
        action in HARD_FLOOR
    )
