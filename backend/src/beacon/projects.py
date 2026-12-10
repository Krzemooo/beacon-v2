"""Projects: the services behind the project API, and the lifecycle listeners.

A project owns repositories (normalised git remotes). A session belongs to a
project when its remote belongs to that project; the mapping is stored on
the session (``sessions.project_id``) and kept up to date in both directions:
an event carrying a known remote sets it, and adding or removing a repo
backfills or clears it for sessions already seen. Beacon keeps only sessions
of a project (ingest drops the first event of any other), so the repos that
sent such events are remembered in ``seen_remotes`` (``record_seen_remote``).

Every function takes the acting ``Principal``, writes one audit row, and
never commits: the caller (an HTTP route today, a chat action later) owns
the transaction, so the change, its audit row and any listener's writes
commit together or not at all.

**Listeners.** Other packages need to react when a project is created,
archived, restored or deleted (the agent ledger creates and drops its
per-project partitions). They register with the decorators below and run
inside the same transaction; a listener that raises rolls the whole change
back.
"""

import re
import secrets
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import case, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from beacon import audit
from beacon.auth.principals import Principal
from beacon.clock import utcnow
from beacon.domain.remotes import normalize_remote
from beacon.domain.status import (
    MAX_STALE_AFTER_SECONDS,
    MIN_STALE_AFTER_SECONDS,
    SessionStatus,
    StaleThresholds,
)
from beacon.errors import Conflict, Invalid, NotFound, Unprocessable
from beacon.models import AgentSession, Event, Project, ProjectRepo, SeenRemote
from beacon.realtime.bus import notify, notify_ref

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
# Only a charset check here; the KB-link package validates the path itself.
KB_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
# The review guidelines go into the review model's prompt whole, next to the
# diff, so they are bounded (in characters).
MAX_REVIEW_GUIDELINES = 20_000

Lifecycle = Literal["created", "archived", "unarchived", "deleted"]
Listener = Callable[[AsyncSession, Project], Awaitable[None]]

_listeners: dict[Lifecycle, list[Listener]] = {
    "created": [],
    "archived": [],
    "unarchived": [],
    "deleted": [],
}


def _register(event: Lifecycle) -> Callable[[Listener], Listener]:
    # A decorator factory: `@on_created` calls the inner function with the
    # decorated function, which stores it and hands it back unchanged.
    def decorator(listener: Listener) -> Listener:
        _listeners[event].append(listener)
        return listener

    return decorator


on_created = _register("created")
on_archived = _register("archived")
on_unarchived = _register("unarchived")
on_deleted = _register("deleted")


async def _fire(event: Lifecycle, db: AsyncSession, project: Project) -> None:
    for listener in _listeners[event]:
        await listener(db, project)


# Up to this many changed sessions get their own `session` frame; more than
# that and one `resync` (panels reload) is cheaper than a burst of
# notifications, each of which makes the listener re-read a row.
FRAME_LIMIT = 50


async def _announce_sessions(db: AsyncSession, session_ids: list[str]) -> None:
    """Tell open panels that these sessions changed (their project, or how
    their staleness is judged), on commit."""
    if len(session_ids) > FRAME_LIMIT:
        await notify(db, "resync", {})
        return
    for session_id in session_ids:
        await notify_ref(db, "session", session_id)


def _check_kb_path(kb_path: str | None) -> None:
    if kb_path is not None and (not KB_PATH.match(kb_path) or ".." in kb_path):
        raise Invalid(f"kb_path {kb_path!r} is not a relative page path")


async def get_by_slug(db: AsyncSession, slug: str) -> Project:
    project = await db.scalar(select(Project).where(Project.slug == slug))
    if project is None:
        raise NotFound(f"no project {slug!r}")
    return project


