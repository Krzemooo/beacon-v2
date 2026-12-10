"""Projects, their repositories, and how sessions are mapped to them."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit, projects
from beacon.config import Settings
from beacon.db import create_engine
from beacon.models import Project
from tests.board_helpers import add_project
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
            "event_count": 1,
            "last_seen_at": unassigned[0]["last_seen_at"],
            "example_cwd": "/home/dev/beacon",
        }
    ]
    # No project owns the repo, so the session was not kept.
    assert user_client.get("/api/sessions/session-1").status_code == 404


def test_adding_a_repo_backfills_and_later_events_keep_the_project(
    user_client: TestClient,
) -> None:
    project = _create(user_client)
    user_client.post("/api/projects/demo/repos", json={"remote_url": TOKEN_URL})
    post_event(user_client, git_remote=TOKEN_URL, git_branch="main", git_head="abc1234")
    session = _session(user_client)
    assert session["git_remote"] == "github.com/example/demo"
    assert (session["git_branch"], session["git_head"]) == ("main", "abc1234")
    assert session["project_id"] == project["project_id"]

    # The repo is let go and the session, which keeps reporting, belongs to no
    # project; adding the repo again takes it back in.
    user_client.delete("/api/projects/demo/repos", params={"remote": "github.com/example/demo"})
    post_event(user_client, git_remote=TOKEN_URL)
    assert _session(user_client)["project_id"] is None

    added = user_client.post("/api/projects/demo/repos", json={"remote_url": TOKEN_URL}).json()
    assert added["repos"] == ["github.com/example/demo"]
    assert added["session_count"] == 1
    assert _session(user_client)["project_id"] == project["project_id"]
    assert user_client.get("/api/repos/unassigned").json() == []

    # An event without git info (an older reporter) keeps both the remote
    # and the project.
    post_event(user_client, git_remote=None)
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
    _create(user_client)
    user_client.post("/api/projects/demo/repos", json={"remote_url": TOKEN_URL})
    post_event(user_client, git_remote=TOKEN_URL)

    response = user_client.delete(
        "/api/projects/demo/repos", params={"remote": "github.com/example/demo"}
    )
    assert response.status_code == 200
    assert response.json()["repos"] == []
    assert _session(user_client)["project_id"] is None

    # The repo is offered right away, with what its session had sent so far.
    offered = user_client.get("/api/repos/unassigned").json()
    assert [(r["git_remote"], r["event_count"]) for r in offered] == [
        ("github.com/example/demo", 1)
    ]

    # The session goes on reporting from a repo no project owns: the same row counts on.
    post_event(user_client, git_remote=TOKEN_URL)
    assert [r["event_count"] for r in user_client.get("/api/repos/unassigned").json()] == [2]


def test_archive_unarchive_and_typed_confirm_delete(user_client: TestClient) -> None:
    _create(user_client)
    user_client.post("/api/projects/demo/repos", json={"remote_url": TOKEN_URL})
    post_event(user_client, git_remote=TOKEN_URL)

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
    project = _create(user_client)
    user_client.post("/api/projects/demo/repos", json={"remote_url": TOKEN_URL})
    post_event(user_client, git_remote=TOKEN_URL)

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


def test_a_project_starts_on_the_server_default_threshold(user_client: TestClient) -> None:
    created = _create(user_client)

    assert created["stale_after_seconds"] is None
    assert user_client.get("/api/health").json()["stale_after_seconds"] == 900


def test_the_threshold_is_set_kept_and_cleared(user_client: TestClient) -> None:
    _create(user_client)

    set_ = user_client.patch("/api/projects/demo", json={"stale_after_seconds": 300})
    renamed = user_client.patch("/api/projects/demo", json={"name": "Renamed"})
    listed = user_client.get("/api/projects").json()
    cleared = user_client.patch("/api/projects/demo", json={"stale_after_seconds": None})

    assert (set_.status_code, set_.json()["stale_after_seconds"]) == (200, 300)
    # Leaving the field out keeps the value.
    assert renamed.json()["stale_after_seconds"] == 300
    assert [p["stale_after_seconds"] for p in listed] == [300]
    assert (cleared.status_code, cleared.json()["stale_after_seconds"]) == (200, None)


def test_threshold_changes_are_audited(user_client: TestClient) -> None:
    _create(user_client)

    user_client.patch("/api/projects/demo", json={"stale_after_seconds": 300})
    user_client.patch("/api/projects/demo", json={"stale_after_seconds": 300})  # no change
    user_client.patch("/api/projects/demo", json={"stale_after_seconds": None})

    rows = user_client.get("/api/audit").json()
    updates = [
        (r["actor_kind"], r["payload_digest"]) for r in rows if r["action"] == "project.update"
    ]
    # Newest first; the log keeps a digest of what changed, not the value.
    assert updates == [
        ("human", audit.digest({"stale_after_seconds": None})),
        ("human", audit.digest({"stale_after_seconds": 300})),
    ]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (60, 200),
        (604_800, 200),
        (59, 422),
        (604_801, 422),
        (0, 422),
        (-900, 422),
        (1.5, 422),
        ("fast", 422),
        ([900], 422),
    ],
    ids=["min", "max", "below-min", "above-max", "zero", "negative", "fraction", "text", "list"],
)
def test_the_threshold_is_bounded(user_client: TestClient, value: object, expected: int) -> None:
    _create(user_client)

    response = user_client.patch("/api/projects/demo", json={"stale_after_seconds": value})

    assert response.status_code == expected
    if expected == 422:
        assert user_client.get("/api/projects/demo").json()["stale_after_seconds"] is None


def test_the_database_refuses_an_out_of_range_threshold(settings: Settings) -> None:
    with pytest.raises(IntegrityError, match="ck_projects_stale_after_range"):
        add_project(settings, stale_after_seconds=59)


# --- review guidelines --------------------------------------------------------------


def test_review_guidelines_are_set_kept_and_cleared(user_client: TestClient) -> None:
    created = _create(user_client)
    guidelines = "Check error handling.\nNo secrets in logs."

    set_ = user_client.patch("/api/projects/demo", json={"review_guidelines": guidelines})
    renamed = user_client.patch("/api/projects/demo", json={"name": "Renamed"})
    got = user_client.get("/api/projects/demo").json()
    listed = user_client.get("/api/projects").json()
    cleared = user_client.patch("/api/projects/demo", json={"review_guidelines": None})

    # None means Beacon's built-in guidelines.
    assert created["review_guidelines"] is None
    assert (set_.status_code, set_.json()["review_guidelines"]) == (200, guidelines)
    # Leaving the field out keeps the value.
    assert renamed.json()["review_guidelines"] == guidelines
    assert got["review_guidelines"] == guidelines
    assert [p["review_guidelines"] for p in listed] == [guidelines]
    assert (cleared.status_code, cleared.json()["review_guidelines"]) == (200, None)


def test_blank_review_guidelines_clear_them(user_client: TestClient) -> None:
    _create(user_client)
    user_client.patch("/api/projects/demo", json={"review_guidelines": "Check the tests."})

    blank = user_client.patch("/api/projects/demo", json={"review_guidelines": " \n "})

    assert (blank.status_code, blank.json()["review_guidelines"]) == (200, None)


@pytest.mark.parametrize(
    ("value", "expected"),
    [("g" * 20_000, 200), ("g" * 20_001, 422), ("nul\x00byte", 422), (["a list"], 422)],
    ids=["max", "above-max", "nul", "list"],
)
def test_review_guidelines_are_bounded(
    user_client: TestClient, value: object, expected: int
) -> None:
    _create(user_client)

    response = user_client.patch("/api/projects/demo", json={"review_guidelines": value})

    assert response.status_code == expected
    stored = user_client.get("/api/projects/demo").json()["review_guidelines"]
    assert stored == (value if expected == 200 else None)


def test_review_guideline_changes_are_audited(user_client: TestClient) -> None:
    _create(user_client)

    user_client.patch("/api/projects/demo", json={"review_guidelines": "Check the tests."})
    user_client.patch("/api/projects/demo", json={"review_guidelines": "Check the tests."})  # same
    user_client.patch("/api/projects/demo", json={"review_guidelines": None})

    rows = user_client.get("/api/audit").json()
    updates = [
        (r["actor_kind"], r["payload_digest"]) for r in rows if r["action"] == "project.update"
    ]
    # Newest first; the log keeps a digest of what changed, not the text.
    assert updates == [
        ("human", audit.digest({"review_guidelines": None})),
        ("human", audit.digest({"review_guidelines": "Check the tests."})),
    ]


def test_review_guidelines_need_the_login(client: TestClient) -> None:
    response = client.patch("/api/projects/demo", json={"review_guidelines": "x"})

    assert response.status_code == 401
