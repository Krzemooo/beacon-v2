import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from beacon import machines
from beacon.api.machines import SAFE_URL
from beacon.config import Settings
from beacon.main import create_app
from beacon.models import Enrollment
from tests.conftest import enroll_machine, make_event

# Kept as a short local name; the helper lives in conftest for other test files.
_enroll = enroll_machine


def _post(client: TestClient, token: str, **overrides: object) -> int:
    event = make_event(**overrides)
    response = client.post("/events", json=event, headers={"Authorization": f"Bearer {token}"})
    return response.status_code


def test_panel_routes_require_login(client: TestClient) -> None:
    assert client.post("/api/enrollments").status_code == 401
    assert client.get("/api/machines").status_code == 401
    assert client.post("/api/machines/x/revoke").status_code == 401


def test_enrollment_gives_a_command_with_the_token_outside_the_url(user_client: TestClient) -> None:
    body = user_client.post("/api/enrollments").json()
    assert body["token"].startswith("be_")
    assert body["command"] == (
        f"curl -fsSL http://testserver/install.sh | sh -s -- {body['token']}"
    )


def test_public_url_overrides_the_request_address(settings: Settings) -> None:
    configured = settings.model_copy(update={"public_url": "https://beacon.example/"})
    with TestClient(create_app(configured)) as client:
        client.post("/api/auth/login", json={"password": "correct horse battery staple"})
        command = client.post("/api/enrollments").json()["command"]
    assert command.startswith("curl -fsSL https://beacon.example/install.sh |")


def test_the_command_can_use_another_address_than_the_public_url(settings: Settings) -> None:
    # The machine cannot resolve (or trust) the public name: the panel user picks an IP.
    configured = settings.model_copy(update={"public_url": "https://beacon.example"})
    with TestClient(create_app(configured)) as client:
        client.post("/api/auth/login", json={"password": "correct horse battery staple"})
        body = client.post("/api/enrollments", json={"base_url": " http://10.0.0.5:8000/ "}).json()
    assert body["command"] == (
        "curl -fsSL http://10.0.0.5:8000/install.sh | "
        f"BEACON_INSTALL_URL='http://10.0.0.5:8000' sh -s -- {body['token']}"
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://x.example/'; rm -rf ~; '",
        "ftp://x.example",
        "x.example",
        "http://a b",
        "http://$(id)",
    ],
)
def test_an_unsafe_base_url_is_refused(user_client: TestClient, url: str) -> None:
    assert user_client.post("/api/enrollments", json={"base_url": url}).status_code == 400


def test_a_custom_address_works_even_when_the_default_cannot_be_built(settings: Settings) -> None:
    hostile = settings.model_copy(update={"public_url": "https://x.example/'; rm -rf ~; '"})
    with TestClient(create_app(hostile)) as client:
        client.post("/api/auth/login", json={"password": "correct horse battery staple"})
        assert client.post("/api/enrollments").status_code == 500
        assert (
            client.post("/api/enrollments", json={"base_url": "http://10.0.0.5"}).status_code == 201
        )


def test_the_install_script_obeys_the_address_the_command_gives(
    client: TestClient, tmp_path: Path
) -> None:
    # Run the real script with curl and python3 replaced by recorders.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    for name in ("curl", "python3"):
        stub = bin_dir / name
        stub.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n')
        stub.chmod(0o755)
    script = client.get("/install.sh").text

    def run(extra_env: dict[str, str]) -> str:
        log.write_text("")
        env = {"PATH": f"{bin_dir}:/usr/bin:/bin", **extra_env}
        subprocess.run(["sh", "-s", "--", "be_tok"], input=script, text=True, env=env, check=True)
        return log.read_text()

    assert "http://testserver/reporter/" in run({})
    moved = run({"BEACON_INSTALL_URL": "http://10.0.0.5:8000"})
    assert "testserver" not in moved
    assert "http://10.0.0.5:8000/reporter/beacon_reporter.py" in moved
    assert "--beacon-url http://10.0.0.5:8000 --enroll-token be_tok" in moved


def test_an_unsafe_url_is_never_put_into_a_shell_command(settings: Settings) -> None:
    hostile = settings.model_copy(update={"public_url": "https://x.example/'; rm -rf ~; '"})
    with TestClient(create_app(hostile)) as client:
        client.post("/api/auth/login", json={"password": "correct horse battery staple"})
        assert client.post("/api/enrollments").status_code == 500
        assert client.get("/install.sh").status_code == 500


def test_an_unsafe_request_address_is_never_put_into_the_install_script(
    settings: Settings,
) -> None:
    # With BEACON_PUBLIC_URL unset the address comes from the request. Starlette
    # drops a hostile Host before it gets here, so the check is exercised with a
    # request whose base_url is already hostile (the defence in depth).
    from fastapi import HTTPException

    from beacon.api.machines import base_url

    class Hostile:
        base_url = "http://x.example/'; rm -rf ~; '"

    with pytest.raises(HTTPException) as refused:
        base_url(Hostile(), settings)  # type: ignore[arg-type]
    assert refused.value.status_code == 500


def test_an_enrolled_machine_reports_with_its_token(user_client: TestClient) -> None:
    token = _enroll(user_client)
    assert token.startswith("bm_")
    assert _post(user_client, token) == 204

    who = user_client.get("/machine", headers={"Authorization": f"Bearer {token}"}).json()
    assert who["machine"] == "mac-mini"
    machine = user_client.get("/api/machines").json()[0]
    assert machine["name"] == "mac-mini"
    assert machine["last_seen_at"] is not None


