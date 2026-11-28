"""A folder KB for tests, with the same helpers as ``FakeKb`` (``put_page``,
``human_edit``, ``delete_page``, ``text``, ``kb()``), so the adapter
contract tests run unchanged against both adapters."""

import os
import time
from pathlib import Path

from beacon.kb.base import KnowledgeBase, ReadOnlyKb
from beacon.kb.folder import FolderKb


class FolderStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._clock = time.time_ns()

    def _file(self, path: str) -> Path:
        return self.root / f"{path}.md"

    def put_page(self, path: str, text: str) -> int:
        """Write a page as a human would; returns its new mtime (ns).

        The mtime is set explicitly and always moves forward, so two edits
        in quick succession never share a timestamp on a coarse clock."""
        file = self._file(path)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        self._clock = max(self._clock + 1_000_000, time.time_ns())
        os.utime(file, ns=(self._clock, self._clock))
        return self._clock

    human_edit = put_page

    def delete_page(self, path: str) -> None:
        self._file(path).unlink(missing_ok=True)

    def text(self, path: str) -> str | None:
        file = self._file(path)
        return file.read_text(encoding="utf-8") if file.exists() else None

    def kb(self, *, writable: bool = True) -> KnowledgeBase:
        folder = FolderKb(self.root)
        return folder if writable else ReadOnlyKb(folder)