async def create_project(
    db: AsyncSession, actor: Principal, *, slug: str, name: str, kb_path: str | None = None
) -> Project:
    if not SLUG.match(slug):
        raise Invalid("slug must be lowercase letters, digits and '-', at most 63 characters")
    _check_kb_path(kb_path)
    if await db.scalar(select(Project.project_id).where(Project.slug == slug)) is not None:
        raise Conflict(f"project {slug!r} already exists")

    project = Project(
        project_id=secrets.token_hex(8),
        slug=slug,
        name=name,
        kb_path=kb_path,
        created_at=utcnow(),
    )
    db.add(project)
    # flush: send the INSERT now (still uncommitted), so listeners that
    # reference the new row with a foreign key can see it.
    await db.flush()
    audit.record(db, actor, "project.create", target=project.project_id, payload={"slug": slug})
    await _fire("created", db, project)
    return project


async def update_project(
    db: AsyncSession,
    actor: Principal,
    slug: str,
    *,
    name: str | None = None,
    kb_path: str | None = None,
    clear_kb_path: bool = False,
) -> Project:
    project = await get_by_slug(db, slug)
    changes: dict[str, str | None] = {}
    if name is not None and name != project.name:
        project.name = changes["name"] = name
    if clear_kb_path and project.kb_path is not None:
        project.kb_path = changes["kb_path"] = None
    elif kb_path is not None and kb_path != project.kb_path:
        _check_kb_path(kb_path)
        project.kb_path = changes["kb_path"] = kb_path
    if changes:
        audit.record(db, actor, "project.update", target=project.project_id, payload=changes)
    return project


async def set_stale_after(
    db: AsyncSession, actor: Principal, slug: str, seconds: int | None
) -> Project:
    """Set how long the project's sessions may stay quiet before they are
    stale; ``None`` goes back to the server default.

    Separate from ``update_project`` because ``None`` is a real value here
    (not "leave it"), and because the change re-judges every live session of
    the project, so open panels hear about each of them.

    Raises:
        Unprocessable: ``seconds`` is outside one minute to one week.
    """
    if seconds is not None and not MIN_STALE_AFTER_SECONDS <= seconds <= MAX_STALE_AFTER_SECONDS:
        raise Unprocessable(
            f"stale_after_seconds must be between {MIN_STALE_AFTER_SECONDS} "
            f"and {MAX_STALE_AFTER_SECONDS}"
        )
    project = await get_by_slug(db, slug)
    if seconds == project.stale_after_seconds:
        return project
    project.stale_after_seconds = seconds
    audit.record(
        db,
        actor,
        "project.update",
        target=project.project_id,
        payload={"stale_after_seconds": seconds},
    )
    # One more than the limit is enough to know a resync is due.
    live = await db.scalars(
        select(AgentSession.session_id)
        .where(
            AgentSession.project_id == project.project_id,
            AgentSession.status != SessionStatus.DONE,
        )
        .order_by(AgentSession.session_id)
        .limit(FRAME_LIMIT + 1)
    )
    await _announce_sessions(db, list(live))
    return project


async def set_review_guidelines(
    db: AsyncSession, actor: Principal, slug: str, guidelines: str | None
) -> Project:
    """Set what the review model checks the project's pull requests against;
    ``None`` (or blank text) goes back to Beacon's built-in guidelines.

    Separate from ``update_project`` for the same reason as
    ``set_stale_after``: ``None`` is a real value here, not "leave it".

    Raises:
        Unprocessable: the text is longer than ``MAX_REVIEW_GUIDELINES``
            characters, or holds a NUL character (Postgres cannot store one).
    """
    if guidelines is not None and not guidelines.strip():
        guidelines = None
    if guidelines is not None:
        if len(guidelines) > MAX_REVIEW_GUIDELINES:
            raise Unprocessable(
                f"review_guidelines must be at most {MAX_REVIEW_GUIDELINES} characters"
            )
        if "\x00" in guidelines:
            raise Unprocessable("review_guidelines must not contain NUL characters")
    project = await get_by_slug(db, slug)
    if guidelines == project.review_guidelines:
        return project
    project.review_guidelines = guidelines
    audit.record(
        db,
        actor,
        "project.update",
        target=project.project_id,
        payload={"review_guidelines": guidelines},
    )
    return project


