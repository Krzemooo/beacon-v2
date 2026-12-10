"""What the review model is shown for one changed file (pure).

A model that reads only a diff invents the rest: it says a name is not
imported when the import is twenty lines above the hunk, or that a removed
function is still called when nothing calls it. So the pull request is
reviewed one changed file at a time (a *unit*), and each unit carries the
code around its change, as sections in this order:

1. ``=== diff: <path> ===``: the file's diff, every line with its reference
   (``R12`` = line 12 of the new file, ``L12`` = line 12 of the old one),
   because models count lines from a hunk header badly. Never cut: a file
   whose diff does not fit is not reviewed at all (``skipped``).
2. ``=== note ===``: Beacon's own words, when the diff removes or renames a
   name that no file of the repository mentions any more
   (``REMOVED_NAMES_NOTE``): the model is told, not left to infer it from a
   missing usage section.
3. ``=== file after the change: <path> ===``: the whole file, as ``12| code``.
   When it does not fit, only the lines around its changes; a document
   (``DOCUMENT_SUFFIXES``) is shown whole only while it takes at most half
   of the room.
4. ``=== test: <path> ===``: its tests (``related.find_tests``).
5. ``=== usage: <path> (lines a-b) ===``: the lines of other files that use
   it, with some lines around them (``related.find_usages``); an import
   statement gets only ``IMPORT_WINDOW_LINES`` around it.

**Room.** ``room_tokens`` is what one prompt can hold. Sections are added in
the order above while they fit, so usages are the first to go, then tests,
then the whole file; what was left out is named in ``ReviewUnit.dropped``.

**All of it is untrusted, outbound text.** The code was written by a coding
agent that may have read anything, and it is on its way to a model endpoint.
Every line of every section has what looks like a credential withheld
(``secret_scan``) and every ``<<`` broken up (``fence.escape``, so nothing
can spell the closing marker of the fence the pipeline puts around it); so
do the labels and ``ReviewUnit.dropped``, which hold repository paths. A
file that holds a private key is not shown at all: withholding the marker
line would leave the key's body in the lines after it.

**Evidence.** ``quotable_lines`` is every line of code of a unit, without
the references. A comment has to quote one of them, which is how a claim
about code the model never saw is recognised (``review_model/review.py``).
"""

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from beacon import secret_scan
from beacon.ai import budget, fence
from beacon.domain.diffs import DiffLine, diff_lines
from beacon.github.client import PrFile
from beacon.github.snapshot import RepoSnapshot
from beacon.review_model import related

# Lines shown before and after the changes of a file that is too large to
# show whole, around a usage, and around an import that is all a file has
# of the module (fifteen lines of import block say nothing).
FILE_WINDOW_LINES: Final = 40
USAGE_WINDOW_LINES: Final = 15
IMPORT_WINDOW_LINES: Final = 3
# Per unit.
MAX_USAGE_FILES: Final = 12
MAX_USAGE_WINDOWS: Final = 40
# Tests come before usages, so a file with many tests would leave no room
# for the files that use it.
MAX_TEST_FILES: Final = 3
# A test file is cut to fit, but a shorter beginning than this says nothing.
MIN_TEST_LINES: Final = 20
# With less room than this no usage could be shown: the repository is not searched.
MIN_USAGE_ROOM_TOKENS: Final = 64
# What Beacon tells the model when the diff removes or renames names that
# no file mentions any more: the absence of a usage section is easy to miss.
REMOVED_NAMES_NOTE: Final = (
    "no file of the repository mentions these names any more; the diff removes or renames them:"
)
NOTE_LABEL: Final = "note"
# Documents and generated data: shown whole only while they take at most
# half of a unit's room (a long README would crowd out the code around a
# one-line change). Code is shown whole whenever it fits.
DOCUMENT_SUFFIXES: Final = (".md", ".markdown", ".mdx", ".rst", ".txt", ".adoc", ".json")

