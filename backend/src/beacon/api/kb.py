"""The KB link's panel API (all routes need the panel login).

* ``GET /kb/status``: is the KB link on, and how did the last poll go.
* ``GET /kb/validate?path=``: what the KB has at a path, before it is saved
  as a project's ``kb_path``.
* ``GET /projects/{slug}/decisions/{seq}/adr-preview``: the ADR page that
  accepting a decision would create (the accept dialog shows it).
* ``POST /kb/adr-requests/{id}/retry``: try a failed ADR page again.
"""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from beacon import projects
from beacon.api.deps import CurrentUser, Db, HumanPrincipal, SettingsDep
from beacon.errors import BadGateway, Conflict, NotFound
from beacon.kb import adr, link, panel_url
from beacon.kb.base import KbError, KnowledgeBase
from beacon.ledger import queries
from beacon.models import KbAdrRequest, KbSyncState

router = APIRouter(tags=["kb"], dependencies=[CurrentUser])


def get_kb(request: Request) -> KnowledgeBase | None:
    """The app's KB adapter (None when the KB link is off). Built once in
    ``create_app``; tests replace ``app.state.kb`` with a fake."""
    kb: KnowledgeBase | None = request.app.state.kb
    return kb


Kb = Annotated[KnowledgeBase | None, Depends(get_kb)]


class KbStatus(BaseModel):
    enabled: bool
    writes_enabled: bool
    search_enabled: bool
    # "silverbullet" or "folder"; None when off.
    adapter: str | None
    # The KB's web UI, for links (None: show paths as text).
    browse_url: str | None
    last_poll_at: datetime | None
    last_ok_at: datetime | None
    last_error: str | None
    pages_total: int
    pages_indexed: int


@router.get("/kb/status", response_model=KbStatus)
async def kb_status(db: Db, settings: SettingsDep, kb: Kb) -> KbStatus:
    state = await db.get(KbSyncState, 1)
    return KbStatus(
        enabled=kb is not None,
        writes_enabled=kb is not None and kb.writable,
        search_enabled=settings.kb_search_url is not None,
        adapter=kb.adapter if kb is not None else None,
        browse_url=settings.kb_browse_url,
        last_poll_at=state.last_poll_at if state else None,
        last_ok_at=state.last_ok_at if state else None,
        last_error=state.last_error if state else None,
        pages_total=state.pages_total if state else 0,
        pages_indexed=state.pages_indexed if state else 0,
    )


class PathCheckOut(BaseModel):
    path: str
    exists: bool
    pages: int
    has_decisions: bool
    template_path: str | None
    overlaps: list[str]


@router.get("/kb/validate", response_model=PathCheckOut)
async def kb_validate(
    db: Db,
    kb: Kb,
    path: Annotated[str, Query(max_length=200)],
    project: Annotated[str | None, Query(max_length=200, description="slug to ignore")] = None,
) -> PathCheckOut:
    """What the KB has under ``path``; 409 when the KB link is off."""
    except_project = None
    if project is not None:
        except_project = (await projects.get_by_slug(db, project)).project_id
    check = await link.inspect_path(db, kb, path, except_project=except_project)
    return PathCheckOut(
        path=check.path,
        exists=check.exists,
        pages=check.pages,
        has_decisions=check.has_decisions,
        template_path=check.template_path,
        overlaps=check.overlaps,
    )


class AdrPreview(BaseModel):
    # Where the page would be created (the number is the next free one now;
    # the job takes a fresh one when it runs).
    path: str
    number: int
    template_path: str | None
    markdown: str


@router.get("/projects/{slug}/decisions/{seq}/adr-preview", response_model=AdrPreview)
async def adr_preview(slug: str, seq: int, db: Db, kb: Kb, settings: SettingsDep) -> AdrPreview:
    """The ADR page accepting decision ``seq`` would create (409 when the KB
    link is off, the project has no KB path, or the entry is private)."""
    kb = link.require_kb(kb)
    project = await projects.get_by_slug(db, slug)
    if project.kb_path is None:
        raise Conflict(f"project {slug!r} has no KB path")
    entry = (await queries.entries_by_seq(db, project.project_id, [seq], audience=None)).get(seq)
    if entry is None or entry.type not in ("decision", "convention"):
        raise NotFound(f"no decision #{seq} in {slug!r}")
    if entry.visibility == "private":
        raise Conflict("private decisions never go to the KB")
    try:
        draft = await adr.draft(
            db,
            kb,
            project,
            entry,
            None,
            today=datetime.now(UTC).date(),
            panel_url=panel_url(settings),
        )
    except KbError as exc:
        raise BadGateway(f"the KB could not be read: {exc}") from None
    return AdrPreview(
        path=draft.path, number=draft.number, template_path=draft.template_path, markdown=draft.text
    )


class AdrRequestOut(BaseModel):
    id: int
    ledger_seq: int
    entry_id: str
    subject: str
    state: str
    attempts: int
    adr_number: int | None
    kb_ref: str | None
    error: str | None
    created_at: datetime
    done_at: datetime | None


def adr_request_out(row: KbAdrRequest) -> AdrRequestOut:
    return AdrRequestOut(
        id=row.id,
        ledger_seq=row.ledger_seq,
        entry_id=row.entry_id,
        subject=row.subject,
        state=row.state,
        attempts=row.attempts,
        adr_number=row.adr_number,
        kb_ref=row.kb_ref,
        error=row.error,
        created_at=row.created_at,
        done_at=row.done_at,
    )


@router.post("/kb/adr-requests/{request_id}/retry", response_model=AdrRequestOut)
async def retry_adr_request(request_id: int, db: Db, actor: HumanPrincipal) -> AdrRequestOut:
    row = await adr.retry(db, request_id, actor, now=datetime.now(UTC))
    await db.commit()
    return adr_request_out(row)
