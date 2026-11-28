"""Embeddings for search_history: the chunks, their vectors, the backlog.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-28

PLAN-008 called this migration 0010. It needs the pgvector extension from
0001. A row is inserted with ``embedding`` NULL (the backlog) and filled by
the worker's ``embed_backlog`` job; ``content_tsv`` is computed by Postgres,
so full-text search works for a row before (or without) its vector.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SOURCE_KINDS = ("transcript_window", "task_result", "chat_summary", "ledger_entry")
DIMENSIONS = 1024
# 'simple': the text mixes Polish and English, so no language's stemmer.
TSV_SQL = "to_tsvector('simple'::regconfig, content)"


def _ts() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.create_table(
        "embeddings",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("source_kind", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("chunk_no", sa.Integer(), nullable=False),
        sa.Column(
            "project_id",
            sa.Text(),
            sa.ForeignKey(
                "projects.project_id",
                ondelete="SET NULL",
                name="fk_embeddings_project_id_projects",
            ),
            nullable=True,
        ),
        sa.Column("session_id", sa.Text(), nullable=True),
        sa.Column("visibility", sa.Text(), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=False),
        sa.Column(
            "content_tsv",
            postgresql.TSVECTOR(),
            sa.Computed(TSV_SQL, persisted=True),
            nullable=True,
        ),
        sa.Column("embedding", Vector(DIMENSIONS), nullable=True),
        sa.Column("embed_model", sa.Text(), nullable=True),
        sa.Column("source_at", _ts(), nullable=False),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("embedded_at", _ts(), nullable=True),
        sa.UniqueConstraint("source_kind", "content_sha256", name="uq_embeddings_source_kind"),
        sa.CheckConstraint(
            _in("source_kind", SOURCE_KINDS), name=op.f("ck_embeddings_source_kind")
        ),
    )
    op.create_index(
        "ix_embeddings_vector",
        "embeddings",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )
    op.create_index("ix_embeddings_tsv", "embeddings", ["content_tsv"], postgresql_using="gin")
    # The backlog: rows still waiting for a vector. Partial, so it stays as
    # small as the backlog itself.
    op.create_index(
        "ix_embeddings_backlog",
        "embeddings",
        ["id"],
        postgresql_where=sa.text("embedding IS NULL"),
    )
    op.create_index("ix_embeddings_source", "embeddings", ["source_kind", "source_id"])

    op.create_table(
        "embed_cursors",
        sa.Column("source_kind", sa.Text(), primary_key=True),
        sa.Column("last_seen_at", _ts(), nullable=False),
        sa.Column("updated_at", _ts(), nullable=False),
        sa.CheckConstraint(
            _in("source_kind", SOURCE_KINDS), name=op.f("ck_embed_cursors_source_kind")
        ),
    )


def downgrade() -> None:
    op.drop_table("embed_cursors")
    op.drop_index("ix_embeddings_source", table_name="embeddings")
    op.drop_index("ix_embeddings_backlog", table_name="embeddings")
    op.drop_index("ix_embeddings_tsv", table_name="embeddings")
    op.drop_index("ix_embeddings_vector", table_name="embeddings")
    op.drop_table("embeddings")
