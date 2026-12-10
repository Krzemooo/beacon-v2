"""Task branches, pull requests and their code review.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-10

Every task of a project with a repository now works on its own branch
(``beacon/<task_id>``) cut from a base branch the operator names, and ends in a
pull request that Beacon's GitHub App finds (or opens) and links to the task
(docs/github.md). The operator reviews it on the task's review page: line
comments are drafts in Beacon (``review_comments``) until they are submitted
to GitHub as one review (``code_reviews``); a review model may suggest drafts
(``review_runs``). ``projects.review_guidelines`` is what that model checks
against.

All new columns are nullable, so tasks created before keep working without a
branch. The downgrade drops the three tables and the new columns, and with
them every review draft, submitted-review record and model run: data this
migration's feature created, nothing older.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written.
PR_STATES = ("open", "closed", "merged")
RUN_STATUSES = ("queued", "running", "done", "failed")
EVENTS = ("COMMENT", "REQUEST_CHANGES", "APPROVE")
REVIEW_STATES = ("pending", "submitted", "failed")
SIDES = ("LEFT", "RIGHT")
AUTHORS = ("human", "reviewer_model")
COMMENT_STATES = ("draft", "submitted", "discarded")
ACTOR_KINDS = ("human", "machine", "session", "orchestrator", "policy", "agent_conn", "system")

TASK_COLUMNS = (
    ("repo", sa.Text()),
    ("base_branch", sa.Text()),
    ("work_branch", sa.Text()),
    ("pr_number", sa.Integer()),
    ("pr_url", sa.Text()),
    ("pr_state", sa.Text()),
    ("pr_head_sha", sa.Text()),
    ("pr_checked_at", sa.DateTime(timezone=True)),
)


def _ts() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _task_fk(table: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "task_id",
        sa.Text(),
        sa.ForeignKey("tasks.task_id", ondelete="CASCADE", name=f"fk_{table}_task_id_tasks"),
        nullable=False,
    )


def upgrade() -> None:
    op.add_column("projects", sa.Column("review_guidelines", sa.Text(), nullable=True))

    for name, type_ in TASK_COLUMNS:
        op.add_column("tasks", sa.Column(name, type_, nullable=True))
    op.create_check_constraint(
        op.f("ck_tasks_branch_fields_together"),
        "tasks",
        "(repo IS NULL AND base_branch IS NULL AND work_branch IS NULL)"
        " OR (repo IS NOT NULL AND base_branch IS NOT NULL AND work_branch IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_tasks_pr_state"), "tasks", "pr_state IS NULL OR " + _in("pr_state", PR_STATES)
    )
    op.create_index(
        "ix_tasks_pr_sync",
        "tasks",
        ["pr_checked_at"],
        postgresql_where=sa.text("work_branch IS NOT NULL"),
    )

    op.create_table(
        "review_runs",
        sa.Column("run_id", sa.Text(), primary_key=True),
        _task_fk("review_runs"),
        sa.Column("pr_number", sa.Integer(), nullable=False),
        sa.Column("commit_sha", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("comment_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("started_at", _ts(), nullable=True),
        sa.Column("finished_at", _ts(), nullable=True),
        sa.CheckConstraint(_in("status", RUN_STATUSES), name=op.f("ck_review_runs_status")),
    )
    op.create_index("ix_review_runs_task_created", "review_runs", ["task_id", "created_at"])

    op.create_table(
        "code_reviews",
        sa.Column("review_id", sa.Text(), primary_key=True),
        _task_fk("code_reviews"),
        sa.Column("pr_number", sa.Integer(), nullable=False),
        sa.Column("commit_sha", sa.Text(), nullable=False),
        sa.Column("event", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("github_review_id", sa.BigInteger(), nullable=True),
        sa.Column("github_url", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("actor_kind", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("submitted_at", _ts(), nullable=True),
        sa.CheckConstraint(_in("event", EVENTS), name=op.f("ck_code_reviews_event")),
        sa.CheckConstraint(_in("state", REVIEW_STATES), name=op.f("ck_code_reviews_state")),
        sa.CheckConstraint(_in("actor_kind", ACTOR_KINDS), name=op.f("ck_code_reviews_actor_kind")),
    )
    op.create_index("ix_code_reviews_task_created", "code_reviews", ["task_id", "created_at"])
    op.create_index(
        "uq_code_reviews_one_pending",
        "code_reviews",
        ["task_id"],
        unique=True,
        postgresql_where=sa.text("state = 'pending'"),
    )

    op.create_table(
        "review_comments",
        sa.Column("comment_id", sa.Text(), primary_key=True),
        _task_fk("review_comments"),
        sa.Column("pr_number", sa.Integer(), nullable=False),
        sa.Column("commit_sha", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("line", sa.Integer(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("author_kind", sa.Text(), nullable=False),
        sa.Column(
            "run_id",
            sa.Text(),
            sa.ForeignKey(
                "review_runs.run_id",
                ondelete="SET NULL",
                name="fk_review_comments_run_id_review_runs",
            ),
            nullable=True,
        ),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column(
            "review_id",
            sa.Text(),
            sa.ForeignKey(
                "code_reviews.review_id",
                ondelete="SET NULL",
                name="fk_review_comments_review_id_code_reviews",
            ),
            nullable=True,
        ),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("updated_at", _ts(), nullable=False),
        sa.Column("submitted_at", _ts(), nullable=True),
        sa.CheckConstraint("line >= 1", name=op.f("ck_review_comments_line_positive")),
        sa.CheckConstraint(_in("side", SIDES), name=op.f("ck_review_comments_side")),
        sa.CheckConstraint(
            _in("author_kind", AUTHORS), name=op.f("ck_review_comments_author_kind")
        ),
        sa.CheckConstraint(_in("state", COMMENT_STATES), name=op.f("ck_review_comments_state")),
    )
    op.create_index("ix_review_comments_task_state", "review_comments", ["task_id", "state"])


def downgrade() -> None:
    op.drop_index("ix_review_comments_task_state", table_name="review_comments")
    op.drop_table("review_comments")
    op.drop_index("uq_code_reviews_one_pending", table_name="code_reviews")
    op.drop_index("ix_code_reviews_task_created", table_name="code_reviews")
    op.drop_table("code_reviews")
    op.drop_index("ix_review_runs_task_created", table_name="review_runs")
    op.drop_table("review_runs")
    op.drop_index("ix_tasks_pr_sync", table_name="tasks")
    op.drop_constraint(op.f("ck_tasks_pr_state"), "tasks", type_="check")
    op.drop_constraint(op.f("ck_tasks_branch_fields_together"), "tasks", type_="check")
    for name, _ in reversed(TASK_COLUMNS):
        op.drop_column("tasks", name)
    op.drop_column("projects", "review_guidelines")
