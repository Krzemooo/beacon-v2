"""The MCP tools task_list and task_claim: a session sees and takes the
queued tasks pinned to its own machine, and nothing else."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.main import create_app
from tests.board_helpers import fetch
from tests.conftest import PASSWORD, enroll_machine, post_event
from tests.test_mcp import call_tool, rpc

SESSION = {"X-Beacon-Session": "s-1"}
TOOLS = {"task_list", "task_claim"}


@pytest.fixture
def board(settings: Settings) -> Iterator[TestClient]:
    """An app with the board switched on (briefs are delivered), logged in."""
    with TestClient(create_app(settings.model_copy(update={"directives_enabled": True}))) as c:
        assert c.post("/api/auth/login", json={"password": PASSWORD}).status_code == 204
        yield c


@pytest.fixture
def token(board: TestClient) -> str:
    return enroll_machine(board)


def _task(client: TestClient, title: str, **fields: Any) -> str:
    body = {"title": title, "brief": f"Do {title}.", **fields}
    response = client.post("/api/tasks", json=body)
    assert response.status_code == 201, response.text
    task_id: str = response.json()["task_id"]
    return task_id


def _listed(client: TestClient, token: str, headers: dict[str, str] | None = None) -> list[Any]:
    result = call_tool(client, token, "task_list", headers=headers)
    assert not result.get("isError"), result
    tasks: list[Any] = result["structuredContent"]["tasks"]
    return tasks


def _claim(client: TestClient, token: str, task_id: str, headers: Any = SESSION) -> dict[str, Any]:
    return call_tool(client, token, "task_claim", {"task_id": task_id}, headers=headers)


def _error(result: dict[str, Any]) -> str:
    assert result.get("isError") is True, result
    text: str = result["content"][0]["text"]
    return text


def test_the_tools_are_offered_only_when_the_board_is_on(
    user_client: TestClient, board: TestClient, token: str
) -> None:
    on = {t["name"] for t in rpc(board, token, "tools/list").json()["result"]["tools"]}
    assert on >= TOOLS
    off_token = enroll_machine(user_client)
    off = {t["name"] for t in rpc(user_client, off_token, "tools/list").json()["result"]["tools"]}
    assert not TOOLS & off


def test_list_shows_only_queued_tasks_pinned_to_this_machine(board: TestClient, token: str) -> None:
    mine = _task(board, "mine", machine="mac-mini", priority=1)
    _task(board, "theirs", machine="other-box")
    _task(board, "anyones")
    taken = _task(board, "taken", machine="mac-mini")
    post_event(board, machine="mac-mini", session_id="s-2")
    assert board.post(f"/api/tasks/{taken}/assign", json={"session_id": "s-2"}).status_code == 200

    tasks = _listed(board, token)
    assert [t["task_id"] for t in tasks] == [mine]
    assert tasks[0]["title"] == "mine"
    assert "brief" not in tasks[0]  # the brief comes with the claim


def test_list_is_best_first(board: TestClient, token: str) -> None:
    low = _task(board, "low", machine="mac-mini", priority=0)
    high = _task(board, "high", machine="mac-mini", priority=5)
    assert [t["task_id"] for t in _listed(board, token)] == [high, low]


def test_a_task_with_tool_grants_is_listed_as_not_claimable(board: TestClient, token: str) -> None:
    plain = _task(board, "plain", machine="mac-mini")
    granted = _task(board, "granted", machine="mac-mini", permitted_tools=["Bash"])
    flags = {t["task_id"]: t["claimable"] for t in _listed(board, token)}
    assert flags == {plain: True, granted: False}


def test_claim_hands_over_the_framed_brief_and_starts_the_task(
    board: TestClient, token: str, settings: Settings
) -> None:
    task_id = _task(board, "Fix it", machine="mac-mini", acceptance="tests pass")
    post_event(board, machine="mac-mini", session_id="s-1")

    result = _claim(board, token, task_id)
    assert not result.get("isError"), result
    claimed = result["structuredContent"]
    assert (claimed["task_id"], claimed["status"]) == (task_id, "in_progress")
    # The brief is fenced as data, like the one a hook delivers.
    assert "Do Fix it." in claimed["instructions"]
    assert "BEACON-BRIEF-" in claimed["instructions"] and "tests pass" in claimed["instructions"]

    task = board.get(f"/api/tasks/{task_id}").json()
    assert task["status"] == "in_progress"
    assert task["assignment"]["session_id"] == "s-1"
    # Delivered here, so no hook carries the same brief a second time.
    rows = fetch(settings, "SELECT delivered_at FROM directives")
    assert [r[0] is not None for r in rows] == [True]

    audit = {(r["action"], r["actor_id"]) for r in board.get("/api/audit").json()}
    assert {("mcp.task_claim", "s-1"), ("task.claim", "s-1")} <= audit


def test_claim_hands_over_the_branch_instructions(board: TestClient, token: str) -> None:
    # The session belongs to the default project, which owns one repository.
    post_event(board, machine="mac-mini", session_id="s-1")
    task_id = _task(board, "Fix it", machine="mac-mini", project_id="p-default")

    result = _claim(board, token, task_id)

    assert not result.get("isError"), result
    instructions = result["structuredContent"]["instructions"]
    assert f"`git switch -c beacon/{task_id} origin/main`" in instructions
    assert f"`gh pr create --base main --head beacon/{task_id}`" in instructions


def test_a_claimed_task_can_be_reported(board: TestClient, token: str) -> None:
    task_id = _task(board, "Fix it", machine="mac-mini")
    post_event(board, machine="mac-mini", session_id="s-1")
    _claim(board, token, task_id)
    done = call_tool(
        board, token, "task_report", {"outcome": "done", "result": "ok"}, headers=SESSION
    )
    assert done["structuredContent"] == {"task_id": task_id, "status": "review"}


def test_a_task_of_another_machine_or_of_none_cannot_be_claimed(
    board: TestClient, token: str
) -> None:
    theirs = _task(board, "theirs", machine="other-box")
    anyones = _task(board, "anyones")
    post_event(board, machine="mac-mini", session_id="s-1")
    for task_id in (theirs, anyones, "no-such-task"):
        assert "no task" in _error(_claim(board, token, task_id))
        # Not found, never "wrong machine": another machine's work is invisible.
    assert {board.get(f"/api/tasks/{t}").json()["status"] for t in (theirs, anyones)} == {"queued"}


def test_claim_needs_a_session(board: TestClient, token: str) -> None:
    task_id = _task(board, "mine", machine="mac-mini")
    assert "needs a session" in _error(_claim(board, token, task_id, headers={}))
    assert board.get(f"/api/tasks/{task_id}").json()["status"] == "queued"


def test_a_task_with_tool_grants_is_left_to_the_operator(board: TestClient, token: str) -> None:
    task_id = _task(board, "granted", machine="mac-mini", permitted_tools=["Bash"])
    post_event(board, machine="mac-mini", session_id="s-1")
    assert "operator" in _error(_claim(board, token, task_id))
    assert board.get(f"/api/tasks/{task_id}").json()["status"] == "queued"


def test_one_task_at_a_time_and_one_taker_per_task(board: TestClient, token: str) -> None:
    first = _task(board, "first", machine="mac-mini")
    second = _task(board, "second", machine="mac-mini")
    post_event(board, machine="mac-mini", session_id="s-1")
    post_event(board, machine="mac-mini", session_id="s-2")
    _claim(board, token, first)
    assert "already holds" in _error(_claim(board, token, second))
    assert "queued" in _error(_claim(board, token, first, headers={"X-Beacon-Session": "s-2"}))
    assert board.get(f"/api/tasks/{second}").json()["status"] == "queued"


def test_an_unauthenticated_call_is_refused(board: TestClient) -> None:
    assert rpc(board, None, "tools/call", {"name": "task_list", "arguments": {}}).status_code == 401