# "R12 +code" and "L3 -code": the reference, a space, the diff's marker, the code.
_DIFF_LINE: Final = re.compile(r"[RL]\d+ (.*)")
# "12| code", and "12|" for an empty line.
_NUMBERED_LINE: Final = re.compile(r"\s*\d+\|(.*)")
# What ``fence.escape`` puts between two "<".
_ZERO_WIDTH_SPACE: Final = "\u200b"


@dataclass(frozen=True, slots=True)
class Material:
    """One section of what the model is shown. ``text`` starts with the line
    ``=== <label> ===`` and is safe to send as it is."""

    label: str
    text: str


@dataclass(frozen=True, slots=True)
class ReviewUnit:
    """One changed file with the code around it: one call of the model."""

    path: str
    # The diff first, then the context in the order of the module docstring.
    sections: list[Material]
    # The lines of the diff: where a comment may sit (``diffs.commentable``).
    lines: list[DiffLine]
    # What did not fit or could not be shown, in words for the operator.
    # Made safe for a prompt like the sections (paths are untrusted text).
    dropped: list[str]


def build_units(
    files: list[PrFile], snapshot: RepoSnapshot | None, room_tokens: int
) -> tuple[list[ReviewUnit], list[str]]:
    """One unit per changed file that can be reviewed, in the order of
    ``files``, and the paths of the files that cannot: no patch (binary, or
    too large for GitHub), not a readable diff, a private key in it, or a
    diff larger than ``room_tokens``.

    ``snapshot`` is the repository at the pull request's head; without one
    (it could not be downloaded) every unit holds only its diff. The same
    arguments always give the same units.
    """
    units: list[ReviewUnit] = []
    skipped: list[str] = []
    for file in files:
        unit = build_unit(file, files, snapshot, room_tokens)
        if unit is None:
            skipped.append(file.path)
        else:
            units.append(unit)
    return units, skipped


def build_unit(
    file: PrFile, files: list[PrFile], snapshot: RepoSnapshot | None, room_tokens: int
) -> ReviewUnit | None:
    """The unit of ``file``, one of the changed ``files``: the same one that
    ``build_units`` gives. None when the file cannot be reviewed.

    Whether a file can be reviewed does not depend on ``snapshot``, and
    without one a unit costs next to nothing. With one, the whole repository
    is searched for the file's users: a caller that needs one unit of many
    builds only that one here.
    """
    lines = _reviewable_lines(file, room_tokens)
    pack = _Pack(room_tokens)
    if not lines or not pack.add(_diff_section(file, lines)):
        return None
    if snapshot is not None:
        code = snapshot.files
        subject = related.subject_of(file.path, lines)
        _add_note(pack, subject, code)
        _add_file(pack, file, lines, code, whole_up_to=_whole_file_room(file.path, room_tokens))
        tests = related.find_tests(subject, [other.path for other in files], code)
        _add_tests(pack, tests, code)
        # A test file is context as a test, never again as a usage.
        _add_usages(pack, subject, code, skip=set(tests))
    # The paths in it are the repository's: made safe for a prompt here, once.
    return ReviewUnit(file.path, pack.sections, lines, [_safe_words(d) for d in pack.dropped])


def material_text(unit: ReviewUnit) -> str:
    """The unit's sections as one text: what goes inside the fence."""
    return "\n\n".join(section.text for section in unit.sections)


def quotable_lines(unit: ReviewUnit) -> set[str]:
    """Every line of code the unit shows, as ``normalise`` leaves it: without
    its reference (``R12``, ``L3``, ``12|``) and the diff's marker. Headings,
    hunk headers and empty lines are not code."""
    quotable: set[str] = set()
    for section in unit.sections:
        for line in section.text.split("\n"):
            code = _code_of(line)
            if code is not None:
                quotable.add(normalise(code))
    quotable.discard("")
    return quotable


