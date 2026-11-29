"""The digest of the page text Beacon is about to PUT, kept across a crash.

Revision ID: 0014

The KB takes a PUT and can then fail the read-back (a timeout, a crash), so
Beacon may not know that the page it finds next cycle is its own write. The
writer now records the SHA-256 of the text it is about to send, and commits it
before the request; the next cycle recognises a page holding exactly those
bytes as its own instead of reporting an edit outside Beacon. Cleared whenever
a baseline is recorded. Existing rows start with NULL (no attempt pending).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("kb_writes", sa.Column("attempt_sha256", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("kb_writes", "attempt_sha256")
