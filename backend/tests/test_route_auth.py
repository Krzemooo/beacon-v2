"""Every route must refuse a caller with no credentials.

Authorization is opt-in per route (a dependency on the router or the route),
so a new route that forgets it would ship open. This test walks the real
route table, calls each route with no cookie and no token, and demands a
refusal unless the route is on the explicit list of public ones. Adding to
that list is a decision a reviewer should look at.
"""

from fastapi.testclient import TestClient
from starlette.routing import Route

from beacon.config import Settings
from beacon.main import create_app
from tests.conftest import make_event

# Open on purpose. Each entry says why.
PUBLIC_PATHS = {
    "/api/health": "liveness probe",
    "/api/auth/me": "tells the panel which screen to show",
    "/api/auth/login": "the login itself (throttled)",
    "/api/auth/logout": "clears the cookie",
    "/enroll": "redeems a one-time enrollment token from the body",
    "/api/enroll": "same, under /api",
    "/install.sh": "install script, contains no secret",
    "/api/install.sh": "same, under /api",
}
PUBLIC_PREFIXES = ("/reporter/", "/api/reporter/")  # the reporter's own source files

# Routes that read who is calling from the body: they need a well-formed body
# before they get as far as the credential check.
NEEDS_BODY = {"/events", "/api/events"}

REFUSALS = {401, 403, 503}  # 503: login not configured at all


def _filled(path: str) -> str:
    # "/sessions/{session_id}" -> "/sessions/x"; "{name:path}" -> "x"
    out = []
    for part in path.split("/"):
        out.append("x" if part.startswith("{") else part)
    return "/".join(out)


def _is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES)


def _calls(app: object) -> list[tuple[str, str]]:
    calls: list[tuple[str, str]] = []
    for route in app.routes:  # type: ignore[attr-defined]
        # FastAPI keeps routers added with include_router() as one lazily
        # expanded entry; effective_route_contexts() yields the real routes
        # with their final paths. It is not documented API, so
        # test_the_route_table_is_not_empty fails loudly if an upgrade changes it.
        if hasattr(route, "effective_route_contexts"):
            for ctx in route.effective_route_contexts():
                methods = set(getattr(ctx.original_route, "methods", None) or {"GET"})
                calls += [(m, _filled(ctx.path)) for m in sorted(methods - {"HEAD", "OPTIONS"})]
        elif isinstance(route, Route):  # e.g. the /mcp ASGI app: any method
            calls.append(("POST", route.path))
    return calls


def test_the_route_table_is_not_empty(settings: Settings) -> None:
    # Guards the guard: if the walk finds nothing, the test below proves nothing.
    assert len(_calls(create_app(settings))) > 50


def test_every_non_public_route_refuses_anonymous_callers(settings: Settings) -> None:
    app = create_app(settings)
    open_routes = []
    with TestClient(app) as client:
        for method, path in _calls(app):
            if _is_public(path):
                continue
            body = make_event() if path in NEEDS_BODY else None
            response = client.request(method, path, json=body)
            if response.status_code not in REFUSALS:
                open_routes.append(f"{method} {path} -> {response.status_code}")
    assert not open_routes, "routes that answered an anonymous caller:\n" + "\n".join(open_routes)


def test_every_backend_route_outside_api_is_kept_from_the_panel_fallback(
    settings: Settings,
) -> None:
    # The panel answers any unknown path with index.html. spa.API_PATHS and
    # API_PREFIXES list the backend's own routes outside /api by hand, so a new
    # root-level route that is not listed would be shadowed on a miss (a 200
    # page of HTML where an API client expects a 404).
    from beacon.spa import API_PATHS, API_PREFIXES

    unlisted = sorted(
        {
            path
            for _, path in _calls(create_app(settings))
            if not path.startswith("/api/")
            and path.lstrip("/") not in API_PATHS
            and not path.lstrip("/").startswith(API_PREFIXES)
        }
    )
    assert not unlisted, f"add to spa.API_PATHS / API_PREFIXES: {unlisted}"
