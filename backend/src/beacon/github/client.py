"""Beacon's one connection to GitHub, as a GitHub App (docs/github.md).

Every GitHub call goes through this module, so the credentials, the timeouts
and the failure mapping are decided once.

**How an App authenticates.** The App signs a short JSON Web Token (RS256,
with the private key GitHub issued for it) and trades it for an
*installation token* (``POST /app/installations/{id}/access_tokens``). That
token, valid one hour, is what the API calls carry. It is cached here and
replaced five minutes before it runs out.

**Fail closed.** ``BEACON_GITHUB_ENABLED`` off: every call raises
``GitHubUnavailable`` and nothing is ever sent anywhere.

**Outbound rules.** Requests go to ``BEACON_GITHUB_API_URL`` only, every
path is built from validated parts (``repo_slug``, ``valid_branch``,
integers), redirects are refused rather than followed, and every exchange has
one deadline and a size cap. The one exception is ``tarball``: GitHub answers
it with a redirect to a signed download URL, and exactly that one redirect is
followed, to an allowed https host only, without the token unless the target
is the API itself.

**Failures never carry a secret.** ``GitHubError.message`` is a sentence of
ours (plus GitHub's own short ``message`` for a 422, which says what it
refused); the token, the JWT and the key never appear in it or in a log.
"""

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal
from urllib.parse import quote

import httpx2
import jwt
from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from beacon.config import Settings
from beacon.domain.reviews import CommentSide, PrState, ReviewEvent, valid_branch

log = logging.getLogger(__name__)

# One deadline for a whole exchange: the HTTP client's own timeouts apply per
# phase, so a server that drips bytes would outlast them.
REQUEST_TIMEOUT_SECONDS: Final = 20.0
# A page of 100 files with their patches is a few MB at most. Not Final:
# tests lower it.
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
# GitHub lists up to 3,000 files of a pull request; Beacon reads the first
# 300, already more than anyone reviews line by line.
MAX_PR_FILES: Final = 300
FILES_PER_PAGE: Final = 100
# A repository archive, for the code around a reviewed change: one deadline
# for the redirect and the whole download, and a size cap. Not Final: tests
# lower them.
TARBALL_TIMEOUT_SECONDS = 120.0
MAX_TARBALL_BYTES = 100 * 1024 * 1024
# GitHub accepts a JWT that lives at most 10 minutes, and its clock may be a
# little behind ours: backdated a minute, valid for 9.
JWT_BACKDATE: Final = timedelta(seconds=60)
JWT_LIFETIME: Final = timedelta(minutes=9)
TOKEN_REFRESH_MARGIN: Final = timedelta(minutes=5)
API_VERSION: Final = "2022-11-28"
# How much of GitHub's explanation of a refused request is passed on.
MAX_GITHUB_MESSAGE_CHARS: Final = 300
HTTP_FOUND: Final = 302
HTTP_UNPROCESSABLE: Final = 422
HTTP_TOO_MANY_REQUESTS: Final = 429

# An owner or a repository name: GitHub's characters. "." and ".." are
# refused separately: the HTTP client would resolve them as path segments.
_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
# A full commit id, as GitHub writes it.
_SHA = re.compile(r"[0-9a-f]{40}")


