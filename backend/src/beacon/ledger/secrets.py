"""A secret scanner for text agents want Beacon to keep.

Every ledger entry is scanned before it is stored, and refused (422, naming
the rule) if anything looks like a credential: a stored secret would be
copied into every later digest, prompt and knowledge-base export. Refusing
beats redacting here: the agent learns what it did and can re-phrase, and
Beacon never holds the value at all, not even in a rejected row.

The rules are deliberately broad (a false positive costs one re-phrased
line). The KB link (PLAN-007) reuses ``scan``.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    name: str
    pattern: re.Pattern[str]


RULES: tuple[Rule, ...] = (
    Rule("private-key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----")),
    Rule("github-token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}")),
    Rule("github-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}")),
    # OpenAI, Anthropic (sk-ant-...) and most OpenAI-compatible proxies.
    Rule("api-key-sk", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
    Rule("aws-access-key", re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b")),
    Rule("slack-token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    Rule("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    # Beacon's own machine and enrollment tokens.
    Rule("beacon-token", re.compile(r"\b(bm|be)_[A-Za-z0-9_-]{20,}")),
    # password=..., "api_key": "...", DB_PASSWORD=..., AWS_SECRET_ACCESS_KEY=...
    # (a value of 6+ characters that is not obviously a placeholder like <...>
    # or ${...}). There is deliberately no \b before the keyword: "_" is a word
    # character, so \b would miss every environment-variable name that has a
    # prefix. Only the short "pwd" keeps a guard (no letter before it).
    Rule(
        "credential-assignment",
        re.compile(
            r"(?i)(?:(?<![a-z])pwd|passw(?:or)?d|secret[_-]?access[_-]?key|secret[_-]?key|secret"
            r"|api[_-]?key|access[_-]?token|auth[_-]?token)"
            r"[\"']?\s*[:=]\s*[\"']?(?![<$*{])[^\s\"',;]{6,}"
        ),
    ),
    # Authorization: Bearer <token> / Basic <base64> (an agent pasting a curl).
    Rule("bearer-header", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}")),
    Rule(
        "authorization-basic",
        re.compile(r"(?i)\bauthorization[\"']?\s*[:=]\s*[\"']?basic\s+[A-Za-z0-9+/=]{8,}"),
    ),
    Rule("url-credentials", re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]{3,}@")),
)


def scan(texts: Iterable[str]) -> Rule | None:
    """The first rule any of ``texts`` matches, or None when clean."""
    for value in texts:
        if not value:
            continue
        for rule in RULES:
            if rule.pattern.search(value):
                return rule
    return None
