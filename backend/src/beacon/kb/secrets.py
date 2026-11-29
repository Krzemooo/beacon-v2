"""The secret scan for text Beacon writes into the KB.

The KB is readable by anything on the network without a login, and its
history is kept in a git autocommit: a secret written there is as good as
published. Ledger entries were already scanned on the way in
(``beacon.ledger.secrets``), but rules improve over time and the ledger may
hold entries from before a rule existed, so every export is scanned again:

* **per entry first**: an entry that matches is left out of the page and
  counted (the panel shows "N entries withheld (possible secret)");
* **the whole page last**, as a backstop: a hit refuses the write.

The rules are the ledger's plus one that only matters for text leaving
Beacon (a ``token=`` assignment: too common in prose to refuse on entry).
"""

import re
from collections.abc import Iterable

from beacon.ledger.secrets import RULES as LEDGER_RULES
from beacon.ledger.secrets import Rule

EXTRA_RULES: tuple[Rule, ...] = (
    # token: ..., "token" = ..., GITHUB_TOKEN=... with a value of 8+ characters
    # that is not a placeholder (<...>, ${...}). No \b: see the ledger's
    # credential-assignment rule ("_" is a word character).
    Rule(
        "token-assignment",
        re.compile(r"(?i)(?<![a-z])token[\"']?\s*[:=]\s*[\"']?(?![<$*{])[^\s\"',;]{8,}"),
    ),
)
RULES: tuple[Rule, ...] = LEDGER_RULES + EXTRA_RULES


def scan(texts: Iterable[str]) -> Rule | None:
    """The first rule any of ``texts`` matches, or None when clean."""
    for value in texts:
        if not value:
            continue
        for rule in RULES:
            if rule.pattern.search(value):
                return rule
    return None