def test_an_enrollment_token_works_once(user_client: TestClient) -> None:
    token = user_client.post("/api/enrollments").json()["token"]
    body = {"token": token, "machine": "one"}
    assert user_client.post("/api/enroll", json=body).status_code == 200
    assert user_client.post("/api/enroll", json=body | {"machine": "two"}).status_code == 401


def test_an_expired_enrollment_token_is_refused(user_client: TestClient) -> None:
    token = user_client.post("/api/enrollments").json()["token"]

    async def expire(session_factory: object) -> None:
        async with session_factory() as db:  # type: ignore[operator]
            await db.execute(
                update(Enrollment).values(expires_at=Enrollment.created_at - timedelta(seconds=1))
            )
            await db.commit()

    user_client.portal.call(expire, user_client.app.state.session_factory)  # type: ignore[attr-defined]
    assert user_client.post("/enroll", json={"token": token, "machine": "m"}).status_code == 401


@pytest.mark.parametrize("name", ["", "has space", "pipe|name", "-leading-dash", "x" * 101])
def test_machine_names_are_restricted(user_client: TestClient, name: str) -> None:
    token = user_client.post("/api/enrollments").json()["token"]
    assert user_client.post("/enroll", json={"token": token, "machine": name}).status_code == 422


def test_a_token_only_reports_under_its_own_name(user_client: TestClient) -> None:
    token = _enroll(user_client, "studio")
    assert _post(user_client, token, machine="studio") == 204
    assert _post(user_client, token, machine="studio.local", session_id="other") == 403


def test_a_revoked_machine_cannot_report(user_client: TestClient) -> None:
    token = _enroll(user_client)
    machine_id = user_client.get("/api/machines").json()[0]["machine_id"]

    revoked = user_client.post(f"/api/machines/{machine_id}/revoke").json()
    assert revoked["revoked_at"] is not None
    assert _post(user_client, token) == 401
    # Idempotent: revoking again keeps the first time.
    again = user_client.post(f"/api/machines/{machine_id}/revoke").json()
    assert again["revoked_at"] == revoked["revoked_at"]


def test_re_enrolling_a_name_replaces_the_old_credential(user_client: TestClient) -> None:
    old = _enroll(user_client)
    new = _enroll(user_client)
    assert _post(user_client, old) == 401
    assert _post(user_client, new) == 204
    machines = user_client.get("/api/machines").json()
    assert [m["revoked_at"] is None for m in machines] == [True, False]  # live first


def test_a_machine_cannot_write_another_machines_session(user_client: TestClient) -> None:
    alice = _enroll(user_client, "alice")
    mallory = _enroll(user_client, "mallory")
    assert _post(user_client, alice, machine="alice", session_id="s") == 204
    assert _post(user_client, mallory, machine="mallory", session_id="s") == 403


def test_unknown_machine_token_is_401(client: TestClient) -> None:
    assert _post(client, "bm_not-a-real-token") == 401
    assert client.get("/machine", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_install_script_and_reporter_files(client: TestClient) -> None:
    script = client.get("/install.sh")
    assert script.status_code == 200
    assert "BEACON_URL='http://testserver'" in script.text

    reporter = client.get("/reporter/beacon_reporter.py")
    assert reporter.status_code == 200
    assert "def cmd_report" in reporter.text
    assert client.get("/reporter/beacon-hook.sh").status_code == 200
    assert "/reporter/beacon_wake.py" in script.text
    assert client.get("/reporter/beacon_wake.py").status_code == 200


@pytest.mark.parametrize("name", ["ruff.toml", "..%2Fbackend%2Fpyproject.toml", "nope.py"])
def test_only_the_reporter_files_are_served(client: TestClient, name: str) -> None:
    assert client.get(f"/reporter/{name}").status_code == 404


@pytest.mark.parametrize(
    "url", ["http://[::1]:8000", "https://[2001:db8::1]", "http://[::ffff:10.0.0.1]:80/panel"]
)
def test_a_bracketed_ipv6_host_is_a_safe_url(settings: Settings, url: str) -> None:
    configured = settings.model_copy(update={"public_url": url})
    with TestClient(create_app(configured)) as client:
        client.post("/api/auth/login", json={"password": "correct horse battery staple"})
        command = client.post("/api/enrollments").json()["command"]
    assert command.startswith(f"curl -fsSL {url}/install.sh |")


@pytest.mark.parametrize(
    "url",
    [
        "http://host.example\n",
        "http://host.example/x\nrm -rf ~",
        "http://host.example/ x",
        "http://host.example/'x'",
        'http://host.example/"x"',
        "http://host.example/$HOME",
        "http://host.example/`id`",
        "http://host.example/;id",
        "http://[::1;id]:8000",
        "http://[::1]x",
    ],
)
def test_url_with_shell_metacharacters_is_refused(url: str) -> None:
    assert SAFE_URL.fullmatch(url) is None


def test_a_lost_enrollment_race_is_a_409_and_keeps_the_token(
    user_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = user_client.post("/api/enrollments").json()["token"]
    real = machines.redeem_enrollment

    async def lose_the_race(*args: Any, **kwargs: Any) -> Any:
        await real(*args, **kwargs)
        # What Postgres raises when a concurrent redemption took the name.
        raise IntegrityError("INSERT INTO machines", {}, Exception("uq_machines_live_name"))

    monkeypatch.setattr(machines, "redeem_enrollment", lose_the_race)
    body = {"token": token, "machine": "mac-mini"}
    assert user_client.post("/enroll", json=body).status_code == 409

    # Rolled back: the token was not consumed, and no machine was created.
    monkeypatch.setattr(machines, "redeem_enrollment", real)
    assert user_client.get("/api/machines").json() == []
    assert user_client.post("/enroll", json=body).status_code == 200
