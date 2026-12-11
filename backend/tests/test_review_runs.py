"""Model reviews of a task's pull request: ``POST .../review/model-run``
queues a run, and the chain of ``review_model_run`` jobs reviews one changed
file per step, then the whole pull request. Never a real model or GitHub:
the fake servers."""

import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from beacon.config import Settings
from beacon.github.client import GitHubClient
from beacon.review_model import client as review_client
from beacon.review_model.client import ReviewModelClient
from beacon.reviews import jobs
from beacon.reviews.run_rows import CONTEXT_MISSING
from beacon.worker.registry import handlers
from tests.board_helpers import fetch, run_db
from tests.fakes.github_server import FakeFile, FakeGitHub, FakePull, make_key_pair
from tests.fakes.openai_server import FakeOpenAI, Reply
from tests.review_helpers import (
    APP_SOURCE,
    HEAD,
    REVIEW_MODEL,
    SLUG,
    TASK,
    add_project,
    add_task,
    audit_actions,
    github_on,
    open_pull,
    panel,
    repo_archive,
    review_ai_on,
)

URL = f"/api/tasks/{TASK}/review/model-run"
GUIDELINES = "Every public function has a docstring."
UTIL_PATCH = "@@ -0,0 +1,2 @@\n+def shout(text):\n+    return text.upper()"
UTIL_SOURCE = "def shout(text):\n    return text.upper()\n"
NOT_REVIEWED = "Not reviewed (no readable diff or no room for it): logo.png."


@pytest.fixture
def key_pair() -> tuple[bytes, bytes]:
    return make_key_pair()


@pytest.fixture
def fake(key_pair: tuple[bytes, bytes]) -> FakeGitHub:
    fake = FakeGitHub(public_key=key_pair[1])
    fake.repo(SLUG)
    return fake


@pytest.fixture
def fake_model(monkeypatch: pytest.MonkeyPatch) -> FakeOpenAI:
    fake = FakeOpenAI(models=[REVIEW_MODEL])
    monkeypatch.setattr(review_client, "transport", fake.transport())
    return fake


@pytest.fixture
def on(
    settings: Settings,
    key_pair: tuple[bytes, bytes],
    tmp_path: Path,
    fake: FakeGitHub,
    fake_model: FakeOpenAI,
    monkeypatch: pytest.MonkeyPatch,
) -> Settings:
    """GitHub and the review model on, against the fakes, for the job too."""
    configured = review_ai_on(github_on(settings, key_pair, tmp_path))
    monkeypatch.setattr(jobs, "get_settings", lambda: configured)
    monkeypatch.setattr(
        jobs, "shared_github", lambda s: GitHubClient(s, transport=fake.transport())
    )
    monkeypatch.setattr(jobs, "shared_model", lambda s: ReviewModelClient(s))
    return configured


@pytest.fixture
def pull(fake: FakeGitHub) -> FakePull:
    """The task's pull request, and the repository at its head."""
    pull = open_pull(fake)
    fake.repo(SLUG).tarballs[HEAD] = repo_archive(
        {"src/app.py": APP_SOURCE, "src/util.py": UTIL_SOURCE, "README.md": "widgets\n"}
    )
    return pull


@pytest.fixture
def client(on: Settings, fake: FakeGitHub, pull: FakePull) -> Iterator[TestClient]:
    add_task(on, project_id=add_project(on, GUIDELINES))
    with panel(on, fake) as client:
        yield client


def add_util(fake: FakeGitHub, pull: FakePull) -> None:
    """A second changed file the model can review."""
    util = FakeFile("src/util.py", status="added", additions=2, deletions=0, patch=UTIL_PATCH)
    fake.repo(SLUG).files[pull.number].append(util)


def run_rows(settings: Settings) -> list[Any]:
    return fetch(
        settings,
        "SELECT run_id, status, model, commit_sha, summary, error, comment_count, "
        "units_total, units_done, unverified_count, repeat_count, created_at, started_at, "
        "finished_at FROM review_runs ORDER BY created_at",
    )


