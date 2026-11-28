"""kb_path normalisation, page kinds and ADR numbers."""

import pytest

from beacon.kb import paths


@pytest.mark.parametrize(
    ("raw", "normal"),
    [
        ("projects/demo", "projects/demo"),
        (" /projects/demo/ ", "projects/demo"),
        ("projects/pawstack/pawstack-app", "projects/pawstack/pawstack-app"),
    ],
)
def test_normalise(raw: str, normal: str) -> None:
    assert paths.normalise_kb_path(raw) == normal


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("", "empty"),
        ("/", "empty"),
        ("projects/../etc", "'..'"),
        ("projects//demo", "empty"),
        ("projects/demo.md", ".md"),
        ("Library/Core", "Library"),
        ("Library", "Library"),
        ("with space", "letters"),
        ("projects/<x>", "letters"),
    ],
)
def test_normalise_refuses(raw: str, reason: str) -> None:
    with pytest.raises(paths.BadPath, match=reason):
        paths.normalise_kb_path(raw)


def test_under_and_nesting() -> None:
    assert paths.is_under("projects/demo/index", "projects/demo")
    assert paths.is_under("projects/demo", "projects/demo")
    assert not paths.is_under("projects/demo-two/index", "projects/demo")
    assert paths.nests("projects/pawstack", "projects/pawstack/pawstack-app")
    assert not paths.nests("projects/pawstack/a", "projects/pawstack/b")


def test_owner() -> None:
    kb_paths = {"projects/a": "pa", "projects/b": "pb"}
    assert paths.owner("projects/a/index", kb_paths) == "pa"
    assert paths.owner("projects/c/index", kb_paths) is None


@pytest.mark.parametrize(
    ("path", "number"),
    [
        ("projects/x/30-Decisions/ADR-007-pool-size", 7),
        ("projects/x/30-Decisions/ADR_021_Title", 21),
        ("projects/x/30-Decisions/ADR-1234", 1234),
        ("projects/x/30-Decisions/_TEMPLATE_Decision", None),
        ("projects/x/30-Decisions/ADR-01-too-short", None),
        ("projects/x/30-Decisions/old/ADR-002-nested", None),
        ("projects/x/20-Research/ADR-003-elsewhere", None),
    ],
)
def test_adr_number(path: str, number: int | None) -> None:
    assert paths.adr_number(path, "projects/x") == number


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("projects/x/30-Decisions/ADR-007-pool", "adr"),
        ("projects/x/index", "canonical"),
        ("projects/x/00-Canonical/architecture", "canonical"),
        ("projects/x/00-Concept/pitch", "canonical"),
        ("projects/x/20-Research/notes", "other"),
        ("projects/x/80-Agents/digest", "other"),
    ],
)
def test_kind_of(path: str, kind: str) -> None:
    assert paths.kind_of(path, "projects/x") == kind


def test_owned_pages() -> None:
    assert paths.owned_page("projects/x", "digest") == "projects/x/80-Agents/digest"
    assert paths.is_owned("projects/x/80-Agents/log/2026-11-28")
    assert not paths.is_owned("projects/x/30-Decisions/ADR-001")


def test_linkable() -> None:
    assert paths.linkable("projects/x/30-Decisions/ADR-001-a b")
    assert not paths.linkable("projects/x/evil]]|[[other")
