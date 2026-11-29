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
    "Referrer-Policy": "no-referrer",
    # CSP's frame-ancestors is the modern form; this covers older browsers.
    "X-Frame-Options": "DENY",
}


def _host_of(origin: str) -> str | None:
    """``host[:port]`` of an Origin value; None for ``null`` and non-HTTP origins."""
    parts = urlsplit(origin)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return parts.netloc.lower()


class OriginCheckMiddleware:
    def __init__(self, app: ASGIApp, public_url: str | None = None) -> None:
        self.app = app
        # Behind a reverse proxy the Host header may be rewritten; the
        # configured public address is the other origin we accept.
        self.public_host = _host_of(public_url) if public_url else None

    def _allowed(self, origin: str, host: str | None) -> bool:
        origin_host = _host_of(origin)
        if origin_host is None:
            return False
        return origin_host == (host or "").lower() or origin_host == self.public_host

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
