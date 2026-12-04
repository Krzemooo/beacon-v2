"""KB pages shared with agents: the kept text and a ``kb_page`` embedding kind.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-04

A page of a linked project's KB space that its owner marks
``visibility: shared`` keeps its text in ``kb_pages.shared_body`` (cut to
8,000 characters, never a page with a credential in it, never a decision
that is not accepted). ``share_updated_at`` is when that text last changed,
including when it was cleared: ``embed_enqueue`` scans by it, so a page that
stops being shared has its chunks removed. Every other page's text is still
never kept.

The embeddings' ``source_kind`` CHECK (on ``embeddings`` and on
``embed_cursors``) gains ``kb_page``. Only reads small tables; nothing is
rewritten.

**The downgrade deletes every ``kb_page`` embedding and its cursor** (the old
CHECK cannot hold them) and drops the two columns, so the kept text is lost;
the poller keeps it again on the next change of each page.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written.
OLD_KINDS = ("transcript_window", "task_result", "chat_summary", "ledger_entry")
NEW_KINDS = (*OLD_KINDS, "kb_page")
TABLES = ("embeddings", "embed_cursors")


def _set_kinds(values: Sequence[str]) -> None:
    allowed = ", ".join(repr(v) for v in values)
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT ck_{table}_source_kind")
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT ck_{table}_source_kind "
            f"CHECK (source_kind IN ({allowed}))"
        )


def upgrade() -> None:
    op.add_column("kb_pages", sa.Column("shared_body", sa.Text(), nullable=True))
    op.add_column(
        "kb_pages", sa.Column("share_updated_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index(
        "ix_kb_pages_share_updated",
        "kb_pages",
        ["share_updated_at"],
        postgresql_where=sa.text("share_updated_at IS NOT NULL"),
    )
    _set_kinds(NEW_KINDS)


def downgrade() -> None:
    op.execute("DELETE FROM embeddings WHERE source_kind = 'kb_page'")
    op.execute("DELETE FROM embed_cursors WHERE source_kind = 'kb_page'")
    _set_kinds(OLD_KINDS)
    op.drop_index("ix_kb_pages_share_updated", table_name="kb_pages")
    op.drop_column("kb_pages", "share_updated_at")
    op.drop_column("kb_pages", "shared_body")
