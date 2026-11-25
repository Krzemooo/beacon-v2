"""Git remote normalisation (domain/remotes.py)."""

import pytest

from beacon.domain.remotes import normalize_remote


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("git@github.com:Owner/Repo.git", "github.com/owner/repo"),
        ("git@github.com:owner/repo", "github.com/owner/repo"),
        ("https://github.com/Owner/Repo.git", "github.com/owner/repo"),
        ("https://github.com/Owner/Repo/", "github.com/owner/repo"),
        ("https://github.com/Owner/Repo.git/", "github.com/owner/repo"),
        ("ssh://git@github.com/Owner/Repo.git", "github.com/owner/repo"),
        ("ssh://git@github.com:22/Owner/Repo.git", "github.com/owner/repo"),
        (
            "git+ssh://git@gitlab.example.org/group/sub/proj.git",
            "gitlab.example.org/group/sub/proj",
        ),
        ("http://forge.example:3000/me/thing", "forge.example/me/thing"),
        ("  https://GitHub.com/Owner/Repo  ", "github.com/owner/repo"),
        ("github.com:owner/repo", "github.com/owner/repo"),
        # The normalised form itself (what the panel shows and sends back).
        ("github.com/owner/repo", "github.com/owner/repo"),
        ("GitHub.com/Owner/Repo.git", "github.com/owner/repo"),
    ],
)
def test_spellings_of_one_repository(url: str, expected: str) -> None:
    assert normalize_remote(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://user:ghp_SECRET123@github.com/Owner/Repo.git",
        "https://ghp_SECRET123@github.com/Owner/Repo",
        "ssh://user:SECRET123@github.com:22/Owner/Repo",
    ],
)
def test_credentials_never_survive(url: str) -> None:
    normalized = normalize_remote(url)
    assert normalized == "github.com/owner/repo"
    assert "secret" not in normalized


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "   ",
        "/home/dev/repo",
        "../other-repo",
        "localhost/owner/repo",
        "repo/subdir",
        "github.com/../etc",
        "https://github.com/owner/./repo",
        "file:///home/dev/repo.git",
        "C:\\Users\\dev\\repo",
        "host:/srv/git/repo",
        "https://github.com",
        "https://github.com/owner/repo?x=1#y",
        "https://github.com/owner/re po",
        "ftp://github.com/owner/repo",
        "x" * 600,
    ],
)
def test_things_that_are_not_remotes(url: str | None) -> None:
    assert normalize_remote(url) is None
