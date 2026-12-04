"""The KB link: projects mapped to spaces in an external markdown knowledge
base (ADR-042, PLAN-007).

Off unless ``BEACON_KB_URL`` is set; Beacon writes only when
``BEACON_KB_WRITE_URL`` is set too. Modules:

* ``base.py``: the ``KnowledgeBase`` interface; ``silverbullet.py`` and
  ``folder.py`` implement it.
* ``paths.py``: kb_path rules, page kinds, ADR numbers.
* ``frontmatter.py``: YAML front matter, titles, ADR status.
* ``poller.py``: the ``kb.poll`` job (listing -> ``kb_pages``; ADR status
  changes -> ledger).
* ``guard.py``, ``sanitize.py``: how Beacon writes safely (the secret scan is
  ``beacon.secret_scan``).
* ``render_digest.py``, ``render_log.py``, ``writer.py``: the ``80-Agents/``
  pages and the ``kb.write`` job.
* ``adr.py``: a new ADR page when a decision is accepted.
* ``knowledge.py``, ``search.py``: what agents get (hook pointers,
  ``kb_search``).
* ``share.py``: which pages keep their text for delegates
  (``visibility: shared``); the knowledge pack itself is
  ``beacon.retrieval.pack``.

Design and safety notes: ``docs/kb.md``.
"""

import httpx2

from beacon.config import Settings
from beacon.kb.base import KnowledgeBase, ReadOnlyKb, SplitKb
from beacon.kb.folder import FolderKb
from beacon.kb.silverbullet import SilverBulletKb


def _adapter(url: str, transport: httpx2.AsyncBaseTransport | None) -> KnowledgeBase:
    if url.startswith("file://"):
        return FolderKb.from_url(url)
    return SilverBulletKb(url, transport=transport)


def build_kb(
    settings: Settings, *, transport: httpx2.AsyncBaseTransport | None = None
) -> KnowledgeBase | None:
    """The configured KB, or None when the KB link is off.

    Read-only unless ``BEACON_KB_WRITE_URL`` is set: then pages are read
    and written through that address and only the listing uses
    ``BEACON_KB_URL``.
    """
    if settings.kb_url is None:
        return None
    reader = _adapter(settings.kb_url, transport)
    if settings.kb_write_url is None:
        return ReadOnlyKb(reader)
    return SplitKb(reader, _adapter(settings.kb_write_url, transport))


def panel_url(settings: Settings) -> str | None:
    """The panel's address for links in KB pages, if it is configured."""
    return settings.public_url.rstrip("/") if settings.public_url else None
