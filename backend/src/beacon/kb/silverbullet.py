"""The SilverBullet ``.fs`` adapter: GET/PUT of ``<base>/<path>.md``.

What the API does (probed read-only before this was written):

* ``GET <base>/`` answers ``307`` unless the request carries
  ``X-Sync-Mode: true``; with it, a JSON array of
  ``{name, created, lastModified, contentType, size, perm}``.
* ``GET <base>/<path>.md`` returns the page and an ``X-Last-Modified``
  header (milliseconds). A missing page is ``404``.
* ``HEAD`` answers ``405``, so every check is a ``GET``.
* ``PUT`` replaces the whole file. There is no locking, ETag or If-Match:
  the guard is our own read-before and read-back-after.

Every request has a 10 s timeout and a fresh client (one poll a minute does
not need a connection pool).
"""

from urllib.parse import quote

import httpx2

from beacon.kb.base import KbConflict, KbError, Page, PageMeta

TIMEOUT_SECONDS = 10.0
# A page bigger than this is not read (the listing says how big it is).
MAX_PAGE_BYTES = 2 * 1024 * 1024


class SilverBulletKb:
    adapter = "silverbullet"
    writable = True

    def __init__(self, base_url: str, *, transport: httpx2.AsyncBaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        # Tests pass an ASGI transport that reaches an in-process fake KB.
        self.transport = transport

    def _client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=self.transport, timeout=TIMEOUT_SECONDS, follow_redirects=False
        )

    def _url(self, path: str) -> str:
        # quote() keeps "/" and escapes spaces and the like.
        return f"{self.base_url}/{quote(path)}.md"

    async def list_pages(self) -> list[PageMeta]:
        try:
            async with self._client() as client:
                response = await client.get(f"{self.base_url}/", headers={"X-Sync-Mode": "true"})
        except httpx2.HTTPError as exc:
            raise KbError(f"KB listing failed: {exc.__class__.__name__}") from None
        if response.is_redirect:
            raise KbError(
                f"the KB answered {response.status_code} to the listing: is "
                "BEACON_KB_URL a SilverBullet .fs address (ending in /.fs)?"
            )
        if response.status_code != 200:
            raise KbError(f"KB listing answered HTTP {response.status_code}")
        try:
            items = response.json()
        except ValueError:
            raise KbError("KB listing is not JSON") from None
        if not isinstance(items, list):
            raise KbError("KB listing is not a JSON array")
        pages = []
        for item in items:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if not isinstance(name, str) or not name.endswith(".md"):
                continue  # attachments, plugs, folders
            pages.append(
                PageMeta(
                    path=name[: -len(".md")].lstrip("/"),
                    last_modified=int(item.get("lastModified") or 0),
                    size=int(item.get("size") or 0),
                )
            )
        return pages

    async def read(self, path: str) -> Page | None:
        try:
            async with self._client() as client:
                response = await client.get(self._url(path))
        except httpx2.HTTPError as exc:
            raise KbError(f"reading {path} failed: {exc.__class__.__name__}") from None
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise KbError(f"reading {path} answered HTTP {response.status_code}")
        header = response.headers.get("X-Last-Modified")
        if header is None or not header.strip().isdigit():
            raise KbError(f"reading {path}: no X-Last-Modified header")
        if len(response.content) > MAX_PAGE_BYTES:
            raise KbError(f"{path} is over {MAX_PAGE_BYTES} bytes")
        return Page(
            text=response.content.decode("utf-8", errors="replace"),
            last_modified=int(header),
        )

    async def _put(self, path: str, data: bytes) -> None:
        try:
            async with self._client() as client:
                response = await client.put(
                    self._url(path),
                    content=data,
                    headers={"Content-Type": "text/markdown; charset=utf-8"},
                )
        except httpx2.HTTPError as exc:
            raise KbError(f"writing {path} failed: {exc.__class__.__name__}") from None
        if response.status_code not in (200, 201, 204):
            raise KbError(f"writing {path} answered HTTP {response.status_code}")

    async def _read_back(self, path: str, data: bytes) -> int:
        """The page's new last_modified, if it holds exactly what we sent."""
        page = await self.read(path)
        # Bytes, not strings: two texts can differ in ways a str comparison
        # after decoding might hide (a replaced invalid byte, say).
        if page is None or page.text.encode() != data:
            raise KbConflict(f"{path} changed between our write and the read-back")
        return page.last_modified

    async def create(self, path: str, text: str) -> int:
        if await self.read(path) is not None:
            raise KbConflict(f"{path} already exists")
        data = text.encode()
        await self._put(path, data)
        return await self._read_back(path, data)

    async def replace(self, path: str, text: str, expect_last_modified: int) -> int:
        page = await self.read(path)
        if page is None:
            raise KbConflict(f"{path} was deleted")
        if page.last_modified != expect_last_modified:
            raise KbConflict(f"{path} was edited outside Beacon")
        data = text.encode()
        await self._put(path, data)
        return await self._read_back(path, data)
