"""Page paths: normalising a project's ``kb_path``, who owns a page, what
kind of page it is.

A path is the KB's page name without ``.md`` and without a leading slash:
``projects/demo/30-Decisions/ADR-007-pool-size``.
"""

import re

# Beacon writes only below this folder of a project's space.
OWNED_FOLDER = "80-Agents"
DECISIONS_FOLDER = "30-Decisions"
# SilverBullet keeps its own libraries (Space Lua, templates) here; a project
# never lives in it, and Beacon never touches it.
RESERVED_PREFIXES = ("Library/",)
# The ADR number in a file name: ADR-007-slug, ADR_021_Title, ADR-1234.
ADR_NAME = re.compile(r"^ADR(?P<sep>[-_])(?P<number>\d{3,})(?P<rest>.*)$")
# Characters a kb_path may contain (letters, digits, . _ - / and spaces are
# not allowed: they would need escaping in every link).
KB_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
# Page names Beacon will put inside a [[wiki link]] unescaped.
LINKABLE = re.compile(r"^[^\[\]|#^\n\r]+$")
CANONICAL_NAMES = ("index",)
# Where a project keeps its ADR template, first found wins (the
# SilverBullet template folder, then a template page among the ADRs).
TEMPLATE_CANDIDATES = ("_templates/decision", f"{DECISIONS_FOLDER}/_TEMPLATE_Decision")
CANONICAL_FOLDERS = ("00-Canonical/", "00-Concept/")


class BadPath(ValueError):
    """The reason a kb_path is refused, worded for the panel."""


def normalise_kb_path(raw: str) -> str:
    """``" /projects/demo/ "`` -> ``"projects/demo"``, or BadPath."""
    path = raw.strip().strip("/")
    if not path:
        raise BadPath("the KB path is empty")
    if path.endswith(".md"):
        raise BadPath("a KB path names a folder, without .md")
    if any(part in ("", ".", "..") for part in path.split("/")):
        raise BadPath("a KB path has no empty, '.' or '..' parts")
    if any(path.startswith(prefix) or path + "/" == prefix for prefix in RESERVED_PREFIXES):
        raise BadPath("Library/ belongs to the KB itself, not to a project")
    if not KB_PATH.match(path):
        raise BadPath("letters, digits, '.', '_', '-' and '/' only, at most 200 characters")
    return path


def is_under(path: str, prefix: str) -> bool:
    """True when ``path`` is ``prefix`` itself or anywhere below it."""
    return path == prefix or path.startswith(prefix + "/")


def nests(a: str, b: str) -> bool:
    """True when one of two kb_paths contains the other (or they are equal)."""
    return is_under(a, b) or is_under(b, a)


def owner(path: str, kb_paths: dict[str, str]) -> str | None:
    """The project (id) whose kb_path contains ``path``; ``kb_paths`` maps
    kb_path -> project_id. kb_paths never nest, so at most one matches."""
    for prefix, project_id in kb_paths.items():
        if is_under(path, prefix):
            return project_id
    return None


def owned_page(kb_path: str, name: str) -> str:
    """A page Beacon owns: ``<kb_path>/80-Agents/<name>``."""
    return f"{kb_path}/{OWNED_FOLDER}/{name}"


def is_owned(path: str) -> bool:
    """True for pages inside some project's ``80-Agents/`` folder."""
    return f"/{OWNED_FOLDER}/" in f"/{path}"


def basename(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def adr_number(path: str, kb_path: str) -> int | None:
    """The number of an ADR page directly in ``<kb_path>/30-Decisions/``."""
    folder = f"{kb_path}/{DECISIONS_FOLDER}/"
    if not path.startswith(folder) or "/" in path[len(folder) :]:
        return None
    match = ADR_NAME.match(basename(path))
    return int(match["number"]) if match else None


def kind_of(path: str, kb_path: str) -> str:
    """``adr``, ``canonical`` or ``other``."""
    if adr_number(path, kb_path) is not None:
        return "adr"
    rest = path[len(kb_path) + 1 :] if path != kb_path else ""
    if rest in CANONICAL_NAMES or rest.startswith(CANONICAL_FOLDERS):
        return "canonical"
    return "other"


def linkable(path: str) -> bool:
    """True when ``path`` can go into a ``[[link]]`` as it is."""
    return bool(LINKABLE.match(path))


def find_template(page_paths: set[str], kb_path: str) -> str | None:
    """The project's ADR template page, if it has one."""
    for name in TEMPLATE_CANDIDATES:
        if f"{kb_path}/{name}" in page_paths:
            return f"{kb_path}/{name}"
    return None
