"""The review page of a task's pull request, for the panel (the human
principal only).

The routes are thin: the rules, the GitHub calls and the audit rows live in
``beacon.reviews``; ``DomainError`` becomes the HTTP status in ``main.py``
(GitHub's failures: 502 with GitHub's safe message). Every route needs the
login cookie; a machine's token is refused like no credential at all.
"""

from datetime import datetime
from typing import Self

from fastapi import APIRouter, status
from pydantic import BaseModel, ConfigDict, model_validator

from beacon.api.deps import CurrentUser, Db, GitHubDep, HumanPrincipal, SettingsDep
from beacon.domain.reviews import (
    CommentAuthor,
    CommentSide,
    CommentState,
    PrState,
    ReviewEvent,
    ReviewState,
    RunStatus,
)
from beacon.errors import BadGateway
from beacon.github.client import MAX_PR_FILES, PrFile, PullRequest
from beacon.models import CodeReview, ReviewComment, ReviewRun
from beacon.reviews import consult, drafts, jobs, service, submit
from beacon.reviews.consult import ConsultIn
from beacon.reviews.drafts import DraftEdit, DraftIn, DraftView
from beacon.reviews.submit import SubmitIn

router = APIRouter(prefix="/tasks", tags=["reviews"], dependencies=[CurrentUser])


class PullOut(BaseModel):
    number: int
    url: str
    state: PrState
    head_sha: str

    @classmethod
    def build(cls, pull: PullRequest) -> "PullOut":
        return cls(number=pull.number, url=pull.url, state=pull.state, head_sha=pull.head_sha)


class CommentableLines(BaseModel):
    """The line numbers GitHub accepts a comment on, per side of the diff."""

    LEFT: list[int]
    RIGHT: list[int]


class FileOut(BaseModel):
    path: str
    previous_path: str | None
    # GitHub's: added, removed, modified, renamed, copied, changed, unchanged.
    status: str
    additions: int
    deletions: int
    # The file's unified diff, shown as text; None for a binary file or a
    # diff too large for GitHub to show.
    patch: str | None
    commentable: CommentableLines

    @classmethod
    def build(cls, file: PrFile) -> "FileOut":
        lines = service.commentable(file)
        return cls(
            path=file.path,
            previous_path=file.previous_path,
            status=file.status,
            additions=file.additions,
            deletions=file.deletions,
            patch=file.patch,
            commentable=CommentableLines(
                LEFT=sorted(lines[CommentSide.LEFT]), RIGHT=sorted(lines[CommentSide.RIGHT])
            ),
        )


class CommentOut(BaseModel):
    comment_id: str
    pr_number: int
    # The head commit the line refers to.
    commit_sha: str
    path: str
    line: int
    side: CommentSide
    # Shown as text (markdown source), never as HTML.
    body: str
    # The model's quote of the code the comment relies on; None for the
    # operator's drafts. Text, like the body.
    evidence: str | None
    author_kind: CommentAuthor
    # The model run that drafted it.
    run_id: str | None
    state: CommentState
    # The review it was submitted with.
    review_id: str | None
    created_at: datetime
    updated_at: datetime
    submitted_at: datetime | None
    # On a commit that is no longer the pull request's head: its line may
    # point at other code now, so it is never submitted.
    outdated: bool

    @classmethod
    def build(cls, row: ReviewComment, head_sha: str | None) -> "CommentOut":
        return cls(
            comment_id=row.comment_id,
            pr_number=row.pr_number,
            commit_sha=row.commit_sha,
            path=row.path,
            line=row.line,
            side=CommentSide(row.side),
            body=row.body,
            evidence=row.evidence,
            author_kind=CommentAuthor(row.author_kind),
            run_id=row.run_id,
            state=CommentState(row.state),
            review_id=row.review_id,
            created_at=row.created_at,
            updated_at=row.updated_at,
            submitted_at=row.submitted_at,
            outdated=row.commit_sha != head_sha,
        )


class ReviewOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    review_id: str
    pr_number: int
    commit_sha: str
    event: ReviewEvent
    body: str | None
    # pending: on its way to GitHub (one per task at a time).
    state: ReviewState
    github_review_id: int | None
    github_url: str | None
    # Why GitHub refused it (state failed).
    error: str | None
    created_at: datetime
    submitted_at: datetime | None


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    run_id: str
    pr_number: int
    # The head commit the model read (its drafts anchor to it).
    commit_sha: str
    model: str
    status: RunStatus
    # The model's verdict, shown as text; None while the run is open (the
    # column then holds the steps' notes for the last one: reviews/jobs.py).
    summary: str | None
    error: str | None
    comment_count: int
    # Progress: one step per changed file the model reviews, plus one over
    # the whole pull request. None until the run has read its files.
    units_total: int | None
    units_done: int
    # Comments dropped because their quotes were not in the code, and drafts
    # the last step discarded as repeats.
    unverified_count: int
    repeat_count: int
    created_at: datetime
    # When the run's latest step began.
    started_at: datetime | None
    finished_at: datetime | None

    @model_validator(mode="after")
    def _no_summary_while_open(self) -> Self:
        if self.status in (RunStatus.QUEUED, RunStatus.RUNNING):
            self.summary = None
        return self


