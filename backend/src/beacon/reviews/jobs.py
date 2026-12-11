"""Model reviews: the review model reads a task's pull request one changed
file at a time and drafts comments (docs/github.md#the-review-model).

``start_run`` queues a ``ReviewRun`` and its first ``review_model_run`` job.
The worker runs one job at a time, so a run is a chain of short jobs, one
per step, each queueing the next:

* **Step 0** claims the run, reads the pull request's head and files from
  GitHub, and pins both: the head in ``commit_sha``, the number of steps in
  ``units_total`` (one per changed file that can be reviewed, plus one).
  Then it goes on as any step *k*.
* **Step k** (one per file) reviews the k-th file with the code around it
  (``review_model.context``, read from a snapshot of the repository at the
  pinned head) and stores the comments that survived as drafts of the
  ``reviewer_model`` author at once. The file's summary waits for the last
  step as JSON in ``ReviewRun.summary`` (``run_rows.Progress``; the API does not
  show it while the run is open). ``units_done`` counts the steps done.
* **The last step** consolidates (``review_model.review.consolidate``):
  discards the drafts it names as duplicates, adds comments across files,
  writes the final summary and marks the run ``done``.

Every step reads the head again: a pull request that changed during the
review fails the run (``HEAD_MOVED``), because its drafts would anchor to
code that is gone. A repository that cannot be downloaded is not a failure:
its files are reviewed from their diff alone, and the summary says so.
Drafts already stored stay when a later step fails; a run that finishes
discards the earlier runs' drafts the operator never touched, so running the
review again does not pile up repeats. Nothing is submitted: the operator
decides what reaches GitHub.

One run per task at a time; each job runs once (no retry: a failed review
says so, and the operator starts another). A run the worker lost (killed,
timed out) stays open until ``STALE_AFTER`` has passed since its last
progress, then the next ``start_run`` marks it ``failed``. The last progress
is ``started_at``: each step stamps it when it begins. A late finisher
cannot undo that: a step writes only while its run is still ``running``.

Like ``github.sync``, no transaction is open while GitHub or the model
answers: each step commits what it read before the calls, then writes its
result in a new transaction.
"""

import asyncio
import logging
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import ColumnElement, exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit
from beacon.auth.principals import Principal
from beacon.board import service as board
from beacon.clock import utcnow
from beacon.config import Settings, get_settings
from beacon.domain.reviews import RunStatus
from beacon.errors import Conflict
from beacon.github.client import GitHubClient, GitHubError, PrFile
from beacon.github.client import shared as shared_github
from beacon.github.snapshot import RepoSnapshot, snapshot
from beacon.ids import new_id
from beacon.models import Project, ReviewRun, Task
from beacon.review_model.client import ReviewModelClient, ReviewModelError
from beacon.review_model.client import shared as shared_model
from beacon.review_model.context import ReviewUnit, build_unit, build_units
from beacon.review_model.review import (
    TokenBudget,
    UnitReview,
    consolidate,
    review_unit,
    unit_room,
)
from beacon.reviews import run_rows
from beacon.reviews.service import GITHUB_OFF, NO_PULL, check_human
from beacon.worker.jobs import enqueue
from beacon.worker.registry import handler

log = logging.getLogger(__name__)

RUN_JOB: Final = "review_model_run"
# The model's own request may take 900 s (review_model/client.py), the
# repository's download 120 s (github/client.py); the rest is GitHub's other
# calls, the search for the code around a file and the writes.
RUN_TIMEOUT_SECONDS: Final = 1200
# A run without progress for this long was lost by the worker.
STALE_AFTER: Final = timedelta(hours=1)

MODEL_OFF: Final = "the review model is off (BEACON_REVIEW_AI_BASE_URL is not set)"
HEAD_MOVED: Final = "the pull request changed during the review; run it again"
_OPEN: Final = (RunStatus.QUEUED.value, RunStatus.RUNNING.value)


class _RunPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1, max_length=200)
    # A job queued before runs were chains has no step: it is the first.
    step: int = Field(default=0, ge=0)


@dataclass(frozen=True, slots=True)
class _Target:
    """What a step needs of its run, read before the GitHub and model calls."""

    run_id: str
    task_id: str
    repo: str
    pr_number: int
    guidelines: str
    # The head the run reads; step 0 pins it.
    commit_sha: str


@dataclass(frozen=True, slots=True)
class _Pull:
    """The pull request as one step reads it: its files, and the ones that
    can be reviewed, in order (the same on every step: same files, same head)."""

    files: list[PrFile]
    planned: list[ReviewUnit]
    skipped: list[str]
    room: int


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
        units_done=0,
        unverified_count=0,
        repeat_count=0,
        created_at=utcnow(),
    )
    db.add(run)
    await db.flush()
    await _enqueue_step(db, run.run_id, 0)
    audit.record(db, actor, "review.model_run", target=run.run_id, payload={"task_id": task_id})
    await board.announce(db, task)
    return run


def _is_open() -> ColumnElement[bool]:
    return ReviewRun.status.in_(_OPEN)


async def _fail_stale(db: AsyncSession, task_id: str) -> None:
    now = utcnow()
    last_progress = func.coalesce(ReviewRun.started_at, ReviewRun.created_at)
    await db.execute(
        update(ReviewRun)
        .where(ReviewRun.task_id == task_id, _is_open(), last_progress < now - STALE_AFTER)
        .values(
            status=RunStatus.FAILED.value,
            error="the run did not finish; start another",
            finished_at=now,
        )
    )