def normalise(code: str) -> str:
    """``code`` as two copies of the same line compare equal: no spacing at
    the ends, one space for every run of spaces and tabs inside, and without
    the invisible character the fence puts into ``<<``."""
    return " ".join(code.replace(_ZERO_WIDTH_SPACE, "").split())


def evidence_keys(quote: str) -> set[str]:
    """What a quote by the model can stand for among ``quotable_lines``:
    each of its lines as ``normalise`` leaves it, and also without a
    reference (``R12``, ``12|``) or a diff marker the model copied along."""
    keys: set[str] = set()
    for line in quote.split("\n"):
        stripped = line.strip()
        keys.add(normalise(stripped))
        code = _code_of(stripped)
        if code is not None:
            keys.add(normalise(code))
        if stripped[:1] in ("+", "-"):
            keys.add(normalise(stripped[1:]))
    keys.discard("")
    return keys


def holds_private_key(text: str) -> bool:
    """Whether ``text`` must stay out of a prompt as a whole."""
    # Redacting the marker line would leave the key's body in the lines
    # after it (what ``whole_text`` means).
    return any(rule.whole_text and rule.pattern.search(text) for rule in secret_scan.OUTBOUND_RULES)


# --- one unit -----------------------------------------------------------------------


@dataclass(slots=True)
class _Pack:
    """The sections of one unit while they are chosen: what is in, what was
    left out, and the room that is left."""

    room: int
    sections: list[Material] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)

    def add(self, *materials: Material) -> bool:
        """Take all of ``materials`` when they fit together, else none."""
        cost = sum(budget.estimate(material.text) for material in materials)
        if cost > self.room:
            return False
        self.sections.extend(materials)
        self.room -= cost
        return True

    def may_hold(self, text: str) -> bool:
        """False when ``text`` is certainly too long. Asked before a large
        text is rendered: what is shown is never shorter than the text."""
        return len(text) // budget.CHARS_PER_TOKEN <= self.room


def _reviewable_lines(file: PrFile, room_tokens: int) -> list[DiffLine]:
    """The lines of the file's diff; ``[]`` when it has none that can be sent."""
    patch = file.patch
    # The size first: a lock file of megabytes is not parsed just to find
    # out that it does not fit.
    if patch is None or len(patch) // budget.CHARS_PER_TOKEN > room_tokens:
        return []
    if holds_private_key(patch):
        return []
    return diff_lines(patch)


def _add_note(pack: _Pack, subject: related.Subject, code: Mapping[str, str]) -> None:
    """Beacon's note on the names the diff removes or renames and no file
    mentions any more (``code`` includes the file itself after the change)."""
    names = related.unmentioned(subject.removed, code)
    if not names:
        return
    line = _safe_words(f"{REMOVED_NAMES_NOTE} {', '.join(names)}")
    note = Material(NOTE_LABEL, f"{_heading(NOTE_LABEL)}\n{line}")
    if not pack.add(note):
        pack.dropped.append("the note on the names the diff removes")


def _whole_file_room(path: str, room_tokens: int) -> int:
    """How much room the whole file after the change may take."""
    return room_tokens // 2 if path.lower().endswith(DOCUMENT_SUFFIXES) else room_tokens


def _add_file(
    pack: _Pack, file: PrFile, lines: list[DiffLine], code: Mapping[str, str], *, whole_up_to: int
) -> None:
    """The file after the change: whole while that takes at most
    ``whole_up_to`` tokens and fits, else around its changes, else not."""
    path = file.path
    text = code.get(path)
    if text is None:
        # A removed file has no "after". Any other file was left out of the
        # snapshot (too large, generated).
        if file.status != "removed":
            pack.dropped.append(f"{path} after the change (it is not in the repository snapshot)")
        return
    if holds_private_key(text):
        pack.dropped.append(f"{path} after the change (it holds a private key)")
        return
    source = _lines_of(text)
    label = _label("file after the change", path)
    if pack.may_hold(text):
        whole = _numbered(label, source, 1, len(source))
        if budget.estimate(whole.text) <= whole_up_to and pack.add(whole):
            return
    changed_lines = ((line.new, FILE_WINDOW_LINES) for line in lines if line.new is not None)
    windows = _windows(changed_lines, len(source))
    excerpts = [_numbered(f"{label} (lines {a}-{b})", source, a, b) for a, b in windows]
    if excerpts and pack.add(*excerpts):
        pack.dropped.append(f"the whole of {path} (only the lines around its changes are shown)")
    else:
        pack.dropped.append(f"{path} after the change")


