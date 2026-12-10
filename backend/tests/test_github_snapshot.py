"""A repository's code at one commit: GitHub's tarball, downloaded and read in memory."""

import asyncio
import gzip
import io
import random
import tarfile
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from beacon.config import Settings
from beacon.github import client as github_client
from beacon.github import snapshot as github_snapshot
from beacon.github.client import GitHubClient, GitHubError, GitHubUnavailable
from beacon.github.snapshot import RepoSnapshot, read_snapshot, snapshot
from tests.fakes.github_server import (
    CODELOAD_HOST,
    DOWNLOAD_TOKEN,
    FakeGitHub,
    github_settings,
    make_key_pair,
)

REPO = "github.com/acme/widgets"
SLUG = "acme/widgets"
SHA = "0123456789abcdef0123456789abcdef01234567"
# GitHub's archives hold everything under "<owner>-<repo>-<short sha>/".
TOP = "acme-widgets-0123456"
KEEP = (f"{TOP}/keep.py", b"import os\n")


@pytest.fixture
def key_pair() -> tuple[bytes, bytes]:
    return make_key_pair()


@pytest.fixture
def gh_settings(tmp_path: Path, key_pair: tuple[bytes, bytes]) -> Settings:
    key_file = tmp_path / "app.pem"
    key_file.write_bytes(key_pair[0])
    return github_settings(Settings(), key_file)


@pytest.fixture
def fake(key_pair: tuple[bytes, bytes]) -> FakeGitHub:
    fake = FakeGitHub(public_key=key_pair[1])
    fake.repo(SLUG)
    return fake


def run[T](settings: Settings, fake: FakeGitHub, fn: Callable[[GitHubClient], Awaitable[T]]) -> T:
    """``fn`` with a client that talks to the fake, closed afterwards."""

    async def go() -> T:
        client = GitHubClient(settings, transport=fake.transport())
        try:
            return await fn(client)
        finally:
            await client.close()

    return asyncio.run(go())


def entry(
    name: str, data: bytes = b"", *, kind: bytes = tarfile.REGTYPE, link: str = ""
) -> tuple[tarfile.TarInfo, bytes]:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = link
    info.size = len(data) if kind == tarfile.REGTYPE else 0
    return info, data


def archive(*entries: tuple[str, bytes] | tuple[tarfile.TarInfo, bytes]) -> bytes:
    """A gzip'd tar shaped like GitHub's: a global header naming the commit,
    then the top-level directory, then ``entries``."""
    raw = io.BytesIO()
    with tarfile.open(
        fileobj=raw, mode="w", format=tarfile.PAX_FORMAT, pax_headers={"comment": SHA}
    ) as tar:
        tar.addfile(entry(f"{TOP}/", kind=tarfile.DIRTYPE)[0])
        for name_or_info, data in entries:
            info, data = (
                entry(name_or_info, data) if isinstance(name_or_info, str) else (name_or_info, data)
            )
            tar.addfile(info, io.BytesIO(data) if info.isreg() else None)
    return gzip.compress(raw.getvalue())


# --- downloading the tarball ---------------------------------------------------------


def test_the_archive_comes_from_the_download_host_without_the_token(
    gh_settings: Settings, fake: FakeGitHub
) -> None:
    fake.repo(SLUG).tarballs[SHA] = archive(KEEP)

    body = run(gh_settings, fake, lambda c: c.tarball(REPO, SHA))

    assert body == fake.repo(SLUG).tarballs[SHA]
    (api,) = fake.api_requests()
    assert (api.path, api.authorization) == (f"/repos/{SLUG}/tarball/{SHA}", "Bearer ghs_fake0001")
    (download,) = fake.download_requests()
    assert (download.path, download.query, download.authorization) == (
        f"/{SLUG}/legacy.tar.gz/{SHA}",
        {"token": DOWNLOAD_TOKEN},
        None,
    )


@pytest.mark.parametrize(
    "location",
    [
        "https://elsewhere.test/acme/widgets/legacy.tar.gz",
        f"http://{CODELOAD_HOST}/acme/widgets/legacy.tar.gz",
        f"https://{CODELOAD_HOST}.elsewhere.test/acme/widgets/legacy.tar.gz",
        f"https://{CODELOAD_HOST}:8443/acme/widgets/legacy.tar.gz",
        f"https://user:pw@{CODELOAD_HOST}/acme/widgets/legacy.tar.gz",
        f"https://{CODELOAD_HOST}\\@elsewhere.test/acme/widgets/legacy.tar.gz",
        "/acme/widgets/legacy.tar.gz",
        "",
    ],
    ids=[
        "other-host",
        "plain-http",
        "lookalike-host",
        "other-port",
        "credentials",
        "parser-trick",
        "relative",
        "empty",
    ],
)
def test_a_redirect_anywhere_else_is_refused_and_not_followed(
    gh_settings: Settings, fake: FakeGitHub, location: str
) -> None:
    fake.scripted.append((302, {}, {"location": location}))

    with pytest.raises(GitHubError, match="redirect") as caught:
        run(gh_settings, fake, lambda c: c.tarball(REPO, SHA))

    assert "elsewhere" not in caught.value.message
    assert [r.path for r in fake.api_requests()] == [f"/repos/{SLUG}/tarball/{SHA}"]
    assert fake.download_requests() == []


