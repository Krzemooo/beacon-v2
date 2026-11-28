"""The KB link's panel API (all routes need the panel login).

* ``GET /kb/status``: is the KB link on, and how did the last poll go.
* ``GET /kb/validate?path=``: what the KB has at a path, before it is saved
  as a project's ``kb_path``.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from beacon import projects
from beacon.api.deps import CurrentUser, Db, SettingsDep
from beacon.kb import link
from beacon.kb.base import KnowledgeBase
from beacon.models import KbSyncState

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
