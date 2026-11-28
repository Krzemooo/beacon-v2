"""The ``KnowledgeBase`` interface every KB adapter implements.

Four operations, nothing else, so a new backend (a SilverBullet server, a
folder of markdown files) is a small class:

* ``list_pages()``: every page with its ``last_modified`` (milliseconds, as
  the KB reports them; compared for equality only, never ordered) and size;
* ``read(path)``: one page, or None when it does not exist;
* ``create(path, text)``: write a page that must not exist yet;
* ``replace(path, text, expect_last_modified)``: overwrite a page only if
  it still has the ``last_modified`` the caller saw.

Both writes read the page back afterwards and compare the bytes: a KB with no
locking (SilverBullet has no ETag or If-Match) can only detect a human edit
that landed between our check and our write that way. Both return the
``last_modified`` read back, which the caller records as its new baseline.

A page path is the KB's name without ``.md``: ``projects/demo/index``.

``KnowledgeBase`` is a ``typing.Protocol``: a class "is" a KnowledgeBase when
it has these attributes and methods, without inheriting from anything. mypy
checks that structurally wherever one is expected.
"""

from dataclasses import dataclass
from typing import Protocol


# frozen=True: a value object. Nothing downstream can change a listing
# entry it was handed, and instances can be compared and hashed.
@dataclass(frozen=True)
class PageMeta:
    """One entry of the listing."""

    path: str
    last_modified: int
    size: int


@dataclass(frozen=True)
class Page:
    text: str
    last_modified: int


class KbError(Exception):
    """The KB could not be reached, or answered something unexpected."""


class KbConflict(KbError):
    """The page is not in the state the caller expected: it exists (create),
    it changed or vanished (replace), or someone wrote between our write and
    the read-back. Never retried blindly: a human decides."""


class KbReadOnly(KbError):
    """A write was attempted while ``BEACON_KB_WRITE_URL`` is unset."""


class KnowledgeBase(Protocol):
    # "silverbullet" or "folder"; shown in the panel.
    adapter: str
    # False: create/replace raise KbReadOnly.
    writable: bool

    async def list_pages(self) -> list[PageMeta]: ...

    async def read(self, path: str) -> Page | None: ...

    async def create(self, path: str, text: str) -> int: ...

    async def replace(self, path: str, text: str, expect_last_modified: int) -> int: ...


READ_ONLY = "KB writes are off (BEACON_KB_WRITE_URL is not set)"


class ReadOnlyKb:
    """Wraps an adapter so every write raises ``KbReadOnly``: what Beacon
    uses when only ``BEACON_KB_URL`` is set."""

    writable = False

    def __init__(self, inner: KnowledgeBase) -> None:
        self.inner = inner
        self.adapter = inner.adapter

    async def list_pages(self) -> list[PageMeta]:
        return await self.inner.list_pages()

    async def read(self, path: str) -> Page | None:
        return await self.inner.read(path)

    async def create(self, path: str, text: str) -> int:
        raise KbReadOnly(READ_ONLY)

    async def replace(self, path: str, text: str, expect_last_modified: int) -> int:
        raise KbReadOnly(READ_ONLY)


class SplitKb:
    """Lists through one adapter and reads and writes pages through another
    (``BEACON_KB_URL`` and ``BEACON_KB_WRITE_URL``, normally the same
    server)."""

    writable = True

    def __init__(self, reader: KnowledgeBase, writer: KnowledgeBase) -> None:
        self.reader = reader
        self.writer = writer
        self.adapter = reader.adapter

    async def list_pages(self) -> list[PageMeta]:
        return await self.reader.list_pages()

    async def read(self, path: str) -> Page | None:
        # The write guard compares what it reads with what it wrote, so a
        # page read must see the place the writes go to.
        return await self.writer.read(path)

    async def create(self, path: str, text: str) -> int:
        return await self.writer.create(path, text)

    async def replace(self, path: str, text: str, expect_last_modified: int) -> int:
        return await self.writer.replace(path, text, expect_last_modified)
