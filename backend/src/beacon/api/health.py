"""GET /api/health — is the process up, and can it reach its database?"""

import asyncio
from datetime import datetime
from importlib.metadata import version
from typing import Literal

from fastapi import APIRouter, Request, Response, status
from pydantic import BaseModel
from sqlalchemy import text

from beacon.db import ping

router = APIRouter()


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    database: Literal["ok", "unreachable"]
    version: str
    # When a worker last finished its heartbeat job; None if never (or the
    # database is unreachable). Informational only: a stopped worker does
    # not make the app unhealthy, so Docker never restarts the app for it.
    worker_seen_at: datetime | None


@router.get("/health", response_model=HealthResponse)
async def health(request: Request, response: Response) -> HealthResponse:
    # The engine and settings were put on app.state by the lifespan in main.py.
    settings = request.app.state.settings
    try:
        async with asyncio.timeout(settings.db_health_timeout_seconds):
            db_ok = await ping(request.app.state.engine)
    except TimeoutError:
        db_ok = False
    worker_seen_at = await _worker_seen_at(request) if db_ok else None
    if not db_ok:
        # 503 so a container healthcheck or a monitor sees the failure without
        # having to parse the body.
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthResponse(
        status="ok" if db_ok else "degraded",
        database="ok" if db_ok else "unreachable",
        version=version("beacon"),
        worker_seen_at=worker_seen_at,
    )


async def _worker_seen_at(request: Request) -> datetime | None:
    try:
        async with asyncio.timeout(request.app.state.settings.db_health_timeout_seconds):
            async with request.app.state.engine.connect() as conn:
                seen: datetime | None = await conn.scalar(
                    text("SELECT max(finished_at) FROM jobs WHERE kind = 'heartbeat'")
                )
                return seen
    except Exception:
        return None
