"""The project KB card and Overwrite / Detach / Resume of a Beacon page."""

from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.kb import poller, writer
from beacon.models import AuditEntry
from tests.board_helpers import run_db
from tests.fakes.fake_kb import FakeKb
from tests.kb_helpers import seeded_kb, use_kb

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
DIGEST = "projects/demo/80-Agents/digest"


@pytest.fixture
def fake() -> FakeKb:
    return seeded_kb()


@pytest.fixture
def kb_client(user_client: TestClient, fake: FakeKb, settings: Settings) -> TestClient:
    use_kb(user_client, fake.kb())
    response = user_client.post(
        "/api/projects", json={"slug": "demo", "name": "Demo", "kb_path": "projects/demo"}
    )
    assert response.status_code == 201, response.text
    cycle(settings, fake)
    return user_client


def cycle(settings: Settings, fake: FakeKb) -> None:
    """One poll and one writer run, as the worker would do them."""

    async def go(db: AsyncSession) -> None:
        kb = fake.kb()
        await poller.poll(db, kb, now=NOW)
        await writer.run(db, kb, now=NOW, zone=ZoneInfo("UTC"), settings=settings)

    run_db(settings, go)


def card(client: TestClient) -> dict[str, Any]:
    response = client.get("/api/projects/demo/kb")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def digest_row(client: TestClient) -> dict[str, Any]:
    rows = [row for row in card(client)["owned"] if row["path"] == DIGEST]
    assert len(rows) == 1
    return rows[0]


def test_the_card(kb_client: TestClient) -> None:
    body = card(kb_client)
    assert body["kb_path"] == "projects/demo"
    assert (body["enabled"], body["writes_enabled"]) == (True, True)
    assert [a["adr_number"] for a in body["adrs"]] == [2, 1]
    assert [p["path"] for p in body["canonical"]] == [
        "projects/demo/00-Canonical/architecture",
        "projects/demo/index",
    ]
    assert digest_row(kb_client)["state"] == "ok"
    assert body["adr_requests"] == []
    assert body["last_poll_at"] is not None


def test_overwrite_after_a_human_edit(
    kb_client: TestClient, fake: FakeKb, settings: Settings
) -> None:
    fake.human_edit(DIGEST, "# Mine now\n")
    cycle(settings, fake)
    row = digest_row(kb_client)
    assert row["state"] == "conflict" and row["last_error"] == "edited outside Beacon"
    assert fake.text(DIGEST) == "# Mine now\n"

    response = kb_client.post(f"/api/kb/writes/{row['id']}/resolve", json={"action": "overwrite"})
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "ok"
    text = fake.text(DIGEST)
    assert text is not None and "generated-by: beacon" in text

    async def resolutions(db: AsyncSession) -> list[tuple[str, str | None, str]]:
        rows = await db.scalars(select(AuditEntry).where(AuditEntry.action == "kb.resolve"))
        return [(r.actor_kind, r.target, r.outcome) for r in rows]

    assert run_db(settings, resolutions) == [("human", DIGEST, "ok")]
    # Overwriting again makes no sense: the page is fine now.
    again = kb_client.post(f"/api/kb/writes/{row['id']}/resolve", json={"action": "overwrite"})
    assert again.status_code == 409


def test_detach_then_resume(kb_client: TestClient, fake: FakeKb, settings: Settings) -> None:
    fake.human_edit(DIGEST, "# Mine now\n")
    cycle(settings, fake)
    write_id = digest_row(kb_client)["id"]

    detached = kb_client.post(f"/api/kb/writes/{write_id}/resolve", json={"action": "detach"})
    assert detached.json()["state"] == "detached"
    cycle(settings, fake)
    assert fake.text(DIGEST) == "# Mine now\n"  # never touched again
    assert digest_row(kb_client)["state"] == "detached"

    resumed = kb_client.post(f"/api/kb/writes/{write_id}/resolve", json={"action": "resume"})
    assert resumed.json()["state"] == "ok"
    assert fake.text(DIGEST) == "# Mine now\n"  # resume writes on the next cycle
    cycle(settings, fake)
    text = fake.text(DIGEST)
    assert text is not None and "generated-by: beacon" in text


def test_a_second_edit_after_resolving_is_a_new_conflict(
    kb_client: TestClient, fake: FakeKb, settings: Settings
) -> None:
    fake.human_edit(DIGEST, "# Mine now\n")
    cycle(settings, fake)
    write_id = digest_row(kb_client)["id"]
    kb_client.post(f"/api/kb/writes/{write_id}/resolve", json={"action": "detach"})
    kb_client.post(f"/api/kb/writes/{write_id}/resolve", json={"action": "resume"})
    fake.human_edit(DIGEST, "# Edited again\n")
    cycle(settings, fake)
    assert digest_row(kb_client)["state"] == "conflict"
    assert fake.text(DIGEST) == "# Edited again\n"


def test_refusals(kb_client: TestClient, fake: FakeKb) -> None:
    write_id = digest_row(kb_client)["id"]
    url = f"/api/kb/writes/{write_id}/resolve"
    assert kb_client.post(url, json={"action": "resume"}).status_code == 409  # state ok
    assert kb_client.post(url, json={"action": "delete"}).status_code == 422
    assert (
        kb_client.post("/api/kb/writes/999999/resolve", json={"action": "detach"}).status_code
        == 404
    )
    # Read-only KB: detaching still works (no KB traffic), overwriting does not.
    use_kb(kb_client, fake.kb(writable=False))
    assert kb_client.post(url, json={"action": "detach"}).status_code == 200
    assert kb_client.post(url, json={"action": "overwrite"}).status_code == 409
    # KB off: nothing.
    use_kb(kb_client, None)
    assert kb_client.post(url, json={"action": "resume"}).status_code == 409
    assert card(kb_client)["enabled"] is False


def test_the_card_needs_login_and_a_project(client: TestClient) -> None:
    assert client.get("/api/projects/demo/kb").status_code == 401
    assert client.post("/api/kb/writes/1/resolve", json={"action": "detach"}).status_code == 401
