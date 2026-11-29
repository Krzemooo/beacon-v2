"""Browser-facing protections applied to every response and request.

Two "pure ASGI" middlewares (see ``limits.py`` for what that means).

* ``OriginCheckMiddleware`` stops cross-origin state changes. ``SameSite=Lax``
  on the login cookie is about the *site*, not the origin: a page on another
  port of the same host is same-site, so its requests carry the cookie. A
  browser puts an ``Origin`` header on every cross-origin ``POST``/``PUT``/
  ``PATCH``/``DELETE``, while command-line clients (the reporter, ``curl``,
  ``beacon-log``) send none. So: no ``Origin`` is fine, an ``Origin`` that is
  not Beacon's own is refused.
* ``SecurityHeadersMiddleware`` adds the headers that make a browser treat
  the panel conservatively (no framing, no MIME sniffing, no outside scripts).
"""

from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# The panel only talks to its own origin (fetch, EventSource) and loads no
# outside fonts, images or scripts. 'unsafe-inline' for styles only: React
# sets some style attributes, and inline *style* is far less dangerous than
# inline script, which stays forbidden.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "img-src 'self' data:; "
    "style-src 'self' 'unsafe-inline'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'"
)

SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    # same-origin, not no-referrer: under no-referrer some browsers send
    # "Origin: null" for same-origin POSTs, which the check above would refuse.
    "Referrer-Policy": "same-origin",
    # CSP's frame-ancestors is the modern form; this covers older browsers.
    "X-Frame-Options": "DENY",
}


_DEFAULT_PORTS = {"http": 80, "https": 443}


def origin_of(url: str) -> tuple[str, str] | None:
    """``(scheme, host[:port])`` of an origin or URL, or None if it is not a
    usable http(s) address (``null``, an empty value, another scheme, text
    ``urlsplit`` refuses). A default port is dropped, because browsers send
    ``https://host``, never ``https://host:443``.

    Never raises: this parses a header a client controls.
    """
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname
    if parts.scheme not in _DEFAULT_PORTS or not host:
        return None
    host = f"[{host}]" if ":" in host else host  # an IPv6 literal keeps its brackets
    if port is not None and port != _DEFAULT_PORTS[parts.scheme]:
        host = f"{host}:{port}"
    return parts.scheme, host


class OriginCheckMiddleware:
    def __init__(self, app: ASGIApp, public_url: str | None = None) -> None:
        self.app = app
        # Behind a reverse proxy the Host header may be rewritten; the
        # configured public address is the other origin we accept (scheme
        # included: an http origin is not the https site).
        self.public = origin_of(public_url) if public_url else None

    def _allowed(self, origin: str, host: str | None) -> bool:
        parsed = origin_of(origin)
        if parsed is None:
            return False
        # Matching the Host header ignores the scheme: behind a TLS-terminating
        # proxy the app cannot know which one the browser used.
        return parsed[1] == (host or "").lower() or parsed == self.public

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] not in UNSAFE_METHODS:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        origin = headers.get("origin")
        if origin is not None and not self._allowed(origin, headers.get("host")):
            response = JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)
