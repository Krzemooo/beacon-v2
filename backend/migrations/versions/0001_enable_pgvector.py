"""Enable the pgvector extension.

Revision ID: 0001
Revises:
Create Date: 2026-11-21

Beacon stores embeddings for retrieval (RAG) in Postgres. The extension must
exist before any table declares a ``vector`` column, so it is the very first
migration. The ``pgvector/pgvector`` image ships the extension; on a plain
Postgres image this migration fails, which is the intended signal.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")


def downgrade() -> None:
    op.execute("DROP EXTENSION IF EXISTS vector")
