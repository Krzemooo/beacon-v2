"""The Beacon-owned KB pages: digest and daily log, rendered and written."""

import hashlib
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.auth.principals import OWNER
from beacon.config import Settings
from beacon.kb import poller, render_digest, render_log, writer
from beacon.kb.base import KnowledgeBase
from beacon.kb.render_digest import ActiveSession, AdrLink, DigestPage, Line
from beacon.kb.render_log import LogLine, LogPage
from beacon.ledger import append, review
from beacon.models import KbWrite, Project
from tests.board_helpers import add_session, now, run_db
from tests.fakes.fake_kb import FakeKb
from tests.kb_helpers import seeded_kb
from tests.ledger_helpers import add, agent, make_project

DATA = Path(__file__).parent / "data"
ZONE = ZoneInfo("Europe/Warsaw")
# 13:00 in Warsaw on 2026-11-28.
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
DIGEST = "projects/demo/80-Agents/digest"
TODAY_LOG = "projects/demo/80-Agents/log/2026-11-28"


@pytest.fixture(autouse=True)
def ledger_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Entries get the same fixed day as the writer's clock; with the real
    clock these tests would pass on 2026-11-28 only."""
    monkeypatch.setattr(append, "utcnow", lambda: NOW)


def sample_digest() -> DigestPage:
    return DigestPage(
        name="Demo",
        slug="demo",
        adrs=(
            AdrLink("projects/demo/30-Decisions/ADR-002-pool-size", "ADR-002: Pool size"),
            AdrLink("projects/demo/30-Decisions/ADR-001-x]]", "Odd [[name]]"),
        ),
        accepted=(Line(7, "decision", "accepted", "db/engine", "Postgres 17", "panel"),),
        waiting=(
            Line(9, "decision", "proposed", "cache/ttl", "TTL 5 min ${evil}", "codex@mac-mini"),
        ),
        questions=(Line(5, "question", None, None, "Who owns [[cron]]?", "claude-code@pc"),),
        findings=(
            Line(11, "finding", None, None, "Tests flake on <b>CI</b>", "claude-code@pc"),
            Line(4, "finding", None, "api/auth", "Token TTL is 1h", "claude-code@pc"),
        ),
        sessions=(ActiveSession("mac-mini", "codex", "main"),),
        panel_url="https://beacon.example",
    )


def test_digest_golden() -> None:
    golden = DATA / "kb_digest.golden.md"
    assert render_digest.render(sample_digest()) == golden.read_text()


def test_log_golden() -> None:
    page = LogPage(
        name="Demo",
        slug="demo",
        day=date(2026, 11, 28),
        lines=(
            LogLine(
                4,
                "finding",
                None,
                "api/auth",
                "Token TTL is 1h",
                "claude-code@pc",
                "opus",
                "abc1234",
                "01JAAAAAAAAAAAAAAAAAAAAAAA",
            ),
            LogLine(
                7,
                "decision",
                "accepted",
                "db/engine",
                "Postgres #17",
                "panel",
                None,
                None,
                "01JBBBBBBBBBBBBBBBBBBBBBBB",
            ),
        ),
        panel_url="https://beacon.example",
    )
    golden = DATA / "kb_log.golden.md"
    assert render_log.render(page) == golden.read_text()


def test_size_cap_drops_the_oldest_findings() -> None:
    many = tuple(
        Line(1000 - i, "finding", None, None, "x" * 190, "claude-code@pc") for i in range(600)
    )
    text = render_digest.render(
        DigestPage("Demo", "demo", (), (), (), (), many, (), panel_url=None)
    )
    assert len(text.encode()) <= render_digest.MAX_PAGE_BYTES
    assert "- 1000 · finding" in text  # the newest stays
    assert "- 401 · finding" not in text  # the oldest went
    assert "more in the panel" in text


# --- the writer against the database and the fake KB ------------------------------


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


def cycle(settings: Settings, kb: KnowledgeBase, now: datetime = NOW) -> list[writer.PageWrite]:
    async def go(db: AsyncSession) -> list[writer.PageWrite]:
        return await writer.run(db, kb, now=now, zone=ZONE, settings=settings)

    return run_db(settings, go)


def written(settings: Settings, path: str) -> KbWrite | None:
    async def go(db: AsyncSession) -> KbWrite | None:
        return await db.scalar(select(KbWrite).where(KbWrite.path == path))

    return run_db(settings, go)


def test_digest_page_from_the_ledger(settings: Settings, fake: FakeKb, demo: str) -> None:
    session = agent(settings, demo)
    add(settings, session, demo, summary="The cache ignores the locale")
    add(settings, session, demo, type="question", summary="Who owns the cron job?")
    add(settings, session, demo, type="decision", subject="db/pool", summary="Pool size 8")
    add(settings, session, demo, type="status", summary="running the tests")
    add(settings, session, demo, summary="lan finding", visibility="lan-only")
    add(settings, session, demo, summary="very private finding", visibility="private")

    results = cycle(settings, fake.kb())
    assert [(r.path, r.result.outcome) for r in results] == [
        (DIGEST, "created"),
        (TODAY_LOG, "created"),
    ]
    page = fake.text(DIGEST) or ""
    assert page.startswith("---\ngenerated-by: beacon\ntags: [beacon-generated]\n---\n")
    assert "Generated by Beacon." in page
    assert "The cache ignores the locale" in page
    assert "Who owns the cron job?" in page
    assert "db/pool: Pool size 8" in page
    assert "lan finding" in page
    assert "very private" not in page
    assert "running the tests" not in page
    log = fake.text(TODAY_LOG) or ""
    assert "very private" not in log and "running the tests" not in log
    assert "- 1 · finding · — · The cache ignores the locale · claude-code@mac-mini · —" in log


def test_unchanged_state_writes_nothing(settings: Settings, fake: FakeKb, demo: str) -> None:
    session = agent(settings, demo)
    add(settings, session, demo, summary="one finding")
    cycle(settings, fake.kb())
    stamp = fake.pages[DIGEST].last_modified
    puts = len(fake.puts)
    later = NOW + timedelta(minutes=5)
    assert {r.result.outcome for r in cycle(settings, fake.kb(), later)} == {"unchanged"}
    later = later + timedelta(minutes=5)
    assert {r.result.outcome for r in cycle(settings, fake.kb(), later)} == {"unchanged"}
    assert fake.pages[DIGEST].last_modified == stamp
    assert len(fake.puts) == puts


def test_render_is_stable_across_runs(settings: Settings, demo: str) -> None:
    session = agent(settings, demo)
    add(settings, session, demo, summary="stable")

    async def render_twice(db: AsyncSession) -> set[str]:
        project = await db.get_one(Project, demo)
        texts = set()
        for _ in range(2):
            page, _ = await render_digest.build(db, project, now=NOW, settings=settings)
            texts.add(hashlib.sha256(render_digest.render(page).encode()).hexdigest())
        return texts

    assert len(run_db(settings, render_twice)) == 1


def test_a_secret_entry_is_withheld_and_counted(
    settings: Settings, fake: FakeKb, demo: str
) -> None:
    """Ledger appends are scanned on the way in; an entry that got in anyway
    (an older rule set, a system append) is still kept out of the KB."""
    token = "ghp_" + "a1" * 20

    async def sneak(db: AsyncSession) -> None:
        await append.append_system(
            db, demo, type="finding", summary=f"leaked {token}", source="beacon://test"
        )

    run_db(settings, sneak)
    add(settings, agent(settings, demo), demo, summary="harmless")
    cycle(settings, fake.kb())
    for path in (DIGEST, TODAY_LOG):
        assert token not in (fake.text(path) or "")
        assert "harmless" in (fake.text(path) or "")
        row = written(settings, path)
        assert row is not None and row.withheld_count == 1


def test_yesterday_is_frozen_after_quarter_past_midnight(
    settings: Settings, fake: FakeKb, demo: str
) -> None:
    session = agent(settings, demo)
    add(settings, session, demo, summary="today's finding")
    cycle(settings, fake.kb())
    # 00:10 the next day in Warsaw: too early to freeze.
    early = datetime(2026, 11, 28, 23, 10, tzinfo=UTC)
    cycle(settings, fake.kb(), early)
    assert (row := written(settings, TODAY_LOG)) is not None and row.state == "ok"
    # 00:20: written a last time and frozen.
    late = datetime(2026, 11, 28, 23, 20, tzinfo=UTC)
    cycle(settings, fake.kb(), late)
    assert (row := written(settings, TODAY_LOG)) is not None and row.state == "frozen"
    stamp = fake.pages[TODAY_LOG].last_modified

    # A frozen log is never rewritten, even if the day's entries changed.
    async def backdate(db: AsyncSession) -> None:
        await append.append_system(
            db,
            demo,
            type="finding",
            summary="late arrival",
            source="beacon://test",
            now=datetime(2026, 11, 28, 22, 0, tzinfo=UTC),
        )

    run_db(settings, backdate)
    cycle(settings, fake.kb(), late + timedelta(minutes=5))
    assert fake.pages[TODAY_LOG].last_modified == stamp
    assert "late arrival" not in (fake.text(TODAY_LOG) or "")


def test_no_entries_no_log_page(settings: Settings, fake: FakeKb, demo: str) -> None:
    results = cycle(settings, fake.kb())
    assert [r.path for r in results] == [DIGEST]
    assert not any(p.startswith("projects/demo/80-Agents/log/") for p in fake.pages)


def test_accepted_decision_without_adr_is_listed(
    settings: Settings, fake: FakeKb, demo: str
) -> None:
    proposal = add(
        settings, agent(settings, demo), demo, type="decision", subject="db/pool", summary="8"
    )

    async def accept(db: AsyncSession) -> None:
        project = await db.get_one(Project, demo)
        await review.accept(db, OWNER, project, proposal.entry.id)

    run_db(settings, accept)
    cycle(settings, fake.kb())
    page = fake.text(DIGEST) or ""
    accepted = page.split("## Accepted decisions")[1].split("## Waiting")[0]
    assert "db/pool: 8" in accepted
    assert "no ADR page yet" in accepted


def test_accepted_adrs_in_the_kb_are_linked(settings: Settings, fake: FakeKb, demo: str) -> None:
    async def poll(db: AsyncSession) -> None:
        await poller.poll(db, fake.kb(), now=NOW)

    run_db(settings, poll)
    cycle(settings, fake.kb())
    page = fake.text(DIGEST) or ""
    assert "- [[projects/demo/30-Decisions/ADR-002-pool-size|ADR-002: Pool size]]" in page
    assert "- [[projects/demo/30-Decisions/ADR-001-use-postgres|ADR-001: Use Postgres]]" in page
    # Proposed in the KB: not an accepted decision.
    assert "ADR-003" not in page


@pytest.mark.parametrize(
    ("stale_after_seconds", "listed"),
    [(None, True), (300, False)],
    ids=["server-default", "project-threshold"],
)
def test_the_digest_lists_sessions_live_by_the_projects_threshold(
    settings: Settings, demo: str, stale_after_seconds: int | None, listed: bool
) -> None:
    # Quiet for ten minutes: live under the 15-minute default, stale for a
    # project that allows five.
    add_session(settings, project_id=demo, seen_ago=timedelta(minutes=10))

    async def go(db: AsyncSession) -> DigestPage:
        project = await db.get_one(Project, demo)
        project.stale_after_seconds = stale_after_seconds
        page, _ = await render_digest.build(db, project, now=now(), settings=settings)
        return page

    page = run_db(settings, go)

    assert bool(page.sessions) is listed
