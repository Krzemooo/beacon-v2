"""What the search for a changed file's relatives knows about a language (pure).

``related.py`` looks for the tests and the users of a changed file. What
differs between languages is here, one ``Language`` per family:

* how a line of code *defines* a name (``def``, ``class``, ``func``, ...);
* how a file's tests are *named* (``test_pricing.py``, ``pricing.test.ts``,
  ``pricing_test.go``, ``PricingTest.java``, ``pricing_spec.rb``);
* for Python and JavaScript/TypeScript, which *imports* reach a file.

Nothing here parses code properly: a handful of regular expressions over
single lines and import statements, which is enough to find *where to look*.
All of the text is untrusted, so every pattern is linear on hostile input:
repeats are bounded or cannot overlap.

**The import root is not known.** ``src/shop/pricing.py`` may be imported
as ``shop.pricing`` or as ``src.shop.pricing``, and ``@/lib/api`` may be any
``lib/api`` below the directory the alias stands for. So a name written from
a root counts when it is the *end* of the file's path (``ends_with``), and
one word alone (``import client``) only where that cannot be some other
module. A relative import is resolved against the importing file and has to
match exactly.
"""

import posixpath
import re
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Final

# A module is its path without the extension, in parts:
# ("src", "shop", "pricing").
type Module = tuple[str, ...]

# "import pricing" works from anywhere when pricing.py is directly in one of these.
_SOURCE_ROOTS: Final = frozenset({"src", "lib"})


@dataclass(frozen=True, slots=True)
class Language:
    """One family of languages whose files can use each other."""

    suffixes: tuple[str, ...]
    # Each pattern has one group: the name that a line of code defines.
    definitions: tuple[re.Pattern[str], ...]
    # A module -> a regular expression for the end of the path of a test
    # file named after it.
    test_names: Callable[[Module], str]
    # Whether code names a module by its path with dots ("shop.pricing").
    dotted_modules: bool = False
    # (a module, the names its diff is about, an importing file's path, its
    # text) -> the offsets in the text of the imports that reach the module:
    # the module itself, or one of the names from a package above it that
    # passes it on. None: this language's imports are not understood here.
    imports: Callable[[Module, Collection[str], str, str], Iterator[int]] | None = None


def language_of(path: str) -> Language | None:
    """The language of the file ``path``, by its extension; None when unknown."""
    return next((language for language in _LANGUAGES if path.endswith(language.suffixes)), None)


def ends_with(module: Module, name: Module, *, alone_is_enough: bool) -> bool:
    """Whether ``name``, written from an unknown root, can mean ``module``:
    it is the end of the module's path, and more than one word unless
    ``alone_is_enough``."""
    if not name or module[-len(name) :] != name:
        return False
    return len(name) > 1 or alone_is_enough


def _stands_alone(module: Module) -> bool:
    """Whether the module's last part alone names it from anywhere: it is at
    the root of the repository or of a source directory."""
    return len(module) == 1 or module[-2] in _SOURCE_ROOTS


def _packages_above(module: Module) -> Iterator[Module]:
    """("src", "shop", "pricing") -> ("src", "shop"), ("src",)."""
    for depth in range(len(module) - 1, 0, -1):
        yield module[:depth]


# --- Python -------------------------------------------------------------------------

# "from ..shop.pricing import a, b" and "from . import (a,\n b)". The module
# name starts with a word character, so it cannot share dots with the group
# before it. The gaps are bounded: with nothing between them, two unbounded
# runs of spaces would be tried in every split. A parenthesised list is read
# to its ")", within a bound too.
_PY_FROM: Final = re.compile(
    r"^[ \t]*from[ \t]{1,20}(\.*)((?:\w[\w.]*)?)[ \t]{1,20}import[ \t]{1,20}"
    r"(\([^)]{0,2000}\)|[^\n]*)",
    re.MULTILINE,
)
_PY_IMPORT: Final = re.compile(r"^[ \t]*import[ \t]+([^\n]+)", re.MULTILINE)
_PY_COMMENT: Final = re.compile(r"#[^\n]*")


