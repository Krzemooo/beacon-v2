from datetime import timedelta

from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.main import create_app
from tests.board_helpers import add_project, add_session
from tests.conftest import post_event

ACK_BODY = {"seen_event_received_at": "2026-01-01T00:00:00Z"}


def test_the_board_requires_login(client: TestClient) -> None:
    assert client.get("/api/sessions").status_code == 401
    assert client.get("/api/sessions/x").status_code == 401
    assert client.post("/api/sessions/x/ack", json=ACK_BODY).status_code == 401


def test_unconfigured_login_closes_the_board(settings: Settings) -> None:
    unconfigured = settings.model_copy(update={"panel_password_hash": None})
    with TestClient(create_app(unconfigured)) as client:
        response = client.get("/api/sessions")
    assert response.status_code == 503


def test_list_is_newest_activity_first(user_client: TestClient) -> None:
    post_event(user_client, session_id="older")
    post_event(user_client, session_id="newer")

    ids = [s["session_id"] for s in user_client.get("/api/sessions").json()]
    assert ids == ["newer", "older"]


def test_unknown_session_is_404(user_client: TestClient) -> None:
    assert user_client.get("/api/sessions/nope").status_code == 404
    assert user_client.post("/api/sessions/nope/ack", json=ACK_BODY).status_code == 404


def test_ack_silences_until_the_next_event(user_client: TestClient) -> None:
    post_event(user_client, hook_event_name="Notification", status="waiting")
    assert user_client.get("/api/sessions/session-1").json()["alerting"] is True

    seen = user_client.get("/api/sessions/session-1").json()["last_event_received_at"]
    acked = user_client.post(
        "/api/sessions/session-1/ack", json={"seen_event_received_at": seen}
    ).json()
    assert acked["alerting"] is False
    assert acked["acked_at"] is not None

    post_event(user_client, hook_event_name="Notification", status="waiting")
    assert user_client.get("/api/sessions/session-1").json()["alerting"] is True


def test_a_silent_session_turns_stale(settings: Settings) -> None:
    instant = settings.model_copy(update={"stale_after_seconds": 0})
    with TestClient(create_app(instant)) as client:
        client.post("/api/auth/login", json={"password": "correct horse battery staple"})
        post_event(client)
        session = client.get("/api/sessions").json()[0]
    assert session["stale"] is True


def test_a_working_session_is_not_stale(user_client: TestClient) -> None:
    post_event(user_client)
    assert user_client.get("/api/sessions").json()[0]["stale"] is False


def test_ack_does_not_silence_an_event_the_user_has_not_seen(user_client: TestClient) -> None:
    post_event(user_client, hook_event_name="Notification", status="waiting")
    seen = user_client.get("/api/sessions/session-1").json()["last_event_received_at"]
    # A newer event is ingested after the panel drew the row, before the ack.
    post_event(user_client, hook_event_name="Notification", status="waiting")

    acked = user_client.post(
        "/api/sessions/session-1/ack", json={"seen_event_received_at": seen}
    ).json()
    assert acked["alerting"] is True


def test_ack_is_clamped_to_now_and_never_moves_back(user_client: TestClient) -> None:
    post_event(user_client, hook_event_name="Notification", status="waiting")
    future = user_client.post(
        "/api/sessions/session-1/ack", json={"seen_event_received_at": "2999-01-01T00:00:00Z"}
    ).json()
    assert future["acked_at"] < "2999"
    earlier = user_client.post("/api/sessions/session-1/ack", json=ACK_BODY).json()
    assert earlier["acked_at"] == future["acked_at"]


def test_the_list_can_be_filtered_by_project(user_client: TestClient, settings: Settings) -> None:
    # The project and its repo come first: an event is stored only when its
    # remote already belongs to a project.
    user_client.post("/api/projects", json={"slug": "demo", "name": "Demo"})
    user_client.post("/api/projects", json={"slug": "other", "name": "Other"})
    user_client.post("/api/projects/demo/repos", json={"remote_url": "github.com/example/demo"})
    user_client.post("/api/projects/other/repos", json={"remote_url": "github.com/example/other"})
    post_event(user_client, session_id="in", git_remote="github.com/example/demo")
    post_event(user_client, session_id="out", git_remote="github.com/example/other")

    filtered = user_client.get("/api/sessions", params={"project": "demo"}).json()
    assert [s["session_id"] for s in filtered] == ["in"]
    # No parameter: every linked session.
    assert len(user_client.get("/api/sessions").json()) == 2


def test_filtering_by_an_unknown_project_is_404(user_client: TestClient) -> None:
    assert user_client.get("/api/sessions", params={"project": "nope"}).status_code == 404


def _three_quiet_sessions(settings: Settings) -> None:
    """Three sessions, each silent for 20 minutes: one in a project that
    calls a minute of silence stale, one in a project that allows an hour,
    and one in no project (the server default, 15 minutes)."""
    add_project(settings, "p-fast", "fast", stale_after_seconds=60)
    add_project(settings, "p-slow", "slow", stale_after_seconds=3600)
    quiet = timedelta(minutes=20)
    add_session(settings, "in-fast", project_id="p-fast", seen_ago=quiet)
    add_session(settings, "in-slow", project_id="p-slow", seen_ago=quiet)
    add_session(settings, "no-project", seen_ago=quiet)


def test_the_list_uses_each_projects_own_threshold(
    user_client: TestClient, settings: Settings
) -> None:
    _three_quiet_sessions(settings)

    listed = user_client.get("/api/sessions", params={"include_unlinked": "true"}).json()

    assert {s["session_id"]: s["stale"] for s in listed} == {
        "in-fast": True,
        "in-slow": False,
        "no-project": True,
    }


def test_one_session_uses_its_projects_threshold(
    user_client: TestClient, settings: Settings
) -> None:
    _three_quiet_sessions(settings)

    stale = {
        session_id: user_client.get(f"/api/sessions/{session_id}").json()["stale"]
        for session_id in ("in-fast", "in-slow", "no-project")
    }

    assert stale == {"in-fast": True, "in-slow": False, "no-project": True}