def draft_rows(settings: Settings) -> list[Any]:
    return fetch(
        settings,
        "SELECT author_kind, commit_sha, path, line, side, body, state, evidence "
        "FROM review_comments ORDER BY path, line",
    )


def start(client: TestClient) -> dict[str, Any]:
    response = client.post(URL)
    assert response.status_code == 201, response.text
    run: dict[str, Any] = response.json()
    return run


def queued_steps(settings: Settings) -> list[dict[str, Any]]:
    rows = fetch(
        settings, "SELECT payload FROM jobs WHERE kind = :kind ORDER BY id", kind=jobs.RUN_JOB
    )
    return [row.payload for row in rows]


def run_step(settings: Settings, number: int) -> None:
    """Run the job of step ``number``, as the worker would."""
    payload = queued_steps(settings)[number]
    run_db(settings, lambda db: handlers[jobs.RUN_JOB](db, payload))


def run_chain(settings: Settings) -> None:
    """Run every job of the chain, each step queueing the next."""
    done = 0
    while done < len(queued_steps(settings)):
        run_step(settings, done)
        done += 1


def answer(summary: str, comments: list[dict[str, Any]], **extra: Any) -> Reply:
    return Reply(content=json.dumps({"summary": summary, "comments": comments, **extra}))


def on_app(line: int, body: str, evidence: str) -> dict[str, Any]:
    return {
        "path": "src/app.py",
        "line": line,
        "side": "RIGHT",
        "body": body,
        "evidence": [evidence],
    }


def on_util(line: int, body: str, evidence: str) -> dict[str, Any]:
    return {
        "path": "src/util.py",
        "line": line,
        "side": "RIGHT",
        "body": body,
        "evidence": [evidence],
    }


NAMING = on_app(11, "Name it greeting_line.", 'message = f"{greeting}, {name}"')


# --- queueing ---------------------------------------------------------------------------


def test_a_model_run_is_queued_with_its_first_step(client: TestClient, on: Settings) -> None:
    run = start(client)

    assert run["status"] == "queued"
    assert (run["model"], run["commit_sha"]) == (REVIEW_MODEL, HEAD)
    assert (run["units_total"], run["units_done"]) == (None, 0)
    (row,) = run_rows(on)
    assert (row.run_id, row.status) == (run["run_id"], "queued")
    assert queued_steps(on) == [{"run_id": run["run_id"], "step": 0}]
    assert "review.model_run" in audit_actions(on)
    assert [r["run_id"] for r in client.get(f"/api/tasks/{TASK}/review").json()["runs"]] == [
        run["run_id"]
    ]


def test_a_second_run_while_one_is_open_is_409(client: TestClient, on: Settings) -> None:
    start(client)

    response = client.post(URL)

    assert response.status_code == 409
    assert len(run_rows(on)) == 1


def backdate(settings: Settings, run_id: str, *, created: timedelta, progress: timedelta) -> None:
    fetch(
        settings,
        "UPDATE review_runs SET status = 'running', "
        "created_at = now() - CAST(:created AS interval), "
        "started_at = now() - CAST(:progress AS interval) WHERE run_id = :id RETURNING 1",
        created=created,
        progress=progress,
        id=run_id,
    )


def test_a_run_without_progress_for_too_long_does_not_block_the_next(
    client: TestClient, on: Settings
) -> None:
    stuck = start(client)
    late = jobs.STALE_AFTER + timedelta(minutes=1)
    backdate(on, stuck["run_id"], created=late, progress=late)

    fresh = start(client)

    statuses = {row.run_id: (row.status, row.error) for row in run_rows(on)}
    assert statuses[fresh["run_id"]] == ("queued", None)
    assert statuses[stuck["run_id"]][0] == "failed"


