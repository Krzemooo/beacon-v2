"""The KB writer commits every page as soon as it is written (audit LOG-3).

A page written to the KB cannot be rolled back with the database. If the
baseline (``recorded_last_modified``) were committed only at the end of a
whole cycle, a timeout, a crash or one failing page would leave pages the
guard no longer recognises as its own: the next cycle would report every
one of them as "edited outside Beacon" and need a human click each.
"""

import asyncio
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.kb import writer
from beacon.kb.base import KbError, KnowledgeBase, Page, PageMeta
from beacon.ledger import append
from beacon.models import KbWrite, Project
from tests.board_helpers import in_db, run_db
from tests.fakes.fake_kb import FakeKb
from tests.ledger_helpers import add, agent, make_project

ZONE = ZoneInfo("UTC")
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
DIGEST = "projects/demo/80-Agents/digest"
TODAY_LOG = "projects/demo/80-Agents/log/2026-11-28"


@pytest.fixture(autouse=True)
def ledger_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Entries get the writer's day, so today's log page exists."""
    monkeypatch.setattr(append, "now_utc", lambda: NOW)


class FlakyKb:
    """A KB that behaves like the fake, except that writing ``path`` first
    runs ``before_write`` (to raise, or to wait to be cancelled), or, with
    ``fail_after_write``, performs the write and then reports a failure
    (the PUT landed, the read-back did not)."""

    adapter = "flaky"
    writable = True

    def __init__(
        self,
        inner: KnowledgeBase,
        path: str,
        *,
        raises: BaseException | None = None,
        in_write: asyncio.Event | None = None,
        fail_after_write: bool = False,
    ) -> None:
        self.inner = inner
        self.path = path
        self.raises = raises
        self.in_write = in_write
        self.fail_after_write = fail_after_write

    async def list_pages(self) -> list[PageMeta]:
        return await self.inner.list_pages()

    async def read(self, path: str) -> Page | None:
        return await self.inner.read(path)

    async def create(self, path: str, text: str) -> int:
        if path == self.path:
            await self._trouble_before()
        stamp = await self.inner.create(path, text)
        self._trouble_after(path)
        return stamp

    async def replace(self, path: str, text: str, expect_last_modified: int) -> int:
        if path == self.path:
            await self._trouble_before()
        stamp = await self.inner.replace(path, text, expect_last_modified)
        self._trouble_after(path)
        return stamp

    async def _trouble_before(self) -> None:
        if self.in_write is not None:
            self.in_write.set()
            await asyncio.Event().wait()  # until the test cancels the cycle
        if self.raises is not None:
            raise self.raises

    def _trouble_after(self, path: str) -> None:
        if path == self.path and self.fail_after_write:
            raise KbError(f"reading {path} failed: ReadTimeout")


@pytest.fixture
def fake() -> FakeKb:
    return FakeKb()


@pytest.fixture
def demo(settings: Settings) -> str:
    """A linked project with one finding, so both the digest and today's log exist."""
    project_id = make_project(settings, "demo")

    async def go(db: AsyncSession) -> None:
        (await db.get_one(Project, project_id)).kb_path = "projects/demo"

    run_db(settings, go)
    add(settings, agent(settings, project_id), project_id, summary="The cache ignores the locale")
    return project_id


def cycle(settings: Settings, kb: KnowledgeBase) -> list[writer.PageWrite]:
    async def go(db: AsyncSession) -> list[writer.PageWrite]:
        return await writer.run(db, kb, now=NOW, zone=ZONE, settings=settings)

    return run_db(settings, go)


def row(settings: Settings, path: str) -> KbWrite | None:
    async def go(db: AsyncSession) -> KbWrite | None:
        return await db.scalar(select(KbWrite).where(KbWrite.path == path))

    return run_db(settings, go)


def test_a_failing_page_keeps_the_baseline_of_the_pages_written_before_it(
    settings: Settings, fake: FakeKb, demo: str
) -> None:
    broken = FlakyKb(fake.kb(), TODAY_LOG, raises=RuntimeError("boom"))

    with pytest.raises(RuntimeError, match="boom"):
        cycle(settings, broken)

    digest = row(settings, DIGEST)
    assert digest is not None
    assert digest.state == "ok"
    assert digest.recorded_last_modified == fake.pages[DIGEST].last_modified
    # The next cycle recognises the digest as its own and finishes the job.
    results = cycle(settings, fake.kb())
    assert [(r.path, r.result.outcome) for r in results] == [
        (DIGEST, "unchanged"),
        (TODAY_LOG, "created"),
    ]


