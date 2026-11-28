"""The KB poller against the fake KB."""

from datetime import UTC, datetime

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import plugins
from beacon.config import Settings
from beacon.kb import poller
from beacon.kb.base import KnowledgeBase
from beacon.kb.silverbullet import SilverBulletKb
from beacon.models import KbPage, KbSyncState, Project
from beacon.worker.registry import schedule
from tests.board_helpers import run_db
from tests.fakes.fake_kb import FakeKb
from tests.kb_helpers import seeded_kb
from tests.ledger_helpers import make_project

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)


@pytest.fixture
def fake() -> FakeKb:
    return seeded_kb()


def link(settings: Settings, slug: str, kb_path: str | None) -> str:
    project_id = make_project(settings, slug)

    async def go(db: AsyncSession) -> None:
        project = await db.get_one(Project, project_id)
        project.kb_path = kb_path

    run_db(settings, go)
    return project_id


def poll(settings: Settings, kb: KnowledgeBase) -> poller.PollReport:
    async def go(db: AsyncSession) -> poller.PollReport:
        return await poller.poll(db, kb, now=NOW)

    return run_db(settings, go)


def pages(settings: Settings) -> dict[str, KbPage]:
    async def go(db: AsyncSession) -> dict[str, KbPage]:
        return {row.path: row for row in await db.scalars(select(KbPage))}

    return run_db(settings, go)


def test_poll_is_scheduled_only_with_a_kb(database_url: str) -> None:
    plugins.load()
    off = Settings(database_url=database_url)
    on = Settings(database_url=database_url, kb_url="http://kb.example:3000/.fs")
    assert not schedule["kb.poll"].when(off)
    assert schedule["kb.poll"].when(on)


def test_first_poll_indexes_linked_pages_only(settings: Settings, fake: FakeKb) -> None:
    demo = link(settings, "demo", "projects/demo")
    report = poll(settings, fake.kb())
    assert report.error is None
    # Seven pages under projects/demo are read; nothing else is.
    assert sorted(fake.reads) == sorted(p for p in fake.pages if p.startswith("projects/demo/"))
    assert report.read == 7

    rows = pages(settings)
    assert set(rows) == set(fake.pages)
    adr1 = rows["projects/demo/30-Decisions/ADR-001-use-postgres"]
    assert (adr1.project_id, adr1.kind, adr1.adr_number, adr1.status) == (
        demo,
        "adr",
        1,
        "accepted",
    )
    assert adr1.title == "ADR-001: Use Postgres"
    # YAML dates are stored as ISO strings.
    assert adr1.front_matter == {
        "decision_id": "ADR-001",
        "date": "2026-11-01",
        "status": "accepted",
    }
    assert rows["projects/demo/index"].title == "Demo project"
    assert rows["projects/demo/index"].kind == "canonical"
    assert rows["projects/demo/00-Canonical/architecture"].kind == "canonical"
    assert rows["projects/demo/20-Research/notes"].kind == "other"
    # Unlinked: metadata only.
    other = rows["projects/other/30-Decisions/ADR-001-x"]
    assert (other.project_id, other.content_sha256, other.title) == (None, None, None)

    async def state(db: AsyncSession) -> KbSyncState:
        return await db.get_one(KbSyncState, 1)

    sync = run_db(settings, state)
    assert (sync.last_ok_at, sync.last_error, sync.pages_total, sync.pages_indexed) == (
        NOW,
        None,
        len(fake.pages),
        7,
    )


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ("---\nstatus: Superseded\n---\n# X\n", "superseded"),
        ("# X\n\n**Status:** Accepted\n", "accepted"),
        ("# X\n\n**Status: proposed.** Waiting.\n", "proposed"),
        ("# X\n\n**Status: accepted (the owner, 2026-11-24).**\n", "accepted"),
        ("# X\n\nNo status here.\n", None),
    ],
)
def test_status_styles(settings: Settings, body: str, status: str | None) -> None:
    fake = FakeKb()
    fake.put_page("projects/demo/30-Decisions/ADR-009-x", body)
    link(settings, "demo", "projects/demo")
    poll(settings, fake.kb())
    assert pages(settings)["projects/demo/30-Decisions/ADR-009-x"].status == status


def test_second_poll_reads_nothing_and_an_edit_reads_one(settings: Settings, fake: FakeKb) -> None:
    link(settings, "demo", "projects/demo")
    poll(settings, fake.kb())
    fake.reads.clear()
    assert poll(settings, fake.kb()).read == 0
    assert fake.reads == []

    fake.human_edit("projects/demo/20-Research/notes", "# Better notes\n")
    report = poll(settings, fake.kb())
    assert (report.read, fake.reads) == (1, ["projects/demo/20-Research/notes"])
    assert pages(settings)["projects/demo/20-Research/notes"].title == "Better notes"


def test_broken_front_matter_is_skipped_not_fatal(settings: Settings, fake: FakeKb) -> None:
    fake.put_page("projects/demo/20-Research/broken", "---\nkey: [unclosed\n---\n# Broken\n")
    fake.put_page(
        "projects/demo/20-Research/evil", "---\n!!python/object/apply:os.system ['true']\n---\n"
    )
    link(settings, "demo", "projects/demo")
    report = poll(settings, fake.kb())
    assert report.error is None
    rows = pages(settings)
    assert rows["projects/demo/20-Research/broken"].front_matter is None
    assert rows["projects/demo/20-Research/broken"].title == "Broken"
    assert rows["projects/demo/20-Research/evil"].front_matter is None
    # Indexed anyway (with a hash), so it is not re-read every minute.
    assert rows["projects/demo/20-Research/broken"].content_sha256 is not None


def test_deleted_pages_and_unlinking(settings: Settings, fake: FakeKb) -> None:
    demo = link(settings, "demo", "projects/demo")
    poll(settings, fake.kb())
    fake.delete_page("projects/demo/20-Research/notes")
    assert poll(settings, fake.kb()).deleted == 1
    assert pages(settings)["projects/demo/20-Research/notes"].deleted_at == NOW

    async def unlink(db: AsyncSession) -> None:
        (await db.get_one(Project, demo)).kb_path = None

    run_db(settings, unlink)
    fake.reads.clear()
    poll(settings, fake.kb())
    assert fake.reads == []
    index = pages(settings)["projects/demo/index"]
    assert (index.project_id, index.title, index.content_sha256) == (None, None, None)


def test_a_failing_listing_is_recorded(settings: Settings) -> None:

    async def down(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500)

    report = poll(
        settings, SilverBulletKb("http://kb.test/.fs", transport=httpx2.MockTransport(down))
    )
    assert report.error is not None and "500" in report.error

    async def state(db: AsyncSession) -> KbSyncState:
        return await db.get_one(KbSyncState, 1)

    sync = run_db(settings, state)
    assert (sync.last_poll_at, sync.last_ok_at) == (NOW, None)
    assert sync.last_error is not None and "500" in sync.last_error
