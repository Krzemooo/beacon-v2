"""Tool grants and the PermissionRequest answer: allow-only, exact tool,
this session only, short-lived. Ported from v1's tests/test_permissions.py,
driven through the real POST /events."""

from collections.abc import Iterator
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.auth.principals import ORCHESTRATOR, Principal
from beacon.board import service
from beacon.config import Settings
from beacon.errors import Forbidden
from beacon.main import create_app
from tests.board_helpers import fetch, run_db
from tests.conftest import PASSWORD, auth_for, make_event

ALLOW = {
    "hookSpecificOutput": {
        "hookEventName": "PermissionRequest",
        "decision": {"behavior": "allow"},
    }
}
TASK = {"title": "Run the build", "brief": "Run make and fix what breaks.", "permitted_tools": []}


def _client(settings: Settings, **switches: bool) -> TestClient:
    client = TestClient(create_app(settings.model_copy(update=switches)))
    return client


@pytest.fixture
def on(settings: Settings) -> Iterator[TestClient]:
    with _client(settings, permissions_enabled=True) as client:
        assert client.post("/api/auth/login", json={"password": PASSWORD}).status_code == 204
        yield client


def ask(
    client: TestClient,
    tool_name: str | None = "Bash",
    caps: str | None = "context, directives, permissions",
    hook_name: str = "PermissionRequest",
    **overrides: Any,
) -> tuple[int, Any]:
    event = make_event(
        hook_event_name=hook_name, status="waiting", tool_name=tool_name, **overrides
    )
    headers = auth_for(event)
    if caps is not None:
        headers["X-Beacon-Hook-Output"] = caps
    response = client.post("/events", json=event, headers=headers)
    return response.status_code, response.json() if response.status_code == 200 else None


def start(client: TestClient, session_id: str = "session-1") -> None:
    """Make the session exist (any event will do)."""
    event = make_event(session_id=session_id)
    assert client.post("/events", json=event, headers=auth_for(event)).status_code == 204


def assign(client: TestClient, tools: list[str], session_id: str = "session-1") -> str:
    task = client.post("/api/tasks", json={**TASK, "permitted_tools": tools}).json()
    response = client.post(f"/api/tasks/{task['task_id']}/assign", json={"session_id": session_id})
    assert response.status_code == 200, response.text
    task_id: str = task["task_id"]
    return task_id


# --- the answer -----------------------------------------------------------------


def test_a_granted_tool_is_allowed_and_the_grant_is_not_consumed(on: TestClient) -> None:
    start(on)
    assign(on, ["Bash"])
    for _ in range(3):
        status, body = ask(on)
        assert status == 200
        assert body == {"hook_output": ALLOW, "granted_tool": "Bash"}


@pytest.mark.parametrize("asked", ["Edit", "bash", "BASH", "Bash*", "*", "Bash ", None])
def test_only_the_exact_tool_is_allowed(on: TestClient, asked: str | None) -> None:
    start(on)
    assign(on, ["Bash", "Read"])
    assert ask(on, asked)[0] == 204


def test_a_task_without_permitted_tools_grants_nothing(on: TestClient, settings: Settings) -> None:
    start(on)
    task = on.post("/api/tasks", json={"title": "t", "brief": "b"}).json()
    on.post(f"/api/tasks/{task['task_id']}/assign", json={"session_id": "session-1"})
    assert ask(on)[0] == 204
    assert fetch(settings, "SELECT count(*) FROM tool_grants")[0][0] == 0


def test_another_session_gets_nothing(on: TestClient) -> None:
    start(on)
    start(on, "other")
    assign(on, ["Bash"])
    assert ask(on, session_id="other")[0] == 204


def test_another_machine_cannot_borrow_the_session(on: TestClient) -> None:
    start(on)
    assign(on, ["Bash"])
    event = make_event(
        hook_event_name="PermissionRequest", status="waiting", tool_name="Bash", machine="intruder"
    )
    headers = {**auth_for(event), "X-Beacon-Hook-Output": "permissions"}
    assert on.post("/events", json=event, headers=headers).status_code == 403


@pytest.mark.parametrize("caps", [None, "context", "directives", "context, directives"])
def test_no_permissions_capability_means_no_answer(on: TestClient, caps: str | None) -> None:
    start(on)
    assign(on, ["Bash"])
    assert ask(on, caps=caps)[0] == 204


@pytest.mark.parametrize("hook_name", ["PreToolUse", "PostToolUse", "Notification", "Stop"])
def test_no_other_hook_reaches_a_grant(on: TestClient, hook_name: str) -> None:
    start(on)
    assign(on, ["Bash"])
    assert ask(on, hook_name=hook_name)[0] == 204


def test_server_switch_off_stores_and_answers_nothing(
    settings: Settings, user_client: TestClient
) -> None:
    start(user_client)
    assign(user_client, ["Bash"])
    assert fetch(settings, "SELECT count(*) FROM tool_grants")[0][0] == 0
    assert ask(user_client)[0] == 204


