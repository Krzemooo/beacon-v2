"""GET /api/ai/status: is AI configured, and does the endpoint answer?

200 even when AI is off (as v1's ``/status``): ``configured: false`` is the
answer the panel needs, not an error. The API key is never part of it.
"""

from fastapi import APIRouter, Request
from pydantic import BaseModel

from beacon.ai.client import AiClient
from beacon.api.deps import CurrentUser, Db, SettingsDep
from beacon.retrieval import embed_job

router = APIRouter(prefix="/ai", tags=["ai"], dependencies=[CurrentUser])


class AiStatus(BaseModel):
    configured: bool
    # None when not configured (nothing was asked).
    reachable: bool | None = None
    # Why it is not reachable, in the endpoint's words.
    detail: str | None = None
    default_model: str | None = None
    fast_model: str | None = None
    embed_model: str | None = None
    # The per-conversation switch (BEACON_AI_MODELS), default first.
    models: list[str] = []
    # Chunks waiting for a vector (None without an embedding model). A
    # number that only grows means the embedder is down or misconfigured.
    embed_backlog: int | None = None


def get_ai(request: Request) -> AiClient:
    ai: AiClient = request.app.state.ai
    return ai


@router.get("/status", response_model=AiStatus)
async def ai_status(request: Request, settings: SettingsDep, db: Db) -> AiStatus:
    ai = get_ai(request)
    if not ai.configured:
        return AiStatus(configured=False)
    reach = await ai.reachability()
    return AiStatus(
        configured=True,
        reachable=reach.reachable,
        detail=reach.detail,
        default_model=settings.ai_model,
        fast_model=settings.ai_fast,
        embed_model=settings.ai_embed_model,
        models=settings.ai_model_list,
        embed_backlog=await embed_job.backlog(db) if settings.ai_embed_model else None,
    )
