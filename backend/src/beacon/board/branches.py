"""Where a task's work lands: its repository, its base branch and its own branch.

A task of a project that owns a repository works on a branch of its own,
``beacon/<task_id>``, cut from a base branch; the pull request of that branch
is what the operator reviews (``beacon.domain.reviews``). The three values
are stored together or not at all (the ``branch_fields_together`` CHECK on
``tasks``), and ``settle`` is the one place that decides them, for a new task
and for an edit alike:

* the project owns repositories: ``repo`` is the one named, which must be one
  of the project's own, or the project's only one when none is named;
  ``base_branch`` is the one named, or ``main``;
* no project, or a project that owns no repository: the task has no branch,
  and naming a ``repo`` or a ``base_branch`` is refused rather than ignored.

Both names reach a session's context inside git commands (see
``directives.render``). So a base branch must pass ``valid_branch``, and a
repository is only ever one of the normalised remotes Beacon stored itself.
Neither is echoed back in an error message.
"""

from dataclasses import asdict, dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.domain.remotes import normalize_remote
from beacon.domain.reviews import valid_branch, work_branch
from beacon.errors import Invalid
from beacon.models import ProjectRepo, Task

DEFAULT_BASE_BRANCH = "main"
# The longest branch name ``valid_branch`` accepts, to bound the input early.
MAX_BRANCH = 200
# The worker job that finds (or opens) the pull request of a task's branch
# once the session reports the work done. Its handler is in ``beacon.github``.
PR_LINK_JOB = "github_pr_link"


@dataclass(frozen=True, slots=True)
class TaskBranch:
    repo: str
    base_branch: str
    work_branch: str


def of(task: Task) -> TaskBranch | None:
    """The branch stored on ``task``; None for a task without a repository."""
    if task.repo is None or task.base_branch is None or task.work_branch is None:
        return None
    return TaskBranch(task.repo, task.base_branch, task.work_branch)


def columns(branch: TaskBranch | None) -> dict[str, str | None]:
    """``branch`` as the three task columns, all None without a branch."""
    if branch is None:
        return {"repo": None, "base_branch": None, "work_branch": None}
    return asdict(branch)


async def settle(
    db: AsyncSession,
    *,
    task_id: str,
    project_id: str | None,
    repo: str | None,
    base_branch: str | None,
) -> TaskBranch | None:
    """The branch of task ``task_id`` in ``project_id``, given what the caller
    named (``None``: not named). None when the task has no repository.

    Raises:
        Invalid: a name was given for a task without a repository, the
            repository is not the project's, several repositories and none
            named, or the base branch is not a valid branch name.
    """
    owned = await _repos_of(db, project_id)
    if not owned:
        if repo is not None or base_branch is not None:
            raise Invalid(
                "this task has no repository (no project, or a project that owns none), "
                "so it takes no repo or base_branch"
            )
        return None
    return TaskBranch(
        repo=_pick_repo(owned, repo),
        base_branch=_check_base(base_branch),
        work_branch=work_branch(task_id),
    )


async def _repos_of(db: AsyncSession, project_id: str | None) -> list[str]:
    if project_id is None:
        return []
    rows = await db.scalars(
        select(ProjectRepo.remote_url_normalized)
        .where(ProjectRepo.project_id == project_id)
        .order_by(ProjectRepo.remote_url_normalized)
    )
    return list(rows)


def _pick_repo(owned: list[str], named: str | None) -> str:
    if named is None:
        if len(owned) > 1:
            raise Invalid("the task's project has several repositories: name one as repo")
        return owned[0]
    # Any spelling of the remote is accepted (an SSH or HTTPS URL); what is
    # compared, and stored, is the normalised form the project holds.
    remote = normalize_remote(named)
    if remote is None or remote not in owned:
        raise Invalid("repo is not a repository of the task's project")
    return remote


def _check_base(named: str | None) -> str:
    base = DEFAULT_BASE_BRANCH if named is None else named
    if not valid_branch(base):
        raise Invalid(
            "base_branch is not a branch name Beacon accepts: letters, digits, '.', '_', "
            "'-' and '/', at most 200 characters, as git itself allows them"
        )
    return base
