"""The operator's line-comment drafts on a task's pull request.

**Drafts belong to a commit.** A draft is anchored to the pull request's
head commit when it is written, and its line is checked against that
commit's diff (GitHub refuses a whole review when one comment names a line
outside it). After a new push the draft is *outdated*: still shown, never
submitted, because its line number may now point at different code.

Only a draft changes: a submitted comment is on GitHub, a discarded one is
kept for the record. Nothing here commits.
"""

from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit
from beacon.auth.principals import Principal
from beacon.board import service as board
from beacon.clock import utcnow
from beacon.config import Settings
from beacon.domain.reviews import CommentAuthor, CommentSide, CommentState
from beacon.errors import Conflict, NotFound, Unprocessable
from beacon.github.client import GitHubClient, PrFile
from beacon.ids import new_id
from beacon.models import ReviewComment, Task
from beacon.reviews.service import (
    CommentBody,
    FilePath,
    LineNumber,
    check_human,
    commentable,
    from_github,
    pr_ref,
    refresh,
)


class DraftIn(BaseModel):
    """A new draft: a comment on one line of one side of a file's diff."""

    model_config = ConfigDict(extra="forbid")

    path: FilePath
    line: LineNumber
    side: CommentSide
    body: CommentBody


class DraftEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: CommentBody


@dataclass(frozen=True, slots=True)
class DraftView:
    comment: ReviewComment
    # The pull request's head commit as Beacon last saw it: a comment on
    # another commit is outdated.
    head_sha: str | None


async def add_draft(
    db: AsyncSession,
    actor: Principal,
    client: GitHubClient,
    task_id: str,
    draft: DraftIn,
    *,
    settings: Settings,
) -> DraftView:
    """A draft on the pull request's current head commit.

    Raises:
        Unprocessable: the line is not one GitHub accepts a comment on.
        Conflict, NotFound, BadGateway: as ``page``.
    """
    check_human(actor)
    ref = await pr_ref(db, settings, task_id)
    pull = await from_github(client.get_pull(ref.repo, ref.number))
    files = await from_github(client.pull_files(ref.repo, ref.number))
    _check_commentable(files, draft)
    task = await refresh(db, ref, pull)
    now = utcnow()
    comment = ReviewComment(
        comment_id=new_id(),
        task_id=task_id,
        pr_number=ref.number,
        commit_sha=pull.head_sha,
        path=draft.path,
        line=draft.line,
        side=draft.side.value,
        body=draft.body,
        author_kind=CommentAuthor.HUMAN.value,
        state=CommentState.DRAFT.value,
        created_at=now,
        updated_at=now,
    )
    db.add(comment)
    await db.flush()
    _audit_comment(db, actor, comment, "drafted")
    await board.announce(db, task)
    return DraftView(comment, pull.head_sha)


def _check_commentable(files: list[PrFile], draft: DraftIn) -> None:
    file = next((f for f in files if f.path == draft.path), None)
    if file is None:
        raise Unprocessable(f"{draft.path!r} is not a file of the pull request")
    if draft.line not in commentable(file)[draft.side]:
        raise Unprocessable(
            f"line {draft.line} ({draft.side.value}) of {draft.path!r} is not in the diff: "
            "GitHub accepts comments on the diff's lines only"
        )


async def edit_draft(
    db: AsyncSession, actor: Principal, task_id: str, comment_id: str, body: str
) -> DraftView:
    """Change a draft's text.

    Raises:
        NotFound: no such comment on the task.
        Conflict: it is no longer a draft.
    """
    check_human(actor)
    comment = await _lock_draft(db, task_id, comment_id)
    comment.body = body
    comment.updated_at = utcnow()
    _audit_comment(db, actor, comment, "edited")
    task = await _announce(db, task_id)
    return DraftView(comment, task.pr_head_sha)


async def discard_draft(db: AsyncSession, actor: Principal, task_id: str, comment_id: str) -> None:
    """Drop a draft; the row stays, ``discarded``, for the record.

    Raises:
        NotFound: no such comment on the task.
        Conflict: it is no longer a draft.
    """
    check_human(actor)
    comment = await _lock_draft(db, task_id, comment_id)
    comment.state = CommentState.DISCARDED.value
    comment.updated_at = utcnow()
    _audit_comment(db, actor, comment, "discarded")
    await _announce(db, task_id)


async def _lock_draft(db: AsyncSession, task_id: str, comment_id: str) -> ReviewComment:
    # Locked first, then checked: a submit marking it at the same moment
    # either goes first (and this sees "submitted") or waits.
    comment = await db.scalar(
        select(ReviewComment)
        .where(ReviewComment.comment_id == comment_id, ReviewComment.task_id == task_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if comment is None:
        raise NotFound(f"no comment {comment_id!r} on task {task_id!r}")
    if comment.state != CommentState.DRAFT.value:
        raise Conflict(f"the comment is {comment.state}: only a draft can change")
    return comment


def _audit_comment(db: AsyncSession, actor: Principal, comment: ReviewComment, change: str) -> None:
    # Where and what happened, never the text (audit rows outlive it).
    audit.record(
        db,
        actor,
        "review.comment",
        target=comment.comment_id,
        payload={
            "task_id": comment.task_id,
            "change": change,
            "path": comment.path,
            "line": comment.line,
            "side": comment.side,
        },
    )


async def _announce(db: AsyncSession, task_id: str) -> Task:
    task = await db.get(Task, task_id)
    if task is None:
        raise NotFound(f"no task {task_id!r}")
    await board.announce(db, task)
    return task
