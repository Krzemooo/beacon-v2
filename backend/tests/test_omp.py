"""omp (oh-my-pi) sessions: stored and listed like any other, answered with context only.

An omp reporter sends ``tool: "omp"``. Beacon answers it on ``SessionStart``,
``UserPromptSubmit`` and ``Stop`` with the same ``additionalContext`` shape as Claude Code, never
to a permission prompt, and never with a brief unless the reporter said ``directives``.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.hookout.compose import HookResult
from beacon.hookout.render import OUTPUT_HOOKS, RENDERERS, can_answer, render_omp, response_body
from beacon.main import create_app
from tests.board_helpers import fetch
from tests.conftest import PASSWORD, auth_for, make_event

BRIEF = {
    "title": "Fix the flaky test",
    "brief": "Find out why test_x fails one run in ten.",
    "acceptance": "test_x passes 50 runs in a row",
}
ALL = "context, directives, permissions"


@pytest.fixture
def on(settings: Settings) -> Iterator[TestClient]:
    """Briefs, grants and the session notice switched on, logged in."""
    switches = {
        "directives_enabled": True,
        "permissions_enabled": True,
        "hook_project_notice": True,
    }
    with TestClient(create_app(settings.model_copy(update=switches))) as client:
        assert client.post("/api/auth/login", json={"password": PASSWORD}).status_code == 204
        yield client


def hook(
    client: TestClient,
    hook_name: str,
    caps: str | None = ALL,
    tool: str = "omp",
    **overrides: Any,
) -> tuple[int, Any]:
    event = make_event(hook_event_name=hook_name, status="idle", tool=tool, **overrides)
    headers = auth_for(event)
    if caps is not None:
        headers["X-Beacon-Hook-Output"] = caps
    response = client.post("/events", json=event, headers=headers)
    return response.status_code, response.json() if response.status_code == 200 else None


def assign_task(client: TestClient, session_id: str = "session-1", **fields: Any) -> str:
    task = client.post("/api/tasks", json={**BRIEF, **fields}).json()
    response = client.post(f"/api/tasks/{task['task_id']}/assign", json={"session_id": session_id})
    assert response.status_code == 200, response.text
    task_id: str = task["task_id"]
    return task_id


def pending(settings: Settings) -> int:
    rows = fetch(
        settings,
        "SELECT count(*) FROM directives WHERE delivered_at IS NULL AND cancelled_at IS NULL",
    )
    return int(rows[0][0])


# --- the renderer ---------------------------------------------------------------


def test_omp_is_answered_on_the_three_context_hooks_only() -> None:
    assert OUTPUT_HOOKS["omp"] == {"SessionStart", "UserPromptSubmit", "Stop"}
    assert "omp" in RENDERERS
    for name in OUTPUT_HOOKS["omp"]:
        assert can_answer("omp", name)
    for name in ["PermissionRequest", "PreToolUse", "PostToolUse", "Notification", "SessionEnd"]:
        assert not can_answer("omp", name)
    assert not can_answer("omp", None)


@pytest.mark.parametrize("name", ["SessionStart", "UserPromptSubmit", "Stop"])
def test_the_answer_has_claude_codes_context_shape(name: str) -> None:
    result = HookResult(hook=name, context="a note")
    expected = {"hookSpecificOutput": {"hookEventName": name, "additionalContext": "a note"}}
    assert render_omp(result) == expected
    assert response_body("omp", result) == {"hook_output": expected}


def test_omp_never_renders_a_permission_answer() -> None:
    assert render_omp(HookResult(hook="PermissionRequest", grant="Bash")) is None
    assert render_omp(HookResult(hook="PermissionRequest", context="text")) is None
    assert render_omp(HookResult(hook="Stop")) is None


def test_a_tool_without_a_renderer_is_never_answered() -> None:
    for name in OUTPUT_HOOKS["omp"] | {"PermissionRequest"}:
        assert not can_answer("some-other-agent", name)


# --- through POST /events -------------------------------------------------------


def test_an_omp_event_is_stored_and_listed(user_client: TestClient, settings: Settings) -> None:
    event = make_event(tool="omp", session_id="omp-session")
    assert user_client.post("/events", json=event, headers=auth_for(event)).status_code == 204

    listed = {s["session_id"]: s["tool"] for s in user_client.get("/api/sessions").json()}
    assert listed["omp-session"] == "omp"
    stored = fetch(settings, "SELECT tool FROM events WHERE event_id = :e", e=event["event_id"])
    assert [row.tool for row in stored] == ["omp"]


def test_session_start_gets_the_notice_and_a_retry_replays_it(on: TestClient) -> None:
    event = make_event(hook_event_name="SessionStart", status="idle", tool="omp")
    headers = {**auth_for(event), "X-Beacon-Hook-Output": "context"}
    first = on.post("/events", json=event, headers=headers)
    assert first.status_code == 200
    output = first.json()["hook_output"]["hookSpecificOutput"]
    assert output["hookEventName"] == "SessionStart"
    assert "'session-1'" in output["additionalContext"]
    assert on.post("/events", json=event, headers=headers).content == first.content


@pytest.mark.parametrize("name", ["PreToolUse", "PostToolUse", "Notification", "SessionEnd"])
def test_other_omp_hooks_get_nothing(on: TestClient, name: str) -> None:
    assert hook(on, name)[0] == 204


def test_an_unknown_tool_gets_nothing_whatever_it_asks_for(on: TestClient) -> None:
    for name in ["SessionStart", "UserPromptSubmit", "Stop", "PermissionRequest"]:
        assert hook(on, name, tool="some-other-agent", tool_name="Bash")[0] == 204


def test_a_permission_prompt_is_never_answered_for_omp(on: TestClient) -> None:
    hook(on, "UserPromptSubmit", caps=None, session_id="omp-1")
    hook(on, "UserPromptSubmit", caps=None, session_id="cc-1", tool="claude-code")
    assign_task(on, "omp-1", permitted_tools=["Bash"])
    assign_task(on, "cc-1", permitted_tools=["Bash"])

    # The same grant, the same capabilities: Claude Code is allowed, omp gets no answer.
    status, body = hook(
        on, "PermissionRequest", session_id="cc-1", tool="claude-code", tool_name="Bash"
    )
    assert status == 200 and body["granted_tool"] == "Bash"
    assert hook(on, "PermissionRequest", session_id="omp-1", tool_name="Bash")[0] == 204


# --- briefs need the directives capability --------------------------------------


@pytest.mark.parametrize("caps", [None, "context", "context, permissions", "permissions"])
def test_an_omp_reporter_without_directives_never_claims_a_brief(
    on: TestClient, settings: Settings, caps: str | None
) -> None:
    hook(on, "UserPromptSubmit", caps=None)
    assign_task(on)
    for name in ["SessionStart", "Stop"]:
        status, body = hook(on, name, caps=caps)
        # Only the session notice may come back (SessionStart with the context capability).
        if status == 200:
            assert "Find out why" not in str(body)
    assert pending(settings) == 1


@pytest.mark.parametrize("name", ["SessionStart", "Stop"])
def test_an_omp_reporter_with_directives_gets_the_brief_once(
    on: TestClient, settings: Settings, name: str
) -> None:
    hook(on, "UserPromptSubmit", caps=None)
    task_id = assign_task(on)
    status, body = hook(on, name, caps="directives")
    assert status == 200
    assert set(body) == {"hook_output"}
    specific = body["hook_output"]["hookSpecificOutput"]
    assert specific["hookEventName"] == name
    assert f"task {task_id}" in specific["additionalContext"]
    assert BRIEF["brief"] in specific["additionalContext"]
    assert pending(settings) == 0
    assert hook(on, name, caps="directives")[0] == 204  # nothing left to claim


def test_the_stop_loop_guard_holds_for_omp(on: TestClient, settings: Settings) -> None:
    hook(on, "UserPromptSubmit", caps=None)
    assign_task(on)
    assert hook(on, "Stop", caps="directives", stop_hook_active=True)[0] == 204
    assert pending(settings) == 1
    assert hook(on, "Stop", caps="directives")[0] == 200
