"""Per-job timeouts, and a table for the worker's heartbeat.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("timeout_seconds", sa.Float(), nullable=True))
    # op.f() marks a name as final, so the naming convention does not prefix
    # it a second time.
    op.create_check_constraint(op.f("ck_jobs_timeout_positive"), "jobs", "timeout_seconds > 0")

    op.create_table(
        "worker_heartbeat",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_worker_heartbeat"),
        sa.CheckConstraint("id = 1", name=op.f("ck_worker_heartbeat_single_row")),
    )
    # The heartbeat used to be a periodic job. Its rows have no handler any
    # more, and carry nothing worth keeping.
    op.execute("DELETE FROM jobs WHERE kind = 'heartbeat'")


def downgrade() -> None:
    op.drop_table("worker_heartbeat")
    op.drop_constraint(op.f("ck_jobs_timeout_positive"), "jobs", type_="check")
    op.drop_column("jobs", "timeout_seconds")
