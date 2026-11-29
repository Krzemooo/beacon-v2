"""``private`` ledger entries never reach the KB: not the digest, not the
daily log, not an ADR page (ledger follow-up: the KB is its own audience,
``kb``, which loads ``shared`` and ``lan-only`` only)."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.auth.principals import OWNER
from beacon.config import Settings
from beacon.ledger import review
from beacon.ledger.queries import KB_VISIBILITIES, VISIBLE_TO
from beacon.models import Project
from tests.board_helpers import run_db
from tests.fakes.fake_kb import FakeKb
from tests.kb_helpers import seeded_kb
from tests.ledger_helpers import add, agent, make_project
from tests.test_kb_adr import requests, run
from tests.test_kb_render import DIGEST, TODAY_LOG, cycle, ledger_clock  # noqa: F401

MARK = "PRIVATE-MARK"


@pytest.fixture
def fake() -> FakeKb:
    return seeded_kb()


@pytest.fixture
def demo(settings: Settings) -> str:
    project_id = make_project(settings, "demo")

    async def go(db: AsyncSession) -> None:
        (await db.get_one(Project, project_id)).kb_path = "projects/demo"

    run_db(settings, go)
    return project_id


def accept(settings: Settings, project_id: str, entry_id: str) -> None:
    async def go(db: AsyncSession) -> None:
        project = await db.get_one(Project, project_id)
        await review.accept(db, OWNER, project, entry_id)

    run_db(settings, go)


def test_the_kb_audience_is_shared_and_lan_only() -> None:
    assert tuple(VISIBLE_TO["kb"]) == KB_VISIBILITIES == ("shared", "lan-only")


def test_private_entries_reach_no_kb_page(settings: Settings, fake: FakeKb, demo: str) -> None:
    session = agent(settings, demo)
    private = {"visibility": "private"}
    # Every kind of entry a KB page shows, once private...
    add(settings, session, demo, summary=f"{MARK} finding", **private)
    add(settings, session, demo, type="question", summary=f"{MARK} question", **private)
    add(settings, session, demo, type="handoff", summary=f"{MARK} handoff", **private)
    add(settings, session, demo, type="convention", subject="p/waiting", summary=MARK, **private)
    secret_decision = add(
        settings, session, demo, type="decision", subject="p/accepted", summary=MARK, **private
    )
    accept(settings, demo, secret_decision.entry.id)
    # ...and a shared decision whose ADR page lists ledger entries.
    shared = add(
        settings,
        session,
        demo,
        type="decision",
        subject="db/pool",
        summary="Pool size 8",
        refs=[secret_decision.entry.id],
    )
    accept(settings, demo, shared.entry.id)

    cycle(settings, fake.kb())
    digest = fake.text(DIGEST) or ""
    log = fake.text(TODAY_LOG) or ""
    assert "Pool size 8" in digest and "Pool size 8" in log
    assert MARK not in digest
    assert MARK not in log

    # Only the shared decision got an ADR request, and its page names no
    # private entry.
    [request] = requests(settings)
    assert request.subject == "db/pool"
    done = run(settings, fake.kb(), request.id)
    assert done is not None and done.kb_ref is not None
    page = fake.text(done.kb_ref) or ""
    assert "Pool size 8" in page
    assert MARK not in page
    assert secret_decision.entry.id not in page

    # Nothing anywhere in the KB carries the private text.
    assert not [path for path in fake.pages if MARK in (fake.text(path) or "")]
