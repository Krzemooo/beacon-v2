"""YAML front matter, titles and ADR status of KB pages.

``yaml.safe_load`` only. Plain ``yaml.load`` with the full loader can build
arbitrary Python objects from tags like ``!!python/object/apply:os.system``,
which means running code from whoever can edit a page. ``safe_load`` builds
only plain data: dicts, lists, strings, numbers, booleans, dates.
"""

import json
import re
from datetime import date
from typing import Any

import yaml

# Front matter bigger than this is not parsed (a page is not a database).
MAX_FRONT_MATTER = 64 * 1024

_FENCE = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)
_HEADING = re.compile(r"^#[ \t]+(.+?)[ \t#]*$", re.MULTILINE)
# "**Status:** Accepted", "**Status: proposed.**", "**Status: accepted (x).**"
_BODY_STATUS = re.compile(
    r"^[ \t]*\*\*Status:(?:\*\*)?[ \t]*([A-Za-z][A-Za-z-]*)", re.MULTILINE | re.I
)


class FrontMatterError(ValueError):
    """The page has front matter that is not valid YAML (or too big)."""


def json_safe(value: Any) -> Any:
    """YAML data made storable as JSON: dates become ISO strings, keys
    strings, anything else exotic its ``str()``."""
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [json_safe(v) for v in value]
    # datetime is a subclass of date, so one check covers both.
    if isinstance(value, date):
        return value.isoformat()
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return str(value)


def split(text: str) -> tuple[dict[str, Any], str]:
    """``(front matter, body)``. No front matter: ``({}, text)``. Front
    matter that is not a mapping counts as none. Invalid YAML raises
    ``FrontMatterError``."""
    match = _FENCE.match(text)
    if match is None:
        return {}, text
    raw = match.group(1)
    if len(raw) > MAX_FRONT_MATTER:
        raise FrontMatterError(f"front matter is over {MAX_FRONT_MATTER} bytes")
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise FrontMatterError(
            f"front matter is not valid YAML: {exc.__class__.__name__}"
        ) from None
    body = text[match.end() :]
    if not isinstance(data, dict):
        return {}, body
    safe = json_safe(data)
    # Belt and braces: whatever we store must round-trip through JSON.
    json.dumps(safe)
    return safe, body


def title_of(front_matter: dict[str, Any], body: str, path: str) -> str:
    """``title:`` from the front matter, else the first ``# `` heading,
    else the page's file name."""
    title = front_matter.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()[:300]
    heading = _HEADING.search(body)
    if heading:
        return heading.group(1).strip()[:300]
    return path.rsplit("/", 1)[-1]


def status_of(front_matter: dict[str, Any], body: str) -> str | None:
    """An ADR's status, lower-case: ``status:`` in the front matter, else a
    ``**Status:** ...`` line in the body (both styles exist in real KBs)."""
    status = front_matter.get("status")
    if isinstance(status, str) and status.strip():
        return status.strip().split()[0].strip(".,;").lower()
    match = _BODY_STATUS.search(body)
    return match.group(1).lower() if match else None


def dumps(data: dict[str, Any]) -> str:
    """Front matter for a page Beacon writes: block style, keys in the given
    order, unicode kept."""
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=None)
