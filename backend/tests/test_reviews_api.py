"""The review page's API: a task's pull request, its line-comment drafts, the
submitted review, and questions to the session that did the work. GitHub is
the fake GitHub API, never the real one."""

import asyncio
import contextlib
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from beacon.auth.principals import OWNER
from beacon.config import Settings
from beacon.db import create_engine, create_session_factory
from beacon.domain.reviews import ReviewEvent, work_branch
from beacon.errors import Conflict
from beacon.github.client import GitHubClient, SubmittedReview
from beacon.reviews import submit
from beacon.reviews.submit import PENDING_STALE_AFTER, STALE_PENDING_ERROR, SubmitIn
from tests.board_helpers import fetch
from tests.conftest import enroll_machine
from tests.fakes.github_server import FakeGitHub, FakePull, make_key_pair
from tests.review_helpers import (
    HEAD,
    SLUG,
    TASK,
    add_assignment,
    add_task,
    audit_actions,
    draft,
    get_task,
    github_on,
    open_pull,
    panel,
)

URL = f"/api/tasks/{TASK}/review"
NEW_HEAD = "b" * 40


@pytest.fixture
def key_pair() -> tuple[bytes, bytes]:
    return make_key_pair()


@pytest.fixture
def fake(key_pair: tuple[bytes, bytes]) -> FakeGitHub:
    fake = FakeGitHub(public_key=key_pair[1])
    fake.repo(SLUG)
    return fake


@pytest.fixture
def gh(settings: Settings, key_pair: tuple[bytes, bytes], tmp_path: Path) -> Settings:
    return github_on(settings, key_pair, tmp_path).model_copy(update={"directives_enabled": True})


@pytest.fixture
def pull(fake: FakeGitHub) -> FakePull:
    return open_pull(fake)


@pytest.fixture
def client(gh: Settings, fake: FakeGitHub, pull: FakePull) -> Iterator[TestClient]:
    add_task(gh)
    with panel(gh, fake) as client:
        yield client


def pull_json(pull: FakePull) -> dict[str, Any]:
    """The fake's answer to GET pulls/{n}, for a scripted exchange."""
    return {
        "number": pull.number,
        "html_url": f"https://github.com/{SLUG}/pull/{pull.number}",
        "state": "open",
        "title": pull.title,
        "body": "",
        "merged_at": None,
        "head": {"ref": pull.head, "sha": pull.head_sha},
        "base": {"ref": pull.base, "sha": "0" * 40},
    }


def comment_rows(settings: Settings) -> list[Any]:
    return fetch(
        settings,
        "SELECT comment_id, state, commit_sha, review_id, submitted_at, body "
        "FROM review_comments ORDER BY created_at",
    )


def review_rows(settings: Settings) -> list[Any]:
    return fetch(
        settings,
        "SELECT review_id, state, event, body, github_review_id, github_url, error, "
        "commit_sha FROM code_reviews ORDER BY created_at",
    )


# --- the page ------------------------------------------------------------------------


def test_the_review_shows_the_files_and_their_commentable_lines(
    client: TestClient, gh: Settings, pull: FakePull
) -> None:
    response = client.get(URL)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["task_id"] == TASK
    assert (body["repo"], body["base_branch"], body["work_branch"]) == (
        "github.com/acme/widgets",
        "main",
        work_branch(TASK),
    )
    assert body["pr"] == {
        "number": pull.number,
        "url": f"https://github.com/{SLUG}/pull/{pull.number}",
        "state": "open",
        "head_sha": HEAD,
    }
    app_py, logo = body["files"]
    assert app_py["path"] == "src/app.py"
    assert app_py["commentable"] == {"LEFT": [10, 11, 12, 13], "RIGHT": [10, 11, 12, 13, 14]}
    assert logo["patch"] is None
    assert logo["commentable"] == {"LEFT": [], "RIGHT": []}
    assert body["files_cut"] is False
    assert (body["comments"], body["reviews"], body["runs"]) == ([], [], [])
    assert body["consult_session_id"] is None


def test_viewing_refreshes_the_tasks_head_commit(
    client: TestClient, gh: Settings, pull: FakePull
) -> None:
    pull.head_sha = NEW_HEAD

    assert client.get(URL).json()["pr"]["head_sha"] == NEW_HEAD

    assert get_task(gh).pr_head_sha == NEW_HEAD


