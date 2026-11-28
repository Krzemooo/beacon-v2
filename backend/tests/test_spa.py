from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.main import create_app


def _client(settings: Settings, static_dir: Path) -> TestClient:
    (static_dir / "index.html").write_text("<!doctype html><title>Beacon</title>")
    (static_dir / "app.js").write_text("console.log('panel')")
    return TestClient(create_app(settings.model_copy(update={"static_dir": static_dir})))


def test_panel_routes_fall_back_to_index_html(settings: Settings, tmp_path: Path) -> None:
    with _client(settings, tmp_path) as client:
        response = client.get("/sessions/some-session-id")

    assert response.status_code == 200
    assert "<title>Beacon</title>" in response.text


def test_static_assets_are_served(settings: Settings, tmp_path: Path) -> None:
    with _client(settings, tmp_path) as client:
        response = client.get("/app.js")

    assert response.status_code == 200
    assert "panel" in response.text


def test_unknown_api_route_is_a_real_404(settings: Settings, tmp_path: Path) -> None:
    """An API typo must not be answered with the panel's HTML and a 200."""
    with _client(settings, tmp_path) as client:
        response = client.get("/api/does-not-exist")

    assert response.status_code == 404
    assert "<title>" not in response.text


def test_api_routes_still_win_over_the_panel(settings: Settings, tmp_path: Path) -> None:
    with _client(settings, tmp_path) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


@pytest.mark.parametrize("path", ["/api", "/reporter", "/api/", "/reporter/"])
def test_the_bare_api_and_reporter_paths_are_real_404s(
    settings: Settings, tmp_path: Path, path: str
) -> None:
    with _client(settings, tmp_path) as client:
        response = client.get(path)

    assert response.status_code == 404
    assert "<title>" not in response.text


@pytest.mark.parametrize(
    "path",
    ["/.well-known/oauth-protected-resource/mcp", "/.well-known/oauth-authorization-server"],
)
def test_oauth_discovery_paths_are_real_404s(settings: Settings, tmp_path: Path, path: str) -> None:
    """An MCP client probing for OAuth after a 401 must learn there is none."""
    with _client(settings, tmp_path) as client:
        response = client.get(path)

    assert response.status_code == 404
    assert "<title>" not in response.text
