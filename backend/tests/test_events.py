import asyncio
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from beacon.api import events
from beacon.config import Settings
from beacon.db import create_engine
from beacon.main import create_app
from tests.board_helpers import fetch
from tests.conftest import DEFAULT_REMOTE, auth_for, live_stream, make_event, post_event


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

    session = _session(user_client)
    # The cut is marked, and the mark counts towards the limit.
    assert session["last_message"] == "x" * 7999 + "…"
    assert session["recent_events"][0]["message"] == "x" * 7999 + "…"


def test_a_message_exactly_at_the_limit_is_stored_as_it_is(user_client: TestClient) -> None:
    post_event(user_client, hook_event_name="Notification", message="x" * 8000)

    assert _session(user_client)["last_message"] == "x" * 8000


def test_the_list_clips_the_last_message_and_the_detail_does_not(user_client: TestClient) -> None:
    message = "y" * 5000
    post_event(user_client, hook_event_name="Stop", status="idle", message=message)

    [listed] = user_client.get("/api/sessions").json()
    assert listed["last_message"] == "y" * 599 + "…"
    detail = _session(user_client)
    assert detail["last_message"] == message
    assert detail["recent_events"][0]["message"] == message


@pytest.mark.parametrize("message", ["All done.", "z" * 600], ids=["short", "at-the-list-limit"])
def test_a_message_that_fits_is_the_same_in_the_list_and_the_detail(
    user_client: TestClient, message: str
) -> None:
    post_event(user_client, hook_event_name="Stop", status="idle", message=message)

    [listed] = user_client.get("/api/sessions").json()
    assert listed["last_message"] == message
    assert _session(user_client)["last_message"] == message


def test_a_session_without_a_message_has_none_in_the_list(user_client: TestClient) -> None:
    post_event(user_client, hook_event_name="SessionStart", status="idle", message=None)

    assert user_client.get("/api/sessions").json()[0]["last_message"] is None


def test_the_live_update_carries_the_clipped_message(user_client: TestClient) -> None:
    with live_stream(user_client) as next_message:
        post_event(user_client, hook_event_name="Stop", status="idle", message="w" * 5000)
        message = next_message()

    assert message["session"]["last_message"] == "w" * 599 + "…"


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
    with live_stream(user_client) as next_message:
        post_event(user_client, hook_event_name="Notification")
        message = next_message()

    assert message["type"] == "session"
    assert message["session"]["status"] == "waiting"
    assert message["session"]["alerting"] is True


