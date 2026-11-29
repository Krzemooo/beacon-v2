"""A ledger trust level for edits made in the knowledge base.

Revision ID: 0012
Revises: 0011

``trust = 'human'`` means a click by the logged-in owner in the panel. A status
change that comes back from the knowledge base was labelled ``human`` too, but
anything with write access to the KB can make that edit, so it gets its own
level, ``kb``. Existing rows keep their trust: the ledger is append-only.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written.
OLD_TRUSTS = ("human", "reviewed", "agent", "system")
NEW_TRUSTS = (*OLD_TRUSTS, "kb")
TABLES = ("ledger", "ephemeral")


def _in(values: Sequence[str]) -> str:
    return "trust IN (" + ", ".join(repr(v) for v in values) + ")"


def _set_trusts(values: Sequence[str]) -> None:
    for table in TABLES:
        # On a partitioned table the constraint is inherited by every partition.
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT ck_{table}_trust")
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT ck_{table}_trust CHECK ({_in(values)})")


def upgrade() -> None:
    _set_trusts(NEW_TRUSTS)


def downgrade() -> None:
    # The tables are append-only (a trigger refuses every UPDATE), so rows that
    # use the new level are rewritten with the trigger out of the way.
    for table in TABLES:
        op.execute(f"DROP TRIGGER {table}_append_only ON {table}")
        op.execute(f"UPDATE {table} SET trust = 'system' WHERE trust = 'kb'")
        op.execute(
            f"""
            CREATE TRIGGER {table}_append_only
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION ledger_append_only()
            """
        )
    _set_trusts(OLD_TRUSTS)