class ReviewPageOut(BaseModel):
    task_id: str
    repo: str | None
    base_branch: str | None
    work_branch: str | None
    pr: PullOut
    files: list[FileOut]
    # True when the pull request may have more files than Beacon reads.
    files_cut: bool
    # Drafts and submitted comments, oldest first; discarded ones are left out.
    comments: list[CommentOut]
    # Newest first, the last 20.
    reviews: list[ReviewOut]
    runs: list[RunOut]
    # The session a question goes to (the last one that held the task).
    consult_session_id: str | None


class ConsultOut(BaseModel):
    session_id: str
    # The operator reply that carries the question (a directive id).
    message_id: str


def _comment_out(view: DraftView) -> CommentOut:
    return CommentOut.build(view.comment, view.head_sha)


@router.get("/{task_id}/review")
async def get_review(
    task_id: str, db: Db, settings: SettingsDep, github: GitHubDep
) -> ReviewPageOut:
    """The pull request's files, read live from GitHub, with Beacon's drafts,
    submitted reviews and model runs. 409 when GitHub is off or the task has
    no pull request yet; 502 when GitHub fails."""
    page = await service.page(db, settings, github, task_id)
    await db.commit()
    head = page.pull.head_sha
    return ReviewPageOut(
        task_id=page.task.task_id,
        repo=page.task.repo,
        base_branch=page.task.base_branch,
        work_branch=page.task.work_branch,
        pr=PullOut.build(page.pull),
        files=[FileOut.build(f) for f in page.files],
        files_cut=len(page.files) >= MAX_PR_FILES,
        comments=[CommentOut.build(c, head) for c in page.comments],
        reviews=[ReviewOut.model_validate(r) for r in page.reviews],
        runs=[RunOut.model_validate(r) for r in page.runs],
        consult_session_id=page.consult_session_id,
    )


@router.post("/{task_id}/review/comments", status_code=status.HTTP_201_CREATED)
async def add_draft(
    task_id: str,
    body: DraftIn,
    db: Db,
    settings: SettingsDep,
    github: GitHubDep,
    actor: HumanPrincipal,
) -> CommentOut:
    """A draft on the pull request's current head commit. 422 when GitHub
    would refuse the line (not in the file's diff, or not on that side)."""
    view = await drafts.add_draft(db, actor, github, task_id, body, settings=settings)
    await db.commit()
    return _comment_out(view)


@router.patch("/{task_id}/review/comments/{comment_id}")
async def edit_draft(
    task_id: str, comment_id: str, body: DraftEdit, db: Db, actor: HumanPrincipal
) -> CommentOut:
    """Change a draft's text; 409 for a submitted or discarded comment."""
    view = await drafts.edit_draft(db, actor, task_id, comment_id, body.body)
    await db.commit()
    return _comment_out(view)


@router.delete("/{task_id}/review/comments/{comment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def discard_draft(task_id: str, comment_id: str, db: Db, actor: HumanPrincipal) -> None:
    """Discard a draft; 409 for a submitted or discarded comment."""
    await drafts.discard_draft(db, actor, task_id, comment_id)
    await db.commit()


@router.post("/{task_id}/review/submit")
async def submit_review(
    task_id: str,
    body: SubmitIn,
    db: Db,
    settings: SettingsDep,
    github: GitHubDep,
    actor: HumanPrincipal,
) -> ReviewOut:
    """Post the drafts of the current head commit as one GitHub review.
    A refusal is stored (state failed, the drafts stay) and answered 502
    with GitHub's reason; 409 while another submit of the task is in flight."""
    review: CodeReview = await submit.submit(db, actor, github, task_id, body, settings=settings)
    await db.commit()
    if review.state == ReviewState.FAILED.value:
        raise BadGateway(review.error or "GitHub refused the review")
    return ReviewOut.model_validate(review)


@router.post("/{task_id}/review/consult", status_code=status.HTTP_201_CREATED)
async def ask_session(
    task_id: str, body: ConsultIn, db: Db, settings: SettingsDep, actor: HumanPrincipal
) -> ConsultOut:
    """Ask the session that last held the task about a file (and a line):
    an operator reply, delivered with the session's next hook. 409 when no
    session ever held the task or replies are switched off."""
    reply = await consult.consult(db, actor, task_id, body, settings=settings)
    await db.commit()
    return ConsultOut(session_id=reply.session_id, message_id=reply.directive_id)


@router.post("/{task_id}/review/model-run", status_code=status.HTTP_201_CREATED)
async def start_model_run(
    task_id: str, db: Db, settings: SettingsDep, actor: HumanPrincipal
) -> RunOut:
    """Queue a model review of the pull request: the review model drafts
    comments, the operator decides what to submit. 409 when the review model
    or GitHub is off, there is no pull request, or a run is already open."""
    run: ReviewRun = await jobs.start_run(db, actor, task_id, settings=settings)
    await db.commit()
    return RunOut.model_validate(run)
