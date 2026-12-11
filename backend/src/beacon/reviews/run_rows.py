"""The row of a model review run and its drafts, as the steps of the run
write them (``reviews/jobs.py`` makes the calls; this module the writes).

While a run is open, its ``summary`` column holds ``Progress``: what each
step leaves for the last one (the per-file summaries, the count of comments
dropped for want of evidence, whether the repository was missing). The last
step replaces it with the final summary; a failure, with the per-file
summaries in words. The API does not show the column while the run is open.

Every write goes through ``running``: the row locked, and only while the
run is still ``running``, so a step that finishes after the stale sweep gave
up on its run changes nothing.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Self

from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.board import service as board
from beacon.clock import utcnow
from beacon.domain.reviews import CommentAuthor, CommentSide, CommentState, RunStatus
from beacon.github.client import ReviewCommentIn
from beacon.ids import new_id
from beacon.models import ReviewComment, ReviewRun, Task
from beacon.review_model.answer import ModelComment
from beacon.review_model.review import FinalReview, UnitReview

# The run's summary names at most this many files the model did not read.
MAX_SKIPPED_NAMED: Final = 20
CONTEXT_MISSING: Final = (
    "The repository could not be read from GitHub, so some files were reviewed from their "
    "diff alone, without the code around them."
)


class FileNote(BaseModel):
    path: str
    summary: str
    # Comments dropped because their quotes were not in the material.
    unverified: int = 0


class Progress(BaseModel):
    """What the steps of a running run leave for its last one."""

    files: list[FileNote] = Field(default_factory=list)
    # True once a file was reviewed without the repository around it.
    context_missing: bool = False

    @classmethod
    def of(cls, run: ReviewRun) -> Self:
        return cls.model_validate_json(run.summary) if run.summary else cls()


@dataclass(frozen=True, slots=True)
class Drafted:
    """The run's drafts as the consolidation is shown them, and the id of
    each, in the same order (a duplicate is named by its position)."""

    reviews: list[UnitReview]
    comment_ids: list[str]
    progress: Progress


async def locked(db: AsyncSession, run_id: str) -> ReviewRun | None:
    return await db.scalar(
        select(ReviewRun)
        .where(ReviewRun.run_id == run_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def running(db: AsyncSession, run_id: str) -> ReviewRun | None:
    """The run, locked, while it is still ``running``; None when the stale
    sweep gave up on it meanwhile (the step's outcome is then dropped)."""
    run = await locked(db, run_id)
    if run is None or run.status != RunStatus.RUNNING.value:
        return None
    return run


async def announce(db: AsyncSession, task_id: str) -> None:
    task = await db.get(Task, task_id)
    if task is not None:
        await board.announce(db, task)


def record_file(
    db: AsyncSession, run: ReviewRun, reviewed: UnitReview, *, context_missing: bool
) -> None:
    """One file's drafts and its note for the last step, and the step counted."""
    _add_drafts(db, run, reviewed.comments, utcnow())
    progress = Progress.of(run)
    note = FileNote(
        path=reviewed.path, summary=reviewed.summary, unverified=reviewed.dropped_unverified
    )
    progress.files.append(note)
    progress.context_missing = progress.context_missing or context_missing
    run.summary = progress.model_dump_json()
    run.comment_count += len(reviewed.comments)
    run.units_done += 1


async def drafted(db: AsyncSession, run_id: str) -> Drafted:
    """The run's drafts by file, in the order of its steps; then commits:
    nothing stays open while the model answers."""
    run = await db.get(ReviewRun, run_id, populate_existing=True)
    rows = await db.scalars(
        select(ReviewComment)
        .where(ReviewComment.run_id == run_id, ReviewComment.state == CommentState.DRAFT.value)
        .order_by(
            ReviewComment.created_at,
            ReviewComment.path,
            ReviewComment.line,
            ReviewComment.side,
            ReviewComment.comment_id,
        )
    )
    by_path: defaultdict[str, list[ReviewComment]] = defaultdict(list)
    for row in rows:
        by_path[row.path].append(row)
    progress = Progress() if run is None else Progress.of(run)
    reviews: list[UnitReview] = []
    comment_ids: list[str] = []
    for note in progress.files:
        drafts = by_path.pop(note.path, [])
        comments = [
            ModelComment(
                ReviewCommentIn(d.path, d.line, CommentSide(d.side), d.body), d.evidence or ""
            )
            for d in drafts
        ]
        reviews.append(UnitReview(note.path, note.summary, comments, note.unverified))
        comment_ids.extend(d.comment_id for d in drafts)
    await db.commit()
    return Drafted(reviews, comment_ids, progress)


async def complete(
    db: AsyncSession, run_id: str, final: FinalReview, drafted: Drafted, skipped: list[str]
) -> None:
    """The consolidation's outcome: duplicates discarded, comments across
    files added, the final summary, the run ``done``. The drafts of earlier
    runs that the operator never touched are discarded: this review
    replaces them."""
    run = await running(db, run_id)
    if run is None:
        return
    now = utcnow()
    duplicates = [drafted.comment_ids[position] for position in final.comments_to_drop]
    repeats = 0
    if duplicates:
        discarded = await db.scalars(
            update(ReviewComment)
            # Only while still a draft: the operator may have acted on it.
            .where(
                ReviewComment.comment_id.in_(duplicates),
                ReviewComment.state == CommentState.DRAFT.value,
            )
            .values(state=CommentState.DISCARDED.value, updated_at=now)
            .returning(ReviewComment.comment_id)
        )
        repeats = len(discarded.all())
    # An edit moves ``updated_at``, so an edited draft is the operator's now
    # and stays, as do their own drafts and anything already submitted.
    await db.execute(
        update(ReviewComment)
        .where(
            ReviewComment.task_id == run.task_id,
            ReviewComment.author_kind == CommentAuthor.MODEL.value,
            ReviewComment.run_id != run.run_id,
            ReviewComment.state == CommentState.DRAFT.value,
            ReviewComment.updated_at == ReviewComment.created_at,
        )
        .values(state=CommentState.DISCARDED.value, updated_at=now)
    )
    _add_drafts(db, run, final.extra_comments, now)
    await db.flush()
    kept = await db.scalar(
        select(func.count())
        .select_from(ReviewComment)
        .where(
            ReviewComment.run_id == run.run_id,
            ReviewComment.state != CommentState.DISCARDED.value,
        )
    )
    run.comment_count = kept or 0
    run.summary = summary(final, drafted.progress, skipped)
    run.unverified_count = _unverified(drafted.progress) + final.dropped_unverified
    run.repeat_count = repeats
    run.units_done += 1
    run.status = RunStatus.DONE.value
    run.finished_at = now
    await announce(db, run.task_id)


def summary(final: FinalReview, progress: Progress, skipped: list[str]) -> str:
    """The model's overall summary, then plain sentences about what the
    review could not do: files without the code around them, files not
    reviewed. Comments dropped for want of evidence are a number of the run
    (``unverified_count``), not a sentence."""
    parts = [final.summary] if final.summary else []
    if progress.context_missing:
        parts.append(CONTEXT_MISSING)
    if skipped:
        named = ", ".join(skipped[:MAX_SKIPPED_NAMED])
        more = len(skipped) - MAX_SKIPPED_NAMED
        if more > 0:
            named += f" and {more} more"
        parts.append(f"Not reviewed (no readable diff or no room for it): {named}.")
    return "\n\n".join(parts)


async def fail(db: AsyncSession, run_id: str, error: str) -> None:
    run = await running(db, run_id)
    if run is None:
        return
    progress = Progress.of(run)
    run.status = RunStatus.FAILED.value
    run.error = error
    run.finished_at = utcnow()
    run.unverified_count = _unverified(progress)
    # What was reviewed before the failure, readable; its drafts stay.
    run.summary = "\n\n".join(f"{note.path}: {note.summary}" for note in progress.files) or None
    await announce(db, run.task_id)


def _unverified(progress: Progress) -> int:
    """Comments the reviews of the files dropped for want of evidence."""
    return sum(note.unverified for note in progress.files)


def _add_drafts(
    db: AsyncSession, run: ReviewRun, comments: Iterable[ModelComment], now: datetime
) -> None:
    for kept in comments:
        comment = kept.comment
        db.add(
            ReviewComment(
                comment_id=new_id(),
                task_id=run.task_id,
                pr_number=run.pr_number,
                # The pinned head: the code the model read.
                commit_sha=run.commit_sha,
                path=comment.path,
                line=comment.line,
                side=comment.side.value,
                body=comment.body,
                evidence=kept.evidence,
                author_kind=CommentAuthor.MODEL.value,
                run_id=run.run_id,
                state=CommentState.DRAFT.value,
                created_at=now,
                updated_at=now,
            )
        )
