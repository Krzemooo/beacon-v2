"""Git remote URLs, normalised so that one repository has one name.

The same repository reaches Beacon under many spellings:

* ``git@github.com:Owner/Repo.git`` (scp-like, what ``git clone`` over SSH
  writes),
* ``ssh://git@github.com:22/Owner/Repo``,
* ``https://github.com/Owner/Repo.git``, or with a token in it:
  ``https://user:ghp_xxx@github.com/Owner/Repo``.

All of them become ``github.com/owner/repo``: host plus path, no user, no
password, no port, no ``.git``, lowercase. Dropping the credentials is the
security half of this module: the normalised form is the only one Beacon
ever stores.

Plain Python, no I/O, so it is tested on its own.
"""

import re
from urllib.parse import urlsplit

MAX_LENGTH = 500

# What a normalised remote may contain. Anything else (spaces, quotes, `?`,
# `#`, `%`) means "not a URL we understand", and the answer is None.
_SAFE = re.compile(r"^[a-z0-9.-]+(/[a-z0-9._~-]+)+$")
# scp-like syntax: [user@]host:path, where host has no "/" and the path does
# not start with "/" (that would be an absolute local path, `host:/srv/x`).
_SCP_LIKE = re.compile(r"^(?:[^@/]+@)?(?P<host>[^:/]+):(?P<path>[^/].*)$")
# Already normalised: host/owner/repo, where the host has a dot. This is the
# form Beacon itself shows (the unassigned list), so it must be accepted back.
_BARE = re.compile(r"^(?P<host>[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+)/(?P<path>.+)$")
_URL_SCHEMES = {"http", "https", "ssh", "git", "git+ssh", "ssh+git"}


def normalize_remote(url: str | None) -> str | None:
    """``host/owner/repo`` for a recognised remote URL, else None.

    None also for local paths and ``file://`` URLs: a repository cloned from
    a directory on one machine names nothing another machine could match.
    """
    if url is None:
        return None
    url = url.strip()
    if not url or len(url) > MAX_LENGTH:
        return None

    if "://" in url:
        # urlsplit understands userinfo and ports: .hostname drops both
        # "user:token@" and ":22", and lowercases the host.
        parts = urlsplit(url)
        if parts.scheme.lower() not in _URL_SCHEMES or not parts.hostname:
            return None
        # urlsplit would silently drop these; a remote with them is not one
        # we understand, so refuse rather than guess.
        if parts.query or parts.fragment:
            return None
        host, path = parts.hostname, parts.path
    elif (bare := _BARE.match(url)) is not None:
        host, path = bare["host"], bare["path"]
    else:
        match = _SCP_LIKE.match(url)
        # A one-letter "host" is a Windows drive (C:\repo), not a server.
        if match is None or len(match["host"]) == 1:
            return None
        host, path = match["host"], match["path"]

    path = path.strip("/")
    path = path.removesuffix(".git").rstrip("/")
    normalized = f"{host}/{path}".lower()
    if not _SAFE.match(normalized) or any(part in (".", "..") for part in path.split("/")):
        return None
    return normalized
