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


def test_the_refused_request_did_nothing(user_client: TestClient) -> None:
    user_client.post("/api/enrollments", headers=EVIL)
    assert user_client.get("/api/machines").json() == []
    # And the same call from Beacon's own origin works.
    assert user_client.post("/api/enrollments").status_code == 201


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
