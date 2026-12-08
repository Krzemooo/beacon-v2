"""Index the embeddings by project and kind.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-08

The project page's Knowledge tab counts a project's chunks per kind and lists
them (``retrieval/memory_view.py``). Without this index each of those reads
every row of ``embeddings``; with it they read the project's rows only. It also
serves the count of chunks of no project (``project_id IS NULL``): a b-tree
indexes NULLs.

A plain ``CREATE INDEX``: it locks writes to ``embeddings`` while it builds,
which the embed worker waits out (the table is a derived backlog, rebuilt from
its sources). The downgrade drops the index; nothing else changes.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_embeddings_project_kind", "embeddings", ["project_id", "source_kind"])


def downgrade() -> None:
    op.drop_index("ix_embeddings_project_kind", table_name="embeddings")
