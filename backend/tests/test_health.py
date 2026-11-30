from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.main import create_app


def test_health_reports_ok_when_database_answers(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"
    assert body["version"]


def test_health_is_503_when_database_is_unreachable() -> None:
    # Port 1 on localhost: nothing listens there, so the connection is refused
    # immediately instead of waiting for the timeout.
    settings = Settings(
        database_url="postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none",
        db_health_timeout_seconds=1.0,
    )
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/health")

    assert response.status_code == 503
    assert response.json()["database"] == "unreachable"


def test_health_shows_the_server_default_staleness_threshold(settings: Settings) -> None:
    """The panel shows it next to a project's own setting ("default 900 s")."""
    custom = settings.model_copy(update={"stale_after_seconds": 1200})
    with TestClient(create_app(custom)) as client:
        response = client.get("/api/health")

    assert response.json()["stale_after_seconds"] == 1200
