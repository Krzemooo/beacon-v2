from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.main import create_app


def _spa(settings: Settings, static_dir: Path) -> TestClient:
    (static_dir / "index.html").write_text("<!doctype html><title>Beacon</title>")
    return TestClient(create_app(settings.model_copy(update={"static_dir": static_dir})))


def _check(headers: "object") -> None:
    h = {k.lower(): v for k, v in headers.items()}  # type: ignore[attr-defined]
    assert h["x-content-type-options"] == "nosniff"
    # same-origin, not no-referrer: some browsers send "Origin: null" for same-origin
    # POSTs under no-referrer, which the Origin check would then refuse.
    assert h["referrer-policy"] == "same-origin"
    assert h["x-frame-options"] == "DENY"
    csp = h["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "object-src 'none'" in csp


def test_api_responses_carry_the_security_headers(client: TestClient) -> None:
    _check(client.get("/api/health").headers)


def test_error_responses_carry_them_too(client: TestClient) -> None:
    response = client.get("/api/sessions")  # 401
    assert response.status_code == 401
    _check(response.headers)


def test_panel_pages_carry_them(settings: Settings, tmp_path: Path) -> None:
    with _spa(settings, tmp_path) as client:
        _check(client.get("/sessions/abc").headers)


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/api/openapi.json"])
def test_interactive_docs_and_schema_are_not_served(client: TestClient, path: str) -> None:
    # They describe every route and load Swagger UI from a CDN on Beacon's origin.
    response = client.get(path)
    assert response.status_code == 404


def test_the_schema_can_still_be_generated_offline(settings: Settings) -> None:
    schema = create_app(settings).openapi()
    assert "/api/health" in schema["paths"]
