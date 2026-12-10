"""A task's pull request, found (or opened) and followed (docs/github.md).

The agent pushes ``beacon/<task_id>`` and usually opens the pull request
itself. Beacon never trusts a link from the agent: it asks GitHub for the
newest pull request whose head is the task's branch, and stores what GitHub
says (number, link, state, head commit) on the task.

Two worker jobs do it, because Beacon is LAN-only and gets no webhooks:

* ``github_pr_link`` (payload ``{"task_id"}``), queued when a session reports
  its task ``done`` (which lands in ``review``): link the pull request, or
  open one when the branch was pushed without it. GitHub down: the job fails
  and the worker retries it later.
* ``github_pr_sync``, every ``BEACON_GITHUB_PR_POLL_SECONDS``: the tasks with
  a branch that are being worked on or reviewed, or whose pull request is
  still open, least recently checked first, a bounded batch per run. One
  task's failure does not stop the others; GitHub down ends the run, and the
  next period tries again.

Both do nothing while ``BEACON_GITHUB_ENABLED`` is off.
"""

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Select, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit
from beacon.auth.principals import SYSTEM
from beacon.board import branches, service
from beacon.config import Settings, get_settings
from beacon.domain.reviews import PrState
from beacon.domain.tasks import TaskStatus
from beacon.github.client import (
    HTTP_UNPROCESSABLE,
    GitHubClient,
    GitHubError,
    GitHubUnavailable,
    PullRequest,
    shared,
)
from beacon.models import Task
from beacon.worker.registry import handler, periodic

log = logging.getLogger(__name__)

SYNC_JOB: Final = "github_pr_sync"
# Tasks per poll; the rest wait for the next one, least recently checked
# first, so every task gets its turn. Not Final: tests lower it.
BATCH = 50
# A pull request Beacon opens: its body (the task's result) and title, cut.
MAX_BODY_CHARS: Final = 4000
MAX_TITLE_CHARS: Final = 256
# The poll follows tasks in these states, and any task whose pull request
# is still open (a done task's pull request may be merged days later).
FOLLOWED_STATUSES: Final = (TaskStatus.IN_PROGRESS, TaskStatus.REVIEW)

# "@name" notifies a GitHub user or team, "#12" links (and "Fixes #12" closes)
# an issue. The result is the agent's text, so neither may work: a zero-width
# joiner after the sign keeps the text readable and makes GitHub ignore it.
_MENTION = re.compile(r"([@#])(?=[A-Za-z0-9])")
_ZERO_WIDTH_JOINER: Final = "\u200d"


class _LinkPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str = Field(min_length=1, max_length=200)


@dataclass(frozen=True, slots=True)
class _Branch:
    """What the sync needs of a task, read before the GitHub calls."""

    task_id: str
    status: TaskStatus
    repo: str
    base_branch: str
    work_branch: str
    title: str
    result: str | None


@dataclass(frozen=True, slots=True)
class _Found:
    pull: PullRequest | None
    opened: bool = False


def github_on(settings: Settings) -> bool:
    return settings.github_enabled


def neutralise(text: str) -> str:
    """``text`` with its @mentions and #references made inert on GitHub."""
    return _MENTION.sub(rf"\1{_ZERO_WIDTH_JOINER}", text)


def pull_body(task_id: str, result: str | None) -> str:
    """The body of a pull request Beacon opens for a task."""
    body = neutralise(f"Beacon task {task_id}\n\n{result or ''}".rstrip())
    if len(body) > MAX_BODY_CHARS:
        body = body[: MAX_BODY_CHARS - 1] + "…"
    return body