async def _enqueue_step(db: AsyncSession, run_id: str, step: int) -> None:
    await enqueue(
        db,
        RUN_JOB,
        {"run_id": run_id, "step": step},
        # A step is queued once, whatever happens to the one before it.
        dedupe_key=f"{RUN_JOB}:{run_id}:{step}",
        max_attempts=1,
    )


# --- the job ------------------------------------------------------------------------------


@handler(RUN_JOB, timeout=RUN_TIMEOUT_SECONDS)
async def review_model_run(db: AsyncSession, payload: dict[str, Any]) -> None:
    job = _RunPayload.model_validate(payload)
    settings = get_settings()
    target = await _begin(db, job.run_id, job.step)
    if target is None:
        return
    try:
        await _step(db, settings, target, job.step)
    except (GitHubError, ReviewModelError) as exc:
        await run_rows.fail(db, target.run_id, str(exc))


async def _begin(db: AsyncSession, run_id: str, step: int) -> _Target | None:
    """Mark the run ``running`` at ``step`` and commit; None when it is not
    waiting for that step (failed meanwhile, or the step was done)."""
    run = await run_rows.locked(db, run_id)
    waiting_for = RunStatus.QUEUED if step == 0 else RunStatus.RUNNING
    if run is None or run.status != waiting_for.value or run.units_done != step:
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
        commit_sha=run.commit_sha,
    )
    run.status = RunStatus.RUNNING.value
    # The stale sweep measures from here.
    run.started_at = utcnow()
    await board.announce(db, task)
    # Committed now: the panel shows the progress, and nothing stays open
    # while GitHub and the model answer.
    await db.commit()
    return target


async def _step(db: AsyncSession, settings: Settings, target: _Target, step: int) -> None:
    github = shared_github(settings)
    pull = await github.get_pull(target.repo, target.pr_number)
    if step > 0 and pull.head_sha != target.commit_sha:
        await run_rows.fail(db, target.run_id, HEAD_MOVED)
        return
    tokens = TokenBudget.of(settings)
    read = await _read_pull(github, target, unit_room(tokens, target.guidelines))
    if step == 0:
        pinned = await _pin(db, target, pull.head_sha, len(read.planned) + 1)
        if pinned is None:
            return
        target = pinned
    model = shared_model(settings)
    if step < len(read.planned):
        reviewed, context_missing = await _review_file(github, model, target, read, step, tokens)
        await _store_file(db, target, step, reviewed, context_missing=context_missing)
    else:
        await _finish(db, github, model, target, read, tokens)


async def _read_pull(github: GitHubClient, target: _Target, room: int) -> _Pull:
    files = await github.pull_files(target.repo, target.pr_number)
    # Without the repository: which files can be reviewed does not depend on
    # it, and the list costs next to nothing.
    planned, skipped = build_units(files, None, room)
    return _Pull(files, planned, skipped, room)


async def _pin(db: AsyncSession, target: _Target, head_sha: str, steps: int) -> _Target | None:
    """Pin the head the run reads and its number of steps, and commit."""
    run = await run_rows.running(db, target.run_id)
    if run is None:
        return None
    run.commit_sha = head_sha
    run.units_total = steps
    await run_rows.announce(db, run.task_id)
    await db.commit()
    return replace(target, commit_sha=head_sha)


async def _review_file(
    github: GitHubClient,
    model: ReviewModelClient,
    target: _Target,
    read: _Pull,
    step: int,
    tokens: TokenBudget,
) -> tuple[UnitReview, bool]:
    """The review of the step's file, and whether it lacked the repository."""
    planned = read.planned[step]
    repository = await _repository(github, target)
    unit = planned
    if repository is not None:
        file = next(file for file in read.files if file.path == planned.path)
        # CPU-bound (a search of the whole repository): off the event loop,
        # so the worker keeps renewing the job's lease meanwhile.
        found = await asyncio.to_thread(build_unit, file, read.files, repository, read.room)
        # The same file with the same room: reviewable with or without the repository.
        assert found is not None
        unit = found
    reviewed = await review_unit(model, guidelines=target.guidelines, unit=unit, tokens=tokens)
    return reviewed, repository is None


async def _repository(github: GitHubClient, target: _Target) -> RepoSnapshot | None:
    """The repository at the pinned head; None when GitHub would not give it
    (the review goes on with the diffs alone)."""
    try:
        return await snapshot(github, target.repo, target.commit_sha)
    except GitHubError as exc:
        log.warning("review run %s: the repository could not be read: %s", target.run_id, exc)
        return None


async def _store_file(
    db: AsyncSession, target: _Target, step: int, reviewed: UnitReview, *, context_missing: bool
) -> None:
    """Store one file's drafts and summary, count the step, queue the next."""
    run = await run_rows.running(db, target.run_id)
    if run is None:
        return
    run_rows.record_file(db, run, reviewed, context_missing=context_missing)
    # In the same transaction as the step it follows: never lost, never twice.
    await _enqueue_step(db, run.run_id, step + 1)
    await run_rows.announce(db, run.task_id)
    await db.commit()


async def _finish(
    db: AsyncSession,
    github: GitHubClient,
    model: ReviewModelClient,
    target: _Target,
    read: _Pull,
    tokens: TokenBudget,
) -> None:
    """The last step: the consolidation over the whole pull request."""
    repository = await _repository(github, target)
    # Every file with the code around it: what a comment across files may quote.
    units, _ = await asyncio.to_thread(build_units, read.files, repository, read.room)
    drafted = await run_rows.drafted(db, target.run_id)
    final = await consolidate(
        model,
        guidelines=target.guidelines,
        files=read.files,
        units=units,
        reviews=drafted.reviews,
        tokens=tokens,
    )
    await run_rows.complete(db, target.run_id, final, drafted, read.skipped)
