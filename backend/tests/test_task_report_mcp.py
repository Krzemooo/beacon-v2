"""The MCP tool task_report: a worker session reports on its own task, and only that."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import enroll_machine, post_event
from tests.test_mcp import call_tool, rpc

SESSION = {"X-Beacon-Session": "s-1"}


@pytest.fixture
def token(user_client: TestClient) -> str:
    return enroll_machine(user_client)


def _assigned(client: TestClient, session_id: str = "s-1") -> str:
    post_event(client, machine="mac-mini", session_id=session_id)
    task = client.post("/api/tasks", json={"title": "Fix it", "brief": "Fix the bug."}).json()
    response = client.post(f"/api/tasks/{task['task_id']}/assign", json={"session_id": session_id})
    assert response.status_code == 200, response.text
    task_id: str = task["task_id"]
    return task_id


def report(
    client: TestClient, token: str, outcome: str, result: str, headers: dict[str, str] | None = None
) -> dict[str, Any]:
    return call_tool(
        client,
        token,
        "task_report",
        {"outcome": outcome, "result": result},
        headers=SESSION if headers is None else headers,
    )


def _error(result: dict[str, Any]) -> str:
    assert result.get("isError") is True, result
    text: str = result["content"][0]["text"]
    return text


def test_the_tool_takes_no_task_argument(user_client: TestClient, token: str) -> None:
    tools = {t["name"]: t for t in rpc(user_client, token, "tools/list").json()["result"]["tools"]}
    schema = tools["task_report"]["inputSchema"]
    assert set(schema["properties"]) == {"outcome", "result", "session_id"}
    assert set(schema["required"]) == {"outcome", "result"}
    assert "task_report" in tools and "task_id" not in schema["properties"]


def test_done_goes_to_review_with_the_result(user_client: TestClient, token: str) -> None:
    task_id = _assigned(user_client)
    result = report(user_client, token, "done", "Fixed the race in conftest.")
    assert not result.get("isError"), result
    assert result["structuredContent"] == {"task_id": task_id, "status": "review"}
    task = user_client.get(f"/api/tasks/{task_id}").json()
    assert (task["status"], task["result"]) == ("review", "Fixed the race in conftest.")
    assert task["assignment"] is None  # review ends the attempt

    audit = user_client.get("/api/audit").json()
    rows = {(r["action"], r["actor_kind"], r["actor_id"], r["outcome"]) for r in audit}
    assert ("mcp.task_report", "session", "s-1", "ok") in rows
    assert ("task.report", "session", "s-1", "ok") in rows


def test_blocked_then_failed(user_client: TestClient, token: str) -> None:
    _assigned(user_client)
    blocked = report(user_client, token, "blocked", "Need the API key.", headers={})
    assert "needs a session" in _error(blocked)
    assert (
        report(user_client, token, "blocked", "Need the API key.")["structuredContent"]["status"]
        == "blocked"
    )
    assert report(user_client, token, "failed", "Gave up.")["structuredContent"]["status"] == (
        "failed"
    )


def test_a_session_without_a_task_gets_a_tool_error(user_client: TestClient, token: str) -> None:
    post_event(user_client, machine="mac-mini", session_id="s-1")
    assert "holds no task" in _error(report(user_client, token, "done", "x"))
    audit = user_client.get("/api/audit").json()
    assert [r["outcome"] for r in audit if r["action"] == "mcp.task_report"] == ["denied"]


def test_another_sessions_task_is_out_of_reach(user_client: TestClient, token: str) -> None:
    task_id = _assigned(user_client, session_id="s-2")
    post_event(user_client, machine="mac-mini", session_id="s-1")
    assert "holds no task" in _error(report(user_client, token, "done", "mine now"))
    assert user_client.get(f"/api/tasks/{task_id}").json()["status"] == "assigned"


def test_another_machines_session_is_refused(user_client: TestClient, token: str) -> None:
    post_event(user_client, machine="other-box", session_id="theirs")
    _error(report(user_client, token, "done", "x", headers={"X-Beacon-Session": "theirs"}))


def test_a_session_that_lost_its_lease_cannot_report(user_client: TestClient, token: str) -> None:
    task_id = _assigned(user_client)
    user_client.post(f"/api/tasks/{task_id}/release")
    _error(report(user_client, token, "done", "too late"))
    assert user_client.get(f"/api/tasks/{task_id}").json()["status"] == "queued"


def test_an_unknown_outcome_is_refused(user_client: TestClient, token: str) -> None:
    _assigned(user_client)
    response = rpc(
        user_client,
        token,
        "tools/call",
        {"name": "task_report", "arguments": {"outcome": "approved", "result": "x"}},
        SESSION,
    )
    assert response.json()["result"]["isError"] is True


def test_the_result_is_truncated_at_8000(user_client: TestClient, token: str) -> None:
    task_id = _assigned(user_client)
    report(user_client, token, "done", "y" * 9000)
    assert len(user_client.get(f"/api/tasks/{task_id}").json()["result"]) == 8000