def _run_sql(settings: Settings, statement: str) -> None:
    """Run SQL on its own connection and commit: a write by "someone else"
    in the middle of a request. A thread, because the request's event loop
    is already running and ``asyncio.run`` cannot nest."""

    async def go() -> None:
        engine = create_engine(settings.database_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(text(statement))
        finally:
            await engine.dispose()

    thread = threading.Thread(target=lambda: asyncio.run(go()))
    thread.start()
    thread.join()


def _once_before_upsert(monkeypatch: pytest.MonkeyPatch, action: Callable[[], None]) -> None:
    """Run ``action`` once, after the owner check and before the upsert
    (normalize_remote is called between them)."""
    real = events.normalize_remote
    calls: list[None] = []

    def wrapper(url: str | None) -> str | None:
        if not calls:
            calls.append(None)
            action()
        return real(url)

    monkeypatch.setattr(events, "normalize_remote", wrapper)


def test_two_machines_racing_for_a_new_session_cannot_overwrite_each_other(
    user_client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Machine "other" wins the race: its row appears after our owner check.
    # Its last_event_at is old, so only the machine condition can stop us.
    _once_before_upsert(
        monkeypatch,
        lambda: _run_sql(
            settings,
            "INSERT INTO sessions (session_id, machine, tool, status, last_message, "
            "first_seen_at, last_event_at, last_event_received_at) VALUES "
            "('session-1', 'other', 'claude-code', 'idle', 'theirs', now(), "
            "'2000-01-01', now())",
        ),
    )
    event = make_event(message="mine")
    response = user_client.post("/events", json=event, headers=auth_for(event))
    assert response.status_code == 403

    session = _session(user_client)
    assert (session["machine"], session["status"], session["last_message"]) == (
        "other",
        "idle",
        "theirs",
    )
    assert session["recent_events"] == []  # nothing of ours was stored


def test_an_event_id_cannot_replay_another_sessions_answer(user_client: TestClient) -> None:
    first = make_event(session_id="session-a")
    assert user_client.post("/events", json=first, headers=auth_for(first)).status_code == 204

    clash = make_event(session_id="session-b", event_id=first["event_id"])
    response = user_client.post("/events", json=clash, headers=auth_for(clash))
    assert response.status_code == 409
    assert user_client.get("/api/sessions/session-b").status_code == 404

    other_machine = make_event(machine="other", event_id=first["event_id"], session_id="session-a")
    response = user_client.post("/events", json=other_machine, headers=auth_for(other_machine))
    # The owner check runs before the duplicate check, so this is always a 403.
    assert response.status_code == 403


def test_a_project_added_during_ingest_is_still_applied(
    user_client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = user_client.post("/api/projects", json={"slug": "demo", "name": "Demo"}).json()
    _once_before_upsert(
        monkeypatch,
        lambda: _run_sql(
            settings,
            "INSERT INTO project_repos (remote_url_normalized, project_id, added_at) "
            f"VALUES ('github.com/ex/demo', '{project['project_id']}', now())",
        ),
    )
    post_event(user_client, git_remote="https://github.com/ex/demo.git")
    assert _session(user_client)["project_id"] == project["project_id"]


def test_an_overlong_git_remote_is_ignored_not_rejected(user_client: TestClient) -> None:
    # Truncating could turn it into a different, valid-looking repository.
    post_event(user_client)  # the session exists, in the default project
    post_event(user_client, git_remote="https://github.com/ex/" + "a" * 600)
    assert _session(user_client)["git_remote"] == DEFAULT_REMOTE
    assert user_client.get("/api/repos/unassigned").json() == []


def _times(settings: Settings) -> tuple[datetime, datetime]:
    row = fetch(settings, "SELECT last_event_at, last_event_received_at FROM sessions")[0]
    return row.last_event_at, row.last_event_received_at


def test_a_fast_clock_cannot_push_the_session_far_into_the_future(
    user_client: TestClient, settings: Settings
) -> None:
    # One event dated a day ahead would otherwise make every later (correctly
    # dated) event count as "older" for a day.
    post_event(user_client, timestamp=(datetime.now(UTC) + timedelta(days=1)).isoformat())

    at, received = _times(settings)
    assert at <= received + timedelta(minutes=5, seconds=1)


def test_an_event_from_a_skewed_clock_still_proves_the_session_is_alive(
    user_client: TestClient, settings: Settings
) -> None:
    # Staleness and lease sweeps run on *receive* time, so they must not be
    # fooled by what a machine's clock says (the docs promise that).
    post_event(user_client, timestamp=(datetime.now(UTC) + timedelta(hours=1)).isoformat())
    _, first = _times(settings)

    post_event(user_client, hook_event_name="Stop", status="idle")  # a correct clock
    _, second = _times(settings)

    assert second > first


def test_a_late_older_event_refreshes_liveness_but_not_state(
    user_client: TestClient, settings: Settings
) -> None:
    now = datetime.now(UTC)
    post_event(user_client, hook_event_name="Stop", status="idle", timestamp=now.isoformat())
    at_before, received_before = _times(settings)
    earlier = (now - timedelta(seconds=30)).isoformat()
    post_event(user_client, hook_event_name="PreToolUse", status="working", timestamp=earlier)

    at_after, received_after = _times(settings)
    assert (at_after, _session(user_client)["status"]) == (at_before, "idle")
    assert received_after > received_before


def test_nul_characters_are_stripped_not_a_server_error(user_client: TestClient) -> None:
    # Postgres refuses NUL in text, and the reporter swallows errors, so a 500
    # would silently drop the event.
    post_event(user_client, message="a\x00b", cwd="/work\x00dir", project="be\x00acon")

    session = _session(user_client)
    assert (session["last_message"], session["project"]) == ("ab", "beacon")