def test_only_one_redirect_is_followed(gh_settings: Settings, fake: FakeGitHub) -> None:
    again = f"https://{CODELOAD_HOST}/acme/widgets/legacy.tar.gz/{SHA}"
    fake.scripted.extend([(302, {}, {"location": again}), (302, {}, {"location": again})])

    with pytest.raises(GitHubError, match="redirect"):
        run(gh_settings, fake, lambda c: c.tarball(REPO, SHA))

    assert len(fake.download_requests()) == 1


def test_a_redirect_back_to_the_api_host_keeps_the_token(
    gh_settings: Settings, fake: FakeGitHub
) -> None:
    # GitHub Enterprise serves archives from its own host: the token is
    # needed there and goes nowhere new.
    fake.scripted.extend(
        [
            (302, {}, {"location": f"https://api.github.com/repos/{SLUG}/pulls"}),
            (200, "archive", {}),
        ]
    )

    body = run(gh_settings, fake, lambda c: c.tarball(REPO, SHA))

    assert body == b'"archive"'
    assert [r.authorization for r in fake.api_requests()] == ["Bearer ghs_fake0001"] * 2


def test_an_archive_over_the_cap_is_refused(
    gh_settings: Settings, fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github_client, "MAX_TARBALL_BYTES", 1024)
    fake.repo(SLUG).tarballs[SHA] = archive((f"{TOP}/noise.bin", random.Random(0).randbytes(4096)))

    with pytest.raises(GitHubError, match="too large"):
        run(gh_settings, fake, lambda c: c.tarball(REPO, SHA))


def test_a_download_that_takes_too_long_is_given_up(
    gh_settings: Settings, fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github_client, "TARBALL_TIMEOUT_SECONDS", 0.05)
    fake.repo(SLUG).tarballs[SHA] = archive(KEEP)
    fake.download_delay_seconds = 2.0

    with pytest.raises(GitHubUnavailable, match="in time"):
        run(gh_settings, fake, lambda c: c.tarball(REPO, SHA))


def test_an_unknown_commit_is_a_404(gh_settings: Settings, fake: FakeGitHub) -> None:
    with pytest.raises(GitHubError) as caught:
        run(gh_settings, fake, lambda c: c.tarball(REPO, SHA))

    assert caught.value.status == 404
    assert fake.download_requests() == []


@pytest.mark.parametrize(
    "sha",
    ["abc123", SHA.upper(), SHA + "0", "../" + SHA[3:], SHA[:39] + "\n", "main"],
    ids=["short", "uppercase", "long", "path", "newline", "branch"],
)
def test_anything_but_a_commit_id_is_refused_before_a_request(
    gh_settings: Settings, fake: FakeGitHub, sha: str
) -> None:
    with pytest.raises(GitHubError, match="commit id"):
        run(gh_settings, fake, lambda c: c.tarball(REPO, sha))

    assert fake.requests == []


# --- reading the archive -------------------------------------------------------------


def test_text_files_are_kept_under_their_repository_paths() -> None:
    tar_gz = archive(
        KEEP,
        entry(f"{TOP}/src/", kind=tarfile.DIRTYPE),
        (f"{TOP}/src/build.py", b"def build() -> None: ...\n"),
        (f"{TOP}/docs/vendor.md", "# Vendors — ünïcode\n".encode()),
    )

    found = read_snapshot(REPO, SHA, tar_gz)

    assert found == RepoSnapshot(
        repo=REPO,
        sha=SHA,
        files={
            "keep.py": "import os\n",
            "src/build.py": "def build() -> None: ...\n",
            "docs/vendor.md": "# Vendors — ünïcode\n",
        },
        skipped=0,
    )


