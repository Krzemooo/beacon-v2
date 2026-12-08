"""Index the tasks by project.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-08

The project page lists a project's tasks and its Knowledge tab counts them per
status (``retrieval/inventory.py``). ``ix_tasks_board`` starts with ``status``,
so neither read could use it: each scanned the whole table. A plain
``CREATE INDEX``: the table is small. The downgrade drops the index; nothing
else changes.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_tasks_project_id", "tasks", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_tasks_project_id", table_name="tasks")
