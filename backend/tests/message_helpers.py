"""Shared helpers for the operator-reply tests: a logged-in panel with
directives switched on, an enrolled machine, and hooks posted with that
machine's own token, the way an installed reporter posts them."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.main import create_app
from tests.board_helpers import fetch
from tests.conftest import PASSWORD, enroll_machine, make_event

ALL = "context, directives, permissions"
TEXT = "Yes, go ahead with the second option."


@contextmanager
def reply_app(settings: Settings, **switches: Any) -> Iterator[tuple[TestClient, str]]:
    """A logged-in client of an app with directives on (unless ``switches``
    say otherwise) and the token of the enrolled machine ``mac-mini``."""
    configured = settings.model_copy(update={"directives_enabled": True, **switches})
    with TestClient(create_app(configured)) as client:
        assert client.post("/api/auth/login", json={"password": PASSWORD}).status_code == 204
        yield client, enroll_machine(client)


def event(hook_name: str, **overrides: Any) -> dict[str, Any]:
    return make_event(hook_event_name=hook_name, status="idle", **overrides)


def post(client: TestClient, token: str, body: dict[str, Any], caps: str | None = ALL) -> Any:
    headers = {"Authorization": f"Bearer {token}"}
    if caps is not None:
        headers["X-Beacon-Hook-Output"] = caps
    return client.post("/events", json=body, headers=headers)


def hook(
    client: TestClient, token: str, hook_name: str, caps: str | None = ALL, **overrides: Any
) -> Any:
    return post(client, token, event(hook_name, **overrides), caps)


def start_session(
    client: TestClient, token: str, session_id: str = "session-1", tool: str = "claude-code"
) -> None:
    """Report one event, so the session exists (and asks for no answer)."""
    response = hook(client, token, "UserPromptSubmit", caps=None, session_id=session_id, tool=tool)
    assert response.status_code == 204, response.text


def send(client: TestClient, text: str = TEXT, session_id: str = "session-1") -> dict[str, Any]:
    response = client.post(f"/api/sessions/{session_id}/messages", json={"text": text})
    assert response.status_code == 201, response.text
    message: dict[str, Any] = response.json()
    return message


def context_of(response: Any) -> str:
    assert response.status_code == 200, response.text
    text: str = response.json()["hook_output"]["hookSpecificOutput"]["additionalContext"]
    return text


def message_rows(settings: Settings) -> list[Any]:
    return fetch(
        settings,
        "SELECT directive_id, session_id, delivered_at, cancelled_at FROM directives "
        "WHERE kind = 'operator_message' ORDER BY created_at",
    )


def expire(settings: Settings, message_id: str) -> None:
    fetch(
        settings,
        "UPDATE directives SET expires_at = now() - interval '1 second' "
        "WHERE directive_id = :id RETURNING 1",
        id=message_id,
    )
