"""What a client may send as a ledger entry: closed vocabularies and size caps.

Entries are untrusted agent text. Everything here is about keeping them
small, typed and inert:

* **Closed vocabularies** with ``typing.Literal``: ``Literal["low",
  "medium", "high"]`` is a ``str`` that mypy accepts only as one of those
  exact values, and pydantic rejects anything else with a 422. The database
  repeats every list as a CHECK constraint, so a bug here cannot store a
  value the rest of the code does not expect.
* **Content only.** Provenance (who, which machine, which session, trust,
  seq, time) is stamped by the server from the credential. A body that
  carries ``trust``, ``source`` or ``provenance`` has them ignored, because
  unknown fields are dropped (``extra="ignore"``).
* **Size caps** on every string and list, so one entry can never flood a
  digest, a prompt or the database.
"""

import json
import os
import re
import time
from typing import Annotated, Any, Literal, get_args

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

# Every type the log holds. Clients may send the first seven; `checkpoint`
# is written by the worker and `retraction` by the retract endpoint.
EntryType = Literal[
    "finding",
    "decision",
    "convention",
    "question",
    "answer",
    "status",
    "handoff",
    "checkpoint",
    "retraction",
]
ClientType = Literal["finding", "decision", "convention", "question", "answer", "status", "handoff"]
# get_args() gives a Literal's values back as a tuple.
CLIENT_TYPES: tuple[str, ...] = get_args(ClientType)
DECIDABLE = frozenset(["decision", "convention"])

DecisionStatus = Literal["proposed", "accepted", "rejected", "superseded"]
Visibility = Literal["shared", "lan-only", "private"]
# "human" is a click by the logged-in owner in the panel; "kb" is an edit made in
# the knowledge base, which anything with write access to it can make.
Trust = Literal["human", "reviewed", "agent", "system", "kb"]
Confidence = Literal["low", "medium", "high"]
# Who a digest is rendered for. `cloud`: the prompt leaves the network, so
# only `shared` entries; `lan`: a model inside it, so everything.
Audience = Literal["cloud", "lan"]

MAX_SUMMARY = 200
MAX_SUBJECT = 200
MAX_PART_TEXT = 8_000
MAX_PARTS = 20
MAX_BODY_BYTES = 32_000
MAX_LINKS = 20

