"""Making agent text inert before it goes into a KB page.

Text in a SilverBullet page is not just text. Rendered in the owner's
browser, it can:

* **run code**: a fenced block marked ``space-lua`` defines Lua that the
  KB executes, and ``${...}`` is an inline Lua expression; ``{[...]}`` is
  a command button;
* **invent structure**: ``[[page]]`` links and ``![[page]]`` transclusions
  pull other pages in, ``#tag`` creates tags, ``[key: value]`` sets
  attributes on the list item it sits in;
* **inject markup**: raw HTML (``<script>``, ``<iframe>``), a heading or a
  ``---`` line that ends front matter.

Agent text is untrusted (an agent can be prompt-injected by anything it
read), so every agent string goes through ``inline()`` (one line, for list
items) or ``block()`` (several lines, for an ADR's context). Both escape
every character that starts one of the constructs above with a backslash
(CommonMark's escape: ``\\[`` renders as a literal ``[``), and turn ``<`` and
``>`` into entities. Nothing is removed silently except control characters,
so a reader still sees what the agent wrote.
"""

import re

# Control characters and the Unicode line/paragraph separators.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]")
_SPACES = re.compile(r"\s+")
# Characters that start markup SilverBullet acts on. The backslash itself is
# escaped too, so an agent's own "\[" cannot cancel our escape of "[".
# "~" because "~~~space-lua" opens a fenced code block just like backticks.
_ESCAPED = "\\`~[]{}$#|!"
_ENTITIES = {"&": "&amp;", "<": "&lt;", ">": "&gt;"}

INLINE_LIMIT = 200
BLOCK_LIMIT = 8_000


def _escape(text: str) -> str:
    out = []
    for char in text:
        if char in _ENTITIES:
            out.append(_ENTITIES[char])
        elif char in _ESCAPED:
            out.append("\\" + char)
        else:
            out.append(char)
    escaped = "".join(out)
    # A line that starts with "-", "+" or a number and "." would become a
    # list item or a "---" rule; escape the first character.
    return re.sub(r"^([-+]|\d+[.)])", lambda m: "\\" + m.group(1), escaped)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def inline(text: str | None, limit: int = INLINE_LIMIT) -> str:
    """One inert line of at most ``limit`` characters (before escaping)."""
    one_line = _SPACES.sub(" ", _CONTROL.sub(" ", text or "")).strip()
    return _escape(_cut(one_line, limit))


def block(text: str | None, limit: int = BLOCK_LIMIT) -> str:
    """Inert paragraphs: line breaks kept, each line escaped like
    ``inline``, at most ``limit`` characters in total (before escaping)."""
    cleaned = _CONTROL.sub(" ", (text or "").replace("\r\n", "\n").replace("\r", "\n"))
    lines = [_escape(_SPACES.sub(" ", line).strip()) for line in _cut(cleaned, limit).split("\n")]
    # Collapse runs of blank lines; markdown needs only one.
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def link_alias(text: str | None, limit: int = 120) -> str:
    """Text inside ``[[path|alias]]``: no escapes work there, so the
    characters that would end or split the link are dropped."""
    one_line = _SPACES.sub(" ", _CONTROL.sub(" ", text or "")).strip()
    return _cut(re.sub(r"[\[\]|{}$<>`#]", "", one_line), limit)