def test_a_long_run_that_still_progresses_is_not_given_up(client: TestClient, on: Settings) -> None:
    # Many files: started long ago, but its latest step began minutes ago.
    long = start(client)
    backdate(on, long["run_id"], created=jobs.STALE_AFTER * 3, progress=timedelta(minutes=5))

    response = client.post(URL)

    assert response.status_code == 409
    assert [row.status for row in run_rows(on)] == ["running"]


def test_with_the_review_model_off_a_run_is_409(
    settings: Settings, key_pair: tuple[bytes, bytes], tmp_path: Path, fake: FakeGitHub
) -> None:
    gh = github_on(settings, key_pair, tmp_path)
    open_pull(fake)
    add_task(gh)

    with panel(gh, fake) as client:
        response = client.post(URL)

    assert response.status_code == 409
    assert run_rows(gh) == []
    assert fetch(gh, "SELECT count(*) FROM jobs")[0][0] == 0


def test_without_a_pull_request_a_run_is_409(on: Settings, fake: FakeGitHub) -> None:
    add_task(on, pr_number=None)

    with panel(on, fake) as client:
        response = client.post(URL)

    assert response.status_code == 409
    assert run_rows(on) == []


# --- the chain of jobs ------------------------------------------------------------------


def test_the_first_step_pins_the_run_reviews_one_file_and_queues_the_next(
    client: TestClient, on: Settings, fake: FakeGitHub, fake_model: FakeOpenAI, pull: FakePull
) -> None:
    add_util(fake, pull)
    run = start(client)
    fake_model.script.append(answer("app: the greeting is printed.", [NAMING]))

    run_step(on, 0)

    (row,) = run_rows(on)
    assert (row.status, row.commit_sha, row.units_total, row.units_done) == (
        "running",
        HEAD,
        3,  # two files and the whole pull request
        1,
    )
    assert row.comment_count == 1
    assert [tuple(d) for d in draft_rows(on)] == [
        (
            "reviewer_model",
            HEAD,
            "src/app.py",
            11,
            "RIGHT",
            "Name it greeting_line.",
            "draft",
            'message = f"{greeting}, {name}"',
        )
    ]
    assert queued_steps(on)[1] == {"run_id": run["run_id"], "step": 1}
    page_run = client.get(f"/api/tasks/{TASK}/review").json()["runs"][0]
    assert (page_run["units_total"], page_run["units_done"]) == (3, 1)
    # The steps' notes for the last one are not a summary to show.
    assert page_run["summary"] is None


def test_the_chain_reviews_each_file_then_consolidates_the_pull_request(
    client: TestClient, on: Settings, fake: FakeGitHub, fake_model: FakeOpenAI, pull: FakePull
) -> None:
    add_util(fake, pull)
    start(client)
    invented = on_app(12, "print is shadowed by an import.", "from builtins import print")
    repeated = on_util(1, "Name it greeting_line.", "def shout(text):")
    across = on_util(2, "greet() should shout too.", "print(message)")
    fake_model.script.extend(
        [
            answer("app: the greeting is printed.", [NAMING, invented]),
            answer("util: shouting.", [repeated]),
            answer("Fine overall.", [across], duplicates=[2]),
        ]
    )

    run_chain(on)

    (row,) = run_rows(on)
    assert (row.status, row.error, row.units_total, row.units_done) == ("done", None, 3, 3)
    assert row.comment_count == 2
    # What the review could not do is counted, not written into the summary.
    assert row.summary == f"Fine overall.\n\n{NOT_REVIEWED}"
    assert (row.unverified_count, row.repeat_count) == (1, 1)
    assert row.started_at is not None and row.finished_at is not None
    assert [(d.path, d.line, d.body, d.state, d.evidence) for d in draft_rows(on)] == [
        ("src/app.py", 11, "Name it greeting_line.", "draft", 'message = f"{greeting}, {name}"'),
        ("src/util.py", 1, "Name it greeting_line.", "discarded", "def shout(text):"),
        ("src/util.py", 2, "greet() should shout too.", "draft", "print(message)"),
    ]
    assert {d.commit_sha for d in draft_rows(on)} == {HEAD}
    assert [step["step"] for step in queued_steps(on)] == [0, 1, 2]
    # Each call read the guidelines of the task's project; each file came
    # with the code around it.
    systems = [request["messages"][0]["content"] for request in fake_model.chat_requests]
    assert len(systems) == 3
    assert all(GUIDELINES in system for system in systems)
    first_user = fake_model.chat_requests[0]["messages"][1]["content"]
    assert "=== file after the change: src/app.py ===" in first_user
    assert "\n3| import logging\n" in first_user
    page = client.get(f"/api/tasks/{TASK}/review").json()
    assert page["runs"][0]["summary"] == row.summary
    assert (page["runs"][0]["unverified_count"], page["runs"][0]["repeat_count"]) == (1, 1)
    assert [(c["body"], c["evidence"]) for c in page["comments"]] == [
        ("Name it greeting_line.", 'message = f"{greeting}, {name}"'),
        ("greet() should shout too.", "print(message)"),
    ]


