"""Submitting the operator's drafts to GitHub as one review.

**One review, the operator's words.** Every draft on the pull request's
current head commit goes, as one GitHub review. The operator's text goes as
written; a comment the review model drafted has its @mentions and
#references made inert, since the model read untrusted text (the diff). A
refused review is stored as ``failed`` with GitHub's reason, and its drafts
stay drafts.

**One submit at a time, without a lock across GitHub's answer.** Nothing may
be held while GitHub answers, so the submit claims its turn in the database
instead, in three steps:

1. A short transaction stores the review as ``pending`` and commits. A
   partial unique index allows one pending review per task: a second submit
   at the same moment fails on it and is refused (409), before it sends
   anything.
2. GitHub is called, no transaction open.
3. A second short transaction moves the review to ``submitted`` (and its
   drafts with it) or ``failed`` (the drafts stay drafts); the caller
   commits it.

A process that dies between 1 and 3 leaves a pending review behind; once it
is ``PENDING_STALE_AFTER`` old, the next submit marks it failed, so it never
blocks the task for good.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Final

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit
from beacon.auth.principals import Principal
from beacon.board import service as board
from beacon.clock import utcnow
from beacon.config import Settings
from beacon.domain.reviews import (
    CommentAuthor,
    CommentSide,
    CommentState,
    ReviewEvent,
    ReviewState,
)
from beacon.errors import Conflict, Unprocessable
from beacon.github.client import (
    GitHubClient,
    GitHubError,
    PullRequest,
    ReviewCommentIn,
    SubmittedReview,
)
from beacon.github.sync import neutralise
from beacon.ids import new_id
from beacon.models import CodeReview, ReviewComment
from beacon.reviews.service import CommentBody, PrRef, check_human, from_github, pr_ref, refresh

# Far longer than one call to GitHub may take (its deadline is 20 s): a
# pending review this old belongs to a submit that died.
PENDING_STALE_AFTER: Final = timedelta(minutes=10)
STALE_PENDING_ERROR: Final = (
    "the submit stopped before GitHub's answer was recorded; check the pull request on "
    "GitHub before submitting again"
)
SUBMIT_IN_FLIGHT: Final = "a review of this task is being submitted; wait for it to finish"


class SubmitIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event: ReviewEvent
    # The review's own text, sent as written. An approval needs none.
    body: CommentBody | None = None


@dataclass(frozen=True, slots=True)
class _Claim:
    """A pending review and what goes to GitHub with it."""

    review_id: str
    comments: list[ReviewCommentIn]
    # The drafts sent: they become ``submitted`` when GitHub takes the review.
    draft_ids: list[str]


async def submit(
    db: AsyncSession,
    actor: Principal,
    client: GitHubClient,
    task_id: str,
    request: SubmitIn,
    *,
    settings: Settings,
) -> CodeReview:
    """Post the current head's drafts as one GitHub review and record it.

    Commits the pending review itself (step 1 of the module docstring); the
    outcome is left for the caller to commit. A refusal by GitHub is an
    outcome too: the returned review is ``failed`` with GitHub's reason, and
    the drafts stay drafts.

    Raises:
        Unprocessable: a comment or a request for changes with nothing to say.
        Conflict: another submit of this task is in flight (nothing is sent);
            or as ``page``.
        NotFound, BadGateway: as ``page`` (reading the pull request).
    """
    check_human(actor)
    ref = await pr_ref(db, settings, task_id)
    pull = await from_github(client.get_pull(ref.repo, ref.number))
    claim = await _claim(db, actor, ref, pull, request)
    try:
        outcome: SubmittedReview | GitHubError = await client.submit_review(
            ref.repo,
            ref.number,
            commit_sha=pull.head_sha,
            event=request.event,
            body=request.body,
            comments=claim.comments,
        )
    except GitHubError as exc:
        outcome = exc
    return await _record(db, actor, ref, pull, claim, outcome)


async def _claim(
    db: AsyncSession, actor: Principal, ref: PrRef, pull: PullRequest, request: SubmitIn
) -> _Claim:
    """Store the review as ``pending`` and commit (step 1).

    Raises:
        Unprocessable: nothing to say (see ``submit``).
        Conflict: another review of the task is pending.
    """
    await _fail_stale_pending(db, ref.task_id)
    drafts = await _current_drafts(db, ref, pull.head_sha)
    if request.event is not ReviewEvent.APPROVE and request.body is None and not drafts:
        raise Unprocessable(
            "a comment or a request for changes needs a text or at least one draft "
            "on the pull request's current commit"
        )
    claim = _Claim(
        review_id=new_id(),
        comments=[_outgoing(c) for c in drafts],
        draft_ids=[c.comment_id for c in drafts],
    )
    db.add(
        CodeReview(
            review_id=claim.review_id,
            task_id=ref.task_id,
            pr_number=ref.number,
            commit_sha=pull.head_sha,
            event=request.event.value,
            body=request.body,
            state=ReviewState.PENDING.value,
            actor_kind=actor.kind,
            actor_id=actor.id,
            created_at=utcnow(),
        )
    )
    try:
        # The insert waits for a concurrent submit's pending row to commit,
        # then fails on uq_code_reviews_one_pending.
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise Conflict(SUBMIT_IN_FLIGHT) from None
    await db.commit()
    return claim


async def _fail_stale_pending(db: AsyncSession, task_id: str) -> None:
    await db.execute(
        update(CodeReview)
        .where(
            CodeReview.task_id == task_id,
            CodeReview.state == ReviewState.PENDING.value,
            CodeReview.created_at < utcnow() - PENDING_STALE_AFTER,
        )
        .values(state=ReviewState.FAILED.value, error=STALE_PENDING_ERROR)
    )


async def _current_drafts(db: AsyncSession, ref: PrRef, head_sha: str) -> list[ReviewComment]:
    rows = await db.scalars(
        select(ReviewComment)
        .where(
            ReviewComment.task_id == ref.task_id,
            ReviewComment.pr_number == ref.number,
            ReviewComment.commit_sha == head_sha,
            ReviewComment.state == CommentState.DRAFT.value,
        )
        .order_by(ReviewComment.created_at, ReviewComment.comment_id)
    )
    return list(rows)


def _outgoing(comment: ReviewComment) -> ReviewCommentIn:
    # The model read the diff, which is untrusted: its text must not
    # notify anyone or link an issue on GitHub.
    body = comment.body
    if comment.author_kind == CommentAuthor.MODEL.value:
        body = neutralise(body)
    return ReviewCommentIn(
        path=comment.path, line=comment.line, side=CommentSide(comment.side), body=body
    )


async def _record(
    db: AsyncSession,
    actor: Principal,
    ref: PrRef,
    pull: PullRequest,
    claim: _Claim,
    outcome: SubmittedReview | GitHubError,
) -> CodeReview:
    """Move the pending review to what GitHub answered, with its audit row
    (step 3; the caller commits)."""
    task = await refresh(db, ref, pull)
    review = await db.scalar(
        select(CodeReview)
        .where(CodeReview.review_id == claim.review_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if review is None:
        raise Conflict(f"the review {claim.review_id!r} is gone")  # its task was deleted
    # Written even if a later submit took it for stale meanwhile: GitHub's
    # answer is the truth about what is on the pull request.
    if isinstance(outcome, SubmittedReview):
        review.state = ReviewState.SUBMITTED.value
        review.github_review_id = outcome.review_id
        review.github_url = outcome.url
        review.error = None
        review.submitted_at = utcnow()
        await _mark_submitted(db, review, claim.draft_ids)
    else:
        review.state = ReviewState.FAILED.value
        review.error = outcome.message
    audit.record(
        db,
        actor,
        "review.submit",
        target=review.review_id,
        payload={"task_id": ref.task_id, "event": review.event, "state": review.state},
        outcome="ok" if review.state == ReviewState.SUBMITTED.value else "error",
    )
    await board.announce(db, task)
    return review


async def _mark_submitted(db: AsyncSession, review: CodeReview, draft_ids: list[str]) -> None:
    # Every comment GitHub took, even one edited or discarded while the
    # review was on its way: it is on GitHub now.
    await db.execute(
        update(ReviewComment)
        .where(ReviewComment.comment_id.in_(draft_ids))
        .values(
            state=CommentState.SUBMITTED.value,
            review_id=review.review_id,
            submitted_at=review.submitted_at,
            updated_at=review.submitted_at,
        )
    )
