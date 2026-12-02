"""The secret scanner: one set of rules for everything that stores or sends text.

Two rule sets, one scanner:

* ``ENTRY_RULES``: text agents want Beacon to *keep* (every ledger entry, a
  retraction reason). A match is refused (422, naming the rule) and never
  stored: a stored secret would be copied into every later digest, prompt and
  knowledge-base export. Refusing beats redacting here, because the agent
  learns what it did and can re-phrase.
* ``OUTBOUND_RULES``: text *leaving* Beacon (a KB page, a prompt, a chunk sent
  to an embedding endpoint). The entry rules plus ``token-assignment``, which
  is too common in prose to refuse on entry but must not leave. Rules improve
  over time and old rows predate them, so outbound text is scanned again.
  ``redact`` removes only the matched spans, ``scan`` says whether to refuse.
* Hook events (a command line, a notification) are kept, never refused: a
  hook event is telemetry. Their text is stored only after
  ``redact_or_withhold`` with the outbound rules, because a command line
  holds ``TOKEN=...`` assignments as often as prose does.

The rules are deliberately broad (a false positive costs one re-phrased line).

Every pattern is linear by construction, so hostile input cannot stall the
scanner: no nested unbounded quantifiers, no alternation of overlapping
repeats, and every repeat that is followed by something that can fail is
either bounded or a single character class. Keep it that way when adding a
rule.
"""

import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

log = logging.getLogger(__name__)

# What ``redact`` leaves in place of a secret.
WITHHELD = "[withheld: possible secret]"


@dataclass(frozen=True, slots=True)
class Rule:
    name: str
    pattern: re.Pattern[str]
    # True when the match is only a marker of a larger secret (the header or
    # footer of a PEM block): removing the marker would leave the key body
    # behind, so ``redact`` drops the whole text instead of the span.
    whole_text: bool = False


# A value that is obviously not a real secret. Only these forms are exempt:
# a lookahead on the first character ("<", "$", "{", "*") would also exempt
# real values that happen to start with one. Each form must be the whole
# value (``_VALUE_END``), so "changeme123" or "$uper-secret" are still caught.
# A backslash ends a value too: it starts the escaped quote of JSON text.
_VALUE_END = r"""(?![^\s"',;\\])"""
_PLACEHOLDER = (
    r"(?:<[^<>\r\n]{0,80}>"  # <your password>
    r"|\$\{[^}\r\n]{0,80}\}"  # ${SECRET}
    # $NAME: an upper-case environment reference. Case-sensitive on purpose,
    # so a lowercase "$uper..." is a value, not a reference.
    r"|(?-i:\$[A-Z_][A-Z0-9_]*)"
    r"|\{\{[^}\r\n]{0,80}\}\}"  # {{ template }}
    r"|\*{3,}"  # ****
    r"|x{4,}"  # xxxx
    r"|changeme|redacted)" + _VALUE_END
)


def _assignment(keywords: str, min_length: int) -> re.Pattern[str]:
    """``keyword = value`` in any common spelling.

    Matches ``password=...``, ``DB_PASSWORD: ...``, ``"api_key": "..."``,
    ``export X_TOKEN='...'`` and a quoted value that contains spaces. The
    keyword has deliberately no ``\\b`` before it: "_" is a word character, so
    ``\\b`` would miss every environment-variable name with a prefix.

    A quote may be escaped by backslashes (``\\*``, one per level of nesting):
    JSON inside a string (tool-call arguments, a tool's output) writes
    ``"password": "..."`` as ``\\"password\\": \\"...\\"``, and
    ``PGPASSWORD="..."`` in a command as ``PGPASSWORD=\\"...\\"``.
    """
    separator = r"""\\*["']?\s{0,20}[:=]\s{0,20}"""
    quoted = rf"""\\*["'](?!{_PLACEHOLDER})[^"'\r\n]{{{min_length},}}["']?"""
    bare = rf"""(?!{_PLACEHOLDER})[^\s"',;]{{{min_length},}}"""
    return re.compile(rf"(?:{keywords}){separator}(?:{quoted}|{bare})", re.IGNORECASE)


_CREDENTIAL_KEYWORDS = (
    r"(?<![a-z])pwd|pass(?:w(?:or)?d|[_-]?phrase)"
    r"|secret[_-]?access[_-]?key|secret[_-]?key|secret"
    r"|api[_-]?key|access[_-]?token|auth[_-]?token"
)

