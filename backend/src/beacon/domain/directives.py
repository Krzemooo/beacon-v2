"""The Board's closed vocabulary for what it may say to a running session.

Here rather than in ``beacon/board`` because the models build the
``directives.kind`` CHECK constraint from these names, and the models must
not import the board. The rules for each kind (its payload, the hooks that
carry it, how it is rendered) live in ``beacon/board/directives.py``.
"""

from enum import StrEnum


class DirectiveKind(StrEnum):
    """Everything the Board may say. Adding a kind means adding its
    validation, its delivery hooks and its rendering, which is the point."""

    # "Here is your work": the task's title, brief and acceptance criteria.
    ASSIGN_TASK = "assign_task"
    # "That work is no longer yours": sent only if the brief was delivered.
    WITHDRAW_TASK = "withdraw_task"
