"""A folder of markdown files as a knowledge base (``BEACON_KB_URL=file:///...``).

For a KB that is just a directory (an Obsidian vault, a git checkout of
notes, a SilverBullet space mounted into Beacon's container). Page
``projects/demo/index`` is the file ``<root>/projects/demo/index.md``.

The same contract as the SilverBullet adapter:

* ``last_modified`` is the file's modification time in **nanoseconds**
  (``st_mtime_ns``). The interface only ever compares it for equality, and
  nanoseconds make two writes in the same millisecond still differ.
* ``create`` opens the file with mode ``"x"`` (exclusive): the operating
  system refuses if the file appeared meanwhile, which is a real
  check-and-create in one step, unlike over HTTP.
* ``replace`` writes a temporary file next to the page and moves it over
  the page with ``os.replace``, so a reader never sees half a page.
* Both read the page back and compare, like the HTTP adapter.

**Path safety.** A page path comes from the KB listing or from a project's
``kb_path``; either way it must stay inside the root. ``..`` segments,
absolute paths and symlinks that lead outside are refused.

File I/O blocks, so every operation runs in a worker thread
(``asyncio.to_thread``) and the event loop keeps serving requests.
"""

import asyncio
import os
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlparse

from beacon.kb.base import KbConflict, KbError, Page, PageMeta

MAX_PAGE_BYTES = 2 * 1024 * 1024
SUFFIX = ".md"


class FolderKb:
    adapter = "folder"
    writable = True

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    @classmethod
    def from_url(cls, url: str) -> "FolderKb":
        """``file:///srv/kb`` -> the folder ``/srv/kb`` (percent-escapes decoded)."""
        parsed = urlparse(url)
        if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
            raise ValueError(f"not a local file:/// URL: {url!r}")
        return cls(Path(unquote(parsed.path)))

    # --- paths -------------------------------------------------------------------

    def _file(self, path: str) -> Path:
        """The file for page ``path``; KbError if it would leave the root."""
        parts = path.split("/")
        if (
            not path
            or path.startswith("/")
            or "\\" in path
            or "\x00" in path
            or any(part in ("", ".", "..") for part in parts)
        ):
            raise KbError(f"refused page path {path!r}")
        target = self.root.joinpath(*parts[:-1], parts[-1] + SUFFIX)
        # resolve() follows symlinks: a link pointing out of the root is
        # caught here even though the name itself looked harmless.
        if not target.resolve().is_relative_to(self.root):
            raise KbError(f"page path {path!r} leaves the KB folder")
        return target

    def _check_root(self) -> None:
        if not self.root.is_dir():
            raise KbError(f"the KB folder {self.root} does not exist")

    # --- the four operations (blocking versions) ---------------------------------

    def _list(self) -> list[PageMeta]:
        self._check_root()
        pages = []
        for file in self.root.rglob(f"*{SUFFIX}"):
            relative = file.relative_to(self.root)
            # Hidden folders (.git, .obsidian, .trash) are not pages.
            if any(part.startswith(".") for part in relative.parts):
                continue
            if not file.is_file() or not file.resolve().is_relative_to(self.root):
                continue
            stat = file.stat()
            path = relative.as_posix()[: -len(SUFFIX)]
            pages.append(PageMeta(path=path, last_modified=stat.st_mtime_ns, size=stat.st_size))
        return pages

    def _read(self, path: str) -> Page | None:
        self._check_root()
        file = self._file(path)
        try:
            stat = file.stat()
            if stat.st_size > MAX_PAGE_BYTES:
                raise KbError(f"{path} is larger than {MAX_PAGE_BYTES} bytes")
            data = file.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise KbError(f"could not read {path}: {exc.__class__.__name__}") from None
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise KbError(f"{path} is not UTF-8 text") from None
        return Page(text=text, last_modified=stat.st_mtime_ns)

    def _read_back(self, path: str, text: str) -> int:
        page = self._read(path)
        if page is None or page.text != text:
            raise KbConflict(f"{path} changed while Beacon was writing it")
        return page.last_modified

    def _create(self, path: str, text: str) -> int:
        self._check_root()
        file = self._file(path)
        file.parent.mkdir(parents=True, exist_ok=True)
        try:
            # "x": create, and fail if the file already exists.
            with file.open("x", encoding="utf-8", newline="") as handle:
                handle.write(text)
        except FileExistsError:
            raise KbConflict(f"{path} already exists") from None
        except OSError as exc:
            raise KbError(f"could not create {path}: {exc.__class__.__name__}") from None
        return self._read_back(path, text)

    def _replace(self, path: str, text: str, expect_last_modified: int) -> int:
        self._check_root()
        file = self._file(path)
        try:
            current = file.stat().st_mtime_ns
        except FileNotFoundError:
            raise KbConflict(f"{path} was deleted") from None
        if current != expect_last_modified:
            raise KbConflict(f"{path} changed since Beacon read it")
        try:
            # delete=False: os.replace moves the file, so it must survive
            # the `with` block. On any failure the temporary file is removed.
            with tempfile.NamedTemporaryFile(
                "w", encoding="utf-8", newline="", dir=file.parent, delete=False, suffix=".tmp"
            ) as handle:
                handle.write(text)
                temporary = Path(handle.name)
            try:
                os.replace(temporary, file)
            except OSError:
                temporary.unlink(missing_ok=True)
                raise
        except OSError as exc:
            raise KbError(f"could not write {path}: {exc.__class__.__name__}") from None
        return self._read_back(path, text)

    # --- the async interface -------------------------------------------------------

    async def list_pages(self) -> list[PageMeta]:
        return await asyncio.to_thread(self._list)

    async def read(self, path: str) -> Page | None:
        return await asyncio.to_thread(self._read, path)

    async def create(self, path: str, text: str) -> int:
        return await asyncio.to_thread(self._create, path, text)

    async def replace(self, path: str, text: str, expect_last_modified: int) -> int:
        return await asyncio.to_thread(self._replace, path, text, expect_last_modified)
