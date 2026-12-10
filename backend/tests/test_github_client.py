"""The GitHub App client against the fake GitHub API (tests/fakes/github_server.py)."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path

import pytest

from beacon.config import Settings
from beacon.domain.reviews import CommentSide, PrState, ReviewEvent
from beacon.github import client as github_client
from beacon.github.client import (
    MAX_PR_FILES,
    GitHubClient,
    GitHubError,
    GitHubUnavailable,
    PrFile,
    PullRequest,
    ReviewCommentIn,
    SubmittedReview,
    repo_slug,
)
from tests.fakes.github_server import (
    APP_ID,
    INSTALLATION_ID,
    FakeFile,
    FakeGitHub,
    github_settings,
    make_key_pair,
)

REPO = "github.com/acme/widgets"
SLUG = "acme/widgets"
BRANCH = "beacon/t1"


@pytest.fixture
def key_pair() -> tuple[bytes, bytes]:
    return make_key_pair()


@pytest.fixture
def key_file(tmp_path: Path, key_pair: tuple[bytes, bytes]) -> Path:
    path = tmp_path / "app.pem"
    path.write_bytes(key_pair[0])
    return path


@pytest.fixture
def gh_settings(key_file: Path) -> Settings:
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


# --- the installation token ----------------------------------------------------------


def test_the_app_jwt_buys_one_installation_token_that_is_reused(
    gh_settings: Settings, fake: FakeGitHub
) -> None:
    before = int(time.time())

    async def twice(client: GitHubClient) -> None:
        await client.branch_exists(REPO, BRANCH)
        await client.branch_exists(REPO, BRANCH)

    run(gh_settings, fake, twice)

    assert [r.path for r in fake.token_requests()] == [
        f"/app/installations/{INSTALLATION_ID}/access_tokens"
    ]
    (claims,) = fake.jwt_claims
    assert claims["iss"] == APP_ID
    assert before - 61 <= claims["iat"] <= int(time.time()) - 59
    assert claims["exp"] <= int(time.time()) + 9 * 60
    assert {r.authorization for r in fake.api_requests()} == {"Bearer ghs_fake0001"}


def test_a_token_close_to_its_expiry_is_replaced(gh_settings: Settings, fake: FakeGitHub) -> None:
    fake.token_lifetime = timedelta(minutes=4)

    async def twice(client: GitHubClient) -> None:
        await client.branch_exists(REPO, BRANCH)
        await client.branch_exists(REPO, BRANCH)

    run(gh_settings, fake, twice)

    assert len(fake.token_requests()) == 2
    assert [r.authorization for r in fake.api_requests()] == [
        "Bearer ghs_fake0001",
        "Bearer ghs_fake0002",
    ]


def test_github_switched_off_sends_nothing(gh_settings: Settings, fake: FakeGitHub) -> None:
    off = gh_settings.model_copy(update={"github_enabled": False})

    with pytest.raises(GitHubUnavailable, match="not enabled"):
        run(off, fake, lambda c: c.branch_exists(REPO, BRANCH))

    assert fake.requests == []


def test_a_missing_key_file_is_unavailable(gh_settings: Settings, fake: FakeGitHub) -> None:
    missing = gh_settings.model_copy(update={"github_private_key_file": Path("/nonexistent.pem")})

    with pytest.raises(GitHubUnavailable, match="private key"):
        run(missing, fake, lambda c: c.branch_exists(REPO, BRANCH))

    assert fake.requests == []


def test_a_key_file_that_is_not_a_key_is_unavailable(
    gh_settings: Settings, fake: FakeGitHub, key_file: Path
) -> None:
    key_file.write_text("not a key", encoding="utf-8")

    with pytest.raises(GitHubUnavailable, match="private key"):
        run(gh_settings, fake, lambda c: c.branch_exists(REPO, BRANCH))


def test_a_refused_app_jwt_is_unavailable(gh_settings: Settings, fake: FakeGitHub) -> None:
    fake.public_key = make_key_pair()[1]  # GitHub knows another key

    with pytest.raises(GitHubUnavailable, match="HTTP 401") as caught:
        run(gh_settings, fake, lambda c: c.branch_exists(REPO, BRANCH))

    assert "eyJ" not in str(caught.value)  # no JWT in the message


# --- requests ------------------------------------------------------------------------------


def test_find_pull_asks_for_the_newest_pull_of_the_branch_in_any_state(
    gh_settings: Settings, fake: FakeGitHub
) -> None:
    fake.add_pull(SLUG, head=BRANCH, state="closed")
    newest = fake.add_pull(SLUG, head=BRANCH, title="second go", head_sha="a" * 40)
    fake.add_pull(SLUG, head="beacon/other")

    pull = run(gh_settings, fake, lambda c: c.find_pull(REPO, BRANCH))

    assert pull == PullRequest(
        number=newest.number,
        url=f"https://github.com/acme/widgets/pull/{newest.number}",
        state=PrState.OPEN,
        head_sha="a" * 40,
        head_ref=BRANCH,
        base_ref="main",
        title="second go",
    )
    (request,) = fake.api_requests()
    assert request.path == "/repos/acme/widgets/pulls"
    assert request.query["head"] == "acme:beacon/t1"
    assert request.query["state"] == "all"


def test_find_pull_without_a_pull_is_none(gh_settings: Settings, fake: FakeGitHub) -> None:
    assert run(gh_settings, fake, lambda c: c.find_pull(REPO, BRANCH)) is None


@pytest.mark.parametrize(
    ("state", "merged", "expected"),
    [
        ("open", False, PrState.OPEN),
        ("closed", False, PrState.CLOSED),
        ("closed", True, PrState.MERGED),
    ],
    ids=["open", "closed", "merged"],
)
def test_get_pull_maps_the_state(
    gh_settings: Settings, fake: FakeGitHub, state: str, merged: bool, expected: PrState
) -> None:
    pull = fake.add_pull(SLUG, head=BRANCH, state=state, merged=merged)

    got = run(gh_settings, fake, lambda c: c.get_pull(REPO, pull.number))

    assert got.state is expected


def test_branch_exists_asks_for_the_exact_ref(gh_settings: Settings, fake: FakeGitHub) -> None:
    fake.repo(SLUG).branches.add(BRANCH)

    found = run(gh_settings, fake, lambda c: c.branch_exists(REPO, BRANCH))
    missing = run(gh_settings, fake, lambda c: c.branch_exists(REPO, "beacon/t2"))

    assert (found, missing) == (True, False)
    assert [r.path for r in fake.api_requests()] == [
        "/repos/acme/widgets/git/ref/heads/beacon/t1",
        "/repos/acme/widgets/git/ref/heads/beacon/t2",
    ]


def test_open_pull_sends_head_base_title_and_body(gh_settings: Settings, fake: FakeGitHub) -> None:
    fake.repo(SLUG).branches.add(BRANCH)

    pull = run(
        gh_settings,
        fake,
        lambda c: c.open_pull(REPO, head=BRANCH, base="develop", title="Fix it", body="done"),
    )

    (request,) = fake.api_requests()
    assert (request.method, request.path) == ("POST", "/repos/acme/widgets/pulls")
    assert request.body == {"title": "Fix it", "head": BRANCH, "base": "develop", "body": "done"}
    assert (pull.number, pull.state, pull.base_ref) == (1, PrState.OPEN, "develop")


def test_pull_files_reads_every_page(gh_settings: Settings, fake: FakeGitHub) -> None:
    pull = fake.add_pull(SLUG, head=BRANCH)
    fake.repo(SLUG).files[pull.number] = [FakeFile(f"src/f{i}.py") for i in range(149)] + [
        FakeFile("new.py", status="renamed", previous_filename="old.py", patch=None)
    ]

    files = run(gh_settings, fake, lambda c: c.pull_files(REPO, pull.number))

    assert len(files) == 150
    assert files[-1] == PrFile(
        path="new.py",
        previous_path="old.py",
        status="renamed",
        additions=1,
        deletions=0,
        patch=None,
    )
    assert [r.query["page"] for r in fake.api_requests()] == ["1", "2"]
    assert {r.query["per_page"] for r in fake.api_requests()} == {"100"}


def test_pull_files_stops_at_the_cap(gh_settings: Settings, fake: FakeGitHub) -> None:
    pull = fake.add_pull(SLUG, head=BRANCH)
    fake.repo(SLUG).files[pull.number] = [FakeFile(f"f{i}") for i in range(450)]

    files = run(gh_settings, fake, lambda c: c.pull_files(REPO, pull.number))

    assert len(files) == MAX_PR_FILES == 300
    assert len(fake.api_requests()) == 3


def test_submit_review_posts_one_review_with_its_comments(
    gh_settings: Settings, fake: FakeGitHub
) -> None:
    pull = fake.add_pull(SLUG, head=BRANCH)
    comments = [
        ReviewCommentIn(path="a.py", line=3, side=CommentSide.RIGHT, body="why?"),
        ReviewCommentIn(path="b.py", line=7, side=CommentSide.LEFT, body="keep this"),
    ]

    review = run(
        gh_settings,
        fake,
        lambda c: c.submit_review(
            REPO,
            pull.number,
            commit_sha="c" * 40,
            event=ReviewEvent.REQUEST_CHANGES,
            body="Two things.",
            comments=comments,
        ),
    )

    assert review == SubmittedReview(
        review_id=1001,
        url=f"https://github.com/acme/widgets/pull/{pull.number}#pullrequestreview-1001",
    )
    (sent,) = fake.repo(SLUG).reviews
    assert sent == {
        "number": pull.number,
        "commit_id": "c" * 40,
        "event": "REQUEST_CHANGES",
        "body": "Two things.",
        "comments": [
            {"path": "a.py", "line": 3, "side": "RIGHT", "body": "why?"},
            {"path": "b.py", "line": 7, "side": "LEFT", "body": "keep this"},
        ],
    }


def test_a_review_without_a_body_leaves_it_out(gh_settings: Settings, fake: FakeGitHub) -> None:
    pull = fake.add_pull(SLUG, head=BRANCH)

    run(
        gh_settings,
        fake,
        lambda c: c.submit_review(
            REPO,
            pull.number,
            commit_sha="c" * 40,
            event=ReviewEvent.APPROVE,
            body=None,
            comments=[],
        ),
    )

    (sent,) = fake.repo(SLUG).reviews
    assert "body" not in sent
    assert sent["event"] == "APPROVE"


# --- refusals ------------------------------------------------------------------------------


def test_repo_slug_splits_a_normalised_remote(gh_settings: Settings) -> None:
    assert repo_slug("github.com/acme/widgets", gh_settings) == ("acme", "widgets")
    assert repo_slug("github.com/a-b/c.d_e", gh_settings) == ("a-b", "c.d_e")


@pytest.mark.parametrize(
    "repo",
    [
        "gitlab.com/acme/widgets",
        "github.com.evil.test/acme/widgets",
        "github.com/acme",
        "github.com/acme/widgets/extra",
        "github.com/../widgets",
        "github.com/acme/..",
        "github.com/acme/.",
        "github.com/ac me/widgets",
        "github.com/acme/wid%2Fgets",
        "github.com/acme/widgets?x=1",
        "github.com/acme/wid\x00gets",
        "github.com//widgets",
        "",
        "github.com/" + "a" * 200 + "/widgets",
    ],
    ids=[
        "other-host",
        "host-suffix",
        "no-name",
        "extra-segment",
        "dotdot-owner",
        "dotdot-name",
        "dot-name",
        "space",
        "percent",
        "query",
        "nul",
        "empty-owner",
        "empty",
        "oversized",
    ],
)
def test_repo_slug_refuses_anything_else(gh_settings: Settings, repo: str) -> None:
    with pytest.raises(GitHubError, match="repository"):
        repo_slug(repo, gh_settings)


def test_a_bad_branch_name_is_refused_before_any_request(
    gh_settings: Settings, fake: FakeGitHub
) -> None:
    with pytest.raises(GitHubError, match="branch"):
        run(gh_settings, fake, lambda c: c.branch_exists(REPO, "../../admin"))

    assert fake.requests == []


def test_github_down_is_unavailable(gh_settings: Settings, fake: FakeGitHub) -> None:
    fake.down = True

    with pytest.raises(GitHubUnavailable, match="HTTP 503"):
        run(gh_settings, fake, lambda c: c.find_pull(REPO, BRANCH))


def test_an_unreachable_github_is_unavailable(gh_settings: Settings) -> None:
    async def go() -> None:
        # Port 9 (discard) on loopback: nothing listens there.
        settings = gh_settings.model_copy(update={"github_api_url": "http://127.0.0.1:9"})
        client = GitHubClient(settings)
        try:
            await client.find_pull(REPO, BRANCH)
        finally:
            await client.close()

    with pytest.raises(GitHubUnavailable, match="cannot reach GitHub"):
        asyncio.run(go())


def test_a_refused_token_is_an_error_without_the_token(
    gh_settings: Settings, fake: FakeGitHub
) -> None:
    fake.add_pull(SLUG, head=BRANCH)

    async def go(client: GitHubClient) -> None:
        await client.find_pull(REPO, BRANCH)  # buys the token
        fake.tokens.clear()  # GitHub forgot it
        await client.find_pull(REPO, BRANCH)

    with pytest.raises(GitHubError, match="HTTP 401") as caught:
        run(gh_settings, fake, go)

    assert not isinstance(caught.value, GitHubUnavailable)
    assert "ghs_" not in str(caught.value)


def test_a_redirect_is_not_followed(gh_settings: Settings, fake: FakeGitHub) -> None:
    fake.scripted.append((301, {}, {"location": "https://elsewhere.test/steal"}))

    with pytest.raises(GitHubError, match="redirect"):
        run(gh_settings, fake, lambda c: c.find_pull(REPO, BRANCH))

    assert [r.path for r in fake.api_requests()] == ["/repos/acme/widgets/pulls"]


def test_a_validation_failure_carries_githubs_message(
    gh_settings: Settings, fake: FakeGitHub
) -> None:
    with pytest.raises(GitHubError, match="HTTP 422.*Validation Failed") as caught:
        run(
            gh_settings,
            fake,
            lambda c: c.open_pull(REPO, head=BRANCH, base="main", title="t", body=""),
        )

    assert caught.value.status == 422


def test_an_oversized_answer_is_refused(
    gh_settings: Settings, fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(github_client, "MAX_RESPONSE_BYTES", 2048)
    pull = fake.add_pull(SLUG, head=BRANCH)
    fake.repo(SLUG).files[pull.number] = [FakeFile(f"f{i}", patch="x" * 100) for i in range(50)]

    with pytest.raises(GitHubError, match="too large"):
        run(gh_settings, fake, lambda c: c.pull_files(REPO, pull.number))


def test_a_malformed_answer_is_an_error(gh_settings: Settings, fake: FakeGitHub) -> None:
    fake.scripted.append((200, [{"number": "one"}], {}))

    with pytest.raises(GitHubError, match="not what Beacon expected"):
        run(gh_settings, fake, lambda c: c.find_pull(REPO, BRANCH))


def test_a_pull_link_to_another_host_is_refused(gh_settings: Settings, fake: FakeGitHub) -> None:
    pull = {
        "number": 1,
        "html_url": "https://evil.test/acme/widgets/pull/1",
        "state": "open",
        "title": "t",
        "merged_at": None,
        "head": {"ref": BRANCH, "sha": "a" * 40},
        "base": {"ref": "main", "sha": "b" * 40},
    }
    fake.scripted.append((200, [pull], {}))

    with pytest.raises(GitHubError, match="not what Beacon expected"):
        run(gh_settings, fake, lambda c: c.find_pull(REPO, BRANCH))


def test_rate_limit_is_unavailable(gh_settings: Settings, fake: FakeGitHub) -> None:
    fake.scripted.append(
        (403, {"message": "API rate limit exceeded"}, {"x-ratelimit-remaining": "0"})
    )

    with pytest.raises(GitHubUnavailable, match="rate limit"):
        run(gh_settings, fake, lambda c: c.find_pull(REPO, BRANCH))
