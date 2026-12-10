"""The files that belong with one changed file: its tests and its users (pure).

A reviewer who sees only a diff has to guess what the rest of the repository
does with the code. ``find_tests`` and ``find_usages`` look the answers up in
the repository's files (``{path: text}``, from ``github/snapshot.py``). What
they know about each language is in ``languages.py``.

**Tests** are found by the naming habits of the language; a test file the
pull request itself changed counts when it imports the file's module.

**Usages** are the lines of other files of the same language that import the
file's module, and the lines that use a name the diff defines, changes or
*removes*: a removed function that is still called somewhere is exactly what
a reviewer must see. Names are matched as whole words, and a name shorter
than ``MIN_SYMBOL_CHARS`` or in ``STOP_WORDS`` is not looked for. A removed
or renamed name that no file mentions any more is found too (``unmentioned``),
so that the model can be told so.

**A name is not a usage by itself.** Every queue has a ``send`` and every
service a ``_claim``. Where imports are understood (Python, JavaScript and
TypeScript), a name counts only in a file that imports the module, or that
imports the name from a package above it. In the other languages nothing
ties a name to a file, so a name counts only while few files mention it
(``MAX_FILES_PER_LOOSE_NAME``): more than that is a common word of the
repository.

Names are found in whole files with ``str.find``, not with one regular
expression of all of them: that one tries every name at every character and
takes seconds for a changed file of a large repository.
"""

import re
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Final

from beacon.domain.diffs import DiffLine
from beacon.review_model.languages import Language, Module, ends_with, language_of

MIN_SYMBOL_CHARS: Final = 4
# Per changed file: a rewrite of a whole module defines hundreds of names.
MAX_SYMBOLS: Final = 24
# A longer line is minified or generated code, not a definition to look up.
_MAX_DEFINITION_CHARS: Final = 400
# About as many files as a unit shows usages of.
MAX_FILES_PER_LOOSE_NAME: Final = 12

# Names that are in too many files to say anything (compared in lower case).
STOP_WORDS: Final = frozenset(
    {
        "args", "async", "await", "class", "config", "const", "data", "default", "else",
        "enum", "error", "export", "false", "from", "function", "import", "index", "init",
        "interface", "item", "items", "kwargs", "list", "main", "name", "none", "null",
        "props", "result", "return", "self", "setup", "state", "test", "tests", "this",
        "true", "type", "types", "value", "values", "with",
    }
)  # fmt: skip

# A file that stands for its directory: "shop/__init__.py" is the module
# "shop", and "Price/index.tsx" is imported as "./Price".
_PACKAGE_FILES: Final = frozenset({"__init__", "index"})

_TEST_FILE: Final = re.compile(
    r"(?:^|/)(?:"
    r"test_[^/]*\.(?:py|rb)"
    r"|[^/]*_test\.(?:py|go|rb)"
    r"|[^/]*\.(?:test|spec)\.\w+"
    r"|[^/]*Tests?\.(?:java|kts?)"
    r"|[^/]*_spec\.rb"
    r")$|(?:^|/)__tests__/"
)


@dataclass(frozen=True, slots=True)
class Subject:
    """One changed file, as the search for its relatives needs it."""

    path: str
    # A package file stands for its directory: shop/__init__.py is ("shop",).
    module: Module
    is_package: bool
    # The names its diff defines, changes or removes.
    symbols: tuple[str, ...]
    # The names its diff removes and does not define again: removed or renamed.
    removed: tuple[str, ...]
    # None: nothing is looked for around this file.
    language: Language | None


@dataclass(frozen=True, slots=True)
class Usage:
    """One other file that uses a changed file."""

    path: str
    # The numbers of its lines with a hit, ascending.
    lines: tuple[int, ...]
    # Those of ``lines`` that hold an import statement: a hit that says
    # little about how the file uses the module.
    imports: tuple[int, ...] = ()


def subject_of(path: str, lines: Iterable[DiffLine]) -> Subject:
    """``path`` and the lines of its diff, prepared for the two searches."""
    module = PurePosixPath(path).with_suffix("").parts
    is_package = len(module) > 1 and module[-1] in _PACKAGE_FILES
    # Nothing is looked for around a test file: it has no tests of its own,
    # nobody imports it, and the names it defines (test functions, fixtures
    # called "client") are not used by name.
    language = None if _TEST_FILE.search(path) else language_of(path)
    return Subject(
        path=path,
        module=module[:-1] if is_package else module,
        is_package=is_package,
        symbols=_symbols(language, lines) if language else (),
        removed=_removed(language, lines) if language else (),
        language=language,
    )


