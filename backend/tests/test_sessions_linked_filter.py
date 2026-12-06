"""The board and the AI list only sessions that belong to a project."""

import json
from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient

from beacon.config import Settings
from tests.ai_helpers import run_tool
from tests.board_helpers import add_project, add_session


def _seed(settings: Settings) -> None:
    add_project(settings, "p1", "demo")
    add_session(settings, "linked", project_id="p1", seen_ago=timedelta(minutes=5))
    # The newest session has no project: it must not hide the linked one.
    add_session(settings, "orphan")


def _ids(response: Any) -> list[str]:
    return [s["session_id"] for s in response.json()]


def test_list_hides_unlinked_sessions_by_default(
    user_client: TestClient, settings: Settings
) -> None:
    _seed(settings)
    assert _ids(user_client.get("/api/sessions")) == ["linked"]


def test_include_unlinked_returns_everything_newest_first(
    user_client: TestClient, settings: Settings
) -> None:
    _seed(settings)
    response = user_client.get("/api/sessions", params={"include_unlinked": "true"})
    assert _ids(response) == ["orphan", "linked"]


def test_include_unlinked_combines_with_the_project_filter(
    user_client: TestClient, settings: Settings
) -> None:
    _seed(settings)
    response = user_client.get(
        "/api/sessions", params={"project": "demo", "include_unlinked": "true"}
    )
    assert _ids(response) == ["linked"]


def test_an_unlinked_session_is_still_readable_by_id(
    user_client: TestClient, settings: Settings
) -> None:
    _seed(settings)
    assert user_client.get("/api/sessions/orphan").status_code == 200


def test_the_ai_session_list_skips_unlinked_sessions(settings: Settings) -> None:
    _seed(settings)
    lines = run_tool(settings, "list_sessions").content.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("<<<UNTRUSTED:"))
    items = json.loads("\n".join(lines[start + 1 : -1]))["items"]
    assert [item["session_id"] for item in items] == ["linked"]
