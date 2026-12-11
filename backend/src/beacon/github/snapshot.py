"""A repository's code at one commit, read from GitHub's tarball.

The model review reads each changed file with the code around it: the whole
file, its tests, the files that use it. That code comes from here: one
archive download per commit, read **in memory** (never extracted to disk) into
``{repo-relative path: text}``.

The archive is untrusted input, so reading it is defensive: only regular files
under GitHub's one top-level directory, no ``..``, absolute or odd paths, no
links or devices, no binary, huge, vendored or generated files, caps on what
is kept, and a cap on how much the archive may decompress to (a small gzip can
unpack to gigabytes).
"""

import asyncio
import gzip
import io
import tarfile
import zlib
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final
from weakref import WeakKeyDictionary

from beacon.github.client import GitHubClient, GitHubError

MAX_FILE_BYTES: Final = 512 * 1024
MAX_PATH_CHARS: Final = 400
# Git's own test for "binary": a NUL byte near the start.
BINARY_SNIFF_BYTES: Final = 8 * 1024
# Not Final: tests lower them.
MAX_KEPT_FILES = 20_000
MAX_KEPT_TEXT_BYTES = 64 * 1024 * 1024
MAX_UNPACKED_BYTES = 512 * 1024 * 1024
# Each unit job of a review run needs the same commit, one after another.
CACHED_SNAPSHOTS: Final = 2

# Directories of code nobody reviews: dependencies, build output, git's own.
_SKIPPED_DIRS: Final = frozenset({"node_modules", "vendor", "dist", "build", ".git"})
_SKIPPED_NAMES: Final = frozenset({"package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml"})
_SKIPPED_SUFFIXES: Final = (".lock", ".min.js", ".min.css")


@dataclass(frozen=True, slots=True)
class RepoSnapshot:
    repo: str
    sha: str
    # Repository-relative POSIX path -> the file's UTF-8 text.
    files: Mapping[str, str]
    # Entries of the archive (other than directories) that were not kept.
    skipped: int


def read_snapshot(repo: str, sha: str, tar_gz: bytes) -> RepoSnapshot:
    """The text files of GitHub's tarball ``tar_gz``, read in memory.

    CPU-bound (decompression): async code runs it in a thread.

    Raises:
        GitHubError: the archive is not a readable tar.gz, or it unpacks to
            more than ``MAX_UNPACKED_BYTES``.
    """
    stream = _CappedReader(gzip.GzipFile(fileobj=io.BytesIO(tar_gz)), MAX_UNPACKED_BYTES)
    try:
        # "r|": a stream, read front to back once, so every byte the archive
        # unpacks to passes through the cap (skipped members' too).
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            files, skipped = _read_members(archive)
    # BadGzipFile is an OSError; a cut-off gzip is an EOFError.
    except (tarfile.TarError, OSError, EOFError, zlib.error):
        raise GitHubError("the repository archive from GitHub is not a readable tar.gz") from None
    return RepoSnapshot(repo=repo, sha=sha, files=files, skipped=skipped)


def _read_members(archive: tarfile.TarFile) -> tuple[dict[str, str], int]:
    files: dict[str, str] = {}
    skipped = 0
    kept_bytes = 0
    top: str | None = None
    for member in archive:
        # GitHub puts everything under one directory: the first entry's.
        top = top if top is not None else member.name.partition("/")[0]
        if member.isdir():
            continue
        path = _repo_path(member.name, top)
        too_many = len(files) >= MAX_KEPT_FILES or kept_bytes + member.size > MAX_KEPT_TEXT_BYTES
        if (
            path is None
            or not member.isreg()  # no symlinks, hardlinks, devices or fifos
            or _is_generated(path)
            or member.size > MAX_FILE_BYTES
            or too_many
        ):
            skipped += 1
            continue
        text = _text(_member_bytes(archive, member))
        if text is None:
            skipped += 1
            continue
        files[path] = text
        kept_bytes += member.size
    return files, skipped


def _repo_path(name: str, top: str) -> str | None:
    """``name`` without GitHub's top-level directory, or None when it is not
    a plain relative path under it."""
    parts = name.split("/")
    if (
        len(parts) < 2
        or parts[0] != top
        or any(part in {"", ".", ".."} for part in parts)
        # No NUL, line breaks or other control characters: paths are shown
        # to the model, where a newline could forge a section header.
        or not name.isprintable()
    ):
        return None
    path = "/".join(parts[1:])
    return path if len(path) <= MAX_PATH_CHARS else None


def _is_generated(path: str) -> bool:
    *dirs, name = path.split("/")
    return (
        any(part in _SKIPPED_DIRS for part in dirs)
        or name in _SKIPPED_NAMES
        or name.endswith(_SKIPPED_SUFFIXES)
    )


def _member_bytes(archive: tarfile.TarFile, member: tarfile.TarInfo) -> bytes:
    data = archive.extractfile(member)
    # extractfile gives None only for non-regular members, already skipped.
    return data.read() if data is not None else b""


def _text(data: bytes) -> str | None:
    """``data`` as text, or None for a binary file."""
    if b"\0" in data[:BINARY_SNIFF_BYTES]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


class _CappedReader(io.RawIOBase):
    """A read-only stream that refuses to give more than ``limit`` bytes in
    total: the decompression-bomb guard around the gzip stream."""

    def __init__(self, inner: gzip.GzipFile, limit: int) -> None:
        super().__init__()
        self._inner = inner
        self._limit = limit
        self._total = 0

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1, /) -> bytes:
        data = self._inner.read(size)
        self._total += len(data)
        if self._total > self._limit:
            raise GitHubError(
                f"the repository archive unpacks to more than {self._limit // (1024 * 1024)} MiB"
            )
        return data


# The worker's one client keeps its last few snapshots. Keyed weakly by the
# client, so a client that is gone (a test's) takes its snapshots with it.
_recent: WeakKeyDictionary[GitHubClient, OrderedDict[tuple[str, str], RepoSnapshot]] = (
    WeakKeyDictionary()
)


async def snapshot(client: GitHubClient, repo: str, sha: str) -> RepoSnapshot:
    """``repo`` at commit ``sha``, downloaded once for the last
    ``CACHED_SNAPSHOTS`` commits asked of ``client``.

    Raises:
        GitHubError: see ``GitHubClient.tarball`` and ``read_snapshot``.
    """
    recent = _recent.setdefault(client, OrderedDict())
    key = (repo, sha)
    if (found := recent.get(key)) is not None:
        recent.move_to_end(key)
        return found
    tar_gz = await client.tarball(repo, sha)
    found = await asyncio.to_thread(read_snapshot, repo, sha, tar_gz)
    recent[key] = found
    while len(recent) > CACHED_SNAPSHOTS:
        recent.popitem(last=False)  # the least recently used
    return found
