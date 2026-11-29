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


def test_the_panel_never_serves_a_file_outside_its_directory(
    settings: Settings, tmp_path: Path
) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (tmp_path / "secret.txt").write_text("not for the panel")
    with _client(settings, static) as client:
        for path in ["/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt", "//secret.txt"]:
            response = client.get(path)
            assert "not for the panel" not in response.text, path


def test_an_unknown_path_does_not_accept_writes(settings: Settings, tmp_path: Path) -> None:
    with _client(settings, tmp_path) as client:
        assert client.post("/sessions/x", json={}).status_code in (404, 405)
