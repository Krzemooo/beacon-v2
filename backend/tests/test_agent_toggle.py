"""The per-machine agent opt-in (PLAN-009 step 2)."""

from fastapi.testclient import TestClient

from tests.conftest import enroll_machine


def _machine(client: TestClient) -> dict[str, object]:
    machines: list[dict[str, object]] = client.get("/api/machines").json()
    return machines[0]


def test_toggle_requires_login(client: TestClient) -> None:
    assert client.patch("/api/machines/x/agent", json={"enabled": True}).status_code == 401


def test_a_new_machine_has_no_agent_and_is_not_enabled(user_client: TestClient) -> None:
    enroll_machine(user_client)
    agent = _machine(user_client)["agent"]
    assert agent == {
        "enabled": False,
        "available": False,
        "state": "not_installed",
        "agent_version": None,
        "platform": None,
        "capabilities": None,
        "managed_sessions": None,
        "connected_at": None,
        "disconnected_at": None,
        "last_heartbeat_at": None,
        "close_code": None,
    }


def test_toggle_is_audited_once_per_change(user_client: TestClient) -> None:
    enroll_machine(user_client)
    machine_id = _machine(user_client)["machine_id"]
    for _ in range(2):  # the second call changes nothing and records nothing
        response = user_client.patch(f"/api/machines/{machine_id}/agent", json={"enabled": True})
        assert response.status_code == 200
        assert response.json()["agent"]["enabled"] is True
    user_client.patch(f"/api/machines/{machine_id}/agent", json={"enabled": False})
    entries = user_client.get("/api/audit").json()
    actions = [e["action"] for e in entries if e["action"].startswith("machine.agent")]
    assert sorted(actions) == ["machine.agent_disable", "machine.agent_enable"]
    assert all(
        e["actor_kind"] == "human" for e in entries if e["action"].startswith("machine.agent")
    )


def test_unknown_and_revoked_machines(user_client: TestClient) -> None:
    assert user_client.patch("/api/machines/nope/agent", json={"enabled": True}).status_code == 404
    enroll_machine(user_client)
    machine_id = _machine(user_client)["machine_id"]
    user_client.post(f"/api/machines/{machine_id}/revoke")
    response = user_client.patch(f"/api/machines/{machine_id}/agent", json={"enabled": True})
    assert response.status_code == 409


def test_the_toggle_takes_only_its_one_field(user_client: TestClient) -> None:
    enroll_machine(user_client)
    machine_id = _machine(user_client)["machine_id"]

    response = user_client.patch(
        f"/api/machines/{machine_id}/agent", json={"enabled": True, "machine_id": "other"}
    )

    assert response.status_code == 422
    assert _machine(user_client)["agent"]["enabled"] is False  # type: ignore[index]
