"""Serving the built React panel from the same process as the API."""

from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

# Paths that belong to the backend. A request under one of these must never
# fall back to index.html: an unknown API route has to be a real 404, not a
# 200 with a page of HTML (Beacon v1 shipped exactly that bug for /install.sh).
API_PREFIXES = ("api/", "reporter/")
# Single backend routes outside /api (kept at the root for v1 reporters and a
# short install command). Matched exactly, so "/machines" stays a panel route.
# The bare "api" and "reporter" are here because Starlette strips the leading
# slash, so "/api" arrives as "api", which API_PREFIXES (with "/") misses.
API_PATHS = frozenset({"events", "enroll", "machine", "install.sh", "api", "reporter"})


class SpaStaticFiles(StaticFiles):
    """Static files with a single-page-app fallback.

    The panel uses client-side routing, so ``/sessions/abc`` has no file on
    disk; the browser must get ``index.html`` and let React render the route.
    """

    def __init__(self, directory: Path) -> None:
        super().__init__(directory=directory, html=True)

    async def get_response(self, path: str, scope: Scope) -> Response:
        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404 or path in API_PATHS or path.startswith(API_PREFIXES):
                raise
            return await super().get_response("index.html", scope)
