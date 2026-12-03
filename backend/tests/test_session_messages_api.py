"""Replying to a session from the panel: the HTTP contract, its refusals and
the cancel rules. Delivery through the hooks is in
test_session_messages_delivery.py."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit
from beacon.auth.principals import OWNER
from beacon.board import messages, service
from beacon.config import Settings
from beacon.errors import Conflict
from tests.board_helpers import fetch, in_db
from tests.conftest import live_stream
from tests.message_helpers import (
    TEXT,
    expire,
    hook,
    message_rows,
    reply_app,
    send,
    start_session,
)

URL = "/api/sessions/session-1/messages"


@pytest.fixture
def app(settings: Settings) -> Iterator[tuple[TestClient, str]]:
    with reply_app(settings) as pair:
        start_session(*pair)
        yield pair


def _count(settings: Settings) -> int:
    return int(fetch(settings, "SELECT count(*) FROM directives")[0][0])


# --- sending and listing ------------------------------------------------------


def test_a_reply_is_stored_and_listed_newest_first(
    app: tuple[TestClient, str], settings: Settings
) -> None:
    client, _ = app

    first = send(client, "first")
    second = send(client, "  second\n")

    assert second["text"] == "second"
    assert second["status"] == "pending"
    assert second["session_id"] == "session-1"
    assert second["created_by"] == "human"
    assert second["delivered_at"] is None
    assert second["expires_at"] > second["created_at"]
    listed = client.get(URL).json()
    assert [m["message_id"] for m in listed] == [second["message_id"], first["message_id"]]
    rows = fetch(settings, "SELECT kind, task_id, assignment_id FROM directives")
    assert [tuple(r) for r in rows] == [("operator_message", None, None)] * 2


def test_sending_is_audited_by_id_never_by_text(
    app: tuple[TestClient, str], settings: Settings
) -> None:
    client, _ = app

    message = send(client)

    rows = fetch(
        settings,
        "SELECT actor_kind, action, target, payload_digest FROM audit "
        "WHERE action LIKE 'session.%'",
    )
    # The digest covers exactly the message id: the text is not in the row.
    digest = audit.digest({"message_id": message["message_id"]})
    assert [tuple(r) for r in rows] == [("human", "session.message", "session-1", digest)]


def test_an_unknown_session_is_404(app: tuple[TestClient, str], settings: Settings) -> None:
    client, _ = app
    base = "/api/sessions/nobody/messages"

    assert client.post(base, json={"text": TEXT}).status_code == 404
    assert client.get(base).status_code == 404
    assert client.post(f"{base}/abc/cancel").status_code == 404
    assert _count(settings) == 0


def test_switched_off_is_409_and_stores_nothing(settings: Settings) -> None:
    with reply_app(settings, directives_enabled=False) as (client, token):
        start_session(client, token)

        response = client.post(URL, json={"text": TEXT})

    assert response.status_code == 409
    assert "BEACON_DIRECTIVES_ENABLED" in response.json()["detail"]
    assert _count(settings) == 0


def test_a_session_beacon_cannot_answer_is_409(
    app: tuple[TestClient, str], settings: Settings
) -> None:
    client, token = app
    start_session(client, token, session_id="other-tool", tool="some-other-agent")

    response = client.post("/api/sessions/other-tool/messages", json={"text": TEXT})

    assert response.status_code == 409
    assert _count(settings) == 0


@pytest.mark.parametrize(
    "body",
    [
        {"text": ""},
        {"text": " \n\t "},
        {"text": "\x1b\x07"},
        {"text": "a\x00b"},
        {"text": "x" * 4001},
        {"text": 5},
        {},
        {"text": "ok", "extra": "field"},
    ],
    ids=["empty", "blank", "controls-only", "nul", "too-long", "not-text", "missing", "extra"],
)
def test_invalid_text_is_422_and_stores_nothing(
    app: tuple[TestClient, str], settings: Settings, body: dict[str, Any]
) -> None:
    client, _ = app

    assert client.post(URL, json=body).status_code == 422
    assert _count(settings) == 0


def test_the_longest_reply_is_accepted(app: tuple[TestClient, str]) -> None:
    client, _ = app

    assert len(send(client, "x" * 4000)["text"]) == 4000


def test_control_characters_are_removed_and_line_breaks_kept(app: tuple[TestClient, str]) -> None:
    client, _ = app

    message = send(client, "\x1b[1mhi\x1b[0m\r\nthere\tnow\x7f\x9b\rend")

    assert message["text"] == "[1mhi[0m\nthere\tnow\nend"


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("use ghp_" + "a1" * 18 + " for the push", "github-token"),
        ("DB_PASSWORD=correct-horse-staple", "credential-assignment"),
        # Too common in prose to refuse in the ledger, but a reply leaves Beacon.
        ("set GITHUB_TOKEN=abcd1234efgh5678 first", "token-assignment"),
    ],
    ids=["github-token", "prefixed-password", "token-assignment"],
)
def test_a_reply_that_looks_like_a_secret_is_refused(
    app: tuple[TestClient, str], settings: Settings, text: str, rule: str
) -> None:
    client, _ = app

    response = client.post(URL, json={"text": text})

    assert response.status_code == 422
    assert repr(rule) in response.json()["detail"]
    assert _count(settings) == 0


def test_at_most_twenty_replies_wait_per_session(app: tuple[TestClient, str]) -> None:
    client, _ = app
    sent = [send(client, f"reply {n}") for n in range(messages.MAX_PENDING)]

    assert client.post(URL, json={"text": "one too many"}).status_code == 409

    client.post(f"{URL}/{sent[0]['message_id']}/cancel")
    assert client.post(URL, json={"text": "room again"}).status_code == 201


def test_the_capped_list_never_leaves_out_a_pending_reply(
    app: tuple[TestClient, str], settings: Settings
) -> None:
    client, _ = app
    waiting = send(client, "still waiting")
    # Sixty newer replies that were cancelled (written directly: the cap on
    # pending replies would refuse them through the API).
    fetch(
        settings,
        "INSERT INTO directives (directive_id, session_id, kind, payload, created_at, "
        "created_by_kind, created_by_id, expires_at, cancelled_at) "
        "SELECT 'old-' || n, 'session-1', 'operator_message', '{\"text\": \"x\"}', "
        "now() + n * interval '1 second', 'human', 'owner', now() + interval '1 hour', now() "
        "FROM generate_series(1, 60) n RETURNING 1",
    )

    listed = client.get(URL).json()

    assert len(listed) == messages.LIST_LIMIT
    assert listed[0]["message_id"] == "old-60"
    assert listed[-1]["message_id"] == waiting["message_id"]
    created = [m["created_at"] for m in listed]
    assert created == sorted(created, reverse=True)


def test_every_route_needs_the_login(app: tuple[TestClient, str]) -> None:
    client, token = app
    message = send(client)
    client.cookies.clear()
    calls = [
        ("GET", URL, None),
        ("POST", URL, {"text": TEXT}),
        ("POST", f"{URL}/{message['message_id']}/cancel", None),
    ]

    for method, path, body in calls:
        assert client.request(method, path, json=body).status_code == 401
        machine = {"Authorization": f"Bearer {token}"}
        assert client.request(method, path, json=body, headers=machine).status_code == 401


def test_a_change_is_announced_to_open_panels_by_id(app: tuple[TestClient, str]) -> None:
    client, _ = app

    with live_stream(client) as next_message:
        message = send(client)
        announced = next_message()

    assert announced == {
        "type": "session_message",
        "session_id": "session-1",
        "message_id": message["message_id"],
    }


# --- cancelling ---------------------------------------------------------------


def test_a_pending_reply_can_be_cancelled_once(
    app: tuple[TestClient, str], settings: Settings
) -> None:
    client, _ = app
    message = send(client)
    cancel = f"{URL}/{message['message_id']}/cancel"

    first = client.post(cancel)
    again = client.post(cancel)

    assert first.status_code == 200
    assert first.json()["status"] == "cancelled"
    assert again.status_code == 409
    assert "cancelled" in again.json()["detail"]
    audited = fetch(settings, "SELECT action FROM audit WHERE action LIKE 'session.%' ORDER BY id")
    actions = [r.action for r in audited]
    assert actions == ["session.message", "session.message_cancel"]


def test_a_delivered_reply_cannot_be_cancelled(app: tuple[TestClient, str]) -> None:
    client, token = app
    message = send(client)
    assert hook(client, token, "Stop").status_code == 200

    response = client.post(f"{URL}/{message['message_id']}/cancel")

    assert response.status_code == 409
    assert client.get(URL).json()[0]["status"] == "delivered"


def test_an_expired_reply_cannot_be_cancelled(
    app: tuple[TestClient, str], settings: Settings
) -> None:
    client, _ = app
    message = send(client)
    expire(settings, message["message_id"])

    response = client.post(f"{URL}/{message['message_id']}/cancel")

    assert response.status_code == 409
    assert client.get(URL).json()[0]["status"] == "expired"


def test_cancel_reaches_only_this_sessions_replies(
    app: tuple[TestClient, str], settings: Settings
) -> None:
    client, token = app
    start_session(client, token, session_id="session-2")
    other = send(client, session_id="session-2")
    # A task's directive on this very session: not a reply, so not cancellable here.
    task_directive = fetch(
        settings,
        "INSERT INTO directives (directive_id, session_id, kind, payload, created_at, "
        "created_by_kind, created_by_id, expires_at) VALUES ('withdrawal-1', 'session-1', "
        "'withdraw_task', '{}', now(), 'human', 'owner', now() + interval '1 hour') "
        "RETURNING directive_id",
    )[0].directive_id

    assert client.post(f"{URL}/{other['message_id']}/cancel").status_code == 404
    assert client.post(f"{URL}/{task_directive}/cancel").status_code == 404
    rows = fetch(settings, "SELECT count(*) FROM directives WHERE cancelled_at IS NOT NULL")
    assert rows[0][0] == 0


def test_a_cross_origin_cancel_is_refused_and_changes_nothing(app: tuple[TestClient, str]) -> None:
    client, _ = app
    message = send(client)

    refused = client.post(
        f"{URL}/{message['message_id']}/cancel", headers={"Origin": "http://evil.example"}
    )

    assert refused.status_code == 403
    assert client.get(URL).json()[0]["status"] == "pending"


def test_a_cancel_and_a_delivery_at_the_same_moment_have_one_winner(
    app: tuple[TestClient, str], settings: Settings
) -> None:
    client, _ = app
    on = settings.model_copy(update={"directives_enabled": True})
    for attempt in range(5):
        message_id = send(client, f"race {attempt}")["message_id"]

        async def deliver(db: AsyncSession, attempt: int = attempt) -> bool:
            claimed = await service.deliver_next_directive(
                db, "session-1", "Stop", f"race-event-{attempt}"
            )
            return claimed is not None

        async def cancel(db: AsyncSession, message_id: str = message_id) -> bool:
            try:
                await messages.cancel(db, OWNER, "session-1", message_id)
            except Conflict:
                return False
            return True

        async def race() -> list[bool]:
            return list(await asyncio.gather(in_db(on, deliver), in_db(on, cancel)))

        delivered, cancelled = asyncio.run(race())

        assert delivered != cancelled
        [row] = [r for r in message_rows(settings) if r.directive_id == message_id]
        assert (row.delivered_at is not None) == delivered
        assert (row.cancelled_at is not None) == cancelled
