"""The KB link's panel API (all routes need the panel login).

* ``GET /kb/status``: is the KB link on, and how did the last poll go.
* ``GET /kb/validate?path=``: what the KB has at a path, before it is saved
  as a project's ``kb_path``.
* ``GET /projects/{slug}/decisions/{seq}/adr-preview``: the ADR page that
  accepting a decision would create (the accept dialog shows it).
* ``POST /kb/adr-requests/{id}/retry``: try a failed ADR page again.
* ``GET /projects/{slug}/kb``: the project's KB card (ADRs, canonical
  pages, Beacon's own pages and their state, ADR requests).
* ``POST /kb/writes/{id}/resolve``: Overwrite / Detach / Resume a page
  Beacon stopped writing.
"""

from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy import select

from beacon import projects
from beacon.api.deps import CurrentUser, Db, HumanPrincipal, SettingsDep
from beacon.errors import BadGateway, Conflict, NotFound
from beacon.kb import adr, knowledge, link, panel_url, resolve
from beacon.kb.base import KbError, KnowledgeBase
from beacon.ledger import queries
from beacon.models import KbAdrRequest, KbPage, KbSyncState, KbWrite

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


class KbPageOut(BaseModel):
    path: str
    title: str | None
    adr_number: int | None
    status: str | None


class KbWriteOut(BaseModel):
    id: int
    path: str
    kind: str
    day: date | None
    state: str
    written_at: datetime | None
    conflict_at: datetime | None
    last_error: str | None
    withheld_count: int


class ProjectKb(BaseModel):
    kb_path: str | None
    enabled: bool
    writes_enabled: bool
    browse_url: str | None
    last_poll_at: datetime | None
    adrs: list[KbPageOut]
    canonical: list[KbPageOut]
    # Beacon's own pages: the digest, then the newest daily logs.
    owned: list[KbWriteOut]
    adr_requests: list[AdrRequestOut]


# Daily logs pile up (one a day); the card shows the newest few and every
# page that needs a human.
OWNED_SHOWN = 10
REQUESTS_SHOWN = 20


def kb_write_out(row: KbWrite) -> KbWriteOut:
    return KbWriteOut(
        id=row.id,
        path=row.path,
        kind=row.kind,
        day=row.day,
        state=row.state,
        written_at=row.written_at,
        conflict_at=row.conflict_at,
        last_error=row.last_error,
        withheld_count=row.withheld_count,
    )


@router.get("/projects/{slug}/kb", response_model=ProjectKb)
async def project_kb(slug: str, db: Db, kb: Kb, settings: SettingsDep) -> ProjectKb:
    project = await projects.get_by_slug(db, slug)
    adrs, canonical = await knowledge.pages(db, project.project_id)
    owned = list(
        await db.scalars(
            select(KbWrite)
            .where(KbWrite.project_id == project.project_id)
            # Digest first, then logs newest first.
            .order_by(KbWrite.day.desc().nulls_first(), KbWrite.id)
        )
    )
    needs_human = [row for row in owned if row.state not in ("ok", "frozen")]
    shown = owned[:OWNED_SHOWN] + [row for row in needs_human if row not in owned[:OWNED_SHOWN]]
    requests = await db.scalars(
        select(KbAdrRequest)
        .where(KbAdrRequest.project_id == project.project_id)
        .order_by(KbAdrRequest.id.desc())
        .limit(REQUESTS_SHOWN)
    )
    state = await db.get(KbSyncState, 1)
    return ProjectKb(
        kb_path=project.kb_path,
        enabled=kb is not None,
        writes_enabled=kb is not None and kb.writable,
        browse_url=settings.kb_browse_url,
        last_poll_at=state.last_poll_at if state else None,
        adrs=[_page_out(row) for row in adrs],
        canonical=[_page_out(row) for row in canonical],
        owned=[kb_write_out(row) for row in shown],
        adr_requests=[adr_request_out(row) for row in requests],
    )


def _page_out(row: KbPage) -> KbPageOut:
    return KbPageOut(path=row.path, title=row.title, adr_number=row.adr_number, status=row.status)


class ResolveIn(BaseModel):
    action: resolve.Action


@router.post("/kb/writes/{write_id}/resolve", response_model=KbWriteOut)
async def resolve_write(
    write_id: int,
    body: ResolveIn,
    db: Db,
    kb: Kb,
    actor: HumanPrincipal,
    settings: SettingsDep,
) -> KbWriteOut:
    """Overwrite, detach or resume a Beacon page (409 when the KB link is off
    or the page is not in a state the action applies to)."""
    kb = link.require_kb(kb)
    row = await resolve.resolve(
        db, kb, write_id, body.action, actor, now=datetime.now(UTC), settings=settings
    )
    await db.commit()
    return kb_write_out(row)