def test_a_cancelled_cycle_keeps_the_baseline_of_the_pages_written_before_it(
    settings: Settings, fake: FakeKb, demo: str
) -> None:
    in_write = asyncio.Event()
    stuck = FlakyKb(fake.kb(), TODAY_LOG, in_write=in_write)

    async def cancelled_cycle() -> None:
        async def go(db: AsyncSession) -> list[writer.PageWrite]:
            return await writer.run(db, stuck, now=NOW, zone=ZONE, settings=settings)

        task = asyncio.create_task(in_db(settings, go))
        await in_write.wait()  # the digest is written; the log write is in flight
        task.cancel()  # what the job's timeout does
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancelled_cycle())

    digest = row(settings, DIGEST)
    assert digest is not None and digest.recorded_last_modified is not None
    assert [r.result.outcome for r in cycle(settings, fake.kb())] == ["unchanged", "created"]
    assert (row(settings, DIGEST) or digest).state == "ok"


def test_a_put_whose_read_back_failed_is_not_reported_as_a_conflict(
    settings: Settings, fake: FakeKb, demo: str
) -> None:
    flaky = FlakyKb(fake.kb(), DIGEST, fail_after_write=True)

    first = cycle(settings, flaky)

    assert first[0].result.outcome == "error"
    assert fake.text(DIGEST) is not None  # the page did land
    second = cycle(settings, fake.kb())
    assert second[0].result.outcome == "unchanged"
    digest = row(settings, DIGEST)
    assert digest is not None
    assert digest.state == "ok"
    assert digest.recorded_last_modified == fake.pages[DIGEST].last_modified


def test_a_human_edit_after_a_failed_read_back_is_still_a_conflict(
    settings: Settings, fake: FakeKb, demo: str
) -> None:
    flaky = FlakyKb(fake.kb(), DIGEST, fail_after_write=True)
    cycle(settings, flaky)
    fake.human_edit(DIGEST, "# Mine\n")

    second = cycle(settings, fake.kb())

    assert second[0].result.outcome == "conflict"
    assert fake.text(DIGEST) == "# Mine\n"


def new_finding(settings: Settings, project_id: str, summary: str) -> None:
    """A ledger entry that changes what the next cycle renders."""
    add(settings, agent(settings, project_id, add=False), project_id, summary=summary)


def test_changed_content_after_a_failed_read_back_of_a_create_is_written(
    settings: Settings, fake: FakeKb, demo: str
) -> None:
    cycle(settings, FlakyKb(fake.kb(), DIGEST, fail_after_write=True))
    interrupted = fake.text(DIGEST)
    new_finding(settings, demo, "The retry budget is off by one")

    second = cycle(settings, fake.kb())

    assert second[0].result.outcome == "replaced"
    assert fake.text(DIGEST) != interrupted
    assert "The retry budget is off by one" in (fake.text(DIGEST) or "")
    digest = row(settings, DIGEST)
    assert digest is not None
    assert digest.state == "ok"
    assert digest.attempt_sha256 is None
    assert digest.recorded_last_modified == fake.pages[DIGEST].last_modified


def test_changed_content_after_a_failed_read_back_of_a_replace_is_written(
    settings: Settings, fake: FakeKb, demo: str
) -> None:
    cycle(settings, fake.kb())
    new_finding(settings, demo, "The first change")
    cycle(settings, FlakyKb(fake.kb(), DIGEST, fail_after_write=True))
    interrupted = fake.text(DIGEST)
    assert "The first change" in (interrupted or "")
    new_finding(settings, demo, "The second change")

    third = cycle(settings, fake.kb())

    assert third[0].result.outcome == "replaced"
    assert fake.text(DIGEST) != interrupted
    assert "The second change" in (fake.text(DIGEST) or "")
    digest = row(settings, DIGEST)
    assert digest is not None
    assert digest.state == "ok"
    assert digest.attempt_sha256 is None
    assert digest.recorded_last_modified == fake.pages[DIGEST].last_modified


def test_a_human_edit_after_a_failed_read_back_of_a_replace_is_still_a_conflict(
    settings: Settings, fake: FakeKb, demo: str
) -> None:
    cycle(settings, fake.kb())
    new_finding(settings, demo, "The first change")
    cycle(settings, FlakyKb(fake.kb(), DIGEST, fail_after_write=True))
    fake.human_edit(DIGEST, "# Mine\n")
    new_finding(settings, demo, "The second change")

    third = cycle(settings, fake.kb())

    assert third[0].result.outcome == "conflict"
    assert fake.text(DIGEST) == "# Mine\n"


def test_a_failure_before_the_put_does_not_make_the_next_write_a_conflict(
    settings: Settings, fake: FakeKb, demo: str
) -> None:
    cycle(settings, fake.kb())
    before = fake.text(DIGEST)
    new_finding(settings, demo, "The first change")
    down = FlakyKb(fake.kb(), DIGEST, raises=KbError("the KB is down"))

    failed = cycle(settings, down)

    assert failed[0].result.outcome == "error"
    assert fake.text(DIGEST) == before  # nothing was written
    attempted = row(settings, DIGEST)
    assert attempted is not None
    assert attempted.attempt_sha256 is not None  # recorded ahead of the PUT
    assert [r.result.outcome for r in cycle(settings, fake.kb())][0] == "replaced"
    assert "The first change" in (fake.text(DIGEST) or "")
    healed = row(settings, DIGEST)
    assert healed is not None
    assert healed.state == "ok"
    assert healed.attempt_sha256 is None