# Crockford base32 (no I, L, O, U), 26 characters: 48 bits of milliseconds
# then 80 random bits. Sorts by creation time as plain text.
ULID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ULID = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")
# A path-like key: "api/auth/access-token-ttl".
SUBJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/:@+-]*$")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def new_ulid(now: float | None = None) -> str:
    """A ULID for entries the server writes itself (checkpoints, reviews)."""
    millis = int((time.time() if now is None else now) * 1000)
    value = (millis << 80) | int.from_bytes(os.urandom(10), "big")
    chars = []
    for _ in range(26):
        chars.append(ULID_ALPHABET[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def _ulid(value: str) -> str:
    # Crockford ids are case-insensitive; store one spelling.
    value = value.strip().upper()
    if not ULID.match(value):
        raise ValueError("not a ULID (26 characters of Crockford base32)")
    return value


def _subject(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if not SUBJECT.match(value):
        raise ValueError("subject: letters, digits and . _ / : @ + - only, e.g. api/auth/token-ttl")
    return value


def _summary(value: str) -> str:
    value = value.strip()
    if "\n" in value or "\r" in value:
        raise ValueError("summary must be one line")
    if CONTROL.search(value):
        raise ValueError("summary must not contain control characters")
    if not value:
        raise ValueError("summary must not be empty")
    return value


Ulid = Annotated[str, Field(max_length=40), AfterValidator(_ulid)]
Subject = Annotated[
    str | None, Field(default=None, max_length=MAX_SUBJECT), AfterValidator(_subject)
]
Summary = Annotated[str, Field(min_length=1, max_length=MAX_SUMMARY), AfterValidator(_summary)]


class TextPart(BaseModel):
    kind: Literal["text"]
    text: str = Field(max_length=MAX_PART_TEXT)


class DataPart(BaseModel):
    kind: Literal["data"]
    data: dict[str, Any]


class FilePart(BaseModel):
    """A reference, never content: Beacon does not fetch it."""

    kind: Literal["file"]
    # http(s) only: the panel renders it as a link, and `javascript:` must
    # never become one.
    uri: str = Field(max_length=2_000, pattern=r"^https?://[^\s]+$")
    mediaType: str | None = Field(default=None, max_length=100)  # noqa: N815 (A2A's name)


# A "discriminated union": pydantic looks at `kind` to decide which model a
# part is, instead of trying each in turn.
Part = Annotated[TextPart | DataPart | FilePart, Field(discriminator="kind")]


class GitRef(BaseModel):
    repo: str | None = Field(default=None, max_length=300)
    branch: str | None = Field(default=None, max_length=255)
    commit: str | None = Field(default=None, max_length=64, pattern=r"^[0-9a-fA-F]{4,64}$")


class EntryIn(BaseModel):
    """One entry as a client sends it (REST, MCP, ``beacon-log``)."""

    model_config = ConfigDict(extra="ignore")

    id: Ulid
    type: ClientType
    subject: Subject = None
    # Decisions and conventions only. An agent's is always stored as
    # `proposed`, whatever it says; only a human accepts.
    status: DecisionStatus | None = None
    summary: Summary
    body: list[Part] = Field(default_factory=list, max_length=MAX_PARTS)
    refs: list[Ulid] = Field(default_factory=list, max_length=MAX_LINKS)
    supersedes: list[Ulid] = Field(default_factory=list, max_length=MAX_LINKS)
    derived_from: list[Ulid] = Field(default_factory=list, max_length=MAX_LINKS)
    answers: Ulid | None = None
    confidence: Confidence | None = None
    valid_from: AwareDatetime | None = None
    valid_until: AwareDatetime | None = None
    git: GitRef | None = None
    visibility: Visibility = "shared"
    # The model the client says it runs. Not verifiable, so it is stored
    # and always shown as "client-reported".
    model: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def _rules(self) -> "EntryIn":
        # mode="after": runs on the built model, so it can compare fields.
        if self.type in DECIDABLE and self.subject is None:
            raise ValueError(f"a {self.type} needs a subject (the key it decides)")
        if self.type not in DECIDABLE:
            # A status only means something for decisions and conventions.
            self.status = None
        if self.type == "answer" and self.answers is None:
            raise ValueError("an answer needs `answers`: the id of the question")
        # Postgres refuses NUL in text and jsonb: say 422 here, not 500 there.
        free_text: list[Any] = [self.model, [p.model_dump() for p in self.body]]
        if self.git is not None:
            free_text.append(self.git.model_dump())
        if _contains_nul(free_text):
            raise ValueError("text must not contain a NUL character")
        if len(json.dumps([p.model_dump() for p in self.body])) > MAX_BODY_BYTES:
            raise ValueError(f"body is over {MAX_BODY_BYTES} bytes")
        return self


def _contains_nul(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_contains_nul(k) or _contains_nul(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_contains_nul(item) for item in value)
    return False


def body_json(parts: list[TextPart | DataPart | FilePart]) -> list[dict[str, Any]]:
    # exclude_none: a file part without a mediaType stores no null.
    return [part.model_dump(exclude_none=True) for part in parts]


def entry_texts(entry: EntryIn) -> list[str]:
    """Every string in the entry, for the secret scanner."""
    texts = [entry.summary, entry.subject or "", entry.model or ""]
    for part in entry.body:
        if isinstance(part, TextPart):
            texts.append(part.text)
        elif isinstance(part, DataPart):
            texts.append(json.dumps(part.data))
        else:
            texts.extend([part.uri, part.mediaType or ""])
    if entry.git is not None:
        texts.extend([entry.git.repo or "", entry.git.branch or ""])
    return texts
