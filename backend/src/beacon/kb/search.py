"""A client for a kb-search style semantic search API.

``GET {BEACON_KB_SEARCH_URL}/search?q=<query>&n=<limit>`` with
``Authorization: Bearer <BEACON_KB_SEARCH_TOKEN>`` answers
``{"results": [{"score", "path", "heading", "text"}, ...]}``.

The timeout is part of the contract: an agent waiting on a tool call is a
session doing nothing, so the search gets **5 seconds**, and any failure
(timeout, refused token, a broken answer) is a ``KbSearchError`` with a
message the agent can read, never an exception that becomes a 500.

Results are ranked by similarity, not recency, and Beacon's own
``80-Agents/`` pages are dropped even if the search service indexed them.

``async with httpx2.AsyncClient(...) as client`` opens a client for the
block and closes its connections when the block ends, also on an error.
"""

from dataclasses import dataclass
from typing import Any

import httpx2

from beacon.config import Settings
from beacon.kb import paths

TIMEOUT_SECONDS = 5.0
MAX_TEXT = 1_200
# Tests point this at an in-process fake; None means real HTTP.
transport: httpx2.AsyncBaseTransport | None = None


class KbSearchError(Exception):
    """The search could not be done; the message is for the agent."""


@dataclass(frozen=True)
class Passage:
    path: str
    heading: str | None
    text: str
    score: float


def _passage(item: Any) -> Passage | None:
    if not isinstance(item, dict):
        return None
    path = item.get("path")
    if not isinstance(path, str) or not path:
        return None
    path = path.removesuffix(".md")
    heading = item.get("heading")
    text = item.get("text")
    try:
        score = float(item.get("score") or 0)
    except (TypeError, ValueError):
        score = 0.0
    return Passage(
        path=path,
        heading=heading if isinstance(heading, str) and heading else None,
        text=(text if isinstance(text, str) else "")[:MAX_TEXT],
        score=score,
    )


async def search(settings: Settings, query: str, limit: int = 5) -> list[Passage]:
    if settings.kb_search_url is None:
        raise KbSearchError("KB search is not configured")
    headers = {}
    if settings.kb_search_token is not None:
        headers["Authorization"] = f"Bearer {settings.kb_search_token.get_secret_value()}"
    try:
        async with httpx2.AsyncClient(transport=transport, timeout=TIMEOUT_SECONDS) as client:
            response = await client.get(
                f"{settings.kb_search_url}/search",
                params={"q": query, "n": limit},
                headers=headers,
            )
    except httpx2.TimeoutException:
        raise KbSearchError(f"KB search did not answer within {TIMEOUT_SECONDS:g} s") from None
    except httpx2.HTTPError as exc:
        raise KbSearchError(f"KB search is unreachable ({exc.__class__.__name__})") from None
    if response.status_code in (401, 403):
        raise KbSearchError("KB search refused Beacon's token (check BEACON_KB_SEARCH_TOKEN)")
    if response.status_code != 200:
        raise KbSearchError(f"KB search answered HTTP {response.status_code}")
    try:
        body = response.json()
    except ValueError:
        raise KbSearchError("KB search answered something that is not JSON") from None
    results = body.get("results") if isinstance(body, dict) else None
    if not isinstance(results, list):
        raise KbSearchError("KB search answered without a results list")
    passages = [p for p in (_passage(item) for item in results) if p is not None]
    return [p for p in passages if not paths.is_owned(p.path)][:limit]
