"""GET /api/sessions/{id}/waiting-replies: the machine-side, read-only
question "is a reply waiting for this session?". A session's own reporter
asks it with the ingest credentials (an enrolled machine's token or a v1
session token) to wake an idle session; the reply itself still travels on
a hook answer (test_session_messages_delivery.py)."""

import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.ingest.hmac_tokens import mint_token
from beacon.main import create_app
from tests.board_helpers import fetch
from tests.conftest import INGEST_SECRET, enroll_machine
from tests.ledger_helpers import login
from tests.message_helpers import (
    TEXT,
    context_of,
    expire,
    hook,
    message_rows,
    reply_app,
    send,
    start_session,
)

MACHINE = "mac-mini"


@pytest.fixture
def app(settings: Settings) -> Iterator[tuple[TestClient, str]]:
    with reply_app(settings) as pair:
        start_session(*pair)
        yield pair


def _url(session_id: str = "session-1") -> str:
    return f"/api/sessions/{session_id}/waiting-replies"


def _ask(
    client: TestClient,
    token: str | None,
    session_id: str = "session-1",
    machine: str = MACHINE,
) -> Any:
    # The machine's request carries no panel cookie, the way a reporter calls.
    client.cookies.clear()
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    return client.get(_url(session_id), params={"machine": machine}, headers=headers)


def _waiting(
    client: TestClient, token: str, session_id: str = "session-1", machine: str = MACHINE
) -> list[str]:
    response = _ask(client, token, session_id, machine)
    assert response.status_code == 200, response.text
    body: dict[str, list[str]] = response.json()
    assert set(body) == {"message_ids"}
    return body["message_ids"]


def _session_token(session_id: str, machine: str = MACHINE) -> str:
    return mint_token(machine, session_id, int(time.time()) + 300, INGEST_SECRET)


# --- what it answers ----------------------------------------------------------


def test_it_lists_the_pending_reply_ids_oldest_first_and_nothing_else(
    app: tuple[TestClient, str],
) -> None:
    client, token = app
    first = send(client, "first")
    second = send(client, "second")

    assert _waiting(client, token) == [first["message_id"], second["message_id"]]


def test_it_lists_at_most_ten_the_oldest(app: tuple[TestClient, str]) -> None:
    client, token = app
    sent = [send(client, f"reply {n}")["message_id"] for n in range(12)]

    assert _waiting(client, token) == sent[:10]


def test_delivered_cancelled_and_expired_replies_are_not_waiting(
    app: tuple[TestClient, str], settings: Settings
) -> None:
    client, token = app
    send(client, "delivered")
    assert "delivered" in context_of(hook(client, token, "UserPromptSubmit"))
    cancelled = send(client, "cancelled")
    expired = send(client, "expired")
    waiting = send(client, "waiting")
    cancel = client.post(f"/api/sessions/session-1/messages/{cancelled['message_id']}/cancel")
    assert cancel.status_code == 200, cancel.text
    expire(settings, expired["message_id"])

    assert _waiting(client, token) == [waiting["message_id"]]


def test_only_replies_count_not_task_briefs(
    app: tuple[TestClient, str], settings: Settings
) -> None:
    client, token = app
    task = client.post("/api/tasks", json={"title": "Fix it", "brief": "Find the bug."}).json()
    assigned = client.post(f"/api/tasks/{task['task_id']}/assign", json={"session_id": "session-1"})
    assert assigned.status_code == 200, assigned.text
    brief_kinds = fetch(settings, "SELECT kind FROM directives")
    assert [row.kind for row in brief_kinds] == ["assign_task"]

    assert _waiting(client, token) == []
    login(client)  # asking dropped the panel cookie
    reply = send(client)
    assert _waiting(client, token) == [reply["message_id"]]


def test_nothing_is_waiting_while_directives_are_off(
    app: tuple[TestClient, str], settings: Settings
) -> None:
    client, token = app
    send(client)
    # The same database, served by an app with the switch off: the hooks
    # would not carry the reply, so waking the session would be pointless.
    off = settings.model_copy(update={"directives_enabled": False})
    with TestClient(create_app(off)) as other:
        assert _waiting(other, token) == []


