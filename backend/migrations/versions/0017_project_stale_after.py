"""A staleness threshold per project.

Revision ID: 0017
Revises: 0016
Create Date: 2026-11-30

``projects.stale_after_seconds`` is how long a project's sessions may stay
quiet before the board calls them stale and the lease sweep takes their task
back. NULL means the server default (``BEACON_STALE_AFTER_SECONDS``), so the
upgrade changes nothing for existing projects. A set value lies between one
minute and one week.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written.
MIN_SECONDS = 60
MAX_SECONDS = 7 * 24 * 60 * 60


def upgrade() -> None:
    op.add_column("projects", sa.Column("stale_after_seconds", sa.Integer(), nullable=True))
    op.create_check_constraint(
        op.f("ck_projects_stale_after_range"),
        "projects",
        f"stale_after_seconds BETWEEN {MIN_SECONDS} AND {MAX_SECONDS}",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_projects_stale_after_range"), "projects", type_="check")
    op.drop_column("projects", "stale_after_seconds")
