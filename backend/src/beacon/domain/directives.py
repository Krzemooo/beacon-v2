"""The Board's closed vocabulary for what it may say to a running session.

Here rather than in ``beacon/board`` because the models build the
``directives.kind`` CHECK constraint from these names, and the models must
not import the board. The rules for each kind (its payload, the hooks that
carry it, how it is rendered) live in ``beacon/board/directives.py``.
"""

import re
from datetime import datetime
from enum import StrEnum

# The longest reply the operator may send, in characters. Framed, it stays
# well inside the 10,000-character context budget of every tool Beacon answers.
MAX_MESSAGE_CHARS = 4000

# Every control character but tab and newline: C0, DEL and C1. They carry
# nothing a model needs, and omp shows a reply in its terminal UI, where an
# escape sequence could redraw the screen.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


class DirectiveKind(StrEnum):
    """Everything the Board may say. Adding a kind means adding its
    validation, its delivery hooks and its rendering, which is the point."""

    # "Here is your work": the task's title, brief and acceptance criteria.
    ASSIGN_TASK = "assign_task"
    # "That work is no longer yours": sent only if the brief was delivered.
    WITHDRAW_TASK = "withdraw_task"
    # The operator's reply to a session, typed in the panel. Tied to no task.
    OPERATOR_MESSAGE = "operator_message"


class MessageStatus(StrEnum):
    """Where an operator message is. Derived from its timestamps, never stored."""

    PENDING = "pending"
    DELIVERED = "delivered"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


def message_status(
    *,
    delivered_at: datetime | None,
    cancelled_at: datetime | None,
    expires_at: datetime,
    now: datetime,
) -> MessageStatus:
    """Delivery wins over everything: a delivered message reached the session
    even if it would have expired a moment later."""
    if delivered_at is not None:
        return MessageStatus.DELIVERED
    if cancelled_at is not None:
        return MessageStatus.CANCELLED
    if expires_at <= now:
        return MessageStatus.EXPIRED
    return MessageStatus.PENDING


def clean_message_text(value: str) -> str:
    """The operator's reply as it is stored and sent: line breaks as ``\\n``,
    no other control characters, no surrounding whitespace.

    Invisible characters are removed rather than refused: they usually come
    with text pasted from a terminal, and the operator could not see what to
    fix. NUL is refused, as everywhere else Beacon stores text.

    Raises:
        ValueError: the text holds NUL, or nothing is left after cleaning.
    """
    if "\x00" in value:
        raise ValueError("text must not contain NUL characters")
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = _CONTROL.sub("", value).strip()
    if not value:
        raise ValueError("text must not be blank")
    return value