def test_with_github_off_the_review_is_409(
    settings: Settings, fake: FakeGitHub, pull: FakePull
) -> None:
    add_task(settings)

    with panel(settings, fake) as client:
        response = client.get(URL)

    assert response.status_code == 409
    assert "GitHub is off" in response.json()["detail"]
    assert fake.api_requests() == []


def test_without_a_pull_request_the_review_is_409(gh: Settings, fake: FakeGitHub) -> None:
    add_task(gh, pr_number=None)

    with panel(gh, fake) as client:
        response = client.get(URL)

    assert response.status_code == 409
    assert "no pull request yet" in response.json()["detail"]


def test_an_unknown_task_is_404(client: TestClient) -> None:
    assert client.get("/api/tasks/nope/review").status_code == 404


def test_github_failing_is_502_with_its_message(client: TestClient, fake: FakeGitHub) -> None:
    fake.down = True

    response = client.get(URL)

    assert response.status_code == 502
    assert "GitHub" in response.json()["detail"]


# --- drafts ---------------------------------------------------------------------------


def test_a_draft_is_anchored_to_the_current_head(client: TestClient, gh: Settings) -> None:
    created = draft(client, 11, "LEFT", body="Why was this print removed?")

    assert created["state"] == "draft"
    assert created["author_kind"] == "human"
    assert (created["path"], created["line"], created["side"]) == ("src/app.py", 11, "LEFT")
    assert created["commit_sha"] == HEAD
    assert created["outdated"] is False
    listed = client.get(URL).json()["comments"]
    assert [c["comment_id"] for c in listed] == [created["comment_id"]]


@pytest.mark.parametrize(
    ("path", "line", "side"),
    [
        ("src/app.py", 99, "RIGHT"),
        ("src/app.py", 14, "LEFT"),
        ("logo.png", 1, "RIGHT"),
        ("not/in/the/pull.py", 1, "RIGHT"),
    ],
    ids=["line-outside-the-diff", "wrong-side", "binary-file", "file-not-in-the-pull"],
)
def test_a_line_github_would_refuse_is_422(
    client: TestClient, gh: Settings, path: str, line: int, side: str
) -> None:
    body = {"path": path, "line": line, "side": side, "body": "x"}

    response = client.post(f"{URL}/comments", json=body)

    assert response.status_code == 422
    assert comment_rows(gh) == []


@pytest.mark.parametrize(
    "body",
    [
        {"path": "src/app.py", "line": 11, "side": "RIGHT", "body": ""},
        {"path": "src/app.py", "line": 11, "side": "RIGHT", "body": "x" * 10_001},
        {"path": "src/app.py", "line": 11, "side": "RIGHT", "body": "a\x00b"},
        {"path": "src/app.py", "line": 0, "side": "RIGHT", "body": "x"},
        {"path": "src/app.py", "line": 11, "side": "UP", "body": "x"},
        {"path": "x" * 1001, "line": 11, "side": "RIGHT", "body": "x"},
        {"path": "src/app.py", "line": 11, "side": "RIGHT", "body": "x", "extra": 1},
    ],
    ids=["blank", "too-long", "nul", "line-zero", "bad-side", "path-too-long", "extra-field"],
)
def test_invalid_draft_input_is_422(client: TestClient, gh: Settings, body: dict[str, Any]) -> None:
    assert client.post(f"{URL}/comments", json=body).status_code == 422
    assert comment_rows(gh) == []


def test_a_draft_can_be_edited_and_discarded(client: TestClient, gh: Settings) -> None:
    created = draft(client)
    comment_url = f"{URL}/comments/{created['comment_id']}"

    edited = client.patch(comment_url, json={"body": "Call it `message`."})
    discarded = client.delete(comment_url)

    assert edited.status_code == 200, edited.text
    assert edited.json()["body"] == "Call it `message`."
    assert discarded.status_code == 204
    assert client.get(URL).json()["comments"] == []
    assert [row.state for row in comment_rows(gh)] == ["discarded"]