ENTRY_RULES: tuple[Rule, ...] = (
    # Bounded name length (a PEM label is short): see the module docstring.
    Rule(
        "private-key",
        re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY( BLOCK)?-----"),
        whole_text=True,
    ),
    # A fragment that holds only the end of a key (the body of a long PEM is
    # split by every size limit) is caught by its footer.
    Rule(
        "private-key-end",
        re.compile(r"-----END [A-Z0-9 ]{0,40}PRIVATE KEY( BLOCK)?-----"),
        whole_text=True,
    ),
    Rule("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}")),
    Rule("github-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    # OpenAI, Anthropic (sk-ant-...) and most OpenAI-compatible proxies.
    Rule("api-key-sk", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    Rule("aws-access-key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    Rule("slack-token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    Rule("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    # Beacon's own machine and enrollment tokens.
    Rule("beacon-token", re.compile(r"\b(bm|be)_[A-Za-z0-9_-]{20,}")),
    # Other providers' key prefixes. The lookbehind is "not alphanumeric"
    # rather than \b so a prefix after "_" (STRIPE_KEY_sk_live_...) still hits.
    Rule("stripe-key", re.compile(r"(?<![A-Za-z0-9])[sr]k_live_[A-Za-z0-9]{16,}")),
    Rule("google-api-key", re.compile(r"(?<![A-Za-z0-9])AIza[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])")),
    Rule("gitlab-token", re.compile(r"(?<![A-Za-z0-9])glpat-[A-Za-z0-9_-]{20,}")),
    Rule("npm-token", re.compile(r"(?<![A-Za-z0-9])npm_[A-Za-z0-9]{36}(?![A-Za-z0-9])")),
    Rule("huggingface-token", re.compile(r"(?<![A-Za-z0-9])hf_[A-Za-z0-9]{30,}")),
    Rule(
        "sendgrid-key",
        re.compile(r"(?<![A-Za-z0-9])SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"),
    ),
    # password=..., "api_key": "...", DB_PASSWORD=..., AWS_SECRET_ACCESS_KEY=...
    # with a value of 6+ characters that is not an explicit placeholder.
    # Only "pwd" keeps a guard (no letter before it): it is a common substring.
    Rule("credential-assignment", _assignment(_CREDENTIAL_KEYWORDS, 6)),
    # Authorization: Bearer <token> / Basic <base64> (an agent pasting a curl);
    # the quotes may be JSON-escaped, as in ``_assignment``.
    Rule("bearer-header", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}")),
    Rule(
        "authorization-basic",
        re.compile(
            r"(?i)\bauthorization\\*[\"']?\s{0,20}[:=]\s{0,20}\\*[\"']?basic\s+[A-Za-z0-9+/=]{8,}"
        ),
    ),
    # scheme://user:password@host, including an empty user (redis://:pw@host).
    # The scheme length is bounded: "a.a.a.a..." offers a word boundary at
    # every dot, and an unbounded scheme would be rescanned from each.
    Rule(
        "url-credentials",
        re.compile(r"\b[a-z][a-z0-9+.-]{0,30}://[^/\s:@]*:[^/\s@]{3,}@"),
    ),
)

# token: ..., "token" = ..., GITHUB_TOKEN=... with a value of 8+ characters.
# Too common in prose to refuse on entry, but it must not leave Beacon.
TOKEN_ASSIGNMENT = Rule("token-assignment", _assignment(r"(?<![a-z])token", 8))

OUTBOUND_RULES: tuple[Rule, ...] = ENTRY_RULES + (TOKEN_ASSIGNMENT,)


def scan(texts: Iterable[str], rules: Sequence[Rule] = OUTBOUND_RULES) -> Rule | None:
    """The first rule any of ``texts`` matches, or None when clean.

    Defaults to the outbound rules (the stricter set): code that stores
    agent text passes ``ENTRY_RULES`` explicitly.
    """
    for value in texts:
        if not value:
            continue
        for rule in rules:
            if rule.pattern.search(value):
                return rule
    return None


def redact(text: str, rules: Sequence[Rule] = OUTBOUND_RULES) -> str:
    """``text`` with every secret-looking span replaced by ``WITHHELD``.

    A text that matches a ``whole_text`` rule (a private key) is replaced
    entirely: the key body would survive a span replacement.
    """
    spans: list[tuple[int, int]] = []
    for rule in rules:
        if rule.whole_text and rule.pattern.search(text):
            return WITHHELD
        spans.extend(m.span() for m in rule.pattern.finditer(text))
    if not spans:
        return text
    parts = []
    position = 0
    for start, end in sorted(spans):
        if start < position:  # overlaps the previous span: extend it
            position = max(position, end)
            continue
        parts.append(text[position:start])
        parts.append(WITHHELD)
        position = end
    parts.append(text[position:])
    return "".join(parts)


def redact_or_withhold(text: str, rules: Sequence[Rule] = OUTBOUND_RULES) -> str:
    """``redact`` for text that is stored whatever happens (a hook event).

    Telemetry must never be refused, and a text that could not be scanned
    must never be kept as it came: if scanning fails for any reason, the
    whole text is replaced by ``WITHHELD``.
    """
    try:
        return redact(text, rules)
    except Exception:
        # The traceback, never the text: the text is what may hold a secret.
        log.exception("secret scan failed; the text was withheld")
        return WITHHELD
