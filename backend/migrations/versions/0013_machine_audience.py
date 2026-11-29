"""The ledger audience of a machine, decided when it is enrolled.

Revision ID: 0013
Revises: 0012

A session used to read the ``lan`` audience (``lan-only`` and ``private``
entries) when its own ``tool`` field was listed in BEACON_LEDGER_LAN_TOOLS, but
a session reports its tool about itself. The operator now chooses the audience
per machine. Existing machines and invitations become ``cloud`` (the narrower
audience, so nothing is exposed by the upgrade); set ``lan`` for a machine that
runs a local model in the panel's machine list.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written.
AUDIENCES = ("cloud", "lan")
TABLES = ("machines", "enrollments")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(
            table, sa.Column("audience", sa.Text(), nullable=False, server_default="cloud")
        )
        op.create_check_constraint(
            op.f(f"ck_{table}_audience"),
            table,
            "audience IN (" + ", ".join(repr(a) for a in AUDIENCES) + ")",
        )


def downgrade() -> None:
    for table in TABLES:
        op.drop_constraint(op.f(f"ck_{table}_audience"), table, type_="check")
        op.drop_column(table, "audience")
