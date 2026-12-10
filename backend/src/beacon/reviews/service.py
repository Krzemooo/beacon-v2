"""The review page of a task's pull request, and what every review action
shares: the task's pull request, read from GitHub and written back.

**GitHub is read live.** The page's files come from GitHub on every view,
and what GitHub says about the pull request (its state, its head commit) is
written back onto the task. Like ``github.sync``, no transaction (or row
lock) is open while GitHub answers: the task is read, the read transaction
ends, GitHub is called, then the writes happen in a new short transaction
that the caller commits. Nothing here commits.
"""

import re
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Annotated, Final

from pydantic import AfterValidator, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.auth.principals import Principal
from beacon.board import service as board
from beacon.clock import utcnow
from beacon.config import Settings
from beacon.domain.diffs import commentable_lines
from beacon.domain.reviews import CommentSide, CommentState
from beacon.errors import BadGateway, Conflict, Forbidden, NotFound
from beacon.github.client import GitHubClient, GitHubError, PrFile, PullRequest
from beacon.models import Assignment, CodeReview, ReviewComment, ReviewRun, Task

MAX_BODY_CHARS: Final = 10_000
MAX_PATH_CHARS: Final = 1_000
# The largest line number a hunk header can carry (domain/diffs.py reads
# nine digits at most).
MAX_LINE: Final = 999_999_999
# The page lists the newest submitted reviews and model runs; older ones
# stay in the database. Comments: every draft and submitted one, up to a
# number no review reaches.
MAX_LISTED_REVIEWS: Final = 20
MAX_LISTED_RUNS: Final = 20
MAX_LISTED_COMMENTS: Final = 1_000

GITHUB_OFF: Final = "GitHub is off (BEACON_GITHUB_ENABLED): there is no pull request to review"
NO_PULL: Final = "this task has no pull request yet: it appears once its branch is pushed"
NO_BRANCH: Final = "this task has no branch: it was created without a repository"

# Control characters (line breaks included) have no place in a file path.
_PATH_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _comment_text(value: str) -> str:
    """A comment's text is markdown for GitHub, kept as written; only NUL
    (Postgres cannot store it) and blank text are refused."""
    if "\x00" in value:
        raise ValueError("text must not contain NUL characters")
    if not value.strip():
        raise ValueError("text must not be blank")
    return value


def _file_path(value: str) -> str:
    if _PATH_CONTROL.search(value):
        raise ValueError("a file path must not contain control characters")
    return value


CommentBody = Annotated[
    str, Field(min_length=1, max_length=MAX_BODY_CHARS), AfterValidator(_comment_text)
]
FilePath = Annotated[
    str, Field(min_length=1, max_length=MAX_PATH_CHARS), AfterValidator(_file_path)
]
LineNumber = Annotated[int, Field(ge=1, le=MAX_LINE)]


@dataclass(frozen=True, slots=True)
class PrRef:
    """What a review needs of its task, read before any GitHub call."""

    task_id: str
    repo: str
    number: int


@dataclass(frozen=True, slots=True)
class ReviewPage:
    task: Task
    pull: PullRequest
    files: list[PrFile]
    comments: list[ReviewComment]
    reviews: list[CodeReview]
    runs: list[ReviewRun]
    # The session that last held the task: the one a question goes to.
    consult_session_id: str | None


def check_human(actor: Principal) -> None:
    if actor.kind != "human":
        raise Forbidden("only the operator reviews code")


def commentable(file: PrFile) -> dict[CommentSide, set[int]]:
    """The lines of ``file`` GitHub accepts a comment on; none without a patch
    (a binary file, or a diff too large for GitHub to show)."""
    return commentable_lines(file.patch or "")


# --- the task and its pull request --------------------------------------------------------