class GitHubError(Exception):
    """A GitHub call did not work; ``message`` is safe to show the operator."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        # GitHub's HTTP status, when it answered at all.
        self.status = status


class GitHubUnavailable(GitHubError):
    """GitHub is off, misconfigured, unreachable or busy: nothing the caller
    asked for was wrong, and the same call may work later."""


# --- what callers get and give -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PullRequest:
    number: int
    url: str
    state: PrState
    head_sha: str
    head_ref: str
    base_ref: str
    title: str


@dataclass(frozen=True, slots=True)
class PrFile:
    path: str
    # The old path of a renamed file, else None.
    previous_path: str | None
    # GitHub's: added, removed, modified, renamed, copied, changed, unchanged.
    status: str
    additions: int
    deletions: int
    # The unified diff of the file; None for a binary or a too large diff.
    patch: str | None


@dataclass(frozen=True, slots=True)
class ReviewCommentIn:
    path: str
    line: int
    side: CommentSide
    body: str


@dataclass(frozen=True, slots=True)
class SubmittedReview:
    review_id: int
    url: str


# --- GitHub's answers, parsed at the edge ----------------------------------------------------
# Only the fields Beacon reads; GitHub sends many more, which are ignored.


class _Token(BaseModel):
    token: str = Field(min_length=1)
    expires_at: AwareDatetime


class _Ref(BaseModel):
    ref: str
    sha: str


class _Pull(BaseModel):
    number: int = Field(gt=0)
    html_url: str
    state: Literal["open", "closed"]
    title: str
    merged_at: str | None = None
    head: _Ref
    base: _Ref


class _File(BaseModel):
    filename: str
    previous_filename: str | None = None
    status: str
    additions: int
    deletions: int
    patch: str | None = None


class _Review(BaseModel):
    id: int
    html_url: str


def repo_slug(repo: str, settings: Settings) -> tuple[str, str]:
    """``("owner", "name")`` of a normalised remote (``github.com/owner/name``).

    Raises:
        GitHubError: the repository is not on the configured GitHub host, or
            its owner or name has characters GitHub would not give it.
    """
    host, _, path = repo.partition("/")
    owner, _, name = path.partition("/")
    # Normalised remotes have a lowercase host; the setting may not.
    expected_host = settings.github_host.lower()
    if host != expected_host or not _is_name(owner) or not _is_name(name):
        raise GitHubError(f"{repo!r} is not a repository on {settings.github_host}")
    return owner, name


def _is_name(value: str) -> bool:
    return _NAME.fullmatch(value) is not None and value not in {".", ".."}


def _branch(name: str) -> str:
    if not valid_branch(name):
        raise GitHubError(f"{name!r} is not a branch name Beacon accepts")
    return name


def _number(number: int) -> int:
    if number < 1:
        raise GitHubError(f"{number} is not a pull request number")
    return number


class GitHubClient:
    """One per process (``app.state.github``, or ``shared()`` in the worker).

    Building one opens nothing and reads no key: that happens on the first call.
    """

    def __init__(
        self, settings: Settings, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        self.settings = settings
        # Tests pass a transport that reaches an in-process fake GitHub.
        self.transport = transport
        self._http: httpx2.AsyncClient | None = None
        # (installation token, when it expires)
        self._token: tuple[str, datetime] | None = None
        # One token purchase at a time: concurrent calls wait for it instead
        # of each buying their own.
        self._token_lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return self.settings.github_enabled

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    # --- the API -----------------------------------------------------------------------

    async def find_pull(self, repo: str, head_branch: str) -> PullRequest | None:
        """The newest pull request from ``head_branch`` of ``repo``, in any
        state (open, closed or merged), or None."""
        owner, name = repo_slug(repo, self.settings)
        params = {
            "head": f"{owner}:{_branch(head_branch)}",
            "state": "all",
            "sort": "created",
            "direction": "desc",
            "per_page": "1",
        }
        answer = await self._api("GET", f"/repos/{owner}/{name}/pulls", params=params)
        pulls = _parse_list(_Pull, answer)
        return self._pull(pulls[0]) if pulls else None

    async def get_pull(self, repo: str, number: int) -> PullRequest:
        owner, name = repo_slug(repo, self.settings)
        answer = await self._api("GET", f"/repos/{owner}/{name}/pulls/{_number(number)}")
        return self._pull(_parse(_Pull, answer))

    async def branch_exists(self, repo: str, branch: str) -> bool:
        owner, name = repo_slug(repo, self.settings)
        # git/ref (singular) matches the exact ref; git/refs would match prefixes.
        path = f"/repos/{owner}/{name}/git/ref/heads/{quote(_branch(branch), safe='/')}"
        try:
            await self._api("GET", path)
        except GitHubError as exc:
            if exc.status == 404:
                return False
            raise
        return True

    async def open_pull(
        self, repo: str, *, head: str, base: str, title: str, body: str
    ) -> PullRequest:
        """Open a pull request from ``head`` into ``base`` (both branches of ``repo``).

        Raises:
            GitHubError: with status 422 when GitHub refuses it (one is
                already open for ``head``, or the branch does not exist).
        """
        owner, name = repo_slug(repo, self.settings)
        payload = {"title": title, "head": _branch(head), "base": _branch(base), "body": body}
        answer = await self._api("POST", f"/repos/{owner}/{name}/pulls", body=payload)
        return self._pull(_parse(_Pull, answer))

    async def pull_files(self, repo: str, number: int) -> list[PrFile]:
        """The changed files of a pull request, at most ``MAX_PR_FILES``.

        A list of exactly ``MAX_PR_FILES`` may have been cut: the pull request
        can have more files than Beacon reads.
        """
        owner, name = repo_slug(repo, self.settings)
        path = f"/repos/{owner}/{name}/pulls/{_number(number)}/files"
        files: list[PrFile] = []
        for page in range(1, MAX_PR_FILES // FILES_PER_PAGE + 1):
            params = {"per_page": str(FILES_PER_PAGE), "page": str(page)}
            batch = _parse_list(_File, await self._api("GET", path, params=params))
            files.extend(_file(item) for item in batch)
            if len(batch) < FILES_PER_PAGE:
                return files
        log.info(
            "pull request %s of %s: only the first %s files are read", number, repo, len(files)
        )
        return files

    async def submit_review(
        self,
        repo: str,
        number: int,
        *,
        commit_sha: str,
        event: ReviewEvent,
        body: str | None,
        comments: list[ReviewCommentIn],
    ) -> SubmittedReview:
        """Post one review of the pull request at ``commit_sha``, with its line comments."""
        owner, name = repo_slug(repo, self.settings)
        payload: dict[str, Any] = {
            "commit_id": commit_sha,
            "event": event.value,
            "comments": [
                {"path": c.path, "line": c.line, "side": c.side.value, "body": c.body}
                for c in comments
            ],
        }
        if body is not None:
            payload["body"] = body
        path = f"/repos/{owner}/{name}/pulls/{_number(number)}/reviews"
        review = _parse(_Review, await self._api("POST", path, body=payload))
        return SubmittedReview(review_id=review.id, url=self._html_url(review.html_url))

    async def tarball(self, repo: str, sha: str) -> bytes:
        """The gzip'd tar of ``repo`` at commit ``sha``, at most ``MAX_TARBALL_BYTES``.

        Raises:
            GitHubError: ``sha`` is not a full commit id, GitHub refused, the
                archive is too large, or the download was sent somewhere
                Beacon does not go.
            GitHubUnavailable: GitHub is off, unreachable or too slow.
        """
        owner, name = repo_slug(repo, self.settings)
        if _SHA.fullmatch(sha) is None:
            raise GitHubError("not a commit id (40 lowercase hexadecimal characters)")
        token = await self._installation_token()
        path = f"/repos/{owner}/{name}/tarball/{sha}"
        try:
            async with asyncio.timeout(TARBALL_TIMEOUT_SECONDS):
                return await self._download_tarball(path, token)
        except (httpx2.HTTPError, httpx2.InvalidURL) as exc:
            raise _unreachable(exc) from None
        except TimeoutError:
            raise GitHubUnavailable("GitHub did not send the repository archive in time") from None
        except GitHubError as exc:
            if exc.status == 401:
                self._token = None  # as in _api: the next call buys a new one
            raise

    # --- answers to values ---------------------------------------------------------------

    def _pull(self, pull: _Pull) -> PullRequest:
        if pull.merged_at is not None:
            state = PrState.MERGED
        elif pull.state == "open":
            state = PrState.OPEN
        else:
            state = PrState.CLOSED
        return PullRequest(
            number=pull.number,
            url=self._html_url(pull.html_url),
            state=state,
            head_sha=pull.head.sha,
            head_ref=pull.head.ref,
            base_ref=pull.base.ref,
            title=pull.title,
        )

    def _html_url(self, url: str) -> str:
        """``url`` if it is a page on the configured GitHub host: the panel
        links to it, so it must not point anywhere else."""
        if not url.startswith(f"https://{self.settings.github_host}/"):
            raise GitHubError("GitHub's answer is not what Beacon expected (a link elsewhere)")
        return url

    def _download_url(self, location: str) -> httpx2.URL:
        """Where GitHub redirected a download, if Beacon may go there: https,
        no credentials, on ``codeload.<github_host>`` or on the API's own
        origin (GitHub Enterprise). Parsed by the HTTP client's own parser, so
        the host checked is the host connected to."""
        try:
            url = httpx2.URL(location)
        except httpx2.InvalidURL:
            url = httpx2.URL()  # an empty URL: refused below like any other
        if url.scheme == "https" and not url.userinfo:
            download_host = f"codeload.{self.settings.github_host.lower()}"
            if (url.host == download_host and url.port is None) or self._is_api_origin(url):
                return url
        # Never the location itself: a signed URL is a credential.
        raise GitHubError(
            "GitHub redirected the download to a host Beacon does not accept",
            status=HTTP_FOUND,
        )

    def _is_api_origin(self, url: httpx2.URL) -> bool:
        api = httpx2.URL(self.settings.github_api_url)
        return (url.scheme, url.host, url.port) == (api.scheme, api.host, api.port)

    # --- HTTP --------------------------------------------------------------------------

    def _client(self) -> httpx2.AsyncClient:
        if self._http is None:
            self._http = httpx2.AsyncClient(
                base_url=self.settings.github_api_url,
                transport=self.transport,
                timeout=REQUEST_TIMEOUT_SECONDS,
                follow_redirects=False,
                headers={
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": API_VERSION,
                    "User-Agent": "beacon",
                },
            )
        return self._http

    async def _api(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> object:
        """An API call with the installation token; GitHub's parsed JSON."""
        token = await self._installation_token()
        try:
            return await self._send(method, path, token=token, params=params, body=body)
        except GitHubError as exc:
            if exc.status == 401:
                # GitHub no longer takes the token (revoked, or its clock
                # disagrees): the next call buys a new one.
                self._token = None
            raise

    async def _send(
        self,
        method: str,
        path: str,
        *,
        token: str,
        params: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> object:
        headers = _bearer(token)
        try:
            async with (
                asyncio.timeout(REQUEST_TIMEOUT_SECONDS),
                self._client().stream(
                    method, path, params=params, json=body, headers=headers
                ) as response,
            ):
                if response.is_redirect:
                    raise GitHubError(
                        f"GitHub answered with a redirect (HTTP {response.status_code}), "
                        "which Beacon does not follow: check BEACON_GITHUB_API_URL",
                        status=response.status_code,
                    )
                raw = await _read_capped(response, MAX_RESPONSE_BYTES)
        # InvalidURL is not an HTTPError: an address the client cannot parse
        # would otherwise escape as an exception with the URL in it.
        except (httpx2.HTTPError, httpx2.InvalidURL, TimeoutError) as exc:
            raise _unreachable(exc) from None
        if not response.is_success:
            raise _refusal(response.status_code, response.headers, raw)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:  # JSONDecodeError and bad UTF-8 are both ValueErrors
            raise GitHubError("GitHub's answer is not JSON") from None

    async def _download_tarball(self, path: str, token: str) -> bytes:
        """Ask the API for the archive, then follow its one redirect."""
        async with self._client().stream("GET", path, headers=_bearer(token)) as response:
            if not response.is_redirect:
                return await _archive(response)
            target = self._download_url(response.headers.get("location", ""))
        # The signed URL needs no token; it goes along only to the API itself.
        headers = _bearer(token) if self._is_api_origin(target) else {}
        async with self._client().stream("GET", target, headers=headers) as response:
            if response.is_redirect:
                raise GitHubError(
                    "GitHub's download host answered with another redirect, "
                    "which Beacon does not follow",
                    status=response.status_code,
                )
            return await _archive(response)

    async def _installation_token(self) -> str:
        if not self.settings.github_enabled:
            raise GitHubUnavailable("GitHub is not enabled (BEACON_GITHUB_ENABLED)")
        async with self._token_lock:
            now = datetime.now(UTC)
            if self._token is not None and self._token[1] - TOKEN_REFRESH_MARGIN > now:
                return self._token[0]
            self._token = await self._buy_token(now)
            return self._token[0]

    async def _buy_token(self, now: datetime) -> tuple[str, datetime]:
        installation = self.settings.github_installation_id
        if installation is None:
            raise GitHubUnavailable("the GitHub App is not configured")
        path = f"/app/installations/{int(installation)}/access_tokens"
        app_jwt = await self._app_jwt(now)
        try:
            answer = _parse(_Token, await self._send("POST", path, token=app_jwt))
        except GitHubUnavailable:
            raise
        except GitHubError as exc:
            # A refused JWT is a configuration problem (wrong App id, key or
            # installation), not something the caller did.
            raise GitHubUnavailable(
                f"GitHub refused the App's credentials: {exc.message}", status=exc.status
            ) from None
        return answer.token, answer.expires_at

    async def _app_jwt(self, now: datetime) -> str:
        """The App's signed JWT. The key file is read here, on each purchase
        (about once an hour), so a replaced key needs no restart."""
        app_id = self.settings.github_app_id
        key_file = self.settings.github_private_key_file
        if not app_id or key_file is None:
            raise GitHubUnavailable("the GitHub App is not configured")
        try:
            key = await asyncio.to_thread(key_file.read_bytes)
        except OSError:
            raise GitHubUnavailable("cannot read the GitHub App's private key file") from None
        claims = {
            "iat": int((now - JWT_BACKDATE).timestamp()),
            "exp": int((now + JWT_LIFETIME).timestamp()),
            "iss": app_id,
        }
        try:
            return jwt.encode(claims, key, algorithm="RS256")
        # from None: the cause could quote the key material.
        except (ValueError, TypeError, jwt.PyJWTError):
            raise GitHubUnavailable(
                "the GitHub App's private key is not a usable RSA key"
            ) from None


# --- helpers -------------------------------------------------------------------------------


async def _read_capped(response: httpx2.Response, limit: int) -> bytes:
    """The body, refusing one over ``limit`` bytes."""
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > limit:
            raise GitHubError("GitHub's answer is too large")
        chunks.append(chunk)
    return b"".join(chunks)


async def _archive(response: httpx2.Response) -> bytes:
    """An archive download's body, or GitHub's refusal as an error."""
    if not response.is_success:
        raw = await _read_capped(response, MAX_RESPONSE_BYTES)
        raise _refusal(response.status_code, response.headers, raw)
    return await _read_capped(response, MAX_TARBALL_BYTES)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _unreachable(exc: Exception) -> GitHubUnavailable:
    """A transport failure as a sentence (the class, never its text: some
    carry the URL)."""
    if isinstance(exc, httpx2.TimeoutException | TimeoutError):
        return GitHubUnavailable("GitHub did not answer in time")
    return GitHubUnavailable("cannot reach GitHub")


def _refusal(status: int, headers: httpx2.Headers, raw: bytes) -> GitHubError:
    if status == HTTP_TOO_MANY_REQUESTS or (
        status == 403 and headers.get("x-ratelimit-remaining") == "0"
    ):
        return GitHubUnavailable("GitHub's rate limit is used up; try again later", status=status)
    if status >= 500:
        return GitHubUnavailable(f"GitHub answered HTTP {status}", status=status)
    if status == 401:
        return GitHubError("GitHub refused the App's token (HTTP 401)", status=status)
    if status == 403:
        return GitHubError(
            "the GitHub App may not do this (HTTP 403): check its permissions and "
            "that it is installed on the repository",
            status=status,
        )
    if status == 404:
        return GitHubError(
            "not found on GitHub (HTTP 404), or the GitHub App is not installed on the repository",
            status=status,
        )
    if status == HTTP_UNPROCESSABLE:
        return GitHubError(f"GitHub refused the request (HTTP 422): {_message(raw)}", status=status)
    return GitHubError(f"GitHub answered HTTP {status}", status=status)


def _message(raw: bytes) -> str:
    """GitHub's ``message`` (and its first error's), on one short line."""
    try:
        answer = json.loads(raw)
    except ValueError:
        return "no reason given"
    if not isinstance(answer, dict):
        return "no reason given"
    parts = [answer.get("message")]
    errors = answer.get("errors")
    if isinstance(errors, list) and errors:
        first = errors[0]
        parts.append(first.get("message") if isinstance(first, dict) else first)
    text = "; ".join(p for p in parts if isinstance(p, str) and p)
    text = " ".join(text.split())  # no line breaks or control characters
    return text[:MAX_GITHUB_MESSAGE_CHARS] or "no reason given"


def _parse[M: BaseModel](model: type[M], answer: object) -> M:
    try:
        return model.model_validate(answer)
    except ValidationError:
        raise GitHubError("GitHub's answer is not what Beacon expected") from None


def _parse_list[M: BaseModel](model: type[M], answer: object) -> list[M]:
    if not isinstance(answer, list):
        raise GitHubError("GitHub's answer is not what Beacon expected")
    return [_parse(model, item) for item in answer]


def _file(item: _File) -> PrFile:
    return PrFile(
        path=item.filename,
        previous_path=item.previous_filename,
        status=item.status,
        additions=item.additions,
        deletions=item.deletions,
        patch=item.patch,
    )


_shared: dict[int, GitHubClient] = {}


def shared(settings: Settings) -> GitHubClient:
    """A process-wide client for code without an app (the worker's jobs).
    Keyed by the settings object, so tests with their own settings get their
    own client."""
    client = _shared.get(id(settings))
    if client is None or client.settings is not settings:
        client = _shared[id(settings)] = GitHubClient(settings)
    return client
