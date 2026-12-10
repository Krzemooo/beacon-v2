"""Model reviews: the review model reads a task's pull request and drafts
comments (docs/github.md#the-review-model).

``start_run`` queues a ``ReviewRun`` and its ``review_model_run`` job. The
job reads the pull request's files from GitHub, has the review model review
them (``review_model.review``: the project's guidelines and the diff,
nothing else of the task) and stores its comments as drafts of the
``reviewer_model`` author, anchored to the commit it read. It never submits
anything: the operator decides what reaches GitHub.

One run per task at a time. The job runs once (no retry: a failed review
says so, and the operator starts another); a run the worker lost (killed,
timed out) stays ``queued`` or ``running`` until ``STALE_AFTER`` has passed,
then the next ``start_run`` marks it ``failed``. A late finisher cannot
undo that: the job writes its result only while its run is still
``running``.

Like ``github.sync``, no transaction is open while GitHub or the model
answers: the run is marked ``running`` and committed, the calls are made,
then the result is written in a new transaction.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import ColumnElement, exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit
from beacon.auth.principals import Principal
from beacon.board import service as board
from beacon.clock import utcnow
from beacon.config import Settings, get_settings
from beacon.domain.reviews import CommentAuthor, CommentState, RunStatus
from beacon.errors import Conflict
from beacon.github.client import GitHubError
from beacon.github.client import shared as shared_github
from beacon.ids import new_id
from beacon.models import Project, ReviewComment, ReviewRun, Task
from beacon.review_model.client import ReviewModelError
from beacon.review_model.client import shared as shared_model
from beacon.review_model.review import ModelReview, review
from beacon.reviews.service import GITHUB_OFF, NO_PULL, check_human
from beacon.worker.jobs import enqueue
from beacon.worker.registry import handler

RUN_JOB: Final = "review_model_run"
# The model's own request may take 900 s (review_model/client.py); the
# GitHub calls and the writes get the rest.
RUN_TIMEOUT_SECONDS: Final = 960
# A run still open this long after it was queued was lost by the worker.
STALE_AFTER: Final = timedelta(hours=1)
# The run's summary names at most this many files the model did not read.
MAX_SKIPPED_NAMED: Final = 20

MODEL_OFF: Final = "the review model is off (BEACON_REVIEW_AI_BASE_URL is not set)"
_OPEN: Final = (RunStatus.QUEUED.value, RunStatus.RUNNING.value)


class _RunPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1, max_length=200)


@dataclass(frozen=True, slots=True)
class _Target:
    """What the job needs of its run, read before the GitHub and model calls."""

    run_id: str
    task_id: str
    repo: str
    pr_number: int
    guidelines: str


@dataclass(frozen=True, slots=True)
class _Result:
    head_sha: str
    review: ModelReview


# --- queueing -----------------------------------------------------------------------------


async def start_run(
    db: AsyncSession, actor: Principal, task_id: str, *, settings: Settings
) -> ReviewRun:
    """Queue a model review of the task's pull request (the caller commits).

    Raises:
        Conflict: the review model or GitHub is off, the task has no pull
            request, or a run of it is already queued or running.
        NotFound: no such task.
    """
    check_human(actor)
    if not settings.review_ai_enabled:
        raise Conflict(MODEL_OFF)
    if not settings.github_enabled:
        raise Conflict(GITHUB_OFF)
    # The task's lock makes "is one open? then add one" a single step.
    task = await board.lock_task(db, task_id)
    if task.pr_number is None or task.pr_head_sha is None:
        raise Conflict(NO_PULL)
    await _fail_stale(db, task_id)
    if await db.scalar(select(exists().where(ReviewRun.task_id == task_id, _is_open()))):
        raise Conflict("a model review of this task is already queued or running")
    run = ReviewRun(
        run_id=new_id(),
        task_id=task_id,
        pr_number=task.pr_number,
        # The job reads the head again and anchors the drafts to what it read.
        commit_sha=task.pr_head_sha,
        model=settings.review_ai_model or "",
        status=RunStatus.QUEUED.value,
        comment_count=0,
        created_at=utcnow(),
    )
    db.add(run)
    await db.flush()
    await enqueue(db, RUN_JOB, {"run_id": run.run_id}, max_attempts=1)
    audit.record(db, actor, "review.model_run", target=run.run_id, payload={"task_id": task_id})
    await board.announce(db, task)
    return run


def _is_open() -> ColumnElement[bool]:
    return ReviewRun.status.in_(_OPEN)


async def _fail_stale(db: AsyncSession, task_id: str) -> None:
    now = utcnow()
    await db.execute(
        update(ReviewRun)
        .where(
            ReviewRun.task_id == task_id,
            _is_open(),
            ReviewRun.created_at < now - STALE_AFTER,
        )
        .values(
            status=RunStatus.FAILED.value,
            error="the run did not finish; start another",
            finished_at=now,
        )
    )


# --- the job ------------------------------------------------------------------------------


@handler(RUN_JOB, timeout=RUN_TIMEOUT_SECONDS)
async def review_model_run(db: AsyncSession, payload: dict[str, Any]) -> None:
    settings = get_settings()
    target = await _claim(db, _RunPayload.model_validate(payload).run_id)
    if target is None:
        return
    try:
        result = await _review(settings, target)
    except (GitHubError, ReviewModelError) as exc:
        await _fail(db, target, str(exc))
        return
    await _done(db, target, result)


async def _claim(db: AsyncSession, run_id: str) -> _Target | None:
    """Mark the run ``running`` and commit; None when it is no longer queued."""
    run = await db.scalar(
        select(ReviewRun)
        .where(ReviewRun.run_id == run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None or run.status != RunStatus.QUEUED.value:
        return None
    task = await db.get(Task, run.task_id)
    if task is None or task.repo is None:
        return None  # cannot happen: the run's row goes with its task
    project = None if task.project_id is None else await db.get(Project, task.project_id)
    target = _Target(
        run_id=run.run_id,
        task_id=run.task_id,
        repo=task.repo,
        pr_number=run.pr_number,
        guidelines=(project.review_guidelines if project else None) or "",
    )
    run.status = RunStatus.RUNNING.value
    run.started_at = utcnow()
    await board.announce(db, task)
    # Committed now: the panel shows "running", and nothing stays open
    # while GitHub and the model answer.
    await db.commit()
    return target


async def _review(settings: Settings, target: _Target) -> _Result:
    github = shared_github(settings)
    pull = await github.get_pull(target.repo, target.pr_number)
    files = await github.pull_files(target.repo, target.pr_number)
    drafted = await review(
        shared_model(settings),
        guidelines=target.guidelines,
        files=files,
        budget_tokens=settings.review_ai_context_tokens,
    )
    return _Result(head_sha=pull.head_sha, review=drafted)


async def _done(db: AsyncSession, target: _Target, result: _Result) -> None:
    run = await _still_running(db, target.run_id)
    if run is None:
        return
    _store_drafts(db, run, result)
    await _announce(db, target.task_id)


async def _fail(db: AsyncSession, target: _Target, error: str) -> None:
    run = await _still_running(db, target.run_id)
    if run is None:
        return
    run.status = RunStatus.FAILED.value
    run.error = error
    await _announce(db, target.task_id)


async def _still_running(db: AsyncSession, run_id: str) -> ReviewRun | None:
    """The run, locked and stamped finished, while it is still ``running``;
    None when the stale sweep gave up on it meanwhile (its outcome is then
    dropped)."""
    run = await db.scalar(
        select(ReviewRun)
        .where(ReviewRun.run_id == run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if run is None or run.status != RunStatus.RUNNING.value:
        return None
    run.finished_at = utcnow()
    return run


async def _announce(db: AsyncSession, task_id: str) -> None:
    task = await db.get(Task, task_id)
    if task is not None:
        await board.announce(db, task)


def _store_drafts(db: AsyncSession, run: ReviewRun, result: _Result) -> None:
    now = run.finished_at or utcnow()
    run.commit_sha = result.head_sha
    for comment in result.review.comments:
        db.add(
            ReviewComment(
                comment_id=new_id(),
                task_id=run.task_id,
                pr_number=run.pr_number,
                commit_sha=result.head_sha,
                path=comment.path,
                line=comment.line,
                side=comment.side.value,
                body=comment.body,
                author_kind=CommentAuthor.MODEL.value,
                run_id=run.run_id,
                state=CommentState.DRAFT.value,
                created_at=now,
                updated_at=now,
            )
        )
    run.comment_count = len(result.review.comments)
    run.summary = summary(result.review)
    run.status = RunStatus.DONE.value


def summary(drafted: ModelReview) -> str:
    """The model's summary, and a plain sentence naming the files it did not read."""
    parts = [drafted.summary] if drafted.summary else []
    if drafted.skipped:
        named = ", ".join(drafted.skipped[:MAX_SKIPPED_NAMED])
        more = len(drafted.skipped) - MAX_SKIPPED_NAMED
        if more > 0:
            named += f" and {more} more"
        parts.append(f"Not reviewed (no readable diff or no room for it): {named}.")
    return "\n\n".join(parts)