def test_an_unknown_and_a_foreign_session_get_the_same_empty_answer(
    app: tuple[TestClient, str],
) -> None:
    client, token = app
    other_token = enroll_machine(client, "other-box")
    reported = hook(
        client,
        other_token,
        "UserPromptSubmit",
        caps=None,
        session_id="foreign",
        machine="other-box",
    )
    assert reported.status_code == 204, reported.text
    send(client, session_id="foreign")

    foreign = _ask(client, token, "foreign")
    unknown = _ask(client, token, "no-such-session")

    assert (foreign.status_code, foreign.json()) == (200, {"message_ids": []})
    assert (unknown.status_code, unknown.content) == (foreign.status_code, foreign.content)
    # The owner itself does see it: the empty answer is about the caller.
    assert _waiting(client, other_token, "foreign", machine="other-box") != []


def test_a_v1_session_token_reads_its_own_session(app: tuple[TestClient, str]) -> None:
    client, _ = app
    reply = send(client)

    assert _waiting(client, _session_token("session-1")) == [reply["message_id"]]


# --- who may ask ----------------------------------------------------------------


@pytest.mark.parametrize(
    "authorization",
    [None, "Bearer bm_not-a-real-token", "Basic abc", "Bearer ", "bm_without_scheme"],
    ids=["none", "unknown-token", "not-bearer", "empty-bearer", "no-scheme"],
)
def test_without_a_valid_token_it_is_refused(
    app: tuple[TestClient, str], authorization: str | None
) -> None:
    client, _ = app
    send(client)
    client.cookies.clear()
    headers = {"Authorization": authorization} if authorization is not None else {}

    response = client.get(_url(), params={"machine": MACHINE}, headers=headers)

    assert response.status_code == 401
    assert "message_ids" not in response.text


def test_the_panel_cookie_alone_does_not_open_it(app: tuple[TestClient, str]) -> None:
    client, _ = app
    send(client)

    # Still logged in (send() just used the cookie), but no machine token.
    response = client.get(_url(), params={"machine": MACHINE})

    assert response.status_code == 401


def test_a_token_for_another_machine_is_refused(app: tuple[TestClient, str]) -> None:
    client, token = app
    send(client)

    assert _ask(client, token, machine="other-box").status_code == 403


@pytest.mark.parametrize(
    ("token_session", "token_machine"),
    [("session-2", MACHINE), ("session-1", "other-box")],
    ids=["other-session", "other-machine"],
)
def test_a_v1_token_bound_elsewhere_is_refused(
    app: tuple[TestClient, str], token_session: str, token_machine: str
) -> None:
    client, _ = app
    send(client)
    token = _session_token(token_session, token_machine)

    assert _ask(client, token).status_code == 401


def test_a_v1_token_for_another_machine_sees_nothing_of_this_one(
    app: tuple[TestClient, str],
) -> None:
    """A token minted for other-box's "session-1" is valid for other-box,
    but this session-1 was reported by mac-mini: the answer is empty."""
    client, _ = app
    send(client)
    token = _session_token("session-1", "other-box")

    assert _waiting(client, token, machine="other-box") == []


@pytest.mark.parametrize(
    ("session_id", "params"),
    [
        ("s" * 201, {"machine": MACHINE}),
        ("session-1", {}),
        ("session-1", {"machine": ""}),
        ("session-1", {"machine": "m" * 201}),
    ],
    ids=["long-session", "no-machine", "empty-machine", "long-machine"],
)
def test_inputs_are_bounded(
    app: tuple[TestClient, str], session_id: str, params: dict[str, str]
) -> None:
    client, token = app
    client.cookies.clear()

    response = client.get(
        _url(session_id), params=params, headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 422


# --- it only reads --------------------------------------------------------------


def test_asking_claims_nothing_and_the_next_hook_still_delivers(
    app: tuple[TestClient, str], settings: Settings
) -> None:
    client, token = app
    reply = send(client)
    audit_before = fetch(settings, "SELECT count(*) FROM audit")[0][0]

    assert _waiting(client, token) == [reply["message_id"]]
    assert _waiting(client, token) == [reply["message_id"]]

    assert [r.delivered_at for r in message_rows(settings)] == [None]
    assert fetch(settings, "SELECT count(*) FROM audit")[0][0] == audit_before
    assert TEXT in context_of(hook(client, token, "UserPromptSubmit"))
    assert _waiting(client, token) == []
