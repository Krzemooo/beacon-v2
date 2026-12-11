"""The quote behind a model's comment, and what a review run left out.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-11

A comment of the review model is kept only when it quotes code the model was
shown (docs/github.md#the-review-model). ``review_comments.evidence`` keeps that
quote, so the review page can show it under the comment; a draft of the
operator has none. ``review_runs.unverified_count`` is how many comments a run
dropped because their quotes were not in the code, ``repeat_count`` how many
drafts its last step discarded as repeats: the page shows both as numbers
instead of sentences in the summary. The downgrade drops the three columns:
what they hold was only shown, nothing reads it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("review_comments", sa.Column("evidence", sa.Text(), nullable=True))
    for name in ("unverified_count", "repeat_count"):
        op.add_column(
            "review_runs",
            sa.Column(name, sa.Integer(), nullable=False, server_default=sa.text("0")),
        )


def downgrade() -> None:
    op.drop_column("review_runs", "repeat_count")
    op.drop_column("review_runs", "unverified_count")
    op.drop_column("review_comments", "evidence")