async def pr_ref(db: AsyncSession, settings: Settings, task_id: str) -> PrRef:
    """The task's pull request, read in a transaction that is then ended, so
    nothing is held while GitHub answers.

    Raises:
        Conflict: GitHub is off, or the task has no branch or no pull request.
        NotFound: no such task.
    """
    if not settings.github_enabled:
        raise Conflict(GITHUB_OFF)
    task = await db.get(Task, task_id, populate_existing=True)
    if task is None:
        raise NotFound(f"no task {task_id!r}")
    if task.repo is None:
        raise Conflict(NO_BRANCH)
    if task.pr_number is None:
        raise Conflict(NO_PULL)
    ref = PrRef(task_id=task.task_id, repo=task.repo, number=task.pr_number)
    await db.rollback()
    return ref


async def from_github[T](call: Awaitable[T]) -> T:
    """``call``'s answer; GitHub's failure as a 502 with its safe message."""
    try:
        return await call
    except GitHubError as exc:
        raise BadGateway(exc.message) from exc


async def refresh(db: AsyncSession, ref: PrRef, pull: PullRequest) -> Task:
    """The task, locked, with what GitHub just said about its pull request
    written onto it (announced when it changed; the caller commits)."""
    task = await board.lock_task(db, ref.task_id)
    seen = (pull.url, pull.state.value, pull.head_sha)
    # The poll may have linked another pull request since the read: leave it.
    if task.pr_number == pull.number and (task.pr_url, task.pr_state, task.pr_head_sha) != seen:
        task.pr_url, task.pr_state, task.pr_head_sha = seen
        task.pr_checked_at = utcnow()
        await board.announce(db, task)
    return task


# --- the page ---------------------------------------------------------------------------


async def page(
    db: AsyncSession, settings: Settings, client: GitHubClient, task_id: str
) -> ReviewPage:
    """The review page of the task: its pull request and files from GitHub,
    and Beacon's comments, reviews and model runs (the caller commits the
    refreshed task).

    Raises:
        Conflict: GitHub is off, or the task has no pull request.
        NotFound: no such task.
        BadGateway: GitHub failed.
    """
    ref = await pr_ref(db, settings, task_id)
    pull = await from_github(client.get_pull(ref.repo, ref.number))
    files = await from_github(client.pull_files(ref.repo, ref.number))
    task = await refresh(db, ref, pull)
    return ReviewPage(
        task=task,
        pull=pull,
        files=files,
        comments=await _comments(db, task_id),
        reviews=await _reviews(db, task_id),
        runs=await _runs(db, task_id),
        consult_session_id=await last_session(db, task_id),
    )


async def _comments(db: AsyncSession, task_id: str) -> list[ReviewComment]:
    rows = await db.scalars(
        select(ReviewComment)
        .where(
            ReviewComment.task_id == task_id,
            ReviewComment.state != CommentState.DISCARDED.value,
        )
        .order_by(ReviewComment.created_at, ReviewComment.comment_id)
        .limit(MAX_LISTED_COMMENTS)
    )
    return list(rows)


async def _reviews(db: AsyncSession, task_id: str) -> list[CodeReview]:
    rows = await db.scalars(
        select(CodeReview)
        .where(CodeReview.task_id == task_id)
        .order_by(CodeReview.created_at.desc(), CodeReview.review_id.desc())
        .limit(MAX_LISTED_REVIEWS)
    )
    return list(rows)


async def _runs(db: AsyncSession, task_id: str) -> list[ReviewRun]:
    rows = await db.scalars(
        select(ReviewRun)
        .where(ReviewRun.task_id == task_id)
        .order_by(ReviewRun.created_at.desc(), ReviewRun.run_id.desc())
        .limit(MAX_LISTED_RUNS)
    )
    return list(rows)


async def last_session(db: AsyncSession, task_id: str) -> str | None:
    """The session of the task's most recent assignment."""
    return await db.scalar(
        select(Assignment.session_id)
        .where(Assignment.task_id == task_id)
        .order_by(Assignment.claimed_at.desc(), Assignment.assignment_id.desc())
        .limit(1)
    )