@pytest.mark.parametrize(
    "excluded",
    [
        entry(f"{TOP}/../escape.py", b"x = 1\n"),
        entry("/etc/passwd", b"root\n"),
        entry("other-top/x.py", b"x = 1\n"),
        entry(f"{TOP}/a/./x.py", b"x = 1\n"),
        entry(f"{TOP}/" + "d/" * 200 + "x.py", b"x = 1\n"),
        entry(f"{TOP}/x\n=== diff: y ===.py", b"x = 1\n"),
        entry(f"{TOP}/link.py", kind=tarfile.SYMTYPE, link="/etc/passwd"),
        entry(f"{TOP}/hard.py", kind=tarfile.LNKTYPE, link=f"{TOP}/keep.py"),
        entry(f"{TOP}/tty", kind=tarfile.CHRTYPE),
        entry(f"{TOP}/pipe", kind=tarfile.FIFOTYPE),
        entry(f"{TOP}/logo.png", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"),
        entry(f"{TOP}/latin1.txt", b"caf\xe9\n"),
        entry(f"{TOP}/big.sql", b"-- x\n" * (512 * 1024 // 5 + 1)),
        entry(f"{TOP}/web/node_modules/left-pad/index.js", b"module.exports = 1\n"),
        entry(f"{TOP}/vendor/lib.go", b"package lib\n"),
        entry(f"{TOP}/dist/app.js", b"var a = 1\n"),
        entry(f"{TOP}/build/out.txt", b"out\n"),
        entry(f"{TOP}/.git/config", b"[core]\n"),
        entry(f"{TOP}/uv.lock", b"version = 1\n"),
        entry(f"{TOP}/web/package-lock.json", b"{}\n"),
        entry(f"{TOP}/web/app.min.js", b"var a=1\n"),
    ],
    ids=[
        "parent-dir",
        "absolute",
        "outside-top",
        "dot-segment",
        "long-path",
        "control-char",
        "symlink",
        "hardlink",
        "device",
        "fifo",
        "binary",
        "not-utf8",
        "oversized",
        "node_modules",
        "vendor",
        "dist",
        "build",
        "git",
        "lock",
        "package-lock",
        "minified",
    ],
)
def test_unsafe_binary_big_and_generated_files_are_excluded(
    excluded: tuple[tarfile.TarInfo, bytes],
) -> None:
    found = read_snapshot(REPO, SHA, archive(KEEP, excluded))

    assert dict(found.files) == {"keep.py": "import os\n"}
    assert found.skipped == 1


def test_files_past_the_count_cap_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github_snapshot, "MAX_KEPT_FILES", 2)
    tar_gz = archive((f"{TOP}/a.py", b"a\n"), (f"{TOP}/b.py", b"b\n"), (f"{TOP}/c.py", b"c\n"))

    found = read_snapshot(REPO, SHA, tar_gz)

    assert (sorted(found.files), found.skipped) == (["a.py", "b.py"], 1)


def test_text_past_the_size_cap_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github_snapshot, "MAX_KEPT_TEXT_BYTES", 10)
    tar_gz = archive((f"{TOP}/a.py", b"aaaaa\n"), (f"{TOP}/b.py", b"bbbbb\n"))

    found = read_snapshot(REPO, SHA, tar_gz)

    assert (sorted(found.files), found.skipped) == (["a.py"], 1)


def test_an_archive_that_unpacks_past_the_cap_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Skipped data counts too: it is decompressed all the same.
    monkeypatch.setattr(github_snapshot, "MAX_UNPACKED_BYTES", 64 * 1024)
    tar_gz = archive((f"{TOP}/node_modules/zeros.js", bytes(1024 * 1024)))

    with pytest.raises(GitHubError, match="unpacks"):
        read_snapshot(REPO, SHA, tar_gz)


@pytest.mark.parametrize(
    "tar_gz",
    [b"", b"not a tarball", gzip.compress(b"not a tar"), archive(KEEP)[:-30]],
    ids=["empty", "not-gzip", "not-tar", "truncated"],
)
def test_an_unreadable_archive_is_a_github_error(tar_gz: bytes) -> None:
    with pytest.raises(GitHubError, match="not a readable"):
        read_snapshot(REPO, SHA, tar_gz)


# --- the cache -----------------------------------------------------------------------


def test_the_last_two_commits_are_downloaded_once(gh_settings: Settings, fake: FakeGitHub) -> None:
    first, second, third = (f"{n:040x}" for n in (1, 2, 3))
    for sha in (first, second, third):
        fake.repo(SLUG).tarballs[sha] = archive((f"{TOP}/{sha[-1]}.py", b"x\n"))

    async def reads(client: GitHubClient) -> list[RepoSnapshot]:
        return [await snapshot(client, REPO, sha) for sha in (first, second, first, third, second)]

    found = run(gh_settings, fake, reads)

    assert [list(s.files) for s in found] == [["1.py"], ["2.py"], ["1.py"], ["3.py"], ["2.py"]]
    downloaded = [r.path.rsplit("/", 1)[1] for r in fake.download_requests()]
    assert downloaded == [first, second, third, second]
