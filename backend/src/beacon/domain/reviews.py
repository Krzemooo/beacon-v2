"""The code-review flow's closed vocabularies (docs/github.md).

Every task of a project with a repository works on its own branch,
``beacon/<task_id>``, cut from the task's ``base_branch``; the agent pushes it
and opens a pull request (the Beacon GitHub App opens one if it did not), and
the operator reviews the pull request on the task's review page. Drafts of
review comments live in Beacon until the operator submits them to GitHub as
one review.

Here, apart from the services, because the database's CHECK constraints are
built from these names too: the models module must not import services.
"""

import re
from enum import StrEnum

# Every task branch starts with this, so Beacon's branches are easy to tell
# apart (and to protect or clean up) on the repository.
WORK_BRANCH_PREFIX = "beacon/"

# A branch name Beacon accepts from the operator or the model: git's own
# rules (git check-ref-format), narrowed to plain characters. No leading "-"
# (it would read as a flag), no "..", "//", "@{", a leading or trailing "/",
# a trailing "." or ".lock", and at most 200 characters.
_BRANCH = re.compile(r"[A-Za-z0-9._/-]{1,200}")


def valid_branch(name: str) -> bool:
    if not _BRANCH.fullmatch(name):
        return False
    if name.startswith(("-", "/", ".")) or name.endswith(("/", ".", ".lock")):
        return False
    return ".." not in name and "//" not in name and "/." not in name


def work_branch(task_id: str) -> str:
    """The branch a task's work lands on."""
    return f"{WORK_BRANCH_PREFIX}{task_id}"


class PrState(StrEnum):
    OPEN = "open"
    CLOSED = "closed"  # closed without merging
    MERGED = "merged"


class ReviewEvent(StrEnum):
    """What a submitted review says (GitHub's own names)."""

    COMMENT = "COMMENT"
    REQUEST_CHANGES = "REQUEST_CHANGES"
    APPROVE = "APPROVE"


class CommentSide(StrEnum):
    """Which side of the diff a comment's line is on (GitHub's names):
    LEFT is the base (a deleted or unchanged line's old number), RIGHT the
    head (an added or unchanged line's new number)."""

    LEFT = "LEFT"
    RIGHT = "RIGHT"


class CommentState(StrEnum):
    DRAFT = "draft"  # in Beacon only; editable
    SUBMITTED = "submitted"  # sent to GitHub as part of a review
    DISCARDED = "discarded"  # dropped by the operator; kept for the record


class CommentAuthor(StrEnum):
    HUMAN = "human"  # the operator
    MODEL = "reviewer_model"  # a draft the review model suggested


class ReviewState(StrEnum):
    # Claimed before the call to GitHub: at most one per task at a time (a
    # partial unique index), so two clicks never post two reviews.
    PENDING = "pending"
    SUBMITTED = "submitted"
    FAILED = "failed"


class RunStatus(StrEnum):
    """A review model's run over one pull request."""

    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
