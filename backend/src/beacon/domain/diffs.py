"""Reading the patch of one file of a pull request (pure).

GitHub gives every changed file a ``patch``: the file's hunks in unified
diff format, without the ``diff --git``/``---``/``+++`` lines above them::

    @@ -10,4 +10,5 @@ def greet(name):
         greeting = "hello"
    -    print(greeting)
    +    message = f"{greeting}, {name}"
    +    print(message)
         return name

``@@ -10,4 +10,5 @@`` says: 4 lines of the old file from line 10, 5 lines of
the new file from line 10. Then one line of the patch per line of code,
marked ``-`` (only in the old file), ``+`` (only in the new one) or with a
space (unchanged, in both).

A review comment sits on one of those lines and names its side (GitHub's
rule): ``LEFT`` with the old file's line number, ``RIGHT`` with the new
file's. An unchanged line can be named either way. GitHub refuses a whole
review when one comment names any other line, so both the operator's drafts
and the review model's are checked against ``commentable_lines`` first.

**All or nothing.** A patch that is not exactly this format has no
commentable lines at all: guessing would offer lines GitHub then refuses.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from beacon.domain.reviews import CommentSide

# "@@ -10,4 +10,5 @@", optionally followed by the enclosing function's name.
# A count that is left out means one line. Nine digits at most: no file is
# longer, and int() raises on a number of thousands of digits.
_HUNK_HEADER = re.compile(r"@@ -(\d{1,9})(?:,(\d{1,9}))? \+(\d{1,9})(?:,(\d{1,9}))? @@")

# "\ No newline at end of file": a remark about the line above it, not a line.
_REMARK = "\\"

# The first character of a hunk's line -> whether the line is in the old
# file and in the new one. "" is an unchanged empty line whose single space
# was stripped on the way (editors and mail programs do that).
_SIDES = {" ": (True, True), "": (True, True), "-": (True, False), "+": (False, True)}


@dataclass(frozen=True, slots=True)
class DiffLine:
    """One line of a patch, as it is written there (marker included), with
    its line number in the old file and in the new one. A side the line is
    not on is None; a hunk header and a remark are on neither."""

    text: str
    old: int | None = None
    new: int | None = None


class _Malformed(ValueError):
    """The text is not a per-file unified diff."""


def diff_lines(patch: str) -> list[DiffLine]:
    """The lines of ``patch`` in order, numbered; ``[]`` when it is empty or
    malformed (see the module docstring: all or nothing)."""
    if not patch:
        return []
    try:
        return _parse(patch)
    except _Malformed:
        return []


def commentable(lines: Iterable[DiffLine]) -> dict[CommentSide, set[int]]:
    """The line numbers a review comment may name, per side."""
    numbers: dict[CommentSide, set[int]] = {CommentSide.LEFT: set(), CommentSide.RIGHT: set()}
    for line in lines:
        if line.old is not None:
            numbers[CommentSide.LEFT].add(line.old)
        if line.new is not None:
            numbers[CommentSide.RIGHT].add(line.new)
    return numbers


def commentable_lines(patch: str) -> dict[CommentSide, set[int]]:
    """``commentable`` for a patch as GitHub gives it. Both sides are always
    in the result; both are empty for an empty or malformed patch."""
    return commentable(diff_lines(patch))


@dataclass(slots=True)
class _Side:
    """Where a hunk stands on one side: the next line's number, and how many
    lines the hunk's header still promises."""

    number: int = 0
    remaining: int = 0

    def take(self) -> int:
        if self.remaining == 0:
            raise _Malformed("the hunk has more lines than its header says")
        number = self.number
        self.number += 1
        self.remaining -= 1
        return number


def _parse(patch: str) -> list[DiffLine]:
    lines: list[DiffLine] = []
    old, new = _Side(), _Side()
    # Not str.splitlines(): it also splits at form feeds and other
    # characters that are part of a line of code.
    for text in patch.removesuffix("\n").split("\n"):
        if text.startswith(_REMARK) and lines:
            lines.append(DiffLine(text))
        elif old.remaining == 0 and new.remaining == 0:
            old, new = _hunk_start(text)
            lines.append(DiffLine(text))
        else:
            lines.append(_code_line(text, old, new))
    if old.remaining or new.remaining:
        raise _Malformed("the last hunk is shorter than its header says")
    return lines


def _hunk_start(header: str) -> tuple[_Side, _Side]:
    match = _HUNK_HEADER.match(header)
    if match is None:
        raise _Malformed("a hunk header was expected")
    old_start, old_count, new_start, new_count = match.groups()
    old = _Side(int(old_start), 1 if old_count is None else int(old_count))
    new = _Side(int(new_start), 1 if new_count is None else int(new_count))
    # "-0,0" is how a new file's (empty) old side is written; a side that
    # has lines starts at line 1 or later.
    if (old.remaining and old.number == 0) or (new.remaining and new.number == 0):
        raise _Malformed("line 0 does not exist")
    return old, new


def _code_line(text: str, old: _Side, new: _Side) -> DiffLine:
    sides = _SIDES.get(text[:1])
    if sides is None:
        raise _Malformed("unknown line marker")
    in_old, in_new = sides
    return DiffLine(text, old.take() if in_old else None, new.take() if in_new else None)
