"""Creating an ADR page when a decision is accepted."""

import hashlib
from datetime import UTC, date, datetime

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.auth.principals import OWNER
from beacon.config import Settings
from beacon.kb import adr, frontmatter
from beacon.kb.base import KnowledgeBase, SplitKb
from beacon.kb.silverbullet import SilverBulletKb
from beacon.ledger import review
from beacon.models import AuditEntry, Job, KbAdrRequest, LedgerCurrent, Project
from tests.board_helpers import run_db
from tests.fakes.fake_kb import FakeKb
from tests.kb_helpers import ADR_TEMPLATE, seeded_kb, use_kb
from tests.ledger_helpers import add, agent, make_project

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
TODAY = date(2026, 11, 28)

# The shape of a project whose ADRs are ADR-021_Title and whose template
# is a page among them, with the status in the body (no front matter map).
CLEANSTACK_TEMPLATE = """---
decision_id: ADR-XXX
status: proposed
---
# ADR-XXX: {{title}}

**Status:** Proposed

## Context
Why?

## Decision
What?

## Consequences
So what?
"""


# --- naming --------------------------------------------------------------------------


def test_next_number_skips_gaps_and_mixed_separators() -> None:
    pages = {
        "p/30-Decisions/ADR-001-a",
        "p/30-Decisions/ADR-005-b",
        "p/30-Decisions/ADR_010_Title_Case",
        "p/30-Decisions/_TEMPLATE_Decision",
        "p/30-Decisions/old/ADR-099-nested",
        "q/30-Decisions/ADR-500-other-project",
    }
    assert adr.next_number(pages, "p") == 11
    assert adr.next_number(set(), "p") == 1
    assert adr.style_of(pages, "p") == adr.Style("_", "_", True)
    assert adr.style_of({"p/30-Decisions/ADR-042-beacon-kb-link"}, "p") == adr.Style()


def test_slug_and_path() -> None:
    assert adr.slug("Use Postgres 17, not MySQL!", adr.Style()) == "use-postgres-17-not-mysql"
    assert adr.slug("Zażółć gęślą jaźń", adr.Style()) == "zazoc-gesla-jazn"
    assert adr.slug("Pool size 8", adr.Style("_", "_", True)) == "Pool_Size_8"
    assert adr.slug("!!!", adr.Style()) == "decision"
    assert (
        adr.page_path("projects/x", 7, "Pool size 8", adr.Style())
        == "projects/x/30-Decisions/ADR-007-pool-size-8"
    )


# --- rendering ------------------------------------------------------------------------


def content(summary: str = "Pool size 8", context: str = "We measured it.") -> adr.AdrContent:
    return adr.AdrContent(
        title=summary,
        context=context,
        decision=f"{summary}\n\nAccepted in Beacon by the panel user on 2026-11-28.",
        ledger_lines=("- 3 · decision/proposed · Pool size 8 · 01JAAAAAAAAAAAAAAAAAAAAAAA",),
        entry_id="01JBBBBBBBBBBBBBBBBBBBBBBB",
    )


def test_render_from_a_template_with_a_frontmatter_map() -> None:
    text = adr.render(ADR_TEMPLATE, number=7, today=TODAY, content=content())
    meta, body = frontmatter.split(text)
    assert meta == {
        "decision_id": "ADR-007",
        "date": "2026-11-28",
        "status": "accepted",
        "tags": ["demo", "decision"],
        "beacon-entry": "01JBBBBBBBBBBBBBBBBBBBBBBB",
    }
    assert body.startswith("# ADR-007: Pool size 8\n")
    assert "**Status: accepted** (in Beacon, 2026-11-28)." in body
    assert "## Context\n\nWe measured it.\n" in body
    assert "## Decision\n\nPool size 8\n\nAccepted in Beacon" in body
    # Sections Beacon has nothing for keep the template's text.
    assert "## Options considered\n- Option A" in body
    assert "## Links\n- none yet" in body
    assert body.endswith(
        "## Ledger entries\n- 3 · decision/proposed · Pool size 8 · 01JAAAAAAAAAAAAAAAAAAAAAAA\n"
    )
    assert "template" not in meta.get("tags", [])


def test_render_from_a_template_page_with_body_status() -> None:
    text = adr.render(CLEANSTACK_TEMPLATE, number=22, today=TODAY, content=content())
    meta, body = frontmatter.split(text)
    assert (meta["decision_id"], meta["status"]) == ("ADR-022", "accepted")
    assert body.startswith("# ADR-022: Pool size 8\n")
    assert "**Status: accepted** (in Beacon, 2026-11-28)." in body
    assert "## Consequences\nSo what?" in body