def _python_imports(
    module: Module, symbols: Collection[str], importer: str, text: str
) -> Iterator[int]:
    package = PurePosixPath(importer).parent.parts
    # "import pricing" also means the file next to the importing one: a
    # script's directory is on the import path.
    alone = _stands_alone(module) or module[:-1] == package
    for match in _PY_FROM.finditer(text):
        dots, source_name, imported = match.groups()
        source = tuple(source_name.split(".")) if source_name else ()
        names = _imported_names(imported)
        if dots:
            # A relative import is resolved like Python does: one dot is the
            # importing file's package, each further dot one package up.
            up = len(dots) - 1
            if up > len(package):
                continue
            hit = _from_path(module, symbols, package[: len(package) - up] + source, names)
        else:
            hit = _from_name(module, symbols, source, names, alone_is_enough=alone)
        if hit:
            yield match.start()
    for match in _PY_IMPORT.finditer(text):
        imported_modules = [tuple(name.split(".")) for name in _imported_names(match[1])]
        if any(ends_with(module, name, alone_is_enough=alone) for name in imported_modules):
            yield match.start()


def _from_path(module: Module, symbols: Collection[str], source: Module, names: list[str]) -> bool:
    """Whether ``from <source> import <names>`` reaches ``module``, for a
    ``source`` that is a path from the repository's root."""
    # "from shop import pricing" names shop, or shop.pricing.
    if source == module or any(source + (name,) == module for name in names):
        return True
    is_above = len(source) < len(module) and module[: len(source)] == source
    return is_above and any(name in symbols for name in names)


def _from_name(
    module: Module,
    symbols: Collection[str],
    source: Module,
    names: list[str],
    *,
    alone_is_enough: bool,
) -> bool:
    """The same for an absolute import, whose root is not known."""
    named = [source, *(source + (name,) for name in names)]
    if any(ends_with(module, name, alone_is_enough=alone_is_enough) for name in named):
        return True
    if not any(name in symbols for name in names):
        return False
    return any(
        ends_with(package, source, alone_is_enough=_stands_alone(package))
        for package in _packages_above(module)
    )


def _imported_names(imported: str) -> list[str]:
    """``"a as x, b"`` (with or without parentheses and comments) -> a, b."""
    names: list[str] = []
    for part in _PY_COMMENT.sub("", imported).strip("() \t").split(","):
        words = part.split()
        if words:
            names.append(words[0])
    return names


def _python_tests(module: Module) -> str:
    stem = re.escape(module[-1])
    # "test_github_client.py" for github/client.py: with the directory's name.
    parent = rf"(?:{re.escape(module[-2])}_)?" if len(module) > 1 else ""
    return rf"(?:test_{parent}{stem}|{stem}_test)\.py"


# --- JavaScript and TypeScript ------------------------------------------------------

# from "x", import "x", import("x"), require("x"); the gaps are bounded.
_JS_SPECIFIER: Final = re.compile(
    r"""\b(?:from|import|require)\s{0,20}\(?\s{0,20}["']([^"'\n]{1,300})["']"""
)
# import { a, type B as C } from "x", and the same with "export".
_JS_NAMED: Final = re.compile(
    r"""\b(?:import|export)\s{1,20}(?:type\s{1,20})?\{([^}]{0,2000})\}"""
    r"""\s{0,20}from\s{0,20}["']([^"'\n]{1,300})["']"""
)
_JS_EXTENSION: Final = re.compile(r"\.[cm]?[jt]sx?$")
# What projects commonly map to their source directory.
_JS_ALIASES: Final = ("@/", "~/")


def _script_imports(
    module: Module, symbols: Collection[str], importer: str, text: str
) -> Iterator[int]:
    directory = posixpath.dirname(importer)
    for match in _JS_SPECIFIER.finditer(text):
        if _specifier_is(module, directory, match[1]):
            yield match.start(1)
    for match in _JS_NAMED.finditer(text):
        names, specifier = match.groups()
        # A name of the module, imported from the index file of a directory
        # above it (a "barrel" that passes it on).
        if any(name in symbols for name in _braced_names(names)) and any(
            _specifier_is(package, directory, specifier) for package in _packages_above(module)
        ):
            yield match.start(2)


def _specifier_is(module: Module, directory: str, specifier: str) -> bool:
    """Whether ``specifier``, imported by a file in ``directory``, is ``module``."""
    specifier = _JS_EXTENSION.sub("", specifier)
    if specifier.startswith("."):
        # Relative to the importing file.
        target = posixpath.normpath(posixpath.join(directory, specifier))
        return _without_index(target) == module
    for alias in _JS_ALIASES:
        if specifier.startswith(alias):
            name = _without_index(specifier.removeprefix(alias))
            return ends_with(module, name, alone_is_enough=True)
    # "src/lib/api" with a base URL; a package ("react") is one word.
    return ends_with(module, _without_index(specifier), alone_is_enough=False)


