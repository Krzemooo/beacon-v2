"""The pull-request sync: the ``github_pr_link`` job (after a task's ``done``
report) and the ``github_pr_sync`` poll, against the fake GitHub API."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.board import branches
from beacon.config import Settings
from beacon.domain.reviews import PrState, work_branch
from beacon.domain.tasks import TaskStatus
from beacon.github import sync
from beacon.github.client import GitHubClient, GitHubUnavailable
from beacon.models import AuditEntry, Task
from beacon.worker.registry import handlers, schedule
from tests.board_helpers import run_db
from tests.fakes.github_server import FakeGitHub, github_settings, make_key_pair

REPO = "github.com/acme/widgets"
SLUG = "acme/widgets"


@pytest.fixture
def key_pair() -> tuple[bytes, bytes]:
    return make_key_pair()


@pytest.fixture
def fake(key_pair: tuple[bytes, bytes]) -> FakeGitHub:
    fake = FakeGitHub(public_key=key_pair[1])
    fake.repo(SLUG)
    return fake


@pytest.fixture
def gh(
    settings: Settings,
    fake: FakeGitHub,
    key_pair: tuple[bytes, bytes],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Settings:
    """GitHub on, against the fake, for the registered jobs too."""
    key_file = tmp_path / "app.pem"
    key_file.write_bytes(key_pair[0])
    on = github_settings(settings, key_file)
    monkeypatch.setattr(sync, "get_settings", lambda: on)
    monkeypatch.setattr(sync, "shared", lambda s: GitHubClient(s, transport=fake.transport()))
    return on


def add_task(
    settings: Settings,
    task_id: str = "t1",
    *,
    status: TaskStatus = TaskStatus.REVIEW,
    branch: bool = True,
    result: str | None = "All done.",
    pr_number: int | None = None,
    pr_state: PrState | None = None,
    checked_ago: timedelta | None = None,
) -> None:
    async def go(db: AsyncSession) -> None:
        now = datetime.now(UTC)
        db.add(
            Task(
                task_id=task_id,
                title=f"Task {task_id}",
                brief="do it",
                status=status,
                result=result,
                created_at=now,
                updated_at=now,
                created_by_kind="human",
                created_by_id="owner",
                repo=REPO if branch else None,
                base_branch="develop" if branch else None,
                work_branch=work_branch(task_id) if branch else None,
                pr_number=pr_number,
                pr_state=pr_state.value if pr_state is not None else None,
                pr_checked_at=now - checked_ago if checked_ago is not None else None,
            )
        )

    run_db(settings, go)


def get_task(settings: Settings, task_id: str = "t1") -> Task:
    async def go(db: AsyncSession) -> Task:
        task = await db.get(Task, task_id)
        assert task is not None
        return task

    return run_db(settings, go)


def audit_actions(settings: Settings) -> list[tuple[str, str | None]]:
    async def go(db: AsyncSession) -> list[tuple[str, str | None]]:
        rows = await db.execute(
            select(AuditEntry.action, AuditEntry.target).order_by(AuditEntry.id)
        )
        return [(row.action, row.target) for row in rows]

    return run_db(settings, go)


def link(settings: Settings, payload: dict[str, Any] | None = None) -> None:
    run_db(settings, lambda db: handlers[branches.PR_LINK_JOB](db, payload or {"task_id": "t1"}))


def poll(settings: Settings) -> None:
    run_db(settings, lambda db: handlers[sync.SYNC_JOB](db, {}))


def posts(fake: FakeGitHub) -> list[str]:
    return [r.path for r in fake.api_requests() if r.method == "POST"]


# --- the link job ----------------------------------------------------------------------------


def test_an_existing_pull_is_linked(gh: Settings, fake: FakeGitHub) -> None:
    add_task(gh)
    pull = fake.add_pull(SLUG, head="beacon/t1", base="develop", head_sha="a" * 40)

    link(gh)

    task = get_task(gh)
    assert (task.pr_number, task.pr_url, task.pr_state, task.pr_head_sha) == (
        pull.number,
        f"https://github.com/acme/widgets/pull/{pull.number}",
        "open",
        "a" * 40,
    )
    assert task.pr_checked_at is not None
    assert posts(fake) == []
    assert audit_actions(gh) == [("task.pr_linked", "t1")]


def test_a_task_in_review_with_a_pushed_branch_gets_a_pull(gh: Settings, fake: FakeGitHub) -> None:
    add_task(gh, result="Fixed it, thanks @octocat and @acme/team. Fixes #12.")
    fake.repo(SLUG).branches.add("beacon/t1")

    link(gh)

    (opened,) = fake.repo(SLUG).pulls
    assert (opened.head, opened.base, opened.title) == ("beacon/t1", "develop", "Task t1")
    assert opened.body == (
        "Beacon task t1\n\nFixed it, thanks @\u200doctocat and @\u200dacme/team. Fixes #\u200d12."
    )
    task = get_task(gh)
    assert (task.pr_number, task.pr_state) == (opened.number, "open")
    assert audit_actions(gh) == [("task.pr_opened", "t1")]


def test_the_body_of_an_opened_pull_is_capped(gh: Settings, fake: FakeGitHub) -> None:
    add_task(gh, result="x" * 10_000)
    fake.repo(SLUG).branches.add("beacon/t1")

    link(gh)

    (opened,) = fake.repo(SLUG).pulls
    assert len(opened.body) == sync.MAX_BODY_CHARS
    assert opened.body.startswith("Beacon task t1\n\nxxx")


def test_a_task_still_in_progress_without_a_pull_is_only_stamped(
    gh: Settings, fake: FakeGitHub
) -> None:
    add_task(gh, status=TaskStatus.IN_PROGRESS)
    fake.repo(SLUG).branches.add("beacon/t1")

    link(gh)

    task = get_task(gh)
    assert task.pr_number is None
    assert task.pr_checked_at is not None
    assert posts(fake) == []
    assert audit_actions(gh) == []


def test_a_task_in_review_without_a_pushed_branch_opens_nothing(
    gh: Settings, fake: FakeGitHub
) -> None:
    add_task(gh)

    link(gh)

    assert fake.repo(SLUG).pulls == []
    assert get_task(gh).pr_number is None


def test_a_task_without_a_branch_is_left_alone(gh: Settings, fake: FakeGitHub) -> None:
    add_task(gh, branch=False)

    link(gh)

    assert fake.requests == []
    assert get_task(gh).pr_checked_at is None


def test_a_pull_opened_meanwhile_is_linked_instead(gh: Settings, fake: FakeGitHub) -> None:
    add_task(gh)
    pull = fake.add_pull(SLUG, head="beacon/t1")
    # The first search misses it (the agent opened it a moment later).
    fake.scripted.append((200, [], {}))

    link(gh)

    assert len(fake.repo(SLUG).pulls) == 1
    assert get_task(gh).pr_number == pull.number
    assert audit_actions(gh) == [("task.pr_linked", "t1")]


def test_github_down_fails_the_link_job_so_it_is_retried(gh: Settings, fake: FakeGitHub) -> None:
    add_task(gh)
    fake.down = True

    with pytest.raises(GitHubUnavailable):
        link(gh)

    task = get_task(gh)
    assert task.pr_number is None
    assert task.pr_checked_at is not None


def test_github_switched_off_links_nothing(
    gh: Settings, fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    off = gh.model_copy(update={"github_enabled": False})
    monkeypatch.setattr(sync, "get_settings", lambda: off)
    add_task(gh)
    fake.add_pull(SLUG, head="beacon/t1")

    link(gh)
    poll(gh)

    assert fake.requests == []
    assert get_task(gh).pr_checked_at is None


def test_an_unknown_task_is_nothing_to_do(gh: Settings, fake: FakeGitHub) -> None:
    link(gh, {"task_id": "nope"})

    assert fake.requests == []


# --- the poll --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("merged", "expected"),
    [(True, "merged"), (False, "closed")],
    ids=["merged", "closed"],
)
def test_the_poll_follows_the_state_of_an_open_pull(
    gh: Settings, fake: FakeGitHub, merged: bool, expected: str
) -> None:
    pull = fake.add_pull(SLUG, head="beacon/t1", state="closed", merged=merged)
    add_task(gh, status=TaskStatus.DONE, pr_number=pull.number, pr_state=PrState.OPEN)

    poll(gh)

    assert get_task(gh).pr_state == expected


def test_the_poll_skips_tasks_it_has_nothing_to_learn_about(gh: Settings, fake: FakeGitHub) -> None:
    add_task(gh, "queued", status=TaskStatus.QUEUED)
    add_task(gh, "merged", status=TaskStatus.DONE, pr_number=1, pr_state=PrState.MERGED)
    add_task(gh, "plain", status=TaskStatus.IN_PROGRESS, branch=False)
    add_task(gh, "working", status=TaskStatus.IN_PROGRESS)

    poll(gh)

    assert [r.query.get("head") for r in fake.api_requests()] == ["acme:beacon/working"]


def test_the_poll_takes_the_least_recently_checked_first(
    gh: Settings, fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sync, "BATCH", 2)
    add_task(gh, "recent", status=TaskStatus.IN_PROGRESS, checked_ago=timedelta(minutes=1))
    add_task(gh, "old", status=TaskStatus.IN_PROGRESS, checked_ago=timedelta(hours=1))
    add_task(gh, "never", status=TaskStatus.IN_PROGRESS)

    poll(gh)

    assert [r.query.get("head") for r in fake.api_requests()] == [
        "acme:beacon/never",
        "acme:beacon/old",
    ]


def test_one_task_failing_does_not_stop_the_poll(gh: Settings, fake: FakeGitHub) -> None:
    add_task(gh, "lost", status=TaskStatus.IN_PROGRESS)
    add_task(gh, "t1", status=TaskStatus.IN_PROGRESS, checked_ago=timedelta(minutes=1))
    pull = fake.add_pull(SLUG, head="beacon/t1")
    fake.scripted.append((404, {"message": "Not Found"}, {}))  # the first task's search

    poll(gh)

    assert get_task(gh, "lost").pr_checked_at is not None
    assert get_task(gh, "t1").pr_number == pull.number


def test_github_down_ends_the_poll_quietly(gh: Settings, fake: FakeGitHub) -> None:
    add_task(gh, "a", status=TaskStatus.IN_PROGRESS)
    add_task(gh, "b", status=TaskStatus.IN_PROGRESS)
    fake.down = True

    poll(gh)

    # One attempt: the rest waits for the next period.
    assert len(fake.requests) == 1
    assert get_task(gh, "a").pr_number is None


def test_the_poll_is_scheduled_only_with_github_on(gh: Settings) -> None:
    item = schedule[sync.SYNC_JOB]

    assert item.when(gh)
    assert not item.when(gh.model_copy(update={"github_enabled": False}))
