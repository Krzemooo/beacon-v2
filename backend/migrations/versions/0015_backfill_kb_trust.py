"""Relabel the entries that came back from the knowledge base.

Revision ID: 0015
Revises: 0014

Before ``0012`` an ADR status change made in the knowledge base was recorded
with ``trust = 'human'``; since then it is ``trust = 'kb'``. The rows written
earlier keep the old label unless they are relabelled, and a digest would go on
showing them as a human's decision. The entry tables are append-only (a trigger
refuses every UPDATE), so the trigger is dropped around the UPDATE and put back.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("ledger", "ephemeral")
KB_SOURCE = "beacon://kb"


def _relabel(old: str, new: str) -> None:
    for table in TABLES:
        op.execute(f"DROP TRIGGER {table}_append_only ON {table}")
        op.execute(
            f"UPDATE {table} SET trust = '{new}' WHERE source = '{KB_SOURCE}' AND trust = '{old}'"
        )
        op.execute(
            f"""
            CREATE TRIGGER {table}_append_only
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION ledger_append_only()
            """
        )


def upgrade() -> None:
    _relabel("human", "kb")


def downgrade() -> None:
    # What the code before 0012 wrote for these rows.
    _relabel("kb", "human")