def test_a_finished_run_replaces_the_untouched_drafts_of_earlier_runs(
    client: TestClient, on: Settings, fake_model: FakeOpenAI
) -> None:
    printed = on_app(12, "Log it instead.", "print(message)")
    # The first run drafts two comments on the file, then fails at the summary.
    start(client)
    fake_model.script.append(answer("app: the greeting is printed.", [NAMING, printed]))
    run_step(on, 0)
    fake_model.down = True
    run_step(on, 1)
    assert [row.status for row in run_rows(on)] == ["failed"]
    # The operator rewrites one of them and writes one of their own.
    url = f"/api/tasks/{TASK}/review/comments"
    (rewritten,) = [
        c for c in client.get(f"/api/tasks/{TASK}/review").json()["comments"] if c["line"] == 12
    ]
    assert client.patch(f"{url}/{rewritten['comment_id']}", json={"body": "Use LOG."}).is_success
    own = {"path": "src/app.py", "line": 10, "side": "RIGHT", "body": "Why hello?"}
    assert client.post(url, json=own).status_code == 201

    fake_model.down = False
    start(client)
    fake_model.script.extend([answer("app: again.", [NAMING]), answer("Fine.", [])])
    run_chain(on)

    assert [row.status for row in run_rows(on)] == ["failed", "done"]
    assert sorted((d.author_kind, d.line, d.body, d.state) for d in draft_rows(on)) == [
        ("human", 10, "Why hello?", "draft"),
        # The first run's untouched draft gave way to the second run's.
        ("reviewer_model", 11, "Name it greeting_line.", "discarded"),
        ("reviewer_model", 11, "Name it greeting_line.", "draft"),
        # Rewritten by the operator: theirs now, kept.
        ("reviewer_model", 12, "Use LOG.", "draft"),
    ]


def test_a_pull_request_that_changes_mid_run_fails_the_run_and_keeps_the_drafts(
    client: TestClient, on: Settings, fake: FakeGitHub, fake_model: FakeOpenAI, pull: FakePull
) -> None:
    add_util(fake, pull)
    start(client)
    invented = on_app(12, "print is shadowed by an import.", "from builtins import print")
    fake_model.script.append(answer("app: the greeting is printed.", [NAMING, invented]))
    run_step(on, 0)
    pull.head_sha = "c" * 40

    run_step(on, 1)

    (row,) = run_rows(on)
    assert (row.status, row.error) == ("failed", jobs.HEAD_MOVED)
    assert row.summary == "src/app.py: app: the greeting is printed."
    # Counted for the files reviewed before the failure.
    assert row.unverified_count == 1
    assert row.finished_at is not None
    assert len(draft_rows(on)) == 1
    assert len(fake_model.chat_requests) == 1
    assert len(queued_steps(on)) == 2


