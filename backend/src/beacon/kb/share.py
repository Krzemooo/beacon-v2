"""Which KB pages Beacon keeps the text of, and may hand to a delegate model.

A delegate can be a hosted model (DeepSeek by way of omp), so what reaches it
must be safe to send to an API **always**. The rule is an opt-in made by the
page's owner, page by page, in the page's own front matter::

    ---
    visibility: shared
    ---

Everything else of the KB stays out: no front matter, ``lan-only``,
``private``, a typo, a value that is not text. A decision (ADR) counts only
while it is ``accepted``, so a superseded or rejected one never reaches a
model as guidance. Beacon's own ``80-Agents/`` pages never get here (the
poller reads no body of an owned page).

The text kept is the page's head, at most ``MAX_SHARED_CHARS``: a delegate
gets conventions and decisions, not the whole wiki. A page with something
that looks like a credential in it is not kept at all (the same scanner and
rules as every other text that leaves for a model).

Pure: no database, no network.
"""

from typing import Any

from beacon import secret_scan

SHARED = "shared"
MAX_SHARED_CHARS = 8_000


def requested(front_matter: dict[str, Any]) -> bool:
    """Did the page's owner mark it ``visibility: shared``?"""
    value = front_matter.get("visibility")
    return isinstance(value, str) and value.strip().lower() == SHARED


def shared_text(
    front_matter: dict[str, Any],
    body: str,
    *,
    kind: str,
    status: str | None,
    broken: bool,
) -> str | None:
    """The text to keep for this page, or None when it is not shared.

    ``broken`` is a page whose front matter could not be read: it cannot
    have opted in.
    """
    if broken or not requested(front_matter):
        return None
    if kind == "adr" and status != "accepted":
        return None
    text = body.strip()[:MAX_SHARED_CHARS]
    if not text:
        return None
    if secret_scan.scan([text]) is not None:
        return None
    return text
