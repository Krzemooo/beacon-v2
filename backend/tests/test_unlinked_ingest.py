"""Beacon keeps only the sessions that belong to a project: what POST /events does
with an event from a repository no project owns (or from no repository at all)."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.main import create_app
from tests.board_helpers import fetch
from tests.conftest import auth_for, enroll_machine, live_stream, make_event, post_event

REMOTE = "github.com/ex/unowned"
HEADER = {"X-Beacon-Hook-Output": "context"}


def _count(settings: Settings, table: str) -> int:
    [row] = fetch(settings, f"SELECT count(*) AS n FROM {table}")
    return int(row.n)


def _seen(settings: Settings) -> list[Any]:
    return fetch(
        settings,
        "SELECT remote_url_normalized, event_count, example_cwd FROM seen_remotes ORDER BY 1",
    )


def _own_repo(client: TestClient, remote: str = REMOTE) -> None:
    """A project ``demo`` that owns ``remote``."""
    assert client.post("/api/projects", json={"slug": "demo", "name": "Demo"}).status_code == 201
    response = client.post("/api/projects/demo/repos", json={"remote_url": remote})
    assert response.status_code == 200, response.text


def _disown_repo(client: TestClient, remote: str = REMOTE) -> None:
    response = client.delete("/api/projects/demo/repos", params={"remote": remote})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("git_remote", [REMOTE, None], ids=["unowned repo", "no repo"])
def test_a_new_session_that_belongs_to_no_project_is_not_stored(
    user_client: TestClient, settings: Settings, git_remote: str | None
) -> None:
    # post_event asserts the 204: the reporter must never see a failure.
    post_event(user_client, git_remote=git_remote)

    assert _count(settings, "sessions") == 0
    assert _count(settings, "events") == 0
    assert user_client.get("/api/sessions/session-1").status_code == 404
    assert user_client.get("/api/sessions").json() == []


@pytest.fixture
def notice_client(settings: Settings) -> Iterator[TestClient]:
    """An app whose SessionStart hook has an answer for every session."""
    with TestClient(create_app(settings.model_copy(update={"hook_project_notice": True}))) as c:
        yield c


def test_a_dropped_event_gets_no_hook_output_even_when_asked_for_one(
    notice_client: TestClient, settings: Settings
) -> None:
    event = make_event(hook_event_name="SessionStart", status="idle", git_remote=REMOTE)
    response = notice_client.post("/events", json=event, headers={**auth_for(event), **HEADER})

    assert response.status_code == 204
    assert response.content == b""
    assert _count(settings, "hook_outputs") == 0


def test_a_dropped_event_still_shows_the_machine_is_alive(
    user_client: TestClient, settings: Settings
) -> None:
    token = enroll_machine(user_client)
    assert fetch(settings, "SELECT last_seen_at FROM machines")[0].last_seen_at is None
    event = make_event(git_remote=REMOTE)

    response = user_client.post("/events", json=event, headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 204
    assert _count(settings, "sessions") == 0
    assert fetch(settings, "SELECT last_seen_at FROM machines")[0].last_seen_at is not None


def test_a_dropped_event_does_not_tell_open_panels(user_client: TestClient) -> None:
    with live_stream(user_client) as next_message:
        post_event(user_client, git_remote=REMOTE)
        # The next thing the panel hears is the marker, not a session frame.
        post_event(user_client, session_id="linked")
        message = next_message()

    assert message["session"]["session_id"] == "linked"


def test_the_machine_is_still_checked_before_an_event_is_dropped(client: TestClient) -> None:
    event = make_event(git_remote=REMOTE)
    assert client.post("/events", json=event).status_code == 401


def test_a_session_that_lost_its_repo_keeps_being_updated(
    user_client: TestClient, settings: Settings
) -> None:
    _own_repo(user_client)
    post_event(user_client, git_remote=REMOTE, message="first", cwd="/work/one")
    _disown_repo(user_client)
    assert user_client.get("/api/sessions/session-1").json()["project_id"] is None

    post_event(
        user_client,
        git_remote=REMOTE,
        hook_event_name="Stop",
        status="idle",
        message="second",
        cwd="/work/two",
    )

    session = user_client.get("/api/sessions/session-1").json()
    assert (session["status"], session["last_message"], session["project_id"]) == (
        "idle",
        "second",
        None,
    )
    assert len(session["recent_events"]) == 2
    # The repo stays listed: seeded at the removal (one event), counting on.
    assert [tuple(r) for r in _seen(settings)] == [(REMOTE, 2, "/work/two")]


def test_a_retried_event_of_an_unlinked_session_is_counted_once(
    user_client: TestClient, settings: Settings
) -> None:
    _own_repo(user_client)
    post_event(user_client, git_remote=REMOTE)
    _disown_repo(user_client)
    event = make_event(git_remote=REMOTE)

    for _ in range(2):
        assert user_client.post("/events", json=event, headers=auth_for(event)).status_code == 204

    # One from seeding at the removal, one from the retried event (counted once).
    assert [(r.remote_url_normalized, r.event_count) for r in _seen(settings)] == [(REMOTE, 2)]


def test_an_event_of_a_linked_session_leaves_seen_remotes_alone(
    user_client: TestClient, settings: Settings
) -> None:
    post_event(user_client)  # the default repo: its project owns it

    assert _seen(settings) == []


def test_an_event_without_a_repo_for_an_unlinked_session_records_nothing(
    user_client: TestClient, settings: Settings
) -> None:
    _own_repo(user_client)
    post_event(user_client, git_remote=REMOTE)
    _disown_repo(user_client)

    seeded = [tuple(r) for r in _seen(settings)]
    assert [row[:2] for row in seeded] == [(REMOTE, 1)]  # from removing the repo

    post_event(user_client, git_remote=None)  # a hook that skipped the git lookup

    assert [tuple(r) for r in _seen(settings)] == seeded
    assert len(user_client.get("/api/sessions/session-1").json()["recent_events"]) == 2


def test_unassigned_repos_count_events_and_show_the_latest_cwd(user_client: TestClient) -> None:
    post_event(user_client, session_id="a", git_remote=REMOTE, cwd="/work/old")
    post_event(user_client, session_id="b", git_remote=REMOTE, cwd="/work/new")
    post_event(user_client, session_id="b", git_remote="github.com/ex/other", cwd="/work/other")

    listed = user_client.get("/api/repos/unassigned").json()

    # Most recently seen first.
    assert [(r["git_remote"], r["event_count"], r["example_cwd"]) for r in listed] == [
        ("github.com/ex/other", 1, "/work/other"),
        (REMOTE, 2, "/work/new"),
    ]
    fields = {"git_remote", "event_count", "last_seen_at", "example_cwd"}
    assert all(set(r) == fields for r in listed)


def test_a_repo_a_project_owns_is_not_unassigned(user_client: TestClient) -> None:
    post_event(user_client, git_remote=REMOTE)
    assert [r["git_remote"] for r in user_client.get("/api/repos/unassigned").json()] == [REMOTE]

    _own_repo(user_client)
    assert user_client.get("/api/repos/unassigned").json() == []

    _disown_repo(user_client)
    assert [r["git_remote"] for r in user_client.get("/api/repos/unassigned").json()] == [REMOTE]


def test_the_credentials_in_a_remote_never_reach_seen_remotes(
    user_client: TestClient, settings: Settings
) -> None:
    post_event(user_client, git_remote="https://user:tok_SECRET@github.com/Example/Demo.git")

    assert [r.remote_url_normalized for r in _seen(settings)] == ["github.com/example/demo"]


def test_a_session_whose_project_was_deleted_keeps_being_updated(user_client: TestClient) -> None:
    # Deleting a project leaves its sessions with project_id NULL; their
    # events keep arriving.
    _own_repo(user_client)
    post_event(user_client, git_remote=REMOTE)
    assert user_client.delete("/api/projects/demo", params={"confirm": "demo"}).status_code == 204

    post_event(user_client, git_remote=REMOTE, message="still here")

    assert user_client.get("/api/sessions/session-1").json()["last_message"] == "still here"
