"""The adapter contract, run against both adapters, plus what only a folder
can get wrong (paths leaving the root, symlinks, hidden folders)."""

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.config import Settings
from beacon.kb import build_kb, poller, writer
from beacon.kb.base import KbConflict, KbError, KbReadOnly, KnowledgeBase, ReadOnlyKb
from beacon.kb.folder import FolderKb
from beacon.models import KbWrite, Project
from tests.board_helpers import run_db
from tests.fakes.fake_kb import FakeKb
from tests.fakes.folder_store import FolderStore
from tests.ledger_helpers import make_project

DIGEST = "projects/demo/80-Agents/digest"


class Store(Protocol):
    """What both FakeKb and FolderStore offer the tests."""

    def put_page(self, path: str, text: str) -> int: ...
    def human_edit(self, path: str, text: str) -> int: ...
    def delete_page(self, path: str) -> None: ...
    def text(self, path: str) -> str | None: ...
    def kb(self, *, writable: bool = True) -> KnowledgeBase: ...


@pytest.fixture(params=["silverbullet", "folder"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Store:
    store: Store = FakeKb() if request.param == "silverbullet" else FolderStore(tmp_path)
    store.put_page("projects/demo/index", "# Demo\n")
    store.put_page("projects/demo/30-Decisions/ADR-001-first", "---\nstatus: accepted\n---\n")
    return store


def test_listing(store: Store) -> None:
    pages = asyncio.run(store.kb().list_pages())
    assert sorted(p.path for p in pages) == [
        "projects/demo/30-Decisions/ADR-001-first",
        "projects/demo/index",
    ]
    assert all(p.last_modified > 0 and p.size > 0 for p in pages)


def test_read(store: Store) -> None:
    kb = store.kb()
    assert asyncio.run(kb.read("projects/demo/nope")) is None
    page = asyncio.run(kb.read("projects/demo/index"))
    assert page is not None and page.text == "# Demo\n"
    listed = {p.path: p.last_modified for p in asyncio.run(kb.list_pages())}
    assert page.last_modified == listed["projects/demo/index"]


def test_create_refuses_an_existing_page(store: Store) -> None:
    kb = store.kb()
    with pytest.raises(KbConflict):
        asyncio.run(kb.create("projects/demo/index", "overwritten?"))
    assert store.text("projects/demo/index") == "# Demo\n"
    stamp = asyncio.run(kb.create(DIGEST, "hello ✓"))
    assert store.text(DIGEST) == "hello ✓"
    page = asyncio.run(kb.read(DIGEST))
    assert page is not None and page.last_modified == stamp


def test_replace_refuses_a_stale_baseline(store: Store) -> None:
    base = store.put_page(DIGEST, "v1")
    store.human_edit(DIGEST, "edited by a human")
    with pytest.raises(KbConflict):
        asyncio.run(store.kb().replace(DIGEST, "v2", base))
    assert store.text(DIGEST) == "edited by a human"


def test_replace_of_a_deleted_page_is_a_conflict(store: Store) -> None:
    base = store.put_page(DIGEST, "v1")
    store.delete_page(DIGEST)
    with pytest.raises(KbConflict, match="deleted"):
        asyncio.run(store.kb().replace(DIGEST, "v2", base))
    assert store.text(DIGEST) is None


def test_replace_returns_the_new_baseline(store: Store) -> None:
    kb = store.kb()
    base = store.put_page(DIGEST, "v1")
    stamp = asyncio.run(kb.replace(DIGEST, "v2 ✓", base))
    assert stamp != base
    assert store.text(DIGEST) == "v2 ✓"
    # The baseline works for the next replace.
    asyncio.run(kb.replace(DIGEST, "v3", stamp))
    assert store.text(DIGEST) == "v3"


def test_read_only_refuses_writes(store: Store) -> None:
    kb = store.kb(writable=False)
    with pytest.raises(KbReadOnly):
        asyncio.run(kb.create(DIGEST, "x"))
    assert store.text(DIGEST) is None


# --- folder only ---------------------------------------------------------------


@pytest.mark.parametrize(
    "path", ["../outside", "projects/../../etc/passwd", "/etc/passwd", "a//b", "a/./b", "a\\b", ""]
)
def test_paths_cannot_leave_the_folder(tmp_path: Path, path: str) -> None:
    root = tmp_path / "kb"
    root.mkdir()
    kb = FolderKb(root)
    with pytest.raises(KbError):
        asyncio.run(kb.read(path))
    with pytest.raises(KbError):
        asyncio.run(kb.create(path, "x"))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["kb"]


def test_a_symlink_out_of_the_folder_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "kb"
    (root / "projects").mkdir(parents=True)
    outside = tmp_path / "secret"
    outside.mkdir()
    (outside / "keys.md").write_text("private")
    os.symlink(outside, root / "projects" / "leak")
    kb = FolderKb(root)
    with pytest.raises(KbError, match="leaves"):
        asyncio.run(kb.read("projects/leak/keys"))
    with pytest.raises(KbError, match="leaves"):
        asyncio.run(kb.create("projects/leak/new", "x"))
    assert [p.path for p in asyncio.run(kb.list_pages())] == []


def test_hidden_folders_and_other_files_are_not_pages(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD.md").write_text("x")
    (tmp_path / "image.png").write_bytes(b"\x89PNG")
    (tmp_path / "index.md").write_text("# Home")
    assert [p.path for p in asyncio.run(FolderKb(tmp_path).list_pages())] == ["index"]


def test_a_missing_folder_or_bad_text_is_a_kb_error(tmp_path: Path) -> None:
    with pytest.raises(KbError, match="does not exist"):
        asyncio.run(FolderKb(tmp_path / "nowhere").list_pages())
    (tmp_path / "latin1.md").write_bytes("café".encode("latin-1"))
    with pytest.raises(KbError, match="UTF-8"):
        asyncio.run(FolderKb(tmp_path).read("latin1"))


def test_no_temporary_files_are_left_behind(tmp_path: Path) -> None:
    store = FolderStore(tmp_path)
    base = store.put_page(DIGEST, "v1")
    asyncio.run(store.kb().replace(DIGEST, "v2", base))
    assert sorted(p.name for p in (tmp_path / "projects/demo/80-Agents").iterdir()) == ["digest.md"]


def test_build_kb_with_a_file_url(database_url: str, tmp_path: Path) -> None:
    url = (tmp_path / "my kb").as_uri()  # spaces become %20
    (tmp_path / "my kb").mkdir()
    reader = build_kb(Settings(database_url=database_url, kb_url=url))
    assert isinstance(reader, ReadOnlyKb) and reader.adapter == "folder"
    both = build_kb(Settings(database_url=database_url, kb_url=url, kb_write_url=url))
    assert both is not None and both.writable
    asyncio.run(both.create("index", "# Home\n"))
    assert (tmp_path / "my kb" / "index.md").read_text() == "# Home\n"


def test_from_url_refuses_remote_hosts() -> None:
    with pytest.raises(ValueError):
        FolderKb.from_url("file://server/share")
    assert FolderKb.from_url("file:///srv/kb").root == Path("/srv/kb").resolve()


def test_poll_and_write_on_a_folder(settings: Settings, tmp_path: Path) -> None:
    """The whole loop on a folder: link, poll, write the digest, detect an edit."""
    store = FolderStore(tmp_path)
    store.put_page("projects/demo/index", "# Demo\n")
    store.put_page(
        "projects/demo/30-Decisions/ADR-001-first", "# ADR-001: First\n\n**Status:** Accepted\n"
    )
    project_id = make_project(settings, "demo")
    now = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)

    async def cycle(db: AsyncSession) -> None:
        project = await db.get_one(Project, project_id)
        project.kb_path = "projects/demo"
        await poller.poll(db, store.kb(), now=now)
        await writer.run(db, store.kb(), now=now, zone=ZoneInfo("UTC"), settings=settings)

    run_db(settings, cycle)
    text = store.text(DIGEST)
    assert text is not None and "generated-by: beacon" in text
    assert "ADR-001" in text

    store.human_edit(DIGEST, "# Mine\n")
    run_db(settings, cycle)
    assert store.text(DIGEST) == "# Mine\n"

    async def state(db: AsyncSession) -> str | None:
        return await db.scalar(select(KbWrite.state).where(KbWrite.path == DIGEST))

    assert run_db(settings, state) == "conflict"