def test_a_discarded_comment_cannot_be_edited(client: TestClient) -> None:
    created = draft(client)
    comment_url = f"{URL}/comments/{created['comment_id']}"
    client.delete(comment_url)

    assert client.patch(comment_url, json={"body": "again"}).status_code == 409
    assert client.delete(comment_url).status_code == 409


def test_an_unknown_comment_is_404(client: TestClient) -> None:
    assert client.patch(f"{URL}/comments/nope", json={"body": "x"}).status_code == 404
    assert client.delete(f"{URL}/comments/nope").status_code == 404


def test_a_draft_on_an_old_head_is_shown_outdated(client: TestClient, pull: FakePull) -> None:
    created = draft(client)
    pull.head_sha = NEW_HEAD

    listed = client.get(URL).json()["comments"]

    assert [(c["comment_id"], c["outdated"]) for c in listed] == [(created["comment_id"], True)]


# --- submitting ----------------------------------------------------------------------


def test_submit_posts_the_current_heads_drafts_as_one_review(
    client: TestClient, gh: Settings, fake: FakeGitHub, pull: FakePull
) -> None:
    old = draft(client, 11, body="On the old head.")
    pull.head_sha = NEW_HEAD
    first = draft(client, 12, body="Print once.")
    second = draft(client, 11, "LEFT", body="Keep the old print?")

    response = client.post(
        f"{URL}/submit", json={"event": "REQUEST_CHANGES", "body": "Two things, @team."}
    )

    assert response.status_code == 200, response.text
    sent = fake.repo(SLUG).reviews
    assert len(sent) == 1
    assert sent[0]["commit_id"] == NEW_HEAD
    assert sent[0]["event"] == "REQUEST_CHANGES"
    # The operator's own text goes as written.
    assert sent[0]["body"] == "Two things, @team."
    assert sent[0]["comments"] == [
        {"path": "src/app.py", "line": 12, "side": "RIGHT", "body": "Print once."},
        {"path": "src/app.py", "line": 11, "side": "LEFT", "body": "Keep the old print?"},
    ]
    review = response.json()
    assert review["state"] == "submitted"
    assert review["github_review_id"] == 1001
    assert review["github_url"] == f"https://github.com/{SLUG}/pull/1#pullrequestreview-1001"
    states = {row.comment_id: (row.state, row.review_id) for row in comment_rows(gh)}
    assert states == {
        old["comment_id"]: ("draft", None),
        first["comment_id"]: ("submitted", review["review_id"]),
        second["comment_id"]: ("submitted", review["review_id"]),
    }
    (stored,) = review_rows(gh)
    assert (stored.state, stored.commit_sha, stored.github_review_id) == (
        "submitted",
        NEW_HEAD,
        1001,
    )


def test_a_submitted_comment_cannot_be_edited(client: TestClient) -> None:
    created = draft(client)
    client.post(f"{URL}/submit", json={"event": "COMMENT"})

    response = client.patch(f"{URL}/comments/{created['comment_id']}", json={"body": "later"})

    assert response.status_code == 409


def test_mentions_in_a_model_draft_are_made_inert(
    client: TestClient, gh: Settings, fake: FakeGitHub
) -> None:
    created = draft(client, body="Ask @alice about #12.")
    fetch(
        gh,
        "UPDATE review_comments SET author_kind = 'reviewer_model' WHERE comment_id = :id "
        "RETURNING 1",
        id=created["comment_id"],
    )

    assert client.post(f"{URL}/submit", json={"event": "COMMENT"}).status_code == 200

    (sent,) = fake.repo(SLUG).reviews[0]["comments"]
    assert sent["body"] == "Ask @\u200dalice about #\u200d12."


@pytest.mark.parametrize("event", ["COMMENT", "REQUEST_CHANGES"])
def test_an_empty_review_that_github_needs_text_for_is_422(
    client: TestClient, gh: Settings, fake: FakeGitHub, event: str
) -> None:
    response = client.post(f"{URL}/submit", json={"event": event})

    assert response.status_code == 422
    assert fake.repo(SLUG).reviews == []
    assert review_rows(gh) == []


def test_an_approval_needs_no_text(client: TestClient, fake: FakeGitHub) -> None:
    response = client.post(f"{URL}/submit", json={"event": "APPROVE"})

    assert response.status_code == 200, response.text
    assert fake.repo(SLUG).reviews[0]["event"] == "APPROVE"
    assert "body" not in fake.repo(SLUG).reviews[0]


