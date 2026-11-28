"""An in-memory imitation of SilverBullet's ``.fs`` API, for tests.

Never a real KB in CI. The fake reproduces exactly the behaviour Beacon
relies on:

* the listing answers ``307`` without ``X-Sync-Mode: true``;
* ``GET`` of a page returns ``X-Last-Modified`` (milliseconds), a missing
  page is ``404``, ``HEAD`` is ``405``;
* ``PUT`` replaces the whole file and moves ``lastModified`` on (always
  forward: a counter, so two writes in one millisecond still differ);
* hooks to play the human: ``human_edit()`` between two Beacon calls, and
  ``after_put`` to edit a page right after Beacon's PUT (so only the
  read-back can notice).

Reach it through ``httpx2.ASGITransport(app=fake.app)``; ``fake.kb()``
builds a ``SilverBulletKb`` wired that way.
"""

from collections.abc import Callable
from dataclasses import dataclass, field

import httpx2
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from beacon.kb.base import ReadOnlyKb, SplitKb
from beacon.kb.silverbullet import SilverBulletKb

BASE_URL = "http://kb.test/.fs"


@dataclass
class FakePage:
    text: str
    last_modified: int
    created: int


@dataclass
class FakeKb:
    pages: dict[str, FakePage] = field(default_factory=dict)
    # Paths (without .md) of every page body served, in order.
    reads: list[str] = field(default_factory=list)
    puts: list[str] = field(default_factory=list)
    listings: int = 0
    # Called with the path after every PUT: a "human" who edits right then.
    after_put: Callable[[str], None] | None = None
    clock: int = 1_700_000_000_000

    def __post_init__(self) -> None:
        self.app = Starlette(
            routes=[
                Route("/.fs/", self._listing, methods=["GET", "HEAD"]),
                Route("/.fs/{path:path}", self._page, methods=["GET", "HEAD", "PUT", "DELETE"]),
            ]
        )

    # --- what tests use ----------------------------------------------------------

    def _tick(self) -> int:
        self.clock += 1_000
        return self.clock

    def put_page(self, path: str, text: str) -> int:
        """Create or overwrite a page (a human, or the fixture's setup)."""
        now = self._tick()
        created = self.pages[path].created if path in self.pages else now
        self.pages[path] = FakePage(text=text, last_modified=now, created=created)
        return now

    human_edit = put_page

    def delete_page(self, path: str) -> None:
        self.pages.pop(path, None)

    def text(self, path: str) -> str | None:
        page = self.pages.get(path)
        return page.text if page else None

    def transport(self) -> httpx2.ASGITransport:
        return httpx2.ASGITransport(app=self.app)

    def kb(self, *, writable: bool = True) -> SplitKb | ReadOnlyKb:
        """A KnowledgeBase that talks to this fake, as build_kb() wires one."""
        reader = SilverBulletKb(BASE_URL, transport=self.transport())
        if not writable:
            return ReadOnlyKb(reader)
        return SplitKb(reader, SilverBulletKb(BASE_URL, transport=self.transport()))

    # --- the HTTP side -------------------------------------------------------------

    async def _listing(self, request: Request) -> Response:
        if request.method == "HEAD":
            return Response(status_code=405)
        if request.headers.get("x-sync-mode") != "true":
            # What SilverBullet does: send a browser to the UI.
            return Response(status_code=307, headers={"Location": "/"})
        self.listings += 1
        items = [
            {
                "name": f"{path}.md",
                "created": page.created,
                "lastModified": page.last_modified,
                "contentType": "text/markdown",
                "size": len(page.text.encode()),
                "perm": "rw",
            }
            for path, page in sorted(self.pages.items())
        ]
        # An attachment, which Beacon must skip.
        items.append(
            {
                "name": "Library/logo.png",
                "created": 1,
                "lastModified": 1,
                "contentType": "image/png",
                "size": 10,
                "perm": "ro",
            }
        )
        return JSONResponse(items)

    async def _page(self, request: Request) -> Response:
        name: str = request.path_params["path"]
        if request.method == "HEAD":
            return Response(status_code=405)
        if not name.endswith(".md"):
            return Response(status_code=404)
        path = name[: -len(".md")]
        if request.method == "GET":
            page = self.pages.get(path)
            if page is None:
                return Response("Not found", status_code=404)
            self.reads.append(path)
            return Response(
                page.text.encode(),
                media_type="text/markdown",
                headers={"X-Last-Modified": str(page.last_modified), "X-Permission": "rw"},
            )
        if request.method == "DELETE":
            self.pages.pop(path, None)
            return Response(status_code=200)
        body = await request.body()
        self.put_page(path, body.decode())
        self.puts.append(path)
        if self.after_put is not None:
            self.after_put(path)
        return Response(status_code=200)