async def archive_project(db: AsyncSession, actor: Principal, slug: str) -> Project:
    project = await get_by_slug(db, slug)
    if project.archived_at is None:
        project.archived_at = utcnow()
        audit.record(db, actor, "project.archive", target=project.project_id)
        await _fire("archived", db, project)
    return project


async def unarchive_project(db: AsyncSession, actor: Principal, slug: str) -> Project:
    project = await get_by_slug(db, slug)
    if project.archived_at is not None:
        project.archived_at = None
        audit.record(db, actor, "project.unarchive", target=project.project_id)
        await _fire("unarchived", db, project)
    return project


async def delete_project(db: AsyncSession, actor: Principal, slug: str, *, confirm: str) -> None:
    """Delete a project for good. ``confirm`` must repeat the slug: deleting
    also drops whatever other packages keep per project."""
    if confirm != slug:
        raise Invalid("to delete a project, pass its slug again as `confirm`")
    project = await get_by_slug(db, slug)
    await _fire("deleted", db, project)
    audit.record(db, actor, "project.delete", target=project.project_id, payload={"slug": slug})
    # Repos go with it (ON DELETE CASCADE); sessions keep existing with
    # project_id set to NULL (ON DELETE SET NULL).
    await db.delete(project)


async def add_repo(db: AsyncSession, actor: Principal, slug: str, remote_url: str) -> str:
    """Map a repository to the project; returns its normalised form."""
    remote = normalize_remote(remote_url)
    if remote is None:
        raise Invalid("not a git remote URL Beacon understands (e.g. github.com/owner/repo)")
    project = await get_by_slug(db, slug)
    owner = await db.scalar(
        select(ProjectRepo.project_id).where(ProjectRepo.remote_url_normalized == remote)
    )
    if owner is not None and owner != project.project_id:
        raise Conflict(f"{remote} already belongs to another project")

    if owner is None:
        db.add(
            ProjectRepo(
                remote_url_normalized=remote, project_id=project.project_id, added_at=utcnow()
            )
        )
    # Backfill: sessions already seen from this repo join the project now.
    # It also runs when the repo was already mapped (idempotent re-add), so
    # a session that ingest left unassigned in a race is repaired. Only
    # unassigned sessions are touched, which also lets Postgres use the
    # partial index ix_sessions_unassigned_remote.
    # RETURNING hands back the ids of the rows the UPDATE changed.
    changed = await db.scalars(
        update(AgentSession)
        .where(AgentSession.git_remote == remote, AgentSession.project_id.is_(None))
        .values(project_id=project.project_id)
        .returning(AgentSession.session_id)
    )
    await _announce_sessions(db, list(changed))
    if owner is not None:
        return remote  # already here: nothing to audit
    audit.record(
        db, actor, "project.repo_add", target=project.project_id, payload={"remote": remote}
    )
    return remote