def _without_index(path: str) -> Module:
    parts = tuple(path.split("/"))
    return parts[:-1] if len(parts) > 1 and parts[-1] == "index" else parts


def _braced_names(names: str) -> list[str]:
    """``"a as x, type B"`` -> a, B: the names as the other module has them."""
    found: list[str] = []
    for part in names.split(","):
        words = [word for word in part.split() if word != "type"]
        if words:
            found.append(words[0])
    return found


def _script_tests(module: Module) -> str:
    stem = re.escape(module[-1])
    return rf"(?:{stem}\.(?:test|spec)\.\w+|__tests__/{stem}\.[\w.]+)"


# --- Go, Java and Kotlin, Ruby ------------------------------------------------------


def _go_tests(module: Module) -> str:
    return rf"{re.escape(module[-1])}_test\.go"


def _jvm_tests(module: Module) -> str:
    # pricing.kt is tested by PricingTest.kt.
    stem = module[-1][:1].upper() + module[-1][1:]
    return rf"{re.escape(stem)}Tests?\.(?:java|kts?)"


def _ruby_tests(module: Module) -> str:
    stem = re.escape(module[-1])
    return rf"(?:{stem}_(?:spec|test)|test_{stem})\.rb"


_LANGUAGES: Final = (
    Language(
        suffixes=(".py", ".pyi"),
        definitions=(
            # Functions and classes at any depth: a method is used by name too.
            re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_]\w*)"),
            # "NAME = ..." and "NAME: int = ..." at module level only.
            re.compile(r"^([A-Za-z_]\w*)\s*(?::[^=]*)?=(?!=)"),
        ),
        test_names=_python_tests,
        dotted_modules=True,
        imports=_python_imports,
    ),
    Language(
        # Vue and Svelte components import and call the same modules.
        suffixes=(".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".vue", ".svelte"),
        definitions=(
            re.compile(r"\b(?:function\*?|class|interface|enum)\s+([A-Za-z_$][\w$]*)"),
            # At module level only: a local "const" is nobody else's business.
            re.compile(
                r"^(?:export\s+)?(?:declare\s+)?(?:const|let|var|type)\s+([A-Za-z_$][\w$]*)"
            ),
        ),
        test_names=_script_tests,
        imports=_script_imports,
    ),
    Language(
        suffixes=(".go",),
        definitions=(
            # "func Name(" and the method "func (b *Basket) Name(".
            re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)"),
            re.compile(r"^(?:type|var|const)\s+([A-Za-z_]\w*)"),
        ),
        test_names=_go_tests,
    ),
    Language(
        suffixes=(".java", ".kt", ".kts"),
        definitions=(
            # Kotlin's "enum class Kind" is named by its "class".
            re.compile(r"\b(?:class|interface|enum(?!\s+class)|record|object)\s+([A-Za-z_]\w*)"),
            # Kotlin: "fun name(", "fun <T> name(", "fun String.name(".
            re.compile(r"\bfun\s+(?:<[^>]*>\s*)?(?:[\w<>?]+\.)?([A-Za-z_]\w*)\s*\("),
            # Java: modifiers, a return type, the method's name.
            re.compile(
                r"^\s*(?:(?:public|protected|private|static|final|abstract|synchronized)\s+)+"
                r"[\w<>\[\],.?]+\s+([A-Za-z_]\w*)\s*\("
            ),
            re.compile(r"^(?:(?:private|internal|public|const)\s+)*(?:val|var)\s+([A-Za-z_]\w*)"),
        ),
        test_names=_jvm_tests,
        # "import shop.Pricing" names the file src/main/java/shop/Pricing.java.
        dotted_modules=True,
    ),
    Language(
        suffixes=(".rb", ".rake"),
        definitions=(
            re.compile(r"^\s*def\s+(?:self\.)?([A-Za-z_]\w*)"),
            re.compile(r"^\s*(?:class|module)\s+([A-Z]\w*)"),
            re.compile(r"^\s*([A-Z][A-Z0-9_]*)\s*=(?!=)"),
        ),
        test_names=_ruby_tests,
    ),
)
