"""A stand-in knowledge base for docker/smoke-test.sh (standard library only).

It answers like a SilverBullet ``/.fs`` API and a kb-search service, in
memory, so the smoke test checks Beacon's KB link against the real image
without ever touching a real KB:

* ``GET /.fs/`` with ``X-Sync-Mode: true``: the JSON listing (307 without);
* ``GET /.fs/<path>.md``: the page with ``X-Last-Modified`` (404 if none);
* ``PUT /.fs/<path>.md``: store the page;
* ``GET /search?q=&n=`` with ``Authorization: Bearer $FAKE_SEARCH_TOKEN``;
* ``GET /health``.
"""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

PAGES: dict[str, tuple[str, int]] = {}
LOCK = threading.Lock()
SEARCH_TOKEN = os.environ.get("FAKE_SEARCH_TOKEN", "")
_clock = [int(time.time() * 1000)]


def put(path: str, text: str) -> None:
    with LOCK:
        # Strictly increasing, like a real clock between edits.
        _clock[0] = max(_clock[0] + 1, int(time.time() * 1000))
        PAGES[path] = (text, _clock[0])


put("projects/smoke/index", "---\ntitle: Smoke project\n---\n# Smoke\n")
put(
    "projects/smoke/30-Decisions/ADR-001-use-postgres",
    "---\ndecision_id: ADR-001\nstatus: accepted\n---\n# ADR-001: Use Postgres\n",
)


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: bytes = b"", headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _page_path(self) -> str | None:
        path = unquote(urlsplit(self.path).path)
        if path.startswith("/.fs/") and path.endswith(".md"):
            return path[len("/.fs/") : -len(".md")]
        return None

    def do_GET(self) -> None:  # noqa: N802 (the stdlib's naming)
        url = urlsplit(self.path)
        if url.path == "/health":
            return self._send(200, b"ok")
        if url.path == "/.fs/":
            if self.headers.get("X-Sync-Mode") != "true":
                return self._send(307, headers={"Location": "/"})
            with LOCK:
                items = [
                    {"name": f"{p}.md", "lastModified": lm, "size": len(t.encode())}
                    for p, (t, lm) in sorted(PAGES.items())
                ]
            return self._send(200, json.dumps(items).encode(), {"Content-Type": "application/json"})
        if url.path == "/search":
            if self.headers.get("Authorization") != f"Bearer {SEARCH_TOKEN}":
                return self._send(401)
            query = parse_qs(url.query)
            n = int(query.get("n", ["5"])[0])
            with LOCK:
                hits = [
                    {"score": 0.5, "path": f"{p}.md", "heading": None, "text": t[:200]}
                    for p, (t, _) in sorted(PAGES.items())
                ][:n]
            return self._send(200, json.dumps({"results": hits}).encode())
        page = self._page_path()
        with LOCK:
            found = PAGES.get(page) if page is not None else None
        if found is None:
            return self._send(404, b"Not found")
        text, last_modified = found
        return self._send(200, text.encode(), {"X-Last-Modified": str(last_modified)})

    def do_PUT(self) -> None:  # noqa: N802
        page = self._page_path()
        if page is None:
            return self._send(400)
        length = int(self.headers.get("Content-Length") or 0)
        put(page, self.rfile.read(length).decode())
        return self._send(200)

    def log_message(self, format: str, *args: object) -> None:
        pass  # quiet: compose logs show only failures


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 3000), Handler).serve_forever()