def unmentioned(names: Iterable[str], files: Mapping[str, str]) -> list[str]:
    """The ``names`` that no file of ``files`` holds as a whole word, in any
    language, comments and documents included."""
    return [name for name in names if not any(_has_word(text, name) for text in files.values())]


def find_tests(subject: Subject, changed: Iterable[str], files: Mapping[str, str]) -> list[str]:
    """The paths of the subject's test files, the most telling first: the
    test files among ``changed`` (the pull request's files) that import its
    module, then the ones named after it."""
    language = subject.language
    if language is None:
        return []
    named = re.compile(rf"(?:^|/){language.test_names(subject.module)}$")
    # How much each changed test file has to do with the subject.
    hits = {
        path: _hit_count(subject, path, files[path])
        for path in changed
        if path != subject.path
        and path in files
        and path.endswith(language.suffixes)
        and _TEST_FILE.search(path)
        and _module_offsets(subject, path, files[path])
    }
    importing = sorted(hits, key=lambda path: (not named.search(path), -hits[path], path))
    by_name = [
        path for path in files if named.search(path) and path != subject.path and path not in hits
    ]
    # "test_client.py" can be the test of some other client.py: the ones
    # that import this module come first.
    by_name.sort(key=lambda path: (not _module_offsets(subject, path, files[path]), path))
    return importing + by_name


def find_usages(subject: Subject, files: Mapping[str, str], skip: Collection[str]) -> list[Usage]:
    """The files that import the subject's module or use its names, the ones
    with most hits first. The subject's own file and ``skip`` are left out."""
    language = subject.language
    if language is None:
        return []
    usages: list[Usage] = []
    # The files that mention a name without importing the module:
    # path -> name -> offsets.
    loose: dict[str, dict[str, list[int]]] = {}
    for path, text in files.items():
        # Code is used by code of its own language: the same word in a
        # document or in a generated schema is not a usage.
        if not path.endswith(language.suffixes) or path == subject.path or path in skip:
            continue
        dotted, statements = _module_references(subject, path, text)
        if dotted or statements:
            names = _name_offsets(subject.symbols, text)
            hits = dotted + statements + [offset for found in names.values() for offset in found]
            imports = tuple(_line_numbers(text, statements))
            usages.append(Usage(path, tuple(_line_numbers(text, hits)), imports))
        elif language.imports is None:
            loose[path] = _name_offsets(subject.symbols, text)
    usages.extend(_loose_usages(loose, files))
    usages.sort(key=lambda usage: (-len(usage.lines), usage.path))
    return usages


def _loose_usages(
    loose: Mapping[str, Mapping[str, list[int]]], files: Mapping[str, str]
) -> Iterator[Usage]:
    """The usages in files that nothing ties to the module: only of names
    that few of them mention (see the module docstring)."""
    files_per_name = Counter(name for names in loose.values() for name in names)
    for path, names in loose.items():
        offsets = [
            offset
            for name, found in names.items()
            if files_per_name[name] <= MAX_FILES_PER_LOOSE_NAME
            for offset in found
        ]
        if offsets:
            yield Usage(path, tuple(_line_numbers(files[path], offsets)))


# --- the names a diff is about ------------------------------------------------------


def _symbols(language: Language, lines: Iterable[DiffLine]) -> tuple[str, ...]:
    """The names to look for in other files: what the added and removed lines
    define, and the definition a change sits in (its body changed, so its
    callers are affected). Git names that definition in the hunk's header,
    unless a nearer one is among the unchanged lines above the change."""
    # A dict, because it keeps the order of insertion and a set does not.
    found: dict[str, None] = {}
    enclosing: list[str] = []
    for line in lines:
        if line.old is None and line.new is None:
            # "@@ -10,4 +10,5 @@ def greet(name):"; a remark has no "@@".
            if line.text.startswith("@@"):
                enclosing = _defined(language, line.text.partition(" @@")[2][1:])
            continue
        enclosing = _defined(language, line.text[1:]) or enclosing
        is_unchanged = line.old is not None and line.new is not None
        if not is_unchanged:
            found.update(dict.fromkeys(enclosing))
    return tuple(name for name in found if _is_worth_looking_for(name))[:MAX_SYMBOLS]


def _removed(language: Language, lines: Iterable[DiffLine]) -> tuple[str, ...]:
    """The names that removed lines define and no added line defines again."""
    removed: dict[str, None] = {}
    added: set[str] = set()
    for line in lines:
        if line.new is None and line.old is not None:
            removed.update(dict.fromkeys(_defined(language, line.text[1:])))
        elif line.old is None and line.new is not None:
            added.update(_defined(language, line.text[1:]))
    return tuple(name for name in removed if name not in added and _is_worth_looking_for(name))


