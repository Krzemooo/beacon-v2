"""Which lines of a pull-request file can carry a review comment (domain/diffs.py)."""

import pytest

from beacon.domain.diffs import DiffLine, commentable_lines, diff_lines
from beacon.domain.reviews import CommentSide

LEFT = CommentSide.LEFT
RIGHT = CommentSide.RIGHT

ONE_HUNK = """\
@@ -10,4 +10,5 @@ def greet(name):
     greeting = "hello"
-    print(greeting)
+    message = f"{greeting}, {name}"
+    print(message)
     return name
 """

TWO_HUNKS = """\
@@ -1,3 +1,2 @@
 import os
-import sys
 import json
@@ -40,2 +39,3 @@ class Config:
     debug = False
+    verbose = True
     name = None"""

NEW_FILE = """\
@@ -0,0 +1,3 @@
+one
+two
+three"""

REMOVED_FILE = """\
@@ -1,2 +0,0 @@
-one
-two"""

NO_NEWLINE_AT_END = """\
@@ -1,2 +1,2 @@
 first
-last
\\ No newline at end of file
+last, changed
\\ No newline at end of file"""

# A count left out of the header means one line.
SINGLE_LINE_COUNTS = """\
@@ -3 +3 @@
-old
+new"""


@pytest.mark.parametrize(
    ("patch", "left", "right"),
    [
        (ONE_HUNK, {10, 11, 12, 13}, {10, 11, 12, 13, 14}),
        (TWO_HUNKS, {1, 2, 3, 40, 41}, {1, 2, 39, 40, 41}),
        (NEW_FILE, set(), {1, 2, 3}),
        (REMOVED_FILE, {1, 2}, set()),
        (NO_NEWLINE_AT_END, {1, 2}, {1, 2}),
        (SINGLE_LINE_COUNTS, {3}, {3}),
        # What "git diff" prints ends with a newline; GitHub's patch does not.
        (NEW_FILE + "\n", set(), {1, 2, 3}),
        # Windows line endings in the file are part of each line's text.
        (NEW_FILE.replace("\n", "\r\n"), set(), {1, 2, 3}),
        # An editor that strips trailing spaces turns an empty unchanged
        # line (" ") into "": still an unchanged line.
        ("@@ -1,3 +1,3 @@\n a\n\n-b\n+c", {1, 2, 3}, {1, 2, 3}),
        # A line of code that looks like a header is still a line of code.
        ("@@ -1,2 +1,2 @@\n-@@ -9,9 +9,9 @@\n+@@ -8,8 +8,8 @@\n x", {1, 2}, {1, 2}),
        # A form feed inside a line does not end the line.
        ("@@ -1 +1,2 @@\n a\x0cb\n+c\u2028d", {1}, {1, 2}),
        ("", set(), set()),
    ],
    ids=[
        "one-hunk",
        "two-hunks",
        "additions-only",
        "deletions-only",
        "no-newline-marker",
        "counts-left-out",
        "trailing-newline",
        "crlf",
        "stripped-empty-context-line",
        "code-that-looks-like-a-header",
        "form-feed-in-a-line",
        "empty-patch",
    ],
)
def test_lines_that_can_carry_a_comment(patch: str, left: set[int], right: set[int]) -> None:
    assert commentable_lines(patch) == {LEFT: left, RIGHT: right}


@pytest.mark.parametrize(
    "patch",
    [
        "this is not a diff",
        "+added without a hunk header",
        "\\ No newline at end of file",
        "@@ -x,2 +1,2 @@\n a\n b",
        "@@ -1,2 +1,2\n a\n b",
        "@@ 1,2 1,2 @@\n a\n b",
        # A combined diff (of a merge) has two old sides.
        "@@@ -1,2 -1,2 +1,2 @@@\n  a\n  b",
        "@@ -1,2 +1,2 @@\n a\n?b",
        # Fewer lines than the header promises, and more.
        "@@ -1,3 +1,3 @@\n a\n b",
        "@@ -1,1 +1,1 @@\n a\n b",
        "@@ -1,1 +1,2 @@\n a\n-b",
        # The whole "git diff" output of a file, not a per-file patch.
        "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b",
        # Line 0 does not exist.
        "@@ -0,1 +0,1 @@\n a",
        # Numbers no file has (and Python refuses to parse beyond 4300 digits).
        "@@ -" + "9" * 5000 + ",1 +1,1 @@\n a",
        "@@ -1,1 +1,1 @@\n a\n\n",
        "\x00",
    ],
    ids=[
        "prose",
        "no-header",
        "only-the-no-newline-marker",
        "letters-in-the-header",
        "header-not-closed",
        "header-without-signs",
        "combined-diff",
        "unknown-line-marker",
        "hunk-too-short",
        "hunk-too-long",
        "side-too-long",
        "file-headers",
        "line-zero",
        "huge-number",
        "text-after-the-last-hunk",
        "nul",
    ],
)
def test_a_malformed_patch_has_no_commentable_lines(patch: str) -> None:
    assert commentable_lines(patch) == {LEFT: set(), RIGHT: set()}
    assert diff_lines(patch) == []


def test_each_line_knows_its_number_on_the_sides_it_is_on() -> None:
    lines = diff_lines(NO_NEWLINE_AT_END)

    assert lines == [
        DiffLine("@@ -1,2 +1,2 @@"),
        DiffLine(" first", old=1, new=1),
        DiffLine("-last", old=2),
        DiffLine("\\ No newline at end of file"),
        DiffLine("+last, changed", new=2),
        DiffLine("\\ No newline at end of file"),
    ]
