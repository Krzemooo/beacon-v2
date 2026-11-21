from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.main import create_app
from tests.conftest import post_event


def test_the_board_requires_login(client: TestClient) -> None:
    assert client.get("/api/sessions").status_code == 401
    assert client.get("/api/sessions/x").status_code == 401
    assert client.post("/api/sessions/x/ack").status_code == 401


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
    assert user_client.post("/api/sessions/nope/ack").status_code == 404


def test_ack_silences_until_the_next_event(user_client: TestClient) -> None:
    post_event(user_client, hook_event_name="Notification", status="waiting")
    assert user_client.get("/api/sessions/session-1").json()["alerting"] is True

    acked = user_client.post("/api/sessions/session-1/ack").json()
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