def test_release_ends_the_grant(on: TestClient, settings: Settings) -> None:
    start(on)
    task_id = assign(on, ["Bash"])
    on.post(f"/api/tasks/{task_id}/release")
    assert ask(on)[0] == 204
    revoked = fetch(settings, "SELECT count(*) FROM tool_grants WHERE revoked_at IS NOT NULL")
    assert revoked[0][0] == 1


def test_an_expired_grant_asks_the_human(on: TestClient, settings: Settings) -> None:
    start(on)
    assign(on, ["Bash"])

    async def expire(db: AsyncSession) -> None:
        await db.execute(
            text(
                "UPDATE tool_grants SET granted_at = now() - interval '2 hours', "
                "expires_at = now() - interval '1 second'"
            )
        )

    run_db(settings, expire)
    assert ask(on)[0] == 204


def test_the_grant_made_at_assign_lasts_the_configured_ttl(
    on: TestClient, settings: Settings
) -> None:
    start(on)
    assign(on, ["Bash", "Edit"])
    rows = fetch(settings, "SELECT tool, reason, expires_at - granted_at AS ttl FROM tool_grants")
    assert sorted((r.tool, r.reason, r.ttl.total_seconds()) for r in rows) == [
        ("Bash", "assignment", 1800.0),
        ("Edit", "assignment", 1800.0),
    ]


def test_removing_a_tool_from_the_task_ends_its_grant_at_once(on: TestClient) -> None:
    start(on)
    task_id = assign(on, ["Bash", "Edit"])
    on.patch(f"/api/tasks/{task_id}", json={"permitted_tools": ["Edit"]})
    assert ask(on, "Bash")[0] == 204
    assert ask(on, "Edit")[0] == 200


def test_a_reported_task_grants_nothing(on: TestClient, settings: Settings) -> None:
    start(on)
    assign(on, ["Bash"])

    async def report(db: AsyncSession) -> None:
        session = Principal(
            kind="session", id="session-1", machine_name="mac-mini", session_id="session-1"
        )
        await service.report_result(db, session, "done", "built", settings=settings)

    run_db(settings, report)
    assert ask(on)[0] == 204


# --- answer_permission and revoke ------------------------------------------------


def test_answer_permission_grants_for_the_cap_at_most(on: TestClient, settings: Settings) -> None:
    start(on)
    # Assigned with no tools granted up front.
    task = on.post("/api/tasks", json={**TASK, "permitted_tools": ["Bash"]}).json()
    task_id = task["task_id"]
    with _client(settings) as off:
        off.post("/api/auth/login", json={"password": PASSWORD})
        off.post(f"/api/tasks/{task_id}/assign", json={"session_id": "session-1"})
    assert ask(on)[0] == 204

    response = on.post(f"/api/tasks/{task_id}/grants", json={"tool": "Bash", "ttl_seconds": 99999})
    assert response.status_code == 201, response.text
    grant = response.json()
    ttl = datetime.fromisoformat(grant["expires_at"]) - datetime.fromisoformat(grant["granted_at"])
    assert ttl.total_seconds() == 600
    assert grant["reason"] == "answer_permission"
    assert ask(on)[0] == 200

    detail = on.get(f"/api/tasks/{task_id}").json()
    assert [g["grant_id"] for g in detail["grants"]] == [grant["grant_id"]]

    path = f"/api/tasks/{task_id}/grants/{grant['grant_id']}"
    assert on.delete(path).status_code == 204
    assert on.delete(path).status_code == 204  # idempotent
    assert ask(on)[0] == 204
    assert on.get(f"/api/tasks/{task_id}").json()["grants"] == []


def test_answer_permission_refusals(on: TestClient, settings: Settings) -> None:
    start(on)
    queued = on.post("/api/tasks", json={**TASK, "permitted_tools": ["Bash"]}).json()
    no_session = on.post(f"/api/tasks/{queued['task_id']}/grants", json={"tool": "Bash"})
    assert no_session.status_code == 409
    task_id = assign(on, ["Bash"])
    path = f"/api/tasks/{task_id}/grants"
    assert on.post(path, json={"tool": "Edit"}).status_code == 403
    assert on.post(path, json={"tool": "*"}).status_code == 400
    assert on.post(path, json={"tool": "Bash", "ttl_seconds": 0}).status_code == 422
    assert on.post("/api/tasks/nope/grants", json={"tool": "Bash"}).status_code == 404
    with _client(settings) as off:
        off.post("/api/auth/login", json={"password": PASSWORD})
        switched_off = off.post(path, json={"tool": "Bash"})
        assert switched_off.status_code == 409
        assert "BEACON_PERMISSIONS_ENABLED" in switched_off.json()["detail"]


def test_an_orchestrator_cannot_answer_a_permission(on: TestClient, settings: Settings) -> None:
    start(on)
    assign(on, ["Bash"])

    async def go(db: AsyncSession) -> None:
        await service.answer_permission(
            db,
            ORCHESTRATOR,
            "session-1",
            "Bash",
            settings=settings.model_copy(update={"permissions_enabled": True}),
        )

    with pytest.raises(Forbidden):
        run_db(settings, go)
