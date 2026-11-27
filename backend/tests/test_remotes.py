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


# A marker that must never appear in any output when it sits in the userinfo.
_SENTINEL = "S3cr3tT0ken"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        # scp-like with user:token (no scheme, so urlsplit is not involved).
        ("user:S3cr3tT0ken@example.com:Owner/Repo.git", "example.com/owner/repo"),
        ("user:S3cr3tT0ken@EXAMPLE.COM:Owner/Repo", "example.com/owner/repo"),
        ("user:S3cr3tT0ken@example.com:Owner/Repo.git/", "example.com/owner/repo"),
        ("user:S3cr3tT0ken@example.com:owner/repo", "example.com/owner/repo"),
        # Special characters in the token.
        ("user:S3cr3t%40Token@example.com:owner/repo", "example.com/owner/repo"),
        ("user:S3cr3t+Token@example.com:owner/repo", "example.com/owner/repo"),
        ("https://user:S3cr3t%40Token@example.com/owner/repo.git", "example.com/owner/repo"),
        ("https://user:S3cr3t+Token@example.com/owner/repo.git", "example.com/owner/repo"),
        # A literal "@" in the password: the host is what follows the LAST "@".
        ("https://user:S3cr3t@Token@example.com/owner/repo", "example.com/owner/repo"),
        # Scheme forms, uppercase host, port, trailing ".git" and slash.
        ("https://user:S3cr3tT0ken@EXAMPLE.com/Owner/Repo.git/", "example.com/owner/repo"),
        ("ssh://user:S3cr3tT0ken@example.com:2222/owner/repo", "example.com/owner/repo"),
        ("ssh://user:S3cr3tT0ken@Example.COM:2222/Owner/Repo.git", "example.com/owner/repo"),
        ("git+ssh://user:S3cr3tT0ken@example.com/group/sub/proj.git", "example.com/group/sub/proj"),
        # Whitespace and newlines around the input (e.g. a pasted config value).
        ("  user:S3cr3tT0ken@example.com:owner/repo.git\n", "example.com/owner/repo"),
        ("\thttps://user:S3cr3tT0ken@example.com/owner/repo\r\n", "example.com/owner/repo"),
        # User without a password.
        ("git@example.com:owner/repo", "example.com/owner/repo"),
        ("git@EXAMPLE.com:Owner/Repo.git", "example.com/owner/repo"),
    ],
)
def test_userinfo_is_stripped_in_every_spelling(url: str, expected: str) -> None:
    normalized = normalize_remote(url)
    assert normalized == expected
    # The user and the secret are gone, not merely rearranged.
    for leaked in ("user", "git@", "s3cr3t", "token", "@", ":"):
        assert leaked not in normalized


@pytest.mark.parametrize(
    "url",
    [
        # A "/" in the password makes the URL ambiguous: refuse, do not guess
        # (guessing would put part of the secret into the stored name).
        "https://user:S3cr3t/Token@example.com/owner/repo",
        "user:S3cr3t/Token@example.com:owner/repo",
        # A literal "@" in an scp-like password is just as ambiguous.
        "user:S3cr3t@Token@example.com:owner/repo",
        # Nothing but credentials.
        "https://user:S3cr3tT0ken@",
        "user:S3cr3tT0ken@",
    ],
)
def test_ambiguous_credentials_give_none(url: str) -> None:
    assert normalize_remote(url) is None


@pytest.mark.parametrize("scheme", ["https", "http", "ssh", "git+ssh", "ssh+git", "git", ""])
@pytest.mark.parametrize(
    "secret", [_SENTINEL, f"{_SENTINEL}%40x", f"{_SENTINEL}+x", f"x@{_SENTINEL}", f"{_SENTINEL}/x"]
)
@pytest.mark.parametrize("user", ["git", "user", "u%40x", "a.b"])
@pytest.mark.parametrize("suffix", ["", ".git", "/", ".git/"])
def test_sentinel_secret_never_appears_in_output(
    scheme: str, secret: str, user: str, suffix: str
) -> None:
    host_path = "Example.com" + (":2222" if scheme and scheme != "git" else "")
    if scheme:
        url = f"{scheme}://{user}:{secret}@{host_path}/Owner/Repo{suffix}"
    else:
        url = f"{user}:{secret}@Example.com:Owner/Repo{suffix}"
    normalized = normalize_remote(url)
    # A "/" or "@" inside the secret makes the URL ambiguous (None); every
    # other secret must give the clean name. Never a name carrying the secret.
    ambiguous = "/" in secret or "@" in secret and not scheme
    if ambiguous:
        assert normalized is None
    else:
        assert normalized == "example.com/owner/repo"
