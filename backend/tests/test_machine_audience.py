"""Which ledger audience a session reads is a property of its machine.

It used to follow the session's own ``tool`` field, which the session reports
about itself: anything holding a machine token (a prompt-injected agent has it
on disk) could post one event saying ``tool="local-llm"`` and read the ``lan``
audience's entries. The operator now decides when a machine is enrolled, and
can change it in the panel; a client can narrow what it reads, never widen it.
"""

from typing import Any

import pytest
from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.main import create_app
from tests.board_helpers import fetch
from tests.conftest import enroll_machine, make_event
from tests.ledger_helpers import REMOTE, body, lan_machine, login, logout, s_headers, world

URL = "/api/projects/demo/ledger/entries"


def _audiences(client: TestClient) -> dict[str, str]:
    return {m["name"]: m["audience"] for m in client.get("/api/machines").json()}


def test_a_machine_is_enrolled_for_the_cloud_audience_unless_told_otherwise(
    client: TestClient,
) -> None:
    login(client)
    token = client.post("/api/enrollments").json()["token"]  # no body at all
    client.post("/enroll", json={"token": token, "machine": "plain", "tool": "claude-code"})
    enroll_machine(client, "local", audience="lan")

    assert _audiences(client) == {"plain": "cloud", "local": "lan"}


def test_an_unknown_audience_is_refused(client: TestClient) -> None:
    login(client)
    assert client.post("/api/enrollments", json={"audience": "everyone"}).status_code == 422


def test_the_panel_user_can_change_a_machines_audience(
    client: TestClient, settings: Settings
) -> None:
    login(client)
    enroll_machine(client, "box")
    machine = client.get("/api/machines").json()[0]
    assert machine["audience"] == "cloud"

    changed = client.patch(f"/api/machines/{machine['machine_id']}", json={"audience": "lan"})

    assert changed.status_code == 200 and changed.json()["audience"] == "lan"
    audit = fetch(
        settings,
        "SELECT action, actor_kind, target FROM audit WHERE action = 'machine.audience_set'",
    )
    assert [tuple(r) for r in audit] == [("machine.audience_set", "human", machine["machine_id"])]
    assert (
        client.patch(f"/api/machines/{machine['machine_id']}", json={"audience": "x"}).status_code
        == 422
    )
    assert client.patch("/api/machines/nope", json={"audience": "lan"}).status_code == 404


