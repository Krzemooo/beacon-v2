"""Projects and their repositories, for the panel.

The routes are thin: they parse the request, call ``beacon.projects`` with
the logged-in principal, and commit. The rules (and the audit rows) live in
the service, so a chat action can reuse them later without HTTP.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import exists, func, select

from beacon import projects
from beacon.api.deps import CurrentUser, Db, HumanPrincipal
from beacon.api.kb import Kb
from beacon.domain.status import MAX_STALE_AFTER_SECONDS, MIN_STALE_AFTER_SECONDS
from beacon.kb import link
from beacon.models import AgentSession, Project, ProjectRepo, SeenRemote

router = APIRouter(tags=["projects"], dependencies=[CurrentUser])


class ProjectCreate(BaseModel):
    # The slug rule itself (pattern, 63 characters) lives in the service, so
    # every caller gets the same 400 and message; this only bounds the input.
    slug: str = Field(max_length=200)
    name: str = Field(min_length=1, max_length=200)
    kb_path: str | None = Field(default=None, max_length=200)


class ProjectPatch(BaseModel):
    """Only the fields present in the body change. ``"kb_path": null``
    clears the path; leaving ``kb_path`` out keeps it. The same goes for
    ``stale_after_seconds`` (``null`` goes back to the server default) and
    for ``review_guidelines`` (``null`` goes back to Beacon's built-in ones)."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    kb_path: str | None = Field(default=None, max_length=200)
    stale_after_seconds: int | None = Field(
        default=None, ge=MIN_STALE_AFTER_SECONDS, le=MAX_STALE_AFTER_SECONDS
    )
    review_guidelines: str | None = Field(default=None, max_length=projects.MAX_REVIEW_GUIDELINES)


class RepoAdd(BaseModel):
    remote_url: str = Field(max_length=500)


class ProjectOut(BaseModel):
    project_id: str
    slug: str
    name: str
    kb_path: str | None
    created_at: datetime
    archived_at: datetime | None
    # This project's own staleness threshold; None means the server default
    # (GET /api/health shows it).
    stale_after_seconds: int | None
    # What the review model checks this project's pull requests against;
    # None means Beacon's built-in guidelines.
    review_guidelines: str | None
    repos: list[str]
    session_count: int


class UnassignedRepo(BaseModel):
    git_remote: str
    # Events received from it while no project owned it. Sessions of such
    # repos are not stored, so there is no session count.
    event_count: int
    last_seen_at: datetime
    example_cwd: str | None


async def _out(db: Db, project: Project) -> ProjectOut:
    repos = await db.scalars(
        select(ProjectRepo.remote_url_normalized)
        .where(ProjectRepo.project_id == project.project_id)
        .order_by(ProjectRepo.remote_url_normalized)
    )
    count = await db.scalar(
        select(func.count()).where(AgentSession.project_id == project.project_id)
    )
    return _build(project, list(repos), count or 0)


def _build(project: Project, repos: list[str], session_count: int) -> ProjectOut:
    return ProjectOut(
        project_id=project.project_id,
        slug=project.slug,
        name=project.name,
        kb_path=project.kb_path,
        created_at=project.created_at,
        archived_at=project.archived_at,
        stale_after_seconds=project.stale_after_seconds,
        review_guidelines=project.review_guidelines,
        repos=repos,
        session_count=session_count,
    )


@router.get("/projects", response_model=list[ProjectOut])
async def list_projects(db: Db) -> list[ProjectOut]:
    """Live projects first, then archived; alphabetical by slug. Three
    queries in total, however many projects there are."""
    rows = await db.scalars(
        select(Project).order_by(Project.archived_at.is_not(None), Project.slug)
    )
    repos = await projects.repos_by_project(db)
    counts = await projects.session_counts(db)
    return [_build(p, repos.get(p.project_id, []), counts.get(p.project_id, 0)) for p in rows]


@router.post("/projects", response_model=ProjectOut, status_code=status.HTTP_201_CREATED)
async def create_project(body: ProjectCreate, db: Db, actor: HumanPrincipal, kb: Kb) -> ProjectOut:
    kb_path = None
    if body.kb_path is not None:
        # Checked against the KB itself: 409 when the KB link is off, 422
        # for a path that does not exist or overlaps another project's.
        kb_path = await link.check_kb_path(db, kb, body.kb_path)
    project = await projects.create_project(
        db, actor, slug=body.slug, name=body.name, kb_path=kb_path
    )
    await db.commit()
    return await _out(db, project)


@router.get("/projects/{slug}", response_model=ProjectOut)
async def get_project(slug: str, db: Db) -> ProjectOut:
    return await _out(db, await projects.get_by_slug(db, slug))


@router.patch("/projects/{slug}", response_model=ProjectOut)
async def update_project(
    slug: str, body: ProjectPatch, db: Db, actor: HumanPrincipal, kb: Kb
) -> ProjectOut:
    kb_path = None
    if body.kb_path is not None:
        current = await projects.get_by_slug(db, slug)
        if body.kb_path != current.kb_path:
            kb_path = await link.check_kb_path(
                db, kb, body.kb_path, except_project=current.project_id
            )
    # model_fields_set: the fields the client actually sent, which is how
    # "kb_path: null" (clear it) differs from no kb_path at all (keep it).
    # Clearing needs no KB: unlinking works even with the KB link off.
    project = await projects.update_project(
        db,
        actor,
        slug,
        name=body.name,
        kb_path=kb_path,
        clear_kb_path="kb_path" in body.model_fields_set and body.kb_path is None,
    )
    if "stale_after_seconds" in body.model_fields_set:
        project = await projects.set_stale_after(db, actor, slug, body.stale_after_seconds)
    if "review_guidelines" in body.model_fields_set:
        project = await projects.set_review_guidelines(db, actor, slug, body.review_guidelines)
    await db.commit()
    return await _out(db, project)


@router.post("/projects/{slug}/archive", response_model=ProjectOut)
async def archive_project(slug: str, db: Db, actor: HumanPrincipal) -> ProjectOut:
    project = await projects.archive_project(db, actor, slug)
    await db.commit()
    return await _out(db, project)


@router.post("/projects/{slug}/unarchive", response_model=ProjectOut)
async def unarchive_project(slug: str, db: Db, actor: HumanPrincipal) -> ProjectOut:
    project = await projects.unarchive_project(db, actor, slug)
    await db.commit()
    return await _out(db, project)


@router.delete("/projects/{slug}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    slug: str, db: Db, actor: HumanPrincipal, confirm: Annotated[str, Query()] = ""
) -> None:
    await projects.delete_project(db, actor, slug, confirm=confirm)
    await db.commit()


@router.post("/projects/{slug}/repos", response_model=ProjectOut)
async def add_repo(slug: str, body: RepoAdd, db: Db, actor: HumanPrincipal) -> ProjectOut:
    await projects.add_repo(db, actor, slug, body.remote_url)
    await db.commit()
    return await _out(db, await projects.get_by_slug(db, slug))


@router.delete("/projects/{slug}/repos", response_model=ProjectOut)
async def remove_repo(
    slug: str, db: Db, actor: HumanPrincipal, remote: Annotated[str, Query(max_length=500)]
) -> ProjectOut:
    await projects.remove_repo(db, actor, slug, remote)
    await db.commit()
    return await _out(db, await projects.get_by_slug(db, slug))


@router.get("/repos/unassigned", response_model=list[UnassignedRepo])
async def unassigned_repos(db: Db) -> list[UnassignedRepo]:
    """Remotes that sent events while no project owned them, most recent first.
    A repo a project owns now is left out (its row stays, in case the project
    lets it go again)."""
    rows = await db.scalars(
        select(SeenRemote)
        .where(
            ~exists().where(ProjectRepo.remote_url_normalized == SeenRemote.remote_url_normalized)
        )
        .order_by(SeenRemote.last_seen_at.desc())
    )
    return [
        UnassignedRepo(
            git_remote=seen.remote_url_normalized,
            event_count=seen.event_count,
            last_seen_at=seen.last_seen_at,
            example_cwd=seen.example_cwd,
        )
        for seen in rows
    ]
