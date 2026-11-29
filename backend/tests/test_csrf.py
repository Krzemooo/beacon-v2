"""Cross-origin state changes are refused.

SameSite=Lax is about the *site*, not the origin: a page on another port of
the same host is same-site and its requests carry the login cookie. Browsers
put an Origin header on every cross-origin POST, and command-line clients
(the reporter, curl) send none, so an Origin that is not Beacon's own on an
unsafe method is refused.
"""

import pytest
from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.main import create_app
from tests.board_helpers import fetch
from tests.conftest import PASSWORD

EVIL = {"Origin": "http://evil.example"}


def test_cross_origin_post_with_the_login_cookie_is_refused(user_client: TestClient) -> None:
    response = user_client.post("/api/enrollments", headers=EVIL)
    assert response.status_code == 403


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_every_unsafe_method_is_checked(user_client: TestClient, method: str) -> None:
    response = user_client.request(method, "/api/does-not-matter", headers=EVIL)
    assert response.status_code == 403


def test_origin_null_is_refused(user_client: TestClient) -> None:
    # Sandboxed iframes and some redirects send the literal string "null".
    assert user_client.post("/api/enrollments", headers={"Origin": "null"}).status_code == 403


def _enrollments(settings: Settings) -> int:
    return int(fetch(settings, "SELECT count(*) FROM enrollments")[0][0])


def test_the_refused_request_did_nothing(user_client: TestClient, settings: Settings) -> None:
    # Count the table the refused action would have written to.
    assert user_client.post("/api/enrollments", headers=EVIL).status_code == 403
    assert _enrollments(settings) == 0
    # And the same call from Beacon's own origin works.
    assert user_client.post("/api/enrollments").status_code == 201
    assert _enrollments(settings) == 1


def test_a_refused_request_to_a_real_body_less_route_changes_nothing(
    user_client: TestClient, settings: Settings
) -> None:
    from tests.conftest import enroll_machine

    enroll_machine(user_client, "box")
    machine_id = user_client.get("/api/machines").json()[0]["machine_id"]

    refused = user_client.post(f"/api/machines/{machine_id}/revoke", headers=EVIL)

    assert refused.status_code == 403
    revoked = fetch(settings, "SELECT revoked_at FROM machines")[0].revoked_at
    assert revoked is None


@pytest.mark.parametrize(
    "origin", ["http://[", "http://", "ftp://beacon.example", "://x", "http://exa mple", ""]
)
def test_a_malformed_origin_is_refused_not_an_error(user_client: TestClient, origin: str) -> None:
    # urlsplit raises on some of these; a header must never turn into a 500.
    response = user_client.post("/api/enrollments", headers={"Origin": origin})
    assert response.status_code == 403


def test_a_refused_request_still_carries_the_security_headers(user_client: TestClient) -> None:
    response = user_client.post("/api/enrollments", headers=EVIL)
    assert response.status_code == 403
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_same_origin_post_is_allowed(user_client: TestClient) -> None:
    # TestClient's Host is "testserver".
    response = user_client.post("/api/enrollments", headers={"Origin": "http://testserver"})
    assert response.status_code == 201


def test_no_origin_header_is_allowed(user_client: TestClient) -> None:
    # curl, the reporter, beacon-log: not browsers, so not a CSRF vector.
    assert user_client.post("/api/enrollments").status_code == 201


def test_safe_methods_ignore_origin(client: TestClient) -> None:
    assert client.get("/api/health", headers=EVIL).status_code == 200


def test_public_url_origin_is_allowed_behind_a_proxy(settings: Settings) -> None:
    # A reverse proxy may rewrite Host; BEACON_PUBLIC_URL names the real address.
    configured = settings.model_copy(update={"public_url": "https://beacon.example.com"})
    with TestClient(create_app(configured)) as client:
        assert client.post("/api/auth/login", json={"password": PASSWORD}).status_code == 204
        ok = client.post("/api/enrollments", headers={"Origin": "https://beacon.example.com"})
        assert ok.status_code == 201
        assert client.post("/api/enrollments", headers=EVIL).status_code == 403


def test_a_login_from_another_origin_is_refused(client: TestClient) -> None:
    response = client.post("/api/auth/login", json={"password": PASSWORD}, headers=EVIL)
    assert response.status_code == 403


def test_the_public_origin_must_match_scheme_and_host(settings: Settings) -> None:
    configured = settings.model_copy(update={"public_url": "https://beacon.example.com"})
    with TestClient(create_app(configured)) as client:
        assert client.post("/api/auth/login", json={"password": PASSWORD}).status_code == 204
        wrong_scheme = {"Origin": "http://beacon.example.com"}
        assert client.post("/api/enrollments", headers=wrong_scheme).status_code == 403
        wrong_host = {"Origin": "https://beacon.example.org"}
        assert client.post("/api/enrollments", headers=wrong_host).status_code == 403


def test_a_default_port_in_the_public_url_does_not_break_the_match(settings: Settings) -> None:
    # Browsers send "https://host", never "https://host:443".
    configured = settings.model_copy(update={"public_url": "https://beacon.example.com:443"})
    with TestClient(create_app(configured)) as client:
        assert client.post("/api/auth/login", json={"password": PASSWORD}).status_code == 204
        ok = client.post("/api/enrollments", headers={"Origin": "https://beacon.example.com"})
        assert ok.status_code == 201