def _add_tests(pack: _Pack, paths: list[str], code: Mapping[str, str]) -> None:
    for path in paths[:MAX_TEST_FILES]:
        _add_test(pack, path, code[path])
    if len(paths) > MAX_TEST_FILES:
        pack.dropped.append(_count(len(paths) - MAX_TEST_FILES, "more test file"))


def _add_test(pack: _Pack, path: str, text: str) -> None:
    """One test file: whole, else its beginning, else not."""
    if holds_private_key(text):
        pack.dropped.append(f"the test {path} (it holds a private key)")
        return
    source = _lines_of(text)
    label = _label("test", path)
    if pack.may_hold(text) and pack.add(_numbered(label, source, 1, len(source))):
        return
    beginning = _beginning(label, source, pack.room)
    if beginning is not None and pack.add(beginning):
        pack.dropped.append(f"the end of the test {path}")
    else:
        pack.dropped.append(f"the test {path}")


def _add_usages(
    pack: _Pack, subject: related.Subject, code: Mapping[str, str], *, skip: Collection[str]
) -> None:
    if subject.language is None:
        return
    if pack.room < MIN_USAGE_ROOM_TOKENS:
        pack.dropped.append("usages in other files (no room left to look for them)")
        return
    excerpts, beyond_the_caps = _usage_excerpts(related.find_usages(subject, code, skip), code)
    unfit = 0
    for excerpt in excerpts:
        # One that is too long does not stop a shorter one after it.
        if not pack.add(excerpt):
            unfit += 1
    if unfit:
        pack.dropped.append(f"{unfit} of {_count(len(excerpts), 'usage excerpt')}")
    pack.dropped.extend(beyond_the_caps)


def _usage_excerpts(
    usages: list[related.Usage], code: Mapping[str, str]
) -> tuple[list[Material], list[str]]:
    """The windows around the hits of ``usages`` (the files with most hits
    first), up to the caps on files and windows, and what the caps left out."""
    excerpts: list[Material] = []
    left_out: list[str] = []
    files_shown = 0
    for usage in usages:
        if files_shown == MAX_USAGE_FILES or len(excerpts) == MAX_USAGE_WINDOWS:
            break
        text = code[usage.path]
        if holds_private_key(text):
            continue
        source = _lines_of(text)
        radius = {line: IMPORT_WINDOW_LINES for line in usage.imports}
        hits = ((line, radius.get(line, USAGE_WINDOW_LINES)) for line in usage.lines)
        windows = _windows(hits, len(source))
        kept = windows[: MAX_USAGE_WINDOWS - len(excerpts)]
        for first, last in kept:
            label = _label("usage", usage.path, f" (lines {first}-{last})")
            excerpts.append(_numbered(label, source, first, last))
        if len(kept) < len(windows):
            more = _count(len(windows) - len(kept), "more usage excerpt")
            left_out.append(f"{more} of {usage.path}")
        files_shown += 1
    if files_shown < len(usages):
        left_out.append(f"usages in {_count(len(usages) - files_shown, 'more file')}")
    return excerpts, left_out


# --- rendering ----------------------------------------------------------------------