def test_a_refused_review_is_stored_as_failed_and_the_drafts_stay(
    client: TestClient, gh: Settings, fake: FakeGitHub, pull: FakePull
) -> None:
    created = draft(client)
    fake.scripted.extend(
        [
            (200, pull_json(pull), {}),
            (422, {"message": "Validation Failed: line could not be resolved"}, {}),
        ]
    )

    response = client.post(f"{URL}/submit", json={"event": "COMMENT", "body": "See inline."})

    assert response.status_code == 502
    assert "line could not be resolved" in response.json()["detail"]
    (stored,) = review_rows(gh)
    assert stored.state == "failed"
    assert "line could not be resolved" in stored.error
    assert stored.github_review_id is None
    assert [(row.comment_id, row.state) for row in comment_rows(gh)] == [
        (created["comment_id"], "draft")
    ]
    assert client.get(URL).json()["reviews"][0]["state"] == "failed"


def add_pending(settings: Settings, *, ago: timedelta) -> None:
    """A review some other submit is sending (or was, when it died)."""
    fetch(
        settings,
        "INSERT INTO code_reviews (review_id, task_id, pr_number, commit_sha, event, state, "
        "actor_kind, actor_id, created_at) VALUES ('r-other', :task, 1, :sha, 'COMMENT', "
        "'pending', 'human', 'owner', now() - CAST(:ago AS interval)) RETURNING 1",
        task=TASK,
        sha=HEAD,
        ago=ago,
    )


def test_a_submit_while_another_is_in_flight_is_409_and_sends_nothing(
    client: TestClient, gh: Settings, fake: FakeGitHub
) -> None:
    created = draft(client)
    add_pending(gh, ago=timedelta(seconds=5))

    response = client.post(f"{URL}/submit", json={"event": "COMMENT"})

    assert response.status_code == 409
    assert "being submitted" in response.json()["detail"]
    assert fake.repo(SLUG).reviews == []
    assert [row.state for row in review_rows(gh)] == ["pending"]
    assert [(row.comment_id, row.state) for row in comment_rows(gh)] == [
        (created["comment_id"], "draft")
    ]


def test_a_pending_review_of_a_dead_submit_does_not_block_the_next(
    client: TestClient, gh: Settings, fake: FakeGitHub
) -> None:
    draft(client)
    add_pending(gh, ago=PENDING_STALE_AFTER + timedelta(minutes=1))

    response = client.post(f"{URL}/submit", json={"event": "COMMENT"})

    assert response.status_code == 200, response.text
    assert len(fake.repo(SLUG).reviews) == 1
    states = {row.review_id: (row.state, row.error) for row in review_rows(gh)}
    assert states == {
        "r-other": ("failed", STALE_PENDING_ERROR),
        response.json()["review_id"]: ("submitted", None),
    }