async def remove_repo(db: AsyncSession, actor: Principal, slug: str, remote_url: str) -> None:
    remote = normalize_remote(remote_url) or remote_url
    project = await get_by_slug(db, slug)
    repo = await db.get(ProjectRepo, remote)
    if repo is None or repo.project_id != project.project_id:
        raise NotFound(f"{remote} is not a repository of {slug!r}")
    await db.delete(repo)
    changed = await db.scalars(
        update(AgentSession)
        .where(AgentSession.git_remote == remote, AgentSession.project_id == project.project_id)
        .values(project_id=None)
        .returning(AgentSession.session_id)
    )
    changed_ids = list(changed)
    await _announce_sessions(db, changed_ids)
    # The repo is unassigned again: make it show up in the panel at once, not
    # only after the next event. Its sessions are still stored, so their own
    # numbers seed the row; a row from earlier events is left as it is.
    latest = (
        await db.execute(
            select(AgentSession.cwd)
            .where(AgentSession.session_id.in_(changed_ids))
            .order_by(AgentSession.last_event_received_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    event_count = await db.scalar(
        select(func.count()).select_from(Event).where(Event.session_id.in_(changed_ids))
    )
    now = utcnow()
    await db.execute(
        insert(SeenRemote)
        .values(
            remote_url_normalized=remote,
            first_seen_at=now,
            last_seen_at=now,
            event_count=event_count or 0,
            example_cwd=latest,
        )
        .on_conflict_do_nothing(index_elements=[SeenRemote.remote_url_normalized])
    )
    audit.record(
        db, actor, "project.repo_remove", target=project.project_id, payload={"remote": remote}
    )


async def record_seen_remote(
    db: AsyncSession, remote: str, *, cwd: str | None, at: datetime
) -> None:
    """Note one event from a repository that belongs to no project, so the
    panel can list it as unassigned (the caller commits).

    One upsert statement: Postgres increments the count under the row's lock,
    so events arriving at once are all counted. ``at`` is Beacon's clock; the
    cwd kept is the one of the newest event.
    """
    new = insert(SeenRemote).values(
        remote_url_normalized=remote,
        first_seen_at=at,
        last_seen_at=at,
        event_count=1,
        example_cwd=cwd,
    )
    excluded = new.excluded  # Postgres's name for the row we tried to insert
    await db.execute(
        new.on_conflict_do_update(
            index_elements=[SeenRemote.remote_url_normalized],
            set_={
                "event_count": SeenRemote.event_count + 1,
                "last_seen_at": func.greatest(SeenRemote.last_seen_at, excluded.last_seen_at),
                # An event received out of order counts, but does not take
                # over the "latest" cwd.
                "example_cwd": case(
                    (
                        SeenRemote.last_seen_at <= excluded.last_seen_at,
                        func.coalesce(excluded.example_cwd, SeenRemote.example_cwd),
                    ),
                    else_=SeenRemote.example_cwd,
                ),
            },
        )
    )


async def project_for_remote(db: AsyncSession, remote: str | None) -> str | None:
    """The project a normalised remote belongs to, if any (used by ingest)."""
    if remote is None:
        return None
    return await db.scalar(
        select(ProjectRepo.project_id).where(ProjectRepo.remote_url_normalized == remote)
    )


async def repos_by_project(db: AsyncSession) -> dict[str, list[str]]:
    rows = await db.execute(
        select(ProjectRepo.project_id, ProjectRepo.remote_url_normalized).order_by(
            ProjectRepo.remote_url_normalized
        )
    )
    repos: dict[str, list[str]] = {}
    for project_id, remote in rows:
        repos.setdefault(project_id, []).append(remote)
    return repos


async def session_counts(db: AsyncSession) -> dict[str, int]:
    rows = await db.execute(
        select(AgentSession.project_id, func.count())
        .where(AgentSession.project_id.is_not(None))
        .group_by(AgentSession.project_id)
    )
    # The WHERE excludes NULL, but the column's type says `str | None`; the
    # `if` tells mypy what the query already guarantees.
    return {project_id: count for project_id, count in rows if project_id is not None}


async def stale_thresholds(
    db: AsyncSession, project_ids: Iterable[str | None], default: timedelta
) -> StaleThresholds:
    """The staleness thresholds of a batch of sessions' projects, in one
    query however many sessions (none when no session has a project).
    ``default`` is the server's, ``Settings.stale_after``."""
    wanted = {project_id for project_id in project_ids if project_id is not None}
    if not wanted:
        return StaleThresholds(default)
    rows = await db.execute(
        select(Project.project_id, Project.stale_after_seconds).where(
            Project.project_id.in_(wanted), Project.stale_after_seconds.is_not(None)
        )
    )
    overrides = {project_id: seconds for project_id, seconds in rows if seconds is not None}
    return StaleThresholds(default, overrides)


async def stale_after_for(
    db: AsyncSession, project_id: str | None, default: timedelta
) -> timedelta:
    """The staleness threshold of one session's project."""
    thresholds = await stale_thresholds(db, [project_id], default)
    return thresholds.for_project(project_id)
