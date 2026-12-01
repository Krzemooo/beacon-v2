import asyncio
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


@pytest.mark.parametrize("path", ["/", "/index.html", "/sessions/some-session-id"])
def test_the_panel_page_must_be_revalidated(settings: Settings, tmp_path: Path, path: str) -> None:
    """A browser must not reuse an old index.html: it names the old build's assets."""
    with _client(settings, tmp_path) as client:
        response = client.get(path)

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"


def test_an_unchanged_panel_page_is_a_cheap_304_that_stays_revalidated(
    settings: Settings, tmp_path: Path
) -> None:
    with _client(settings, tmp_path) as client:
        etag = client.get("/").headers["etag"]
        response = client.get("/", headers={"If-None-Match": etag})

    assert response.status_code == 304
    assert response.headers["cache-control"] == "no-cache"


def test_a_static_asset_gets_no_cache_directive(settings: Settings, tmp_path: Path) -> None:
    """Only the page is revalidated; hashed assets keep the default caching."""
    with _client(settings, tmp_path) as client:
        response = client.get("/app.js")

    assert "cache-control" not in response.headers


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


def _get(app: object, path: str) -> tuple[int, bytes]:
    """GET ``path`` straight through the ASGI app, byte for byte: an HTTP
    client would normalise ``/../`` away before it was ever sent."""
    sent: list[dict[str, object]] = []

    messages = [{"type": "http.request", "body": b"", "more_body": False}]
    never = asyncio.Event()

    async def receive() -> dict[str, object]:
        # The request once, then silence: a file response listens for a
        # disconnect while it streams and cancels the listener when it is done.
        if messages:
            return messages.pop(0)
        await never.wait()
        raise AssertionError("unreachable")

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(b"host", b"testserver")],
        "client": ("127.0.0.1", 1),
        "server": ("testserver", 80),
    }

    async def run() -> None:
        await app(scope, receive, send)  # type: ignore[operator]

    asyncio.run(run())
    status = int(next(m["status"] for m in sent if m["type"] == "http.response.start"))  # type: ignore[call-overload]
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")  # type: ignore[misc]
    return status, body


def test_the_panel_never_serves_a_file_outside_its_directory(
    settings: Settings, tmp_path: Path
) -> None:
    from beacon.spa import SpaStaticFiles

    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<title>Beacon</title>")
    (static / "app.js").write_text("console.log('panel')")
    (tmp_path / "secret.txt").write_text("not for the panel")
    panel = SpaStaticFiles(static)

    # Positive control: the same route does serve a file inside the directory.
    assert _get(panel, "/app.js") == (200, b"console.log('panel')")
    for path in ["/../secret.txt", "/%2e%2e/secret.txt", "/..%2fsecret.txt", "//secret.txt"]:
        status, body = _get(panel, path)
        assert b"not for the panel" not in body, path
        # Either refused, or answered with the panel's own page: never the file.
        assert (status, body) in ((200, b"<title>Beacon</title>"),) or status == 404, path


def test_an_unknown_path_does_not_accept_writes(settings: Settings, tmp_path: Path) -> None:
    with _client(settings, tmp_path) as client:
        assert client.post("/sessions/x", json={}).status_code == 405