def _diff_section(file: PrFile, lines: list[DiffLine]) -> Material:
    """The file's patch with a reference in front of every line of code."""
    renamed = f" (renamed from {file.previous_path})" if file.previous_path else ""
    label = _label("diff", file.path, renamed)
    shown = [_heading(label)]
    for line in lines:
        if line.new is not None:
            shown.append(_safe(f"R{line.new} {line.text}"))
        elif line.old is not None:
            shown.append(_safe(f"L{line.old} {line.text}"))
        else:
            shown.append(_safe(line.text))
    return Material(label, "\n".join(shown))


def _numbered(label: str, source: Sequence[str], first: int, last: int) -> Material:
    """Lines ``first`` to ``last`` (1-based, inclusive) of ``source``."""
    shown = [_heading(label)]
    shown.extend(_numbered_line(number, source[number - 1]) for number in range(first, last + 1))
    return Material(label, "\n".join(shown))


def _beginning(label: str, source: Sequence[str], room_tokens: int) -> Material | None:
    """As many of the first lines of ``source`` as ``room_tokens`` hold, with
    the cut in the heading; None when that is under ``MIN_TEST_LINES``."""
    total = len(source)
    # The estimate rounds up by two tokens. The heading is counted at its
    # longest, before the number of lines in it is known.
    chars_left = (room_tokens - 2) * budget.CHARS_PER_TOKEN
    chars_left -= len(_heading(f"{label} (lines 1-{total} of {total})"))
    shown: list[str] = []
    for number, code in enumerate(source, 1):
        line = _numbered_line(number, code)
        chars_left -= len(line) + 1
        if chars_left < 0:
            break
        shown.append(line)
    if len(shown) < MIN_TEST_LINES:
        return None
    label = f"{label} (lines 1-{len(shown)} of {total})"
    return Material(label, "\n".join([_heading(label), *shown]))


def _label(kind: str, path: str, note: str = "") -> str:
    return _safe_words(f"{kind}: {path}{note}")


def _safe_words(text: str) -> str:
    """Words about the code (a label, a path, names) as one line that may
    be sent: a file name may contain a line break, a fence marker or what
    looks like a credential."""
    return _safe(" ".join(text.splitlines()))


def _heading(label: str) -> str:
    # The label is safe already (``_label``), and "=== " cannot complete a "<<".
    return f"=== {label} ==="


def _numbered_line(number: int, code: str) -> str:
    return _safe(f"{number}| {code}") if code else f"{number}|"


def _safe(line: str) -> str:
    """One line as it may be sent. Line by line, so that a withheld span
    never swallows a line break and the line numbers stay true."""
    return fence.escape(secret_scan.redact(line))


def _lines_of(text: str) -> list[str]:
    """The lines of a file. Not ``str.splitlines``: it also splits at form
    feeds and other characters that are part of a line of code."""
    if not text:
        return []
    return [line.removesuffix("\r") for line in text.removesuffix("\n").split("\n")]


def _windows(hits: Iterable[tuple[int, int]], line_count: int) -> list[tuple[int, int]]:
    """The ranges of lines (first, last; 1-based, inclusive) that reach
    ``radius`` lines around each ``(hit, radius)``. Ranges that overlap or
    touch are one."""
    # A hit beyond the end: the text is not the one the hits were found in.
    ranges = sorted(
        (max(1, hit - radius), min(line_count, hit + radius))
        for hit, radius in hits
        if hit <= line_count
    )
    windows: list[tuple[int, int]] = []
    for first, last in ranges:
        if windows and first <= windows[-1][1] + 1:
            windows[-1] = (windows[-1][0], max(windows[-1][1], last))
        else:
            windows.append((first, last))
    return windows


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _code_of(line: str) -> str | None:
    """The code in one line of a section; None for a line that is not code."""
    in_diff = _DIFF_LINE.fullmatch(line)
    if in_diff:
        # Without the marker: "+", "-" or the space of an unchanged line.
        return in_diff[1][1:]
    numbered = _NUMBERED_LINE.fullmatch(line)
    return numbered[1] if numbered else None