async def sync_task(db: AsyncSession, client: GitHubClient, task: Task) -> None:
    """Find the pull request of ``task``'s branch (or open it) and store it.

    A task in ``review`` whose branch is on GitHub without a pull request
    gets one, from its branch into its base. ``pr_checked_at`` is stamped
    even when GitHub fails, so a task that keeps failing goes to the back of
    the poll's queue instead of starving the others.

    Like ``ai.summaries.summarize``, this ends its own transactions: no
    transaction (or row lock) is open during the GitHub calls, then one short
    transaction locks the task, writes and commits. Anything the caller left
    uncommitted in ``db`` is rolled back first.

    Raises:
        GitHubError: GitHub failed (``GitHubUnavailable``: it is down or
            misconfigured); the stamp is committed all the same.
    """
    if task.repo is None or task.base_branch is None or task.work_branch is None:
        return
    branch = _Branch(
        task_id=task.task_id,
        status=task.status,
        repo=task.repo,
        base_branch=task.base_branch,
        work_branch=task.work_branch,
        title=task.title,
        result=task.result,
    )
    # End the read transaction: nothing is held while GitHub answers.
    await db.rollback()
    try:
        found = await _look_up(client, branch)
    except GitHubError:
        await _store(db, branch.task_id, _Found(None))
        await db.commit()
        raise
    await _store(db, branch.task_id, found)
    await db.commit()


async def _look_up(client: GitHubClient, branch: _Branch) -> _Found:
    pull = await client.find_pull(branch.repo, branch.work_branch)
    if pull is not None or branch.status is not TaskStatus.REVIEW:
        return _Found(pull)
    if not await client.branch_exists(branch.repo, branch.work_branch):
        return _Found(None)
    try:
        opened = await client.open_pull(
            branch.repo,
            head=branch.work_branch,
            base=branch.base_branch,
            title=neutralise(branch.title)[:MAX_TITLE_CHARS],
            body=pull_body(branch.task_id, branch.result),
        )
    except GitHubError as exc:
        if exc.status != HTTP_UNPROCESSABLE:
            raise
        # Most likely the agent (or another sync) opened it since the search:
        # link that one. Anything else is GitHub's refusal, passed on.
        pull = await client.find_pull(branch.repo, branch.work_branch)
        if pull is None:
            raise
        return _Found(pull)
    return _Found(opened, opened=True)


async def _store(db: AsyncSession, task_id: str, found: _Found) -> None:
    """Write what GitHub said onto the task, under its row lock (the caller commits)."""
    task = await service.lock_task(db, task_id)
    task.pr_checked_at = datetime.now(UTC)
    pull = found.pull
    if pull is None:
        return
    seen = (pull.number, pull.url, pull.state.value, pull.head_sha)
    if (task.pr_number, task.pr_url, task.pr_state, task.pr_head_sha) == seen:
        return
    newly_linked = task.pr_number != pull.number
    task.pr_number, task.pr_url, task.pr_state, task.pr_head_sha = seen
    await db.flush()
    if found.opened or newly_linked:
        action = "task.pr_opened" if found.opened else "task.pr_linked"
        audit.record(
            db, SYSTEM, action, target=task_id, payload={"number": pull.number, "url": pull.url}
        )
    await service.announce(db, task)


def _followed() -> Select[str]:
    return (
        select(Task.task_id)
        .where(
            Task.work_branch.is_not(None),
            or_(Task.status.in_(FOLLOWED_STATUSES), Task.pr_state == PrState.OPEN.value),
        )
        .order_by(Task.pr_checked_at.asc().nulls_first(), Task.task_id)
        .limit(BATCH)
    )


@handler(branches.PR_LINK_JOB, timeout=120)
async def github_pr_link(db: AsyncSession, payload: dict[str, Any]) -> None:
    settings = get_settings()
    if not settings.github_enabled:
        return
    task_id = _LinkPayload.model_validate(payload).task_id
    task = await db.get(Task, task_id)
    if task is None:
        return  # deleted since the report: nothing to link
    await sync_task(db, shared(settings), task)


@periodic(SYNC_JOB, every=get_settings().github_pr_poll_seconds, timeout=300, when=github_on)
async def github_pr_sync(db: AsyncSession, payload: dict[str, Any]) -> None:
    settings = get_settings()
    if not settings.github_enabled:
        return
    client = shared(settings)
    task_ids = (await db.scalars(_followed())).all()
    for task_id in task_ids:
        # populate_existing: the session may hold a copy from before the last commit.
        task = await db.get(Task, task_id, populate_existing=True)
        if task is None:
            continue
        try:
            await sync_task(db, client, task)
        except GitHubUnavailable as exc:
            log.warning("pull request sync stopped, next try in one period: %s", exc.message)
            return
        except GitHubError as exc:
            log.warning("pull request sync of task %s failed: %s", task_id, exc.message)
