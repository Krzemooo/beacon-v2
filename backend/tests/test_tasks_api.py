"""The task REST API (/api/tasks): auth, status codes and the shapes the panel reads."""

import asyncio
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from beacon.config import Settings
from tests.board_helpers import add_project, add_session, assign, create
from tests.conftest import enroll_machine, post_event
from tests.test_bus import Bench, run

BRIEF = {"title": "Fix the flaky test", "brief": "Find out why test_x fails, and fix it."}


def _create(client: TestClient, **fields: Any) -> dict[str, Any]:
    response = client.post("/api/tasks", json={**BRIEF, **fields})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/tasks"),
        ("POST", "/api/tasks"),
        ("GET", "/api/tasks/x"),
        ("PATCH", "/api/tasks/x"),
        ("POST", "/api/tasks/x/assign"),
        ("POST", "/api/tasks/x/release"),
        ("POST", "/api/tasks/x/status"),
        ("GET", "/api/tasks/x/assignments"),
    ],
)
def test_every_route_needs_the_login(client: TestClient, method: str, path: str) -> None:
    assert client.request(method, path, json={}).status_code == 401


def test_a_machine_token_does_not_reach_the_board(user_client: TestClient) -> None:
    token = enroll_machine(user_client)
    user_client.cookies.clear()
    response = user_client.get("/api/tasks", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_create_get_and_list(user_client: TestClient) -> None:
    created = _create(user_client, priority=2, acceptance="tests pass")
    assert created["status"] == "queued"
    assert created["assignment"] is None
    assert created["acceptance"] == "tests pass"
    detail = user_client.get(f"/api/tasks/{created['task_id']}").json()
    assert detail == created
    listed = user_client.get("/api/tasks").json()
    assert [t["task_id"] for t in listed] == [created["task_id"]]
    # The list is the summary: no brief or result.
    assert "brief" not in listed[0]


def test_filters(user_client: TestClient) -> None:
    a = _create(user_client, machine="mac-mini")
    _create(user_client, machine="other")
    listed = user_client.get("/api/tasks", params={"machine": "mac-mini"}).json()
    assert [t["task_id"] for t in listed] == [a["task_id"]]
    assert user_client.get("/api/tasks", params={"status": "done"}).json() == []
    assert user_client.get("/api/tasks", params={"status": "nope"}).status_code == 422


def test_bad_input_is_400_404_or_422(user_client: TestClient) -> None:
    bad_tool = user_client.post("/api/tasks", json={**BRIEF, "permitted_tools": ["Bash*"]})
    assert bad_tool.status_code == 400
    assert "no patterns" in bad_tool.json()["detail"]
    assert user_client.post("/api/tasks", json={**BRIEF, "depends_on": "nope"}).status_code == 404
    assert user_client.post("/api/tasks", json={"title": "t"}).status_code == 422
    assert user_client.get("/api/tasks/nope").status_code == 404


def test_patch_cannot_change_status_and_an_empty_patch_is_a_no_op(
    user_client: TestClient,
) -> None:
    task = _create(user_client)
    path = f"/api/tasks/{task['task_id']}"
    assert user_client.patch(path, json={"status": "done"}).status_code == 422
    unchanged = user_client.patch(path, json={})
    assert unchanged.status_code == 200
    assert unchanged.json() == task
    renamed = user_client.patch(path, json={"title": "Renamed", "acceptance": None}).json()
    assert renamed["title"] == "Renamed"
    assert renamed["status"] == "queued"


def test_assign_release_and_the_attempt_history(user_client: TestClient) -> None:
    post_event(user_client, session_id="s1")
    task = _create(user_client)
    path = f"/api/tasks/{task['task_id']}"

    assigned = user_client.post(f"{path}/assign", json={"session_id": "s1"})
    assert assigned.status_code == 200, assigned.text
    lease = assigned.json()["assignment"]
    assert lease["session_id"] == "s1"
    assert lease["lease_expires_at"] > lease["claimed_at"]
    assert assigned.json()["status"] == "assigned"
    by_session = user_client.get("/api/tasks", params={"session_id": "s1"}).json()
    assert [t["task_id"] for t in by_session] == [task["task_id"]]

    again = user_client.post(f"{path}/assign", json={"session_id": "s1"})
    assert again.status_code == 409
    assert "only a queued task" in again.json()["detail"]

    released = user_client.post(f"{path}/release").json()
    assert released["status"] == "queued"
    assert released["assignment"] is None
    assert released["attempts"] == 1

    history = user_client.get(f"{path}/assignments").json()
    assert [(a["outcome"], a["lease_expires_at"]) for a in history] == [("released", None)]


def test_an_illegal_status_is_409_and_names_the_allowed_ones(user_client: TestClient) -> None:
    task = _create(user_client)
    response = user_client.post(f"/api/tasks/{task['task_id']}/status", json={"status": "done"})
    assert response.status_code == 409
    assert "allowed: assigned, cancelled" in response.json()["detail"]
    cancelled = user_client.post(
        f"/api/tasks/{task['task_id']}/status", json={"status": "cancelled", "result": "dup"}
    )
    assert cancelled.json()["status"] == "cancelled"
    assert cancelled.json()["result"] == "dup"


def test_every_write_is_audited_as_the_human(user_client: TestClient) -> None:
    post_event(user_client, session_id="s1")
    task = _create(user_client)
    path = f"/api/tasks/{task['task_id']}"
    user_client.post(f"{path}/assign", json={"session_id": "s1"})
    user_client.post(f"{path}/release")
    rows = user_client.get("/api/audit").json()
    actions = [(r["action"], r["actor_kind"]) for r in rows if r["action"].startswith("task.")]
    assert sorted(actions) == [
        ("task.assign", "human"),
        ("task.create", "human"),
        ("task.release", "human"),
    ]


def test_unknown_task_routes_stay_real_404s(user_client: TestClient) -> None:
    assert user_client.get("/api/tasks/x/nope").status_code == 404


def test_a_task_write_is_announced_as_a_task_frame(
    user_client: TestClient, settings: Settings
) -> None:
    async def scenario(b: Bench) -> None:
        response = await asyncio.to_thread(
            user_client.post, "/api/tasks", json={**BRIEF, "title": "Live"}
        )
        message = await b.next()
        assert message == {
            "type": "task",
            "task_id": response.json()["task_id"],
            "status": "queued",
        }

    run(settings, scenario)


def test_the_lease_runs_out_on_the_projects_threshold(
    user_client: TestClient, settings: Settings
) -> None:
    add_project(settings, stale_after_seconds=60)
    add_session(settings, project_id="p1")
    task_id = create(settings, project_id="p1")
    assign(settings, task_id)

    lease = user_client.get(f"/api/tasks/{task_id}").json()["assignment"]

    # The session reported before the claim, so the claim is the start.
    claimed = datetime.fromisoformat(lease["claimed_at"])
    expires = datetime.fromisoformat(lease["lease_expires_at"])
    assert expires - claimed == timedelta(seconds=60)
