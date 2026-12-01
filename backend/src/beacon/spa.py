"""Serving the built React panel from the same process as the API."""

from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

# Paths that belong to the backend. A request under one of these must never
# fall back to index.html: an unknown API route has to be a real 404, not a
# 200 with a page of HTML (Beacon v1 shipped exactly that bug for /install.sh).
# ".well-known/" too: after a 401, an MCP client such as Claude Code looks
# for OAuth metadata there. A 404 tells it Beacon has none; index.html with a
# 200 would look like a malformed answer.
API_PREFIXES = ("api/", "reporter/", "mcp/", ".well-known/")
# Single backend routes outside /api (kept at the root for v1 reporters, a
# short install command, and the MCP endpoint). Matched exactly, so
# "/machines" stays a panel route. "mcp" is here for when MCP is turned off:
# the route is then not registered at all and /mcp must still be a 404.
# The bare "api" and "reporter" are here because Starlette strips the leading
# slash, so "/api" arrives as "api", which API_PREFIXES (with "/") misses.
API_PATHS = frozenset({"events", "enroll", "machine", "install.sh", "api", "reporter", "mcp"})
# What Starlette passes for the page itself: "/" arrives as "." and
# "/index.html" as "index.html"; a deep link such as "/sessions/abc" falls
# back to "index.html" below.
INDEX_PATHS = frozenset({".", "index.html"})


class SpaStaticFiles(StaticFiles):
    """Static files with a single-page-app fallback.

    The panel uses client-side routing, so ``/sessions/abc`` has no file on
    disk; the browser must get ``index.html`` and let React render the route.
    """

    def __init__(self, directory: Path) -> None:
        super().__init__(directory=directory, html=True)

    async def get_response(self, path: str, scope: Scope) -> Response:
        if path in API_PATHS or path.startswith(API_PREFIXES):
            # A backend path that no route matched: 404 for every method.
            # Checked first because StaticFiles would answer a POST with 405,
            # and an MCP client posting to a disabled /mcp should see 404.
            raise HTTPException(status_code=404)
        try:
            response = await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            path = "index.html"
            response = await super().get_response(path, scope)
        if path in INDEX_PATHS:
            # index.html names the hashed asset files of one build. Without
            # this header a browser may keep an old copy for hours (it guesses
            # from Last-Modified) and keep loading the old panel after an
            # upgrade. "no-cache" still allows a stored copy, but only after
            # asking the server (ETag), so an unchanged page costs a 304.
            # The hashed assets need nothing: a new build has new file names.
            response.headers["Cache-Control"] = "no-cache"
        return response
