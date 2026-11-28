"""The KB link's panel API: status, path validation, the project link."""

from datetime import UTC, datetime

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.kb.silverbullet import SilverBulletKb
from beacon.models import AuditEntry, Job, Project
from tests.board_helpers import run_db
from tests.fakes.fake_kb import FakeKb
from tests.kb_helpers import seeded_kb, use_kb


@pytest.fixture
def fake() -> FakeKb:
    return seeded_kb()


@pytest.fixture
def kb_client(user_client: TestClient, fake: FakeKb) -> TestClient:
    use_kb(user_client, fake.kb(writable=False))
    return user_client


def _create(client: TestClient, slug: str, kb_path: str | None = None) -> int:
    body = {"slug": slug, "name": slug.title()}
    if kb_path is not None:
        body["kb_path"] = kb_path
    return client.post("/api/projects", json=body).status_code


def test_kb_routes_need_login(client: TestClient) -> None:
    assert client.get("/api/kb/status").status_code == 401
    assert client.get("/api/kb/validate?path=x").status_code == 401


def test_status_when_off(user_client: TestClient, settings: Settings) -> None:
    status = user_client.get("/api/kb/status").json()
    assert status["enabled"] is False
    assert status["writes_enabled"] is False
    assert status["search_enabled"] is False
    assert status["adapter"] is None
    assert user_client.get("/api/kb/validate?path=projects/demo").status_code == 409
    assert _create(user_client, "demo") == 201
    response = user_client.patch("/api/projects/demo", json={"kb_path": "projects/demo"})
    assert response.status_code == 409

    async def kb_jobs(db: AsyncSession) -> list[Job]:
        return list(await db.scalars(select(Job).where(Job.kind.like("kb.%"))))

    assert run_db(settings, kb_jobs) == []


def test_status_read_only(kb_client: TestClient) -> None:
    status = kb_client.get("/api/kb/status").json()
    assert (status["enabled"], status["writes_enabled"], status["adapter"]) == (
        True,
        False,
        "silverbullet",
    )
    assert status["last_poll_at"] is None


def test_validate(kb_client: TestClient) -> None:
    check = kb_client.get("/api/kb/validate?path=/projects/demo/").json()
    assert check == {
        "path": "projects/demo",
        "exists": True,
        "pages": 7,
        "has_decisions": True,
        "template_path": "projects/demo/_templates/decision",
        "overlaps": [],
    }
    missing = kb_client.get("/api/kb/validate?path=projects/nope").json()
    assert (missing["exists"], missing["pages"]) == (False, 0)
    assert kb_client.get("/api/kb/validate?path=Library/Std").status_code == 422
    assert kb_client.get("/api/kb/validate?path=a/../b").status_code == 422


def test_link_a_project(kb_client: TestClient, settings: Settings) -> None:
    assert _create(kb_client, "demo", " projects/demo/ ") == 201
    assert kb_client.get("/api/projects/demo").json()["kb_path"] == "projects/demo"
    assert _create(kb_client, "other") == 201
    # Missing, reserved, nested in demo's space, containing it: all 422.
    for path in ("projects/nope", "Library/Std", "projects/demo/30-Decisions", "projects"):
        response = kb_client.patch("/api/projects/other", json={"kb_path": path})
        assert response.status_code == 422, path
    assert (
        "overlaps"
        in kb_client.patch("/api/projects/other", json={"kb_path": "projects"}).json()["detail"]
    )
    ok = kb_client.patch("/api/projects/other", json={"kb_path": "projects/other"})
    assert ok.status_code == 200
    # Re-saving the same path is not an overlap with itself.
    same = kb_client.patch("/api/projects/demo", json={"kb_path": "projects/demo"})
    assert same.status_code == 200
    # Clearing works and needs no KB.
    use_kb(kb_client, None)
    assert kb_client.patch("/api/projects/other", json={"kb_path": None}).json()["kb_path"] is None

    async def actions(db: AsyncSession) -> list[str]:
        return list(await db.scalars(select(AuditEntry.action)))

    assert "kb.write" not in run_db(settings, actions)


def test_an_unreachable_kb_is_a_502(kb_client: TestClient) -> None:
    async def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")

    use_kb(kb_client, SilverBulletKb("http://kb.test/.fs", transport=httpx2.MockTransport(down)))
    assert kb_client.get("/api/kb/validate?path=projects/demo").status_code == 502


def test_kb_path_is_unique_in_the_database(settings: Settings) -> None:
    """The partial unique index: many NULLs, never the same path twice."""

    async def go(db: AsyncSession) -> None:
        now = datetime.now(UTC)
        db.add(Project(project_id="a", slug="a", name="A", created_at=now))
        db.add(Project(project_id="b", slug="b", name="B", created_at=now))
        db.add(Project(project_id="c", slug="c", name="C", kb_path="projects/x", created_at=now))
        await db.flush()
        db.add(Project(project_id="d", slug="d", name="D", kb_path="projects/x", created_at=now))
        await db.flush()

    with pytest.raises(IntegrityError):
        run_db(settings, go)