def test_render_builtin() -> None:
    text = adr.render(None, number=1, today=TODAY, content=content())
    meta, body = frontmatter.split(text)
    assert (meta["decision_id"], meta["date"], meta["status"]) == (
        "ADR-001",
        "2026-11-28",
        "accepted",
    )
    for heading in ("## Context", "## Options considered", "## Decision", "## Consequences"):
        assert heading in body


def test_title_markup_never_reaches_the_page() -> None:
    evil = content(summary="Use [[x]] ${os.exit()} <b>now</b>", context="\\`\\`\\`space-lua")
    text = adr.render(ADR_TEMPLATE, number=2, today=TODAY, content=evil)
    meta, body = frontmatter.split(text)
    assert "[[x]]" not in body.split("## Context")[0]
    assert "${os" not in text.split("## Decision")[0]
    assert body.startswith("# ADR-002: Use x os.exit() bnow/b\n")


# --- the job against the fake KB ------------------------------------------------------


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


def propose_and_accept(
    settings: Settings, project_id: str, visibility: str = "shared", subject: str = "db/pool"
) -> int:
    """Returns the accepted entry's seq."""
    proposal = add(
        settings,
        agent(settings, project_id, f"s-{subject}"),
        project_id,
        type="decision",
        subject=subject,
        summary="Pool size 8",
        body=[{"kind": "text", "text": "Benchmarks: 8 is the knee. [[not a link]]"}],
        visibility=visibility,
    )

    async def go(db: AsyncSession) -> int:
        project = await db.get_one(Project, project_id)
        return (await review.accept(db, OWNER, project, proposal.entry.id)).entry.seq

    return run_db(settings, go)


def requests(settings: Settings) -> list[KbAdrRequest]:
    async def go(db: AsyncSession) -> list[KbAdrRequest]:
        return list(await db.scalars(select(KbAdrRequest).order_by(KbAdrRequest.id)))

    return run_db(settings, go)


def run(settings: Settings, kb: KnowledgeBase | None, request_id: int) -> KbAdrRequest | None:
    async def go(db: AsyncSession) -> KbAdrRequest | None:
        return await adr.run_request(db, kb, request_id, now=NOW, panel_url=None)

    return run_db(settings, go)


def test_accepting_queues_one_request_and_a_job(settings: Settings, demo: str) -> None:
    seq = propose_and_accept(settings, demo)
    [request] = requests(settings)
    assert (request.ledger_seq, request.subject, request.state) == (seq, "db/pool", "pending")

    async def queued(db: AsyncSession) -> list[tuple[str, dict[str, int]]]:
        return [(j.kind, j.payload) for j in await db.scalars(select(Job))]

    assert run_db(settings, queued) == [("kb.create_adr", {"request_id": request.id})]


def test_private_or_unlinked_decisions_get_no_adr(settings: Settings, demo: str) -> None:
    propose_and_accept(settings, demo, visibility="private")
    other = make_project(settings, "other")
    propose_and_accept(settings, other, subject="x/y")
    assert requests(settings) == []


def test_create_the_adr(settings: Settings, fake: FakeKb, demo: str) -> None:
    propose_and_accept(settings, demo)
    [request] = requests(settings)
    done = run(settings, fake.kb(), request.id)
    path = "projects/demo/30-Decisions/ADR-004-pool-size-8"
    assert done is not None
    assert (done.state, done.kb_ref, done.adr_number, done.attempts) == ("created", path, 4, 1)
    page = fake.text(path) or ""
    meta, body = frontmatter.split(page)
    assert (meta["decision_id"], meta["status"]) == ("ADR-004", "accepted")
    assert "Benchmarks: 8 is the knee. \\[\\[not a link\\]\\]" in body
    assert "## Ledger entries" in body

    async def kb_ref(db: AsyncSession) -> str | None:
        return (await db.get_one(LedgerCurrent, (demo, "db/pool"))).kb_ref

    assert run_db(settings, kb_ref) == path

    async def audited(db: AsyncSession) -> list[tuple[str, str | None, str | None]]:
        rows = await db.execute(
            select(AuditEntry.action, AuditEntry.target, AuditEntry.payload_digest).where(
                AuditEntry.action == "kb.create"
            )
        )
        return [(action, target, sha) for action, target, sha in rows]

    assert run_db(settings, audited) == [
        ("kb.create", path, hashlib.sha256(page.encode()).hexdigest())
    ]
    # Retrying the job (a duplicate delivery) never creates a second page.
    run(settings, fake.kb(), request.id)
    adrs = [p for p in fake.pages if p.startswith("projects/demo/30-Decisions/ADR-")]
    assert len(adrs) == 4


