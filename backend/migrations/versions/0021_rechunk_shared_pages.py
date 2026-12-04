"""Cut the shared KB pages again, into the finer chunks the pack hands over whole.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-04

Until now a shared page was cut into windows of 1,200 characters, and the
knowledge pack clipped each to 650 when it handed it over, so the part of a
chunk that matched could be the part that was dropped. Shared pages are now cut
to 650 (``retrieval/chunk.py``). A page already imported keeps its old chunks
until its text changes, so this marks every page that has shared text as changed
now: ``embed_enqueue`` scans by ``share_updated_at``, replaces the page's chunks
(``replace``) and the backlog embeds the new ones.

Only ``kb_pages`` rows with text are touched, and only one timestamp. Idempotent:
running it again just asks for the same re-cut.

The downgrade has nothing to undo: the old chunk size is not coming back, and a
re-cut of the same text is harmless.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RECHUNK_SQL = "UPDATE kb_pages SET share_updated_at = now() WHERE shared_body IS NOT NULL"


def upgrade() -> None:
    op.execute(RECHUNK_SQL)


def downgrade() -> None:
    pass
