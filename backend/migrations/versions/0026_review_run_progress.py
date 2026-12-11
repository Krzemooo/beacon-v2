"""Progress of a model review run.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-10

A model review now reads a pull request one changed file at a time, each file
with the code around it (the whole file, its tests, its usages), one short
worker job per file and a last one for the whole pull request
(docs/github.md#the-review-model). ``units_total`` is how many steps the run
has, once it knows its files; ``units_done`` how many have finished, so the
panel can show "3 of 10". The downgrade drops both columns: progress only.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("review_runs", sa.Column("units_total", sa.Integer(), nullable=True))
    op.add_column(
        "review_runs",
        sa.Column("units_done", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )


def downgrade() -> None:
    op.drop_column("review_runs", "units_done")
    op.drop_column("review_runs", "units_total")