def test_the_attempt_is_recorded_before_the_put_even_if_the_cycle_dies(
    settings: Settings, fake: FakeKb, demo: str
) -> None:
    with pytest.raises(RuntimeError, match="boom"):
        cycle(settings, FlakyKb(fake.kb(), DIGEST, raises=RuntimeError("boom")))

    digest = row(settings, DIGEST)
    assert digest is not None
    assert digest.attempt_sha256 is not None
    assert digest.recorded_last_modified is None
    assert fake.text(DIGEST) is None
    assert [r.result.outcome for r in cycle(settings, fake.kb())] == ["created", "created"]
    assert (row(settings, DIGEST) or digest).attempt_sha256 is None


YESTERDAY = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def linked_project(settings: Settings, slug: str) -> str:
    """A linked project (KB folder ``projects/<slug>``) with one finding today."""
    project_id = make_project(settings, slug)

    async def go(db: AsyncSession) -> None:
        (await db.get_one(Project, project_id)).kb_path = f"projects/{slug}"

    run_db(settings, go)
    add(
        settings,
        agent(settings, project_id, f"s-{slug}"),
        project_id,
        summary=f"A finding in {slug}",
    )
    return project_id


def finding_yesterday(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, project_id: str, session_id: str
) -> None:
    """A ledger entry dated the day before the writer's day."""
    with monkeypatch.context() as m:
        m.setattr(append, "now_utc", lambda: YESTERDAY)
        add(
            settings,
            agent(settings, project_id, session_id, add=False),
            project_id,
            summary="Found the day before",
        )


def test_a_failure_in_the_second_project_keeps_the_pages_of_the_first(
    settings: Settings, fake: FakeKb
) -> None:
    alpha = linked_project(settings, "alpha")
    linked_project(settings, "beta")
    alpha_pages = [
        "projects/alpha/80-Agents/digest",
        "projects/alpha/80-Agents/log/2026-11-28",
    ]
    broken = FlakyKb(fake.kb(), "projects/beta/80-Agents/digest", raises=RuntimeError("boom"))

    with pytest.raises(RuntimeError, match="boom"):
        cycle(settings, broken)

    for path in alpha_pages:
        written = row(settings, path)
        assert written is not None
        assert written.project_id == alpha
        assert written.state == "ok"
        assert written.recorded_last_modified == fake.pages[path].last_modified
    results = cycle(settings, fake.kb())
    assert [(r.path, r.result.outcome) for r in results] == [
        (alpha_pages[0], "unchanged"),
        (alpha_pages[1], "unchanged"),
        ("projects/beta/80-Agents/digest", "created"),
        ("projects/beta/80-Agents/log/2026-11-28", "created"),
    ]


def test_a_failure_in_the_second_project_keeps_the_frozen_log_of_the_first(
    settings: Settings, fake: FakeKb, monkeypatch: pytest.MonkeyPatch
) -> None:
    alpha = linked_project(settings, "alpha")
    linked_project(settings, "beta")
    finding_yesterday(settings, monkeypatch, alpha, "s-alpha")
    final = "projects/alpha/80-Agents/log/2026-11-27"
    broken = FlakyKb(fake.kb(), "projects/beta/80-Agents/digest", raises=RuntimeError("boom"))

    with pytest.raises(RuntimeError, match="boom"):
        cycle(settings, broken)

    frozen = row(settings, final)
    assert frozen is not None
    assert frozen.state == "frozen"
    assert frozen.recorded_last_modified == fake.pages[final].last_modified
    results = cycle(settings, fake.kb())
    assert [r.result.outcome for r in results if r.path.startswith("projects/alpha/")] == [
        "unchanged",
        "unchanged",
    ]
    assert row(settings, final) is not None


def test_a_failing_log_of_today_keeps_the_final_log_of_yesterday(
    settings: Settings, fake: FakeKb, demo: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    finding_yesterday(settings, monkeypatch, demo, "s1")
    final = "projects/demo/80-Agents/log/2026-11-27"
    broken = FlakyKb(fake.kb(), TODAY_LOG, raises=RuntimeError("boom"))

    with pytest.raises(RuntimeError, match="boom"):
        cycle(settings, broken)

    frozen = row(settings, final)
    assert frozen is not None
    assert frozen.state == "frozen"
    assert frozen.recorded_last_modified == fake.pages[final].last_modified
    # The next cycle finishes today's log; yesterday's frozen page is left alone.
    results = cycle(settings, fake.kb())
    assert [(r.path, r.result.outcome) for r in results] == [
        (DIGEST, "unchanged"),
        (TODAY_LOG, "created"),
    ]
