"""GET /api/audit: the audit log, newest first, for the panel."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel
from sqlalchemy import select

from beacon.api.deps import CurrentUser, Db
from beacon.models import AuditEntry

router = APIRouter(tags=["audit"], dependencies=[CurrentUser])


class AuditRow(BaseModel):
    id: int
    at: datetime
    actor_kind: str
    actor_id: str
    action: str
    target: str | None
    payload_digest: str | None
    outcome: str


@router.get("/audit", response_model=list[AuditRow])
async def list_audit(
    db: Db,
    before_id: Annotated[int | None, Query(ge=1)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[AuditRow]:
    """One page of the log. Pass the smallest ``id`` you have as ``before_id``
    for the next (older) page; ids only grow, so pages never overlap."""
    query = select(AuditEntry).order_by(AuditEntry.id.desc()).limit(limit)
    if before_id is not None:
        query = query.where(AuditEntry.id < before_id)
    rows = await db.scalars(query)
    return [AuditRow.model_validate(row, from_attributes=True) for row in rows]
