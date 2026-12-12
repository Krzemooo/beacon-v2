"""The MCP tool task_create: a session files a task for work it found outside
its own. It decides what the task says, never who runs it or with what."""

import asyncio
import dataclasses
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.board import service
from beacon.config import Settings
from beacon.errors import DomainError
from beacon.main import create_app
from tests.board_helpers import add_project, add_session, fetch, in_db, session_principal
from tests.conftest import DEFAULT_REMOTE, PASSWORD, enroll_machine, post_event, unlink_session
from tests.test_mcp import call_tool, rpc

SESSION = {"X-Beacon-Session": "s-1"}


@contextmanager
def _app(settings: Settings, **update: Any) -> Iterator[TestClient]:
    on = settings.model_copy(update={"directives_enabled": True, **update})
    with TestClient(create_app(on)) as c:
        assert c.post("/api/auth/login", json={"password": PASSWORD}).status_code == 204
        yield c


@pytest.fixture
def board(settings: Settings) -> Iterator[TestClient]:
    """An app with the board switched on, logged in."""
    with _app(settings) as c:
        yield c


@pytest.fixture
def token(board: TestClient) -> str:
    return enroll_machine(board)


def _create(
    client: TestClient, token: str, headers: dict[str, str] | None = SESSION, **arguments: Any
) -> dict[str, Any]:
    arguments.setdefault("title", "Flaky test_sweep")
    arguments.setdefault("brief", "test_sweep fails one run in ten; find out why.")
    return call_tool(client, token, "task_create", arguments, headers=headers)


def _error(result: dict[str, Any]) -> str:
    assert result.get("isError") is True, result
    text: str = result["content"][0]["text"]
    return text


def _task_count(client: TestClient) -> int:
    return len(client.get("/api/tasks").json())


def test_offered_only_when_the_board_is_on_and_takes_only_what_the_task_says(
    user_client: TestClient, board: TestClient, token: str
) -> None:
    tools = {t["name"]: t for t in rpc(board, token, "tools/list").json()["result"]["tools"]}
    # The session says what the task is; project, machine, priority and
    # tools are not its to choose, so they are not arguments at all.
    properties = set(tools["task_create"]["inputSchema"]["properties"])
    assert properties == {"title", "brief", "acceptance", "session_id"}

    off_token = enroll_machine(user_client, name="other-box")
    off = {t["name"] for t in rpc(user_client, off_token, "tools/list").json()["result"]["tools"]}
    assert "task_create" not in off


def test_a_filed_task_is_queued_in_the_sessions_project_for_the_operator(
    board: TestClient, token: str
) -> None:
    post_event(board, machine="mac-mini", session_id="s-1")
    held = board.post("/api/tasks", json={"title": "Own work", "brief": "Do it."}).json()
    assigned = board.post(f"/api/tasks/{held['task_id']}/assign", json={"session_id": "s-1"})
    assert assigned.status_code == 200, assigned.text

    result = _create(board, token, acceptance="test_sweep passes 100 runs in a row")
    assert not result.get("isError"), result
    filed = result["structuredContent"]
    assert filed["status"] == "queued"

    task = board.get(f"/api/tasks/{filed['task_id']}").json()
    assert task["title"] == "Flaky test_sweep"
    assert task["acceptance"] == "test_sweep passes 100 runs in a row"
    assert (task["created_by_kind"], task["created_by_id"]) == ("session", "s-1")
    assert task["project_id"] == "p-default"
    assert task["repo"] == DEFAULT_REMOTE
    assert (task["machine"], task["permitted_tools"], task["priority"]) == (None, None, 0)
    # The brief says who filed it and while doing what.
    assert task["brief"].startswith("test_sweep fails one run in ten; find out why.")
    assert f"session s-1 while working on task {held['task_id']}" in task["brief"]
    # Filing does not touch the session's own task.
    assert board.get(f"/api/tasks/{held['task_id']}").json()["status"] == "assigned"

    created = {(r["action"], r["actor_id"], r["target"]) for r in board.get("/api/audit").json()}
    assert ("task.create", "s-1", filed["task_id"]) in created