def _defined(language: Language, code: str) -> list[str]:
    if len(code) > _MAX_DEFINITION_CHARS:
        return []
    names: list[str] = []
    for pattern in language.definitions:
        match = pattern.search(code)
        if match:
            names.append(match[1])
    return names


def _is_worth_looking_for(name: str) -> bool:
    if len(name) < MIN_SYMBOL_CHARS or name.lower() in STOP_WORDS:
        return False
    # "__init__" and its kind are defined by every class.
    return not (name.startswith("__") and name.endswith("__"))


# --- hits in one file ---------------------------------------------------------------


def _hit_count(subject: Subject, path: str, text: str) -> int:
    names = _name_offsets(subject.symbols, text)
    return len(_module_offsets(subject, path, text)) + sum(map(len, names.values()))


def _name_offsets(symbols: Iterable[str], text: str) -> dict[str, list[int]]:
    """Where each of ``symbols`` is in ``text``; a name that is not there is
    left out."""
    found: dict[str, list[int]] = {}
    for symbol in symbols:
        offsets = list(_whole_words(text, symbol))
        if offsets:
            found[symbol] = offsets
    return found


def _whole_words(text: str, word: str) -> Iterator[int]:
    """The offsets of ``word`` in ``text`` where it is not part of a longer name."""
    start = text.find(word)
    while start != -1:
        end = start + len(word)
        # An empty slice at either end of the text is not a name character.
        if not _is_name_char(text[start - 1 : start]) and not _is_name_char(text[end : end + 1]):
            yield start
        start = text.find(word, end)


def _has_word(text: str, word: str) -> bool:
    return next(_whole_words(text, word), None) is not None


def _is_name_char(char: str) -> bool:
    return char.isalnum() or char in ("_", "$")


def _module_offsets(subject: Subject, path: str, text: str) -> list[int]:
    """Where ``text`` (the file ``path``) reaches the subject's module: an
    import of it, an import of one of its names from a package above it, or
    the module written with dots."""
    dotted, statements = _module_references(subject, path, text)
    return dotted + statements


def _module_references(subject: Subject, path: str, text: str) -> tuple[list[int], list[int]]:
    """``_module_offsets`` in two lists: the module written with dots, and
    the import statements."""
    language = subject.language
    if language is None:
        return [], []
    # Every way of naming a module ends in its last part.
    names_module = subject.module[-1] in text
    dotted: list[int] = []
    if names_module and language.dotted_modules and len(subject.module) > 1:
        dotted.extend(_dotted_mentions(subject, text))
    statements: list[int] = []
    # The check before the import statements are read: most files fail it.
    if language.imports is not None and (
        names_module or any(symbol in text for symbol in subject.symbols)
    ):
        statements.extend(language.imports(subject.module, subject.symbols, path, text))
    return dotted, statements


def _dotted_mentions(subject: Subject, text: str) -> Iterator[int]:
    """Where the module is written with dots, as in ``shop.pricing.TAX`` or
    ``patch("shop.pricing.TAX")``: the last two parts of its path, and any
    longer end of the path before them (``languages.ends_with``)."""
    module = subject.module
    name = f"{module[-2]}.{module[-1]}"
    # A dotted name that is longer than the whole path cannot mean it.
    longest_prefix = len(".".join(module[:-2])) + 2
    start = text.find(name)
    while start != -1:
        end = start + len(name)
        after = text[end : end + 1]
        # "shop.rates" names a module inside the package shop, not shop.
        is_whole = not _is_name_char(after) and not (subject.is_package and after == ".")
        first = start
        while first > 0 and start - first < longest_prefix and _is_dotted_char(text[first - 1]):
            first -= 1
        parts = tuple(text[first:end].split("."))
        if is_whole and ends_with(module, parts, alone_is_enough=False):
            yield first
        start = text.find(name, end)


def _is_dotted_char(char: str) -> bool:
    return char == "." or _is_name_char(char)


def _line_numbers(text: str, offsets: Iterable[int]) -> list[int]:
    """The 1-based line of each offset, ascending, each line once."""
    numbers: list[int] = []
    line = 1
    position = 0
    for offset in sorted(offsets):
        # Counted from the previous offset on: one pass over the text.
        line += text.count("\n", position, offset)
        position = offset
        if not numbers or numbers[-1] != line:
            numbers.append(line)
    return numbers