def test_without_the_repository_each_file_is_reviewed_from_its_diff_and_the_summary_says_so(
    client: TestClient, on: Settings, fake: FakeGitHub, fake_model: FakeOpenAI
) -> None:
    del fake.repo(SLUG).tarballs[HEAD]
    start(client)
    fake_model.script.extend(
        [answer("app: fine.", [NAMING]), answer("Fine overall.", [], duplicates=[])]
    )

    run_chain(on)

    (row,) = run_rows(on)
    assert (row.status, row.comment_count) == ("done", 1)
    assert row.summary == f"Fine overall.\n\n{CONTEXT_MISSING}\n\n{NOT_REVIEWED}"
    first_user = fake_model.chat_requests[0]["messages"][1]["content"]
    assert "=== diff: src/app.py ===" in first_user
    assert "=== file after the change" not in first_user


def test_the_drafts_anchor_to_the_head_the_first_step_read(
    client: TestClient, on: Settings, fake: FakeGitHub, fake_model: FakeOpenAI, pull: FakePull
) -> None:
    run = start(client)
    pull.head_sha = "c" * 40
    fake_model.script.extend([answer("ok", [NAMING]), answer("ok", [])])

    run_chain(on)

    (row,) = run_rows(on)
    assert (row.run_id, row.status, row.commit_sha) == (run["run_id"], "done", "c" * 40)
    assert {d.commit_sha for d in draft_rows(on)} == {"c" * 40}


def test_with_no_file_the_model_can_read_the_run_is_done_in_one_step(
    client: TestClient, on: Settings, fake: FakeGitHub, fake_model: FakeOpenAI, pull: FakePull
) -> None:
    fake.repo(SLUG).files[pull.number] = [
        FakeFile("logo.png", status="added", additions=0, deletions=0, patch=None)
    ]
    start(client)

    run_chain(on)

    (row,) = run_rows(on)
    assert (row.status, row.units_total, row.units_done, row.comment_count) == ("done", 1, 1, 0)
    assert row.summary.startswith("Nothing was reviewed")
    assert fake_model.chat_requests == []
    assert len(queued_steps(on)) == 1


# --- failures -----------------------------------------------------------------------------


def test_a_failing_model_marks_the_run_failed(
    client: TestClient, on: Settings, fake_model: FakeOpenAI
) -> None:
    start(client)
    fake_model.down = True

    run_chain(on)

    (row,) = run_rows(on)
    assert row.status == "failed"
    assert row.error
    assert row.summary is None
    assert row.finished_at is not None
    assert fetch(on, "SELECT count(*) FROM review_comments")[0][0] == 0


def test_a_failing_github_marks_the_run_failed(
    client: TestClient, on: Settings, fake: FakeGitHub
) -> None:
    start(client)
    fake.down = True

    run_chain(on)

    (row,) = run_rows(on)
    assert row.status == "failed"
    assert "GitHub" in row.error


def test_a_run_that_is_no_longer_queued_is_left_alone(
    client: TestClient, on: Settings, fake_model: FakeOpenAI
) -> None:
    run = start(client)
    fetch(
        on,
        "UPDATE review_runs SET status = 'failed', error = 'gave up' WHERE run_id = :id "
        "RETURNING 1",
        id=run["run_id"],
    )

    run_chain(on)

    (row,) = run_rows(on)
    assert (row.status, row.error) == ("failed", "gave up")
    assert fake_model.chat_requests == []


def test_a_step_of_a_run_given_up_meanwhile_does_nothing(
    client: TestClient, on: Settings, fake: FakeGitHub, fake_model: FakeOpenAI, pull: FakePull
) -> None:
    add_util(fake, pull)
    run = start(client)
    fake_model.script.append(answer("app: fine.", [NAMING]))
    run_step(on, 0)
    fetch(
        on,
        "UPDATE review_runs SET status = 'failed', error = 'gave up' WHERE run_id = :id "
        "RETURNING 1",
        id=run["run_id"],
    )

    run_step(on, 1)

    (row,) = run_rows(on)
    assert (row.status, row.error, row.units_done) == ("failed", "gave up", 1)
    assert len(fake_model.chat_requests) == 1
