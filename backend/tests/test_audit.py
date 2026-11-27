"""The audit log: every write path leaves one row, stamped by the server."""

from typing import Any

from fastapi.testclient import TestClient

from beacon import audit
from tests.conftest import PASSWORD, enroll_machine


def _actions(client: TestClient) -> list[tuple[str, str, str, str]]:
    rows: list[dict[str, Any]] = client.get("/api/audit").json()
    return [(r["action"], r["actor_kind"], r["actor_id"], r["outcome"]) for r in rows]


def test_the_audit_log_needs_login(client: TestClient) -> None:
    assert client.get("/api/audit").status_code == 401


def test_logins_are_audited_both_ways(client: TestClient) -> None:
    assert client.post("/api/auth/login", json={"password": "wrong"}).status_code == 401
    assert client.post("/api/auth/login", json={"password": PASSWORD}).status_code == 204

    # Newest first.
    assert _actions(client) == [
        ("auth.login", "human", "owner", "ok"),
        ("auth.login", "human", "anonymous", "denied"),
    ]


def test_enrollment_redemption_and_revocation_are_audited(user_client: TestClient) -> None:
    enroll_machine(user_client)
    machine_id = user_client.get("/api/machines").json()[0]["machine_id"]
    user_client.post(f"/api/machines/{machine_id}/revoke")
    # A second revoke changes nothing, so it records nothing.
    user_client.post(f"/api/machines/{machine_id}/revoke")

    assert _actions(user_client) == [
        ("machine.revoke", "human", "owner", "ok"),
        ("machine.enroll", "machine", machine_id, "ok"),
        ("machine.enrollment_create", "human", "owner", "ok"),
        ("auth.login", "human", "owner", "ok"),
    ]


def test_paging_with_before_id(user_client: TestClient) -> None:
    for _ in range(3):
        user_client.post("/api/enrollments")
    first = user_client.get("/api/audit", params={"limit": 2}).json()
    rest = user_client.get("/api/audit", params={"before_id": first[-1]["id"]}).json()

    ids = [r["id"] for r in first + rest]
    assert len(ids) == 4  # one login, three enrollments
    assert ids == sorted(ids, reverse=True)


def test_digest_ignores_key_order_and_whitespace() -> None:
    assert audit.digest({"a": 1, "b": [1, 2]}) == audit.digest({"b": [1, 2], "a": 1})
    assert audit.digest({"a": 1}) != audit.digest({"a": 2})
    assert audit.digest(None) is None


def test_re_enrolling_audits_the_revoked_machine(user_client: TestClient) -> None:
    enroll_machine(user_client)
    old_id = user_client.get("/api/machines").json()[0]["machine_id"]
    enroll_machine(user_client)
    new_id = next(
        m["machine_id"] for m in user_client.get("/api/machines").json() if m["revoked_at"] is None
    )

    actions = _actions(user_client)
    assert ("machine.revoke", "machine", new_id, "ok") in actions
    rows = user_client.get("/api/audit").json()
    revoke = next(r for r in rows if r["action"] == "machine.revoke")
    assert revoke["target"] == old_id
