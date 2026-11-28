"""The KnowledgeBase adapters against the fake SilverBullet ``.fs`` API."""

import asyncio

import httpx2
import pytest
from pydantic import ValidationError

from beacon.config import Settings
from beacon.kb import build_kb
from beacon.kb.base import KbConflict, KbError, KbReadOnly, KnowledgeBase, ReadOnlyKb, SplitKb
from beacon.kb.silverbullet import SilverBulletKb
from tests.fakes.fake_kb import BASE_URL, FakeKb


@pytest.fixture
def fake() -> FakeKb:
    fake = FakeKb()
    fake.put_page("projects/demo/index", "# Demo\n")
    fake.put_page("projects/demo/30-Decisions/ADR-001-first", "---\nstatus: accepted\n---\n")
    return fake


def test_listing_needs_the_sync_header(fake: FakeKb) -> None:
    pages = asyncio.run(fake.kb().list_pages())
    assert sorted(p.path for p in pages) == [
        "projects/demo/30-Decisions/ADR-001-first",
        "projects/demo/index",
    ]
    assert all(p.last_modified > 0 and p.size > 0 for p in pages)


def test_a_307_listing_is_a_clear_error(fake: FakeKb) -> None:
    # Without the header the fake redirects, as SilverBullet does. Here the
    # adapter is pointed at the wrong base, which answers the same way.
    async def redirecting(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(307, headers={"Location": "/"})

    kb = SilverBulletKb(BASE_URL, transport=httpx2.MockTransport(redirecting))
    with pytest.raises(KbError, match="307"):
        asyncio.run(kb.list_pages())


def test_unreachable_kb_is_a_kb_error() -> None:
    async def down(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused")

    kb = SilverBulletKb(BASE_URL, transport=httpx2.MockTransport(down))
    with pytest.raises(KbError, match="ConnectError"):
        asyncio.run(kb.list_pages())
    with pytest.raises(KbError):
        asyncio.run(kb.read("x"))


def test_read_missing_is_none(fake: FakeKb) -> None:
    assert asyncio.run(fake.kb().read("projects/demo/nope")) is None
    page = asyncio.run(fake.kb().read("projects/demo/index"))
    assert page is not None
    assert page.text == "# Demo\n"
    assert page.last_modified == fake.pages["projects/demo/index"].last_modified


def test_create_refuses_an_existing_page(fake: FakeKb) -> None:
    kb = fake.kb()
    with pytest.raises(KbConflict, match="exists"):
        asyncio.run(kb.create("projects/demo/index", "overwritten?"))
    assert fake.text("projects/demo/index") == "# Demo\n"
    stamp = asyncio.run(kb.create("projects/demo/80-Agents/digest", "hello"))
    assert stamp == fake.pages["projects/demo/80-Agents/digest"].last_modified
    assert fake.text("projects/demo/80-Agents/digest") == "hello"


def test_replace_refuses_a_stale_baseline(fake: FakeKb) -> None:
    kb = fake.kb()
    base = fake.put_page("projects/demo/80-Agents/digest", "v1")
    fake.human_edit("projects/demo/80-Agents/digest", "edited by a human")
    with pytest.raises(KbConflict, match="edited outside"):
        asyncio.run(kb.replace("projects/demo/80-Agents/digest", "v2", base))
    assert fake.text("projects/demo/80-Agents/digest") == "edited by a human"


def test_replace_of_a_deleted_page_is_a_conflict(fake: FakeKb) -> None:
    base = fake.put_page("projects/demo/80-Agents/digest", "v1")
    fake.delete_page("projects/demo/80-Agents/digest")
    with pytest.raises(KbConflict, match="deleted"):
        asyncio.run(fake.kb().replace("projects/demo/80-Agents/digest", "v2", base))
    assert "projects/demo/80-Agents/digest" not in fake.pages


def test_read_back_mismatch_raises(fake: FakeKb) -> None:
    """A human who writes between our PUT and our read-back is caught."""
    base = fake.put_page("projects/demo/80-Agents/digest", "v1")
    fake.after_put = lambda path: fake.human_edit(path, "the human was faster")
    with pytest.raises(KbConflict, match="read-back"):
        asyncio.run(fake.kb().replace("projects/demo/80-Agents/digest", "v2", base))


def test_replace_returns_the_new_baseline(fake: FakeKb) -> None:
    base = fake.put_page("projects/demo/80-Agents/digest", "v1")
    stamp = asyncio.run(fake.kb().replace("projects/demo/80-Agents/digest", "v2 ✓", base))
    assert stamp != base
    assert stamp == fake.pages["projects/demo/80-Agents/digest"].last_modified
    assert fake.text("projects/demo/80-Agents/digest") == "v2 ✓"


def test_read_only_wrapper_refuses_writes(fake: FakeKb) -> None:
    kb = fake.kb(writable=False)
    with pytest.raises(KbReadOnly):
        asyncio.run(kb.create("projects/demo/80-Agents/digest", "x"))
    with pytest.raises(KbReadOnly):
        asyncio.run(kb.replace("projects/demo/index", "x", 1))
    assert fake.puts == []


def test_build_kb_is_off_without_a_url(database_url: str) -> None:
    assert build_kb(Settings(database_url=database_url)) is None
    # A write URL alone does not turn the KB on.
    assert build_kb(Settings(database_url=database_url, kb_write_url=BASE_URL)) is None


def test_build_kb_read_only_and_writable(database_url: str) -> None:
    kb: KnowledgeBase | None = build_kb(Settings(database_url=database_url, kb_url=BASE_URL))
    assert isinstance(kb, ReadOnlyKb)
    assert not kb.writable
    kb = build_kb(Settings(database_url=database_url, kb_url=BASE_URL, kb_write_url=BASE_URL))
    assert isinstance(kb, SplitKb)
    assert kb.writable


@pytest.mark.parametrize("url", ["ftp://kb.example/.fs", "kb.example:3000", "javascript:x"])
def test_kb_urls_must_be_http_or_file(database_url: str, url: str) -> None:
    with pytest.raises(ValidationError):
        Settings(database_url=database_url, kb_url=url)


def test_blank_kb_settings_are_unset(database_url: str) -> None:
    settings = Settings(database_url=database_url, kb_url="  ", kb_search_token="  ")
    assert settings.kb_url is None
    assert settings.kb_search_token is None
    assert not settings.kb_enabled
    trimmed = Settings(database_url=database_url, kb_url="http://kb.example:3000/.fs/")
    assert trimmed.kb_url == "http://kb.example:3000/.fs"