def test_a_machine_cannot_change_its_own_audience(client: TestClient) -> None:
    token = world(client)  # leaves the panel logged out; the machine has only its token
    response = client.patch(
        "/api/machines/anything",
        json={"audience": "lan"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401


def test_a_session_claiming_a_local_tool_does_not_gain_the_lan_audience(
    client: TestClient,
) -> None:
    token = world(client)  # an ordinary (cloud) machine
    client.post(URL, json=body(summary="shared note"), headers=s_headers(token))
    client.post(
        URL, json=body(summary="internal note", visibility="lan-only"), headers=s_headers(token)
    )
    # The attack: one event that says the session runs a local model.
    event = make_event(session_id="s-evil", tool="local-llm", git_remote=REMOTE)
    assert (
        client.post("/events", json=event, headers={"Authorization": f"Bearer {token}"}).status_code
        == 204
    )

    seen = client.get(URL, headers=s_headers(token, "s-evil")).json()
    assert [e["summary"] for e in seen] == ["shared note"]
    asked = client.get(f"{URL}?audience=lan", headers=s_headers(token, "s-evil"))
    assert asked.status_code == 403
    digest = client.get("/api/ledger/digest", headers=s_headers(token, "s-evil")).text
    assert "internal note" not in digest and "audience cloud" in digest


def test_every_session_of_a_lan_machine_reads_lan_whatever_its_tool_says(
    client: TestClient,
) -> None:
    token = world(client)
    client.post(
        URL, json=body(summary="internal note", visibility="lan-only"), headers=s_headers(token)
    )
    lan_token = lan_machine(client)
    event = make_event(
        machine="lan-box", session_id="s-other", tool="claude-code", git_remote=REMOTE
    )
    client.post("/events", json=event, headers={"Authorization": f"Bearer {lan_token}"})

    seen = client.get(URL, headers=s_headers(lan_token, "s-other")).json()

    assert [e["summary"] for e in seen] == ["internal note"]


def test_a_change_in_the_panel_applies_to_the_next_request(client: TestClient) -> None:
    token = world(client)
    client.post(
        URL, json=body(summary="internal note", visibility="lan-only"), headers=s_headers(token)
    )
    assert client.get(URL, headers=s_headers(token)).json() == []

    login(client)
    machine_id = client.get("/api/machines").json()[0]["machine_id"]
    client.patch(f"/api/machines/{machine_id}", json={"audience": "lan"})
    logout(client)
    assert len(client.get(URL, headers=s_headers(token)).json()) == 1

    login(client)
    client.patch(f"/api/machines/{machine_id}", json={"audience": "cloud"})
    logout(client)
    assert client.get(URL, headers=s_headers(token)).json() == []


def test_the_session_start_digest_follows_the_machines_audience(settings: Settings) -> None:
    on = settings.model_copy(update={"ledger_digest_enabled": True})
    header = {"X-Beacon-Hook-Output": "context"}
    with TestClient(create_app(on)) as client:
        token = world(client)
        client.post(URL, json=body(summary="shared note"), headers=s_headers(token))
        client.post(
            URL, json=body(summary="internal note", visibility="lan-only"), headers=s_headers(token)
        )
        lan_token = lan_machine(client)

        def start(machine: str, session: str, bearer: str, tool: str) -> str:
            event = make_event(
                machine=machine,
                session_id=session,
                tool=tool,
                hook_event_name="SessionStart",
                status="idle",
                git_remote=REMOTE,
            )
            response = client.post(
                "/events", json=event, headers={"Authorization": f"Bearer {bearer}", **header}
            )
            assert response.status_code == 200, response.text
            text: Any = response.json()["hook_output"]["hookSpecificOutput"]["additionalContext"]
            return str(text)

        cloud_text = start("mac-mini", "s-cloud", token, "claude-code")
        lan_text = start(
            "lan-box", "s-lan", lan_token, "claude-code"
        )  # hooks answer Claude Code only

    assert "internal note" not in cloud_text and "audience cloud" in cloud_text
    assert "internal note" in lan_text and "audience lan" in lan_text


@pytest.mark.parametrize("path", ["/api/ledger/digest", "/api/ledger/entries"])
def test_the_shared_hmac_secret_cannot_act_as_a_session_on_the_ledger(
    client: TestClient, path: str
) -> None:
    # A v1 (HMAC) token has no machine row behind it, so it cannot even act as
    # a session on the ledger API: it is refused, not treated as lan.
    from tests.conftest import auth_for

    world(client)
    event = make_event(session_id="s-hmac", tool="local-llm", git_remote=REMOTE)
    assert client.post("/events", json=event, headers=auth_for(event)).status_code == 204
    response = client.get(path, headers={**auth_for(event), "X-Beacon-Session": "s-hmac"})
    assert response.status_code == 401


def test_a_patch_that_changes_nothing_writes_no_audit_row(
    client: TestClient, settings: Settings
) -> None:
    login(client)
    enroll_machine(client, "box")
    machine_id = client.get("/api/machines").json()[0]["machine_id"]

    same = client.patch(f"/api/machines/{machine_id}", json={"audience": "cloud"})

    assert same.status_code == 200 and same.json()["audience"] == "cloud"
    assert (
        fetch(settings, "SELECT count(*) FROM audit WHERE action = 'machine.audience_set'")[0][0]
        == 0
    )


def test_the_audience_of_a_revoked_machine_can_still_be_read_and_set(
    client: TestClient,
) -> None:
    # Revoking stops the token; the record (and its audience) stays editable
    # history. Pinned so a change is a decision, not an accident.
    login(client)
    enroll_machine(client, "box")
    machine_id = client.get("/api/machines").json()[0]["machine_id"]
    client.post(f"/api/machines/{machine_id}/revoke")

    changed = client.patch(f"/api/machines/{machine_id}", json={"audience": "lan"})

    assert changed.status_code == 200
    assert changed.json()["revoked_at"] is not None and changed.json()["audience"] == "lan"
