"""Model reviews of a task's pull request: ``POST .../review/model-run``
queues a run, and the ``review_model_run`` job drafts comments with the
review model. Never a real model or GitHub: the fake servers."""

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
from beacon.worker.registry import handlers
from tests.board_helpers import fetch, run_db
from tests.fakes.github_server import FakeGitHub, FakePull, make_key_pair
from tests.fakes.openai_server import FakeOpenAI, Reply
from tests.review_helpers import (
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
    review_ai_on,
)

URL = f"/api/tasks/{TASK}/review/model-run"
GUIDELINES = "Every public function has a docstring."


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
    return open_pull(fake)


@pytest.fixture
def client(on: Settings, fake: FakeGitHub, pull: FakePull) -> Iterator[TestClient]:
    add_task(on, project_id=add_project(on, GUIDELINES))
    with panel(on, fake) as client:
        yield client


def run_rows(settings: Settings) -> list[Any]:
    return fetch(
        settings,
        "SELECT run_id, status, model, commit_sha, summary, error, comment_count, "
        "started_at, finished_at FROM review_runs ORDER BY created_at",
    )


def start(client: TestClient) -> dict[str, Any]:
    response = client.post(URL)
    assert response.status_code == 201, response.text
    run: dict[str, Any] = response.json()
    return run


def run_job(settings: Settings, run_id: str) -> None:
    run_db(settings, lambda db: handlers[jobs.RUN_JOB](db, {"run_id": run_id}))


def answer(summary: str, comments: list[dict[str, Any]]) -> Reply:
    return Reply(content=json.dumps({"summary": summary, "comments": comments}))


# --- queueing ---------------------------------------------------------------------------


def test_a_model_run_is_queued_with_its_job(client: TestClient, on: Settings) -> None:
    run = start(client)

    assert run["status"] == "queued"
    assert (run["model"], run["commit_sha"]) == (REVIEW_MODEL, HEAD)
    (row,) = run_rows(on)
    assert (row.run_id, row.status) == (run["run_id"], "queued")
    jobs_rows = fetch(on, "SELECT kind, payload FROM jobs")
    assert [(j.kind, j.payload) for j in jobs_rows] == [(jobs.RUN_JOB, {"run_id": run["run_id"]})]
    assert "review.model_run" in audit_actions(on)
    assert [r["run_id"] for r in client.get(f"/api/tasks/{TASK}/review").json()["runs"]] == [
        run["run_id"]
    ]


def test_a_second_run_while_one_is_open_is_409(client: TestClient, on: Settings) -> None:
    start(client)

    response = client.post(URL)

    assert response.status_code == 409
    assert len(run_rows(on)) == 1


def test_a_run_that_never_finished_does_not_block_the_next(
    client: TestClient, on: Settings
) -> None:
    stuck = start(client)
    fetch(
        on,
        "UPDATE review_runs SET status = 'running', created_at = now() - CAST(:ago AS interval) "
        "WHERE run_id = :id RETURNING 1",
        ago=jobs.STALE_AFTER + timedelta(minutes=1),
        id=stuck["run_id"],
    )

    fresh = start(client)

    statuses = {row.run_id: (row.status, row.error) for row in run_rows(on)}
    assert statuses[fresh["run_id"]] == ("queued", None)
    assert statuses[stuck["run_id"]][0] == "failed"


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


# --- the job ----------------------------------------------------------------------------


def test_the_job_stores_the_models_drafts_and_summary(
    client: TestClient, on: Settings, fake_model: FakeOpenAI
) -> None:
    run = start(client)
    fake_model.script.append(
        answer(
            "Small change; one naming issue.",
            [{"path": "src/app.py", "line": 11, "side": "RIGHT", "body": "Name it greeting_line."}],
        )
    )

    run_job(on, run["run_id"])

    (row,) = run_rows(on)
    assert row.status == "done"
    assert row.comment_count == 1
    assert row.error is None
    assert row.started_at is not None and row.finished_at is not None
    assert row.summary == (
        "Small change; one naming issue.\n\nNot reviewed (no readable diff or no room "
        "for it): logo.png."
    )
    # The model read the guidelines of the task's project.
    assert GUIDELINES in fake_model.chat_requests[0]["messages"][0]["content"]
    drafts = fetch(
        on,
        "SELECT author_kind, run_id, commit_sha, path, line, side, body, state "
        "FROM review_comments",
    )
    assert [tuple(d) for d in drafts] == [
        (
            "reviewer_model",
            run["run_id"],
            HEAD,
            "src/app.py",
            11,
            "RIGHT",
            "Name it greeting_line.",
            "draft",
        )
    ]
    page = client.get(f"/api/tasks/{TASK}/review").json()
    assert page["runs"][0]["status"] == "done"
    assert page["comments"][0]["author_kind"] == "reviewer_model"


def test_the_drafts_anchor_to_the_head_the_model_read(
    client: TestClient, on: Settings, fake_model: FakeOpenAI, pull: FakePull
) -> None:
    run = start(client)
    pull.head_sha = "c" * 40
    fake_model.script.append(
        answer("ok", [{"path": "src/app.py", "line": 12, "side": "RIGHT", "body": "Fine."}])
    )

    run_job(on, run["run_id"])

    assert run_rows(on)[0].commit_sha == "c" * 40
    assert fetch(on, "SELECT commit_sha FROM review_comments")[0][0] == "c" * 40


def test_a_failing_model_marks_the_run_failed(
    client: TestClient, on: Settings, fake_model: FakeOpenAI
) -> None:
    run = start(client)
    fake_model.down = True

    run_job(on, run["run_id"])

    (row,) = run_rows(on)
    assert row.status == "failed"
    assert row.error
    assert row.finished_at is not None
    assert fetch(on, "SELECT count(*) FROM review_comments")[0][0] == 0


def test_a_failing_github_marks_the_run_failed(
    client: TestClient, on: Settings, fake: FakeGitHub
) -> None:
    run = start(client)
    fake.down = True

    run_job(on, run["run_id"])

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

    run_job(on, run["run_id"])

    (row,) = run_rows(on)
    assert (row.status, row.error) == ("failed", "gave up")
    assert fake_model.chat_requests == []
