"""Linking a project to its KB space: checking a ``kb_path`` before it is
saved.

A kb_path is set by hand (Mopla lives at ``projects/cleanstack``: the path
cannot be derived from the name), so it is checked against a fresh listing:
it must exist, and it must not contain or sit inside another project's
space (each page belongs to at most one project, which is what makes the
poller's "whose page is this" question have one answer).

The check needs the network, so it runs in the HTTP route, never in a hook.
"""

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from beacon.errors import BadGateway, Conflict, Unprocessable
from beacon.kb import paths
from beacon.kb.base import KbError, KnowledgeBase
from beacon.models import Project

KB_OFF = "KB integration is off (BEACON_KB_URL is not set)"


@dataclass(frozen=True)
class PathCheck:
    path: str
    exists: bool
    pages: int
    has_decisions: bool
    template_path: str | None
    # Slugs of other projects whose kb_path contains this one or sits in it.
    overlaps: list[str] = field(default_factory=list)


def require_kb(kb: KnowledgeBase | None) -> KnowledgeBase:
    if kb is None:
        raise Conflict(KB_OFF)
    return kb


async def inspect_path(
    db: AsyncSession, kb: KnowledgeBase | None, raw: str, *, except_project: str | None = None
) -> PathCheck:
    """What the KB has at ``raw`` (409 when the KB is off, 422 for a path
    that can never be valid, 502 when the KB cannot be listed)."""
    kb = require_kb(kb)
    try:
        path = paths.normalise_kb_path(raw)
    except paths.BadPath as exc:
        raise Unprocessable(str(exc)) from None
    try:
        listing = await kb.list_pages()
    except KbError as exc:
        raise BadGateway(f"the KB could not be listed: {exc}") from None
    under = {p.path for p in listing if paths.is_under(p.path, path)}
    rows = await db.execute(
        select(Project.slug, Project.kb_path).where(
            Project.kb_path.is_not(None), Project.project_id != (except_project or "")
        )
    )
    overlaps = [slug for slug, other in rows if other is not None and paths.nests(path, other)]
    return PathCheck(
        path=path,
        exists=bool(under),
        pages=len(under),
        has_decisions=any(paths.is_under(p, f"{path}/{paths.DECISIONS_FOLDER}") for p in under),
        template_path=paths.find_template(under, path),
        overlaps=sorted(overlaps),
    )


async def check_kb_path(
    db: AsyncSession, kb: KnowledgeBase | None, raw: str, *, except_project: str | None = None
) -> str:
    """The normalised path, if it may be saved; else 409, 422 or 502."""
    check = await inspect_path(db, kb, raw, except_project=except_project)
    if not check.exists:
        raise Unprocessable(f"the KB has no pages under {check.path!r}")
    if check.overlaps:
        raise Unprocessable(
            f"{check.path!r} overlaps the KB path of project {check.overlaps[0]!r}; "
            "project spaces must not contain each other"
        )
    return check.path
