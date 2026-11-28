"""Projects, their repositories, and how sessions are mapped to them."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import projects
from beacon.db import create_engine
from beacon.models import Project
from tests.conftest import post_event

TOKEN_URL = "https://user:tok_SECRET@github.com/Example/Demo.git"


def _create(client: TestClient, slug: str = "demo", **extra: Any) -> dict[str, Any]:
    response = client.post("/api/projects", json={"slug": slug, "name": slug.title(), **extra})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def _session(client: TestClient, session_id: str = "session-1") -> dict[str, Any]:
    body: dict[str, Any] = client.get(f"/api/sessions/{session_id}").json()
    return body


def test_project_routes_need_login(client: TestClient) -> None:
    assert client.get("/api/projects").status_code == 401
    assert client.post("/api/projects", json={"slug": "x", "name": "X"}).status_code == 401
    assert client.get("/api/repos/unassigned").status_code == 401


def test_create_list_get_and_patch(user_client: TestClient) -> None:
    # kb_path is checked against the KB, so its own tests are in test_kb_api.
    _create(user_client)
    assert (
        user_client.post("/api/projects", json={"slug": "demo", "name": "Again"}).status_code == 409
    )

    listed = user_client.get("/api/projects").json()
    assert [p["slug"] for p in listed] == ["demo"]

    patched = user_client.patch("/api/projects/demo", json={"name": "Renamed"}).json()
    assert (patched["name"], patched["kb_path"]) == ("Renamed", None)
    cleared = user_client.patch("/api/projects/demo", json={"kb_path": None}).json()
    assert cleared["kb_path"] is None
    assert user_client.get("/api/projects/nope").status_code == 404


@pytest.mark.parametrize("slug", ["Demo", "-demo", "de mo", "a" * 64, ""])
def test_bad_slugs_are_refused(user_client: TestClient, slug: str) -> None:
    response = user_client.post("/api/projects", json={"slug": slug, "name": "X"})
    assert response.status_code == 400


@pytest.mark.parametrize("kb_path", ["../etc", "projects/demo"])
def test_kb_paths_need_the_kb_link(user_client: TestClient, kb_path: str) -> None:
    """With the KB link off, no kb_path can be set (409), whatever it is."""
    response = user_client.post(
        "/api/projects", json={"slug": "demo", "name": "Demo", "kb_path": kb_path}
    )
    assert response.status_code == 409
    assert "KB integration is off" in response.json()["detail"]


def test_an_unknown_repo_is_listed_without_its_credentials(user_client: TestClient) -> None:
    post_event(user_client, git_remote=TOKEN_URL, git_branch="main", git_head="abc1234")

    unassigned = user_client.get("/api/repos/unassigned").json()
    assert unassigned == [
        {
            "git_remote": "github.com/example/demo",
            "session_count": 1,
            "last_seen_at": unassigned[0]["last_seen_at"],
            "example_cwd": "/home/dev/beacon",
        }
    ]
    session = _session(user_client)
    assert session["git_remote"] == "github.com/example/demo"
    assert (session["git_branch"], session["git_head"]) == ("main", "abc1234")
    assert session["project_id"] is None


def test_adding_a_repo_backfills_and_later_events_keep_the_project(
    user_client: TestClient,
) -> None:
    post_event(user_client, git_remote=TOKEN_URL)
    project = _create(user_client)

    added = user_client.post("/api/projects/demo/repos", json={"remote_url": TOKEN_URL}).json()
    assert added["repos"] == ["github.com/example/demo"]
    assert added["session_count"] == 1
    assert _session(user_client)["project_id"] == project["project_id"]
    assert user_client.get("/api/repos/unassigned").json() == []

    # An event without git info (an older reporter) keeps both the remote
    # and the project.
    post_event(user_client)
    session = _session(user_client)
    assert session["project_id"] == project["project_id"]
    assert session["git_remote"] == "github.com/example/demo"

    # A brand-new session from the same repo is mapped on its first event.
    post_event(user_client, session_id="session-2", git_remote="git@github.com:example/demo.git")
    assert _session(user_client, "session-2")["project_id"] == project["project_id"]


def test_a_repo_belongs_to_one_project(user_client: TestClient) -> None:
    _create(user_client, "one")
    _create(user_client, "two")
    url = "git@github.com:example/demo.git"
    assert user_client.post("/api/projects/one/repos", json={"remote_url": url}).status_code == 200
    # Same project again: idempotent.
    assert user_client.post("/api/projects/one/repos", json={"remote_url": url}).status_code == 200
    response = user_client.post("/api/projects/two/repos", json={"remote_url": url})
    assert response.status_code == 409
    assert "another project" in response.json()["detail"]


def test_removing_a_repo_clears_its_sessions(user_client: TestClient) -> None:
    post_event(user_client, git_remote=TOKEN_URL)
    _create(user_client)
    user_client.post("/api/projects/demo/repos", json={"remote_url": TOKEN_URL})

    response = user_client.delete(
        "/api/projects/demo/repos", params={"remote": "github.com/example/demo"}
    )
    assert response.status_code == 200
    assert response.json()["repos"] == []
    assert _session(user_client)["project_id"] is None
    assert len(user_client.get("/api/repos/unassigned").json()) == 1


def test_archive_unarchive_and_typed_confirm_delete(user_client: TestClient) -> None:
    post_event(user_client, git_remote=TOKEN_URL)
    _create(user_client)
    user_client.post("/api/projects/demo/repos", json={"remote_url": TOKEN_URL})

    assert user_client.post("/api/projects/demo/archive").json()["archived_at"] is not None
    assert user_client.post("/api/projects/demo/unarchive").json()["archived_at"] is None

    assert user_client.delete("/api/projects/demo").status_code == 400
    assert user_client.delete("/api/projects/demo", params={"confirm": "other"}).status_code == 400
    assert user_client.delete("/api/projects/demo", params={"confirm": "demo"}).status_code == 204
    assert user_client.get("/api/projects").json() == []
    # The session outlives its project.
    assert _session(user_client)["project_id"] is None


def test_project_writes_are_audited_as_the_logged_in_human(user_client: TestClient) -> None:
    # A body claiming another actor changes nothing: the principal comes
    # from the credential, never from the payload.
    user_client.post(
        "/api/projects", json={"slug": "demo", "name": "Demo", "actor": "orchestrator"}
    )
    user_client.post("/api/projects/demo/repos", json={"remote_url": TOKEN_URL})

    rows = user_client.get("/api/audit").json()
    assert [(r["action"], r["actor_kind"], r["actor_id"]) for r in rows[:2]] == [
        ("project.repo_add", "human", "owner"),
        ("project.create", "human", "owner"),
    ]


@pytest.fixture
def listener_calls() -> Iterator[list[str]]:
    """Register a lifecycle listener for one test, then remove it."""
    calls: list[str] = []

    async def record(db: AsyncSession, project: Project) -> None:
        calls.append(project.slug)
        if project.slug == "boom":
            raise RuntimeError("listener failed")

    projects.on_created(record)
    yield calls
    projects._listeners["created"].remove(record)


def test_a_failing_listener_rolls_the_create_back(
    user_client: TestClient, listener_calls: list[str]
) -> None:
    _create(user_client, "fine")
    with pytest.raises(RuntimeError):
        user_client.post("/api/projects", json={"slug": "boom", "name": "Boom"})

    assert listener_calls == ["fine", "boom"]
    assert [p["slug"] for p in user_client.get("/api/projects").json()] == ["fine"]


def test_re_adding_a_repo_repairs_an_unassigned_session(
    user_client: TestClient, settings: Any
) -> None:
    post_event(user_client, git_remote=TOKEN_URL)
    project = _create(user_client)
    user_client.post("/api/projects/demo/repos", json={"remote_url": TOKEN_URL})

    # A session left unassigned (e.g. by a race between ingest and add_repo).
    async def unassign() -> None:
        engine = create_engine(settings.database_url)
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE sessions SET project_id = NULL"))
        await engine.dispose()

    asyncio.run(unassign())
    assert _session(user_client)["project_id"] is None

    again = user_client.post("/api/projects/demo/repos", json={"remote_url": TOKEN_URL})
    assert again.status_code in (200, 201)
    assert _session(user_client)["project_id"] == project["project_id"]
