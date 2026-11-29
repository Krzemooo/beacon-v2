"""The write guard, branch by branch, against the fake KB."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.kb import guard
from beacon.kb.base import KnowledgeBase
from beacon.models import AuditEntry, KbWrite
from tests.board_helpers import run_db
from tests.fakes.fake_kb import FakeKb
from tests.ledger_helpers import make_project

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
PAGE = "projects/demo/80-Agents/digest"


@pytest.fixture
def fake() -> FakeKb:
    return FakeKb()


@pytest.fixture
def project(settings: Settings) -> str:
    return make_project(settings, "demo")


def write(settings: Settings, kb: KnowledgeBase, project: str, text: str) -> guard.GuardResult:
    async def go(db: AsyncSession) -> guard.GuardResult:
        return await guard.write_owned_page(
            db, kb, project_id=project, path=PAGE, kind="digest", text=text, now=NOW
        )

    return run_db(settings, go)


def row(settings: Settings) -> KbWrite:
    async def go(db: AsyncSession) -> KbWrite:
        found = await db.scalar(select(KbWrite).where(KbWrite.path == PAGE))
        assert found is not None
        return found

    return run_db(settings, go)


def audit_rows(settings: Settings) -> list[tuple[str, str | None, str]]:
    async def go(db: AsyncSession) -> list[tuple[str, str | None, str]]:
        result = await db.execute(
            select(AuditEntry.action, AuditEntry.target, AuditEntry.outcome).order_by(AuditEntry.id)
        )
        return [(a, t, o) for a, t, o in result]

    return run_db(settings, go)


def test_create_then_replace_then_unchanged(settings: Settings, fake: FakeKb, project: str) -> None:
    kb = fake.kb()
    assert write(settings, kb, project, "v1").outcome == "created"
    first = row(settings)
    assert first.recorded_last_modified == fake.pages[PAGE].last_modified
    assert first.content_sha256 == guard.sha256(b"v1")
    assert write(settings, kb, project, "v2").outcome == "replaced"
    assert fake.text(PAGE) == "v2"
    puts = len(fake.puts)
    assert write(settings, kb, project, "v2").outcome == "unchanged"
    assert len(fake.puts) == puts
    # One audit row per real write, with the SHA-256 of the bytes.
    assert audit_rows(settings)[-2:] == [
        ("kb.write", PAGE, "ok"),
        ("kb.write", PAGE, "ok"),
    ]

    async def digests(db: AsyncSession) -> list[str | None]:
        return list(await db.scalars(select(AuditEntry.payload_digest).order_by(AuditEntry.id)))

    assert run_db(settings, digests)[-1] == guard.sha256(b"v2")


def test_a_human_edit_is_a_conflict_and_never_overwritten(
    settings: Settings, fake: FakeKb, project: str
) -> None:
    kb = fake.kb()
    write(settings, kb, project, "v1")
    fake.human_edit(PAGE, "my notes, please keep")
    result = write(settings, kb, project, "v2")
    assert (result.outcome, result.detail) == ("conflict", "edited outside Beacon")
    assert fake.text(PAGE) == "my notes, please keep"
    state = row(settings)
    assert (state.state, state.conflict_at) == ("conflict", NOW)
    assert audit_rows(settings)[-1] == ("kb.write", PAGE, "refused")
    # Later cycles leave it alone until a human resolves it.
    assert write(settings, kb, project, "v3").outcome == "skipped"
    assert fake.text(PAGE) == "my notes, please keep"


def test_an_edit_between_put_and_read_back_is_caught(
    settings: Settings, fake: FakeKb, project: str
) -> None:
    kb = fake.kb()
    write(settings, kb, project, "v1")
    fake.after_put = lambda path: fake.human_edit(path, "typed at the same moment")
    result = write(settings, kb, project, "v2")
    assert result.outcome == "conflict"
    assert "read-back" in (result.detail or "")
    fake.after_put = None
    assert fake.text(PAGE) == "typed at the same moment"
    assert row(settings).state == "conflict"


def test_a_deleted_page_is_a_conflict(settings: Settings, fake: FakeKb, project: str) -> None:
    kb = fake.kb()
    write(settings, kb, project, "v1")
    fake.delete_page(PAGE)
    assert write(settings, kb, project, "v2").detail == "deleted outside Beacon"
    assert PAGE not in fake.pages


def test_a_page_beacon_never_wrote_is_not_overwritten(
    settings: Settings, fake: FakeKb, project: str
) -> None:
    fake.put_page(PAGE, "a human made this first")
    result = write(settings, fake.kb(), project, "v1")
    assert result.outcome == "conflict"
    assert fake.text(PAGE) == "a human made this first"


def test_a_secret_refuses_the_whole_page(settings: Settings, fake: FakeKb, project: str) -> None:
    token = "ghp_" + "a1" * 20
    result = write(settings, fake.kb(), project, f"- leaked {token}\n")
    assert result.outcome == "refused"
    assert "github-token" in (result.detail or "")
    assert PAGE not in fake.pages
    assert audit_rows(settings)[-1] == ("kb.write", PAGE, "refused")


@pytest.mark.parametrize("state", ["detached", "frozen"])
def test_hands_off_states(settings: Settings, fake: FakeKb, project: str, state: str) -> None:
    kb = fake.kb()
    write(settings, kb, project, "v1")

    async def set_state(db: AsyncSession) -> None:
        found = await guard.owned_row(db, PAGE)
        assert found is not None
        found.state = state

    run_db(settings, set_state)
    assert write(settings, kb, project, "v2").outcome == "skipped"
    assert fake.text(PAGE) == "v1"


def test_read_only_kb_is_an_error_not_a_crash(
    settings: Settings, fake: FakeKb, project: str
) -> None:
    result = write(settings, fake.kb(writable=False), project, "v1")
    assert result.outcome == "error"
    assert row(settings).state == "error"
    # Recovers once writes work.
    assert write(settings, fake.kb(), project, "v1").outcome == "created"
    assert row(settings).state == "ok"


def test_only_owned_pages(settings: Settings, fake: FakeKb, project: str) -> None:
    async def go(db: AsyncSession) -> guard.GuardResult:
        return await guard.write_owned_page(
            db,
            fake.kb(),
            project_id=project,
            path="projects/demo/30-Decisions/ADR-001",
            kind="digest",
            text="x",
            now=NOW,
        )

    with pytest.raises(ValueError, match="80-Agents"):
        run_db(settings, go)


def test_the_attempt_marker_is_cleared_once_a_write_is_confirmed(
    settings: Settings, fake: FakeKb, project: str
) -> None:
    kb = fake.kb()

    write(settings, kb, project, "v1")
    assert row(settings).attempt_sha256 is None
    write(settings, kb, project, "v2")
    assert row(settings).attempt_sha256 is None


def test_an_edit_between_put_and_read_back_leaves_no_attempt_pending(
    settings: Settings, fake: FakeKb, project: str
) -> None:
    kb = fake.kb()
    write(settings, kb, project, "v1")
    fake.after_put = lambda path: fake.human_edit(path, "# Mine\n")

    assert write(settings, kb, project, "v2").outcome == "conflict"

    assert row(settings).attempt_sha256 is None
