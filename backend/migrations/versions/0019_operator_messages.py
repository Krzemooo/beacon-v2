"""A third directive kind: the operator's reply to a session.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-03

``operator_message`` is text the human typed in the panel as a reply to one
session; it reaches the session through the answer to one of its hooks, like
a task brief. It belongs to no task, so ``task_id`` and ``assignment_id``
stay NULL (both columns already allow it).

The upgrade swaps the ``kind`` CHECK and adds an index for the panel's list
of a session's messages (newest first). Both only read ``directives``, a
small table; nothing is rewritten.

**The downgrade deletes every ``operator_message`` row**, delivered or not:
the old CHECK cannot hold them and the code before 0019 has no notion of a
message. A delivered message has already reached its session (the stored
hook answer in ``hook_outputs`` keeps what was sent); one still pending is
lost, as it would be after its TTL anyway.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written.
OLD_KINDS = ("assign_task", "withdraw_task")
NEW_KINDS = (*OLD_KINDS, "operator_message")


def _set_kinds(values: Sequence[str]) -> None:
    allowed = ", ".join(repr(v) for v in values)
    op.execute("ALTER TABLE directives DROP CONSTRAINT ck_directives_kind")
    op.execute(
        f"ALTER TABLE directives ADD CONSTRAINT ck_directives_kind CHECK (kind IN ({allowed}))"
    )


def upgrade() -> None:
    _set_kinds(NEW_KINDS)
    op.create_index(
        "ix_directives_session_id_created_at", "directives", ["session_id", "created_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_directives_session_id_created_at", table_name="directives")
    op.execute("DELETE FROM directives WHERE kind = 'operator_message'")
    _set_kinds(OLD_KINDS)