def test_a_page_that_appears_meanwhile_takes_the_next_number(
    settings: Settings, fake: FakeKb, demo: str
) -> None:
    class Racing(SplitKb):
        """Someone creates exactly our page between our listing and our PUT."""

        raced = False

        async def create(self, path: str, text: str) -> int:
            if not self.raced:
                self.raced = True
                fake.put_page(path, "a human was faster")
            return await super().create(path, text)

    base = fake.kb()
    assert isinstance(base, SplitKb)
    propose_and_accept(settings, demo)
    [request] = requests(settings)
    done = run(settings, Racing(base.reader, base.writer), request.id)
    assert done is not None and done.adr_number == 5
    assert fake.text("projects/demo/30-Decisions/ADR-004-pool-size-8") == "a human was faster"


def test_a_crashed_attempt_is_adopted_not_duplicated(
    settings: Settings, fake: FakeKb, demo: str
) -> None:
    propose_and_accept(settings, demo)
    [request] = requests(settings)

    async def crash(db: AsyncSession) -> None:
        project = await db.get_one(Project, demo)
        row = await db.get_one(KbAdrRequest, request.id)
        await adr.create(db, fake.kb(), project, row, today=TODAY, panel_url=None)
        await db.rollback()  # the worker died before committing

    run_db(settings, crash)
    done = run(settings, fake.kb(), request.id)
    assert done is not None and done.kb_ref == "projects/demo/30-Decisions/ADR-004-pool-size-8"
    assert [p for p in fake.pages if "ADR-005" in p] == []


def test_failures_retry_then_fail_then_retry_from_the_panel(
    settings: Settings, fake: FakeKb, demo: str, user_client: TestClient
) -> None:
    propose_and_accept(settings, demo)
    [request] = requests(settings)
    # Writes off: fails at once, with a reason the panel shows.
    done = run(settings, fake.kb(writable=False), request.id)
    assert done is not None and done.state == "failed"
    assert "BEACON_KB_WRITE_URL" in (done.error or "")

    use_kb(user_client, fake.kb())
    response = user_client.post(f"/api/kb/adr-requests/{request.id}/retry")
    assert response.status_code == 200, response.text
    assert response.json()["state"] == "pending"
    assert user_client.post(f"/api/kb/adr-requests/{request.id}/retry").status_code == 409
    assert run(settings, fake.kb(), request.id) is not None
    assert requests(settings)[0].state == "created"


def test_an_unreachable_kb_is_retried_with_backoff(settings: Settings, demo: str) -> None:
    async def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")

    broken = SilverBulletKb("http://kb.test/.fs", transport=httpx2.MockTransport(down))
    propose_and_accept(settings, demo)
    [request] = requests(settings)
    for attempt in range(1, adr.MAX_ATTEMPTS + 1):
        done = run(settings, SplitKb(broken, broken), request.id)
        assert done is not None and done.attempts == attempt
    assert requests(settings)[0].state == "failed"

    async def keys(db: AsyncSession) -> list[str | None]:
        return sorted(j.dedupe_key for j in await db.scalars(select(Job)) if j.dedupe_key)

    assert len(run_db(settings, keys)) == adr.MAX_ATTEMPTS  # first + 4 retries


def test_preview_endpoint(
    settings: Settings, fake: FakeKb, demo: str, user_client: TestClient
) -> None:
    proposal = add(
        settings, agent(settings, demo), demo, type="decision", subject="a/b", summary="Do it"
    )
    url = f"/api/projects/demo/decisions/{proposal.entry.seq}/adr-preview"
    assert user_client.get(url).status_code == 409  # the KB link is off
    use_kb(user_client, fake.kb(writable=False))
    preview = user_client.get(url)
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["path"] == "projects/demo/30-Decisions/ADR-004-do-it"
    assert body["template_path"] == "projects/demo/_templates/decision"
    assert "# ADR-004: Do it" in body["markdown"]
    assert fake.puts == []
    assert user_client.get("/api/projects/demo/decisions/999/adr-preview").status_code == 404