def test_a_filed_task_cannot_be_claimed_by_any_session(board: TestClient, token: str) -> None:
    post_event(board, machine="mac-mini", session_id="s-1")
    task_id = _create(board, token)["structuredContent"]["task_id"]

    listed = call_tool(board, token, "task_list", headers=SESSION)["structuredContent"]["tasks"]
    assert listed == []
    claim = call_tool(board, token, "task_claim", {"task_id": task_id}, headers=SESSION)
    assert "no task" in _error(claim)
    assert board.get(f"/api/tasks/{task_id}").json()["status"] == "queued"


def test_a_session_without_a_task_may_file_one(board: TestClient, token: str) -> None:
    post_event(board, machine="mac-mini", session_id="s-1")
    task_id = _create(board, token)["structuredContent"]["task_id"]
    assert "session s-1 while holding no task" in board.get(f"/api/tasks/{task_id}").json()["brief"]


def test_filing_needs_a_session(board: TestClient, token: str) -> None:
    assert "needs a session" in _error(_create(board, token, headers={}))
    assert _task_count(board) == 0


def test_a_session_of_another_machine_is_refused(board: TestClient, token: str) -> None:
    post_event(board, machine="other-box", session_id="theirs")
    _error(_create(board, token, headers={"X-Beacon-Session": "theirs"}))
    assert _task_count(board) == 0


def test_a_session_without_a_project_is_refused(
    board: TestClient, token: str, settings: Settings
) -> None:
    post_event(board, machine="mac-mini", session_id="s-1")
    unlink_session(settings, "s-1")
    assert "no Beacon project" in _error(_create(board, token))
    assert _task_count(board) == 0


@pytest.mark.parametrize(
    "arguments",
    [
        {"title": "   "},
        {"title": "x" * (service.MAX_TITLE + 1)},
        {"brief": " \n "},
        {"brief": "x" * (service.MAX_FILED_BRIEF + 1)},
        {"acceptance": "x" * (service.MAX_ACCEPTANCE + 1)},
    ],
)
def test_invalid_content_is_refused(
    board: TestClient, token: str, arguments: dict[str, Any]
) -> None:
    post_event(board, machine="mac-mini", session_id="s-1")
    _error(_create(board, token, **arguments))
    assert _task_count(board) == 0


def test_the_longest_brief_still_fits_with_its_note(board: TestClient, token: str) -> None:
    # The longest session id ingest accepts, so the longest note.
    session_id = "s" * 200
    post_event(board, machine="mac-mini", session_id=session_id)
    result = _create(
        board,
        token,
        headers={"X-Beacon-Session": session_id},
        brief="x" * service.MAX_FILED_BRIEF,
    )
    assert not result.get("isError"), result


def test_filing_is_rate_limited_per_session(settings: Settings) -> None:
    with _app(settings, task_create_per_hour=2) as client:
        token = enroll_machine(client)
        for session_id in ("s-1", "s-2"):
            post_event(client, machine="mac-mini", session_id=session_id)
        for _ in range(2):
            assert not _create(client, token).get("isError")
        assert "2 tasks an hour" in _error(_create(client, token))
        # Another session has its own allowance.
        assert not _create(client, token, headers={"X-Beacon-Session": "s-2"}).get("isError")
        assert _task_count(client) == 3


def test_concurrent_filings_never_pass_the_limit(settings: Settings) -> None:
    add_project(settings)
    add_session(settings, project_id="p1")
    limited = settings.model_copy(update={"task_create_per_hour": 1})
    session = dataclasses.replace(session_principal(), project_id="p1")
    filed = service.FiledTask(title="Found it", brief="Something outside my task.")

    async def one() -> bool:
        async def go(db: AsyncSession) -> None:
            await service.file_task(db, session, filed, settings=limited)

        try:
            await in_db(settings, go)
        except DomainError:
            return False
        return True

    async def race() -> list[bool]:
        return list(await asyncio.gather(*(one() for _ in range(5))))

    assert sorted(asyncio.run(race())) == [False] * 4 + [True]
    assert len(fetch(settings, "SELECT 1 FROM tasks")) == 1
