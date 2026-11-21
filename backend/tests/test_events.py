from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.main import create_app
from tests.conftest import auth_for, make_event, post_event


def _session(client: TestClient, session_id: str = "session-1") -> dict:
    response = client.get(f"/api/sessions/{session_id}")
    assert response.status_code == 200, response.text
    body: dict = response.json()
    return body


def test_first_event_creates_the_session(user_client: TestClient) -> None:
    post_event(user_client, hook_event_name="SessionStart", status="idle")

    session = _session(user_client)
    assert session["status"] == "idle"
    assert session["machine"] == "mac-mini"
    assert session["project"] == "beacon"
    assert len(session["recent_events"]) == 1


@pytest.mark.parametrize("path", ["/events", "/api/events"])
def test_served_at_the_v1_path_and_under_api(user_client: TestClient, path: str) -> None:
    event = make_event()
    response = user_client.post(path, json=event, headers=auth_for(event))
    assert response.status_code == 204


def test_the_hook_decides_the_status_not_the_reporter(user_client: TestClient) -> None:
    # A v1 server trusted "status"; an old reporter table could send anything.
    post_event(user_client, hook_event_name="PermissionRequest", status="working")
    assert _session(user_client)["status"] == "waiting"


def test_a_retried_event_is_stored_once(user_client: TestClient) -> None:
    event = make_event()
    for _ in range(2):
        response = user_client.post("/events", json=event, headers=auth_for(event))
        assert response.status_code == 204
    assert len(_session(user_client)["recent_events"]) == 1


def test_a_late_older_event_does_not_roll_the_session_back(user_client: TestClient) -> None:
    now = datetime.now(UTC)
    post_event(user_client, hook_event_name="Stop", status="idle", timestamp=now.isoformat())
    earlier = (now - timedelta(seconds=5)).isoformat()
    post_event(user_client, hook_event_name="PreToolUse", status="working", timestamp=earlier)

    session = _session(user_client)
    assert session["status"] == "idle"
    assert len(session["recent_events"]) == 2  # still recorded


def test_a_long_message_is_truncated_not_rejected(user_client: TestClient) -> None:
    post_event(user_client, hook_event_name="Notification", message="x" * 10_000)
    assert len(_session(user_client)["last_message"]) == 2000


def test_timestamp_without_timezone_is_rejected(client: TestClient) -> None:
    event = make_event(timestamp="2026-11-21T12:00:00")
    response = client.post("/events", json=event, headers=auth_for(event))
    assert response.status_code == 422


def test_unknown_fields_are_ignored(user_client: TestClient) -> None:
    post_event(user_client, something_new="from a future reporter")


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer not-an-hmac-token"}],
)
def test_missing_or_unknown_credentials_are_401(client: TestClient, headers: dict) -> None:
    response = client.post("/events", json=make_event(), headers=headers)
    assert response.status_code == 401


def test_wrong_secret_is_401(client: TestClient) -> None:
    event = make_event()
    response = client.post("/events", json=event, headers=auth_for(event, secret="wrong"))
    assert response.status_code == 401
    assert "signature" in response.json()["detail"]


def test_token_for_another_session_is_401(client: TestClient) -> None:
    event = make_event()
    stolen = auth_for(make_event(session_id="someone-else"))
    response = client.post("/events", json=event, headers=stolen)
    assert response.status_code == 401
    assert "session_id" in response.json()["detail"]


def test_without_an_ingest_secret_nothing_is_accepted(settings: Settings) -> None:
    with TestClient(create_app(settings.model_copy(update={"ingest_secret": None}))) as client:
        event = make_event()
        response = client.post("/events", json=event, headers=auth_for(event))
    assert response.status_code == 401
    assert "not enabled" in response.json()["detail"]


def test_ingest_publishes_the_session_to_open_panels(user_client: TestClient) -> None:
    hub = user_client.app.state.hub  # type: ignore[attr-defined]
    with hub.subscribe() as queue:
        post_event(user_client, hook_event_name="Notification")
        # Nobody awaits the queue here, so reading it synchronously is safe
        # even though the app put the message in from its own thread.
        message = queue.get_nowait()

    assert message["type"] == "session"
    assert message["session"]["status"] == "waiting"
    assert message["session"]["alerting"] is True