def test_two_submits_at_once_post_one_review(
    client: TestClient, gh: Settings, fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft(client)
    github = GitHubClient(gh, transport=fake.transport())
    send = github.submit_review
    request = SubmitIn(event=ReviewEvent.COMMENT)

    async def race() -> list[str]:
        refused = asyncio.Event()

        async def held(*args: Any, **kwargs: Any) -> SubmittedReview:
            # The submit that got through waits at GitHub's door until the
            # other one is answered, so both are in flight together. Were
            # both let through, each would post after the timeout.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(refused.wait(), timeout=5)
            return await send(*args, **kwargs)

        monkeypatch.setattr(github, "submit_review", held)
        engine = create_engine(gh.database_url)
        sessions = create_session_factory(engine)

        async def one() -> str:
            async with sessions() as db:
                try:
                    review = await submit.submit(db, OWNER, github, TASK, request, settings=gh)
                except Conflict:
                    refused.set()
                    return "refused"
                await db.commit()
                return review.state

        try:
            return list(await asyncio.gather(one(), one()))
        finally:
            await github.close()
            await engine.dispose()

    outcomes = asyncio.run(race())

    assert sorted(outcomes) == ["refused", "submitted"]
    assert len(fake.repo(SLUG).reviews) == 1
    assert [row.state for row in review_rows(gh)] == ["submitted"]


# --- consulting the session -------------------------------------------------------------


def test_a_question_goes_to_the_session_that_last_held_the_task(
    client: TestClient, gh: Settings
) -> None:
    add_assignment(gh, "s-old", claimed_ago=timedelta(hours=3), assignment_id="a1")
    add_assignment(gh, "s-last", claimed_ago=timedelta(hours=1), assignment_id="a2")

    response = client.post(
        f"{URL}/consult",
        json={"path": "src/app.py", "line": 12, "question": "Why print twice?"},
    )

    assert response.status_code == 201, response.text
    answer = response.json()
    assert answer["session_id"] == "s-last"
    (row,) = fetch(
        gh,
        "SELECT directive_id, session_id, kind, payload FROM directives",
    )
    assert (row.directive_id, row.session_id, row.kind) == (
        answer["message_id"],
        "s-last",
        "operator_message",
    )
    assert row.payload["text"] == (
        f"About src/app.py:12 on branch {work_branch(TASK)} (PR #1): Why print twice?"
    )
    assert client.get(URL).json()["consult_session_id"] == "s-last"


def test_a_question_about_a_whole_file_names_no_line(client: TestClient, gh: Settings) -> None:
    add_assignment(gh, "s1", claimed_ago=timedelta(hours=1), assignment_id="a1")

    response = client.post(f"{URL}/consult", json={"path": "logo.png", "question": "Why?"})

    assert response.status_code == 201, response.text
    (row,) = fetch(gh, "SELECT payload FROM directives")
    assert row.payload["text"] == f"About logo.png on branch {work_branch(TASK)} (PR #1): Why?"


def test_a_question_without_a_session_is_409(client: TestClient, gh: Settings) -> None:
    response = client.post(f"{URL}/consult", json={"path": "src/app.py", "question": "Why?"})

    assert response.status_code == 409
    assert fetch(gh, "SELECT count(*) FROM directives")[0][0] == 0


# --- who may do it, and the record -------------------------------------------------------


def test_every_route_needs_the_panel_login(client: TestClient) -> None:
    created = draft(client)
    token = enroll_machine(client)
    client.cookies.clear()
    comment_url = f"{URL}/comments/{created['comment_id']}"
    new_draft = {"path": "src/app.py", "line": 11, "side": "RIGHT", "body": "x"}
    calls: list[tuple[str, str, dict[str, Any] | None]] = [
        ("GET", URL, None),
        ("POST", f"{URL}/comments", new_draft),
        ("PATCH", comment_url, {"body": "x"}),
        ("DELETE", comment_url, None),
        ("POST", f"{URL}/submit", {"event": "APPROVE"}),
        ("POST", f"{URL}/consult", {"path": "src/app.py", "question": "x"}),
        ("POST", f"{URL}/model-run", None),
    ]

    for method, path, body in calls:
        assert client.request(method, path, json=body).status_code == 401, (method, path)
        machine = {"Authorization": f"Bearer {token}"}
        refused = client.request(method, path, json=body, headers=machine)
        assert refused.status_code == 401, (method, path)


def test_a_cross_origin_submit_is_refused_and_sends_nothing(
    client: TestClient, fake: FakeGitHub
) -> None:
    draft(client)

    response = client.post(
        f"{URL}/submit", json={"event": "COMMENT"}, headers={"Origin": "http://evil.example"}
    )

    assert response.status_code == 403
    assert fake.repo(SLUG).reviews == []


def test_every_write_is_audited(client: TestClient, gh: Settings) -> None:
    add_assignment(gh, "s1", claimed_ago=timedelta(hours=1), assignment_id="a1")
    created = draft(client)
    client.patch(f"{URL}/comments/{created['comment_id']}", json={"body": "Better."})
    second = draft(client, 12)
    client.delete(f"{URL}/comments/{second['comment_id']}")
    client.post(f"{URL}/submit", json={"event": "COMMENT"})
    client.post(f"{URL}/consult", json={"path": "src/app.py", "question": "Why?"})

    review_actions = [a for a in audit_actions(gh) if a.startswith("review.")]

    assert review_actions == [
        "review.comment",
        "review.comment",
        "review.comment",
        "review.comment",
        "review.submit",
        "review.consult",
    ]
