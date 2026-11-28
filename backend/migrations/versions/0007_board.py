"""The Board: tasks, assignments (leases), directives (the outbox) and tool grants.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-28

PLAN-003 called this migration 0005; main already had 0005 and 0006.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written (see 0002).
TASK_STATUSES = (
    "queued",
    "assigned",
    "in_progress",
    "blocked",
    "review",
    "done",
    "failed",
    "cancelled",
)
OUTCOMES = (
    "released",
    "lease_expired",
    "session_ended",
    "undelivered",
    "review",
    "done",
    "failed",
    "cancelled",
)
ACTOR_KINDS = ("human", "machine", "session", "orchestrator", "policy", "agent_conn", "system")


def _ts() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _actor_check(table: str, column: str) -> sa.CheckConstraint:
    # op.f(): the name is final; without it the naming convention would
    # prefix it a second time (the bug 0006 repaired).
    return sa.CheckConstraint(_in(column, ACTOR_KINDS), name=op.f(f"ck_{table}_{column}"))


def upgrade() -> None:
    op.create_table(
        "tasks",
        sa.Column("task_id", sa.Text(), primary_key=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("brief", sa.Text(), nullable=False),
        sa.Column(
            "project_id",
            sa.Text(),
            sa.ForeignKey(
                "projects.project_id", ondelete="SET NULL", name="fk_tasks_project_id_projects"
            ),
            nullable=True,
        ),
        sa.Column("machine", sa.Text(), nullable=True),
        sa.Column(
            "status",
            # Short text plus a CHECK, not a native ENUM (see 0002).
            sa.Enum(
                *TASK_STATUSES,
                name="task_status",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("priority", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "depends_on",
            sa.Text(),
            sa.ForeignKey("tasks.task_id", ondelete="RESTRICT", name="fk_tasks_depends_on_tasks"),
            nullable=True,
        ),
        sa.Column("acceptance", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("3")),
        sa.Column("permitted_tools", postgresql.JSONB(), nullable=True),
        sa.Column("result", sa.Text(), nullable=True),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("updated_at", _ts(), nullable=False),
        sa.Column("created_by_kind", sa.Text(), nullable=False),
        sa.Column("created_by_id", sa.Text(), nullable=False),
        sa.CheckConstraint("max_attempts >= 1", name=op.f("ck_tasks_max_attempts_positive")),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_tasks_attempts_not_negative")),
        _actor_check("tasks", "created_by_kind"),
    )
    op.create_index("ix_tasks_board", "tasks", ["status", sa.text("priority DESC"), "created_at"])

    op.create_table(
        "assignments",
        sa.Column("assignment_id", sa.Text(), primary_key=True),
        sa.Column(
            "task_id",
            sa.Text(),
            sa.ForeignKey("tasks.task_id", ondelete="CASCADE", name="fk_assignments_task_id_tasks"),
            nullable=False,
        ),
        sa.Column(
            "session_id",
            sa.Text(),
            sa.ForeignKey(
                "sessions.session_id",
                ondelete="CASCADE",
                name="fk_assignments_session_id_sessions",
            ),
            nullable=False,
        ),
        sa.Column("machine", sa.Text(), nullable=False),
        sa.Column("claimed_at", _ts(), nullable=False),
        sa.Column("delivered_at", _ts(), nullable=True),
        sa.Column("released_at", _ts(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.CheckConstraint(_in("outcome", OUTCOMES), name=op.f("ck_assignments_outcome")),
    )
    op.create_index("ix_assignments_task_id", "assignments", ["task_id"])
    # One live lease per task (from v1) and, new in v2, one live task per
    # session. Partial unique indexes: they cover only unreleased rows.
    op.create_index(
        "uq_assignments_live_task",
        "assignments",
        ["task_id"],
        unique=True,
        postgresql_where=sa.text("released_at IS NULL"),
    )
    op.create_index(
        "uq_assignments_live_session",
        "assignments",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("released_at IS NULL"),
    )

    op.create_table(
        "directives",
        sa.Column("directive_id", sa.Text(), primary_key=True),
        sa.Column(
            "session_id",
            sa.Text(),
            sa.ForeignKey(
                "sessions.session_id", ondelete="CASCADE", name="fk_directives_session_id_sessions"
            ),
            nullable=False,
        ),
        sa.Column(
            "task_id",
            sa.Text(),
            sa.ForeignKey("tasks.task_id", ondelete="CASCADE", name="fk_directives_task_id_tasks"),
            nullable=True,
        ),
        sa.Column(
            "assignment_id",
            sa.Text(),
            sa.ForeignKey(
                "assignments.assignment_id",
                ondelete="CASCADE",
                name="fk_directives_assignment_id_assignments",
            ),
            nullable=True,
        ),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("created_by_kind", sa.Text(), nullable=False),
        sa.Column("created_by_id", sa.Text(), nullable=False),
        sa.Column("expires_at", _ts(), nullable=False),
        sa.Column("delivered_at", _ts(), nullable=True),
        sa.Column("delivered_event_id", sa.Text(), nullable=True),
        sa.Column("cancelled_at", _ts(), nullable=True),
        sa.UniqueConstraint("delivered_event_id", name="uq_directives_delivered_event_id"),
        sa.CheckConstraint(
            "kind IN ('assign_task', 'withdraw_task')", name=op.f("ck_directives_kind")
        ),
        _actor_check("directives", "created_by_kind"),
    )
    op.create_index(
        "ix_directives_pending",
        "directives",
        ["session_id", "created_at"],
        postgresql_where=sa.text("delivered_at IS NULL AND cancelled_at IS NULL"),
    )
    op.create_index("ix_directives_task_id", "directives", ["task_id"])

    op.create_table(
        "tool_grants",
        sa.Column("grant_id", sa.Text(), primary_key=True),
        sa.Column(
            "assignment_id",
            sa.Text(),
            sa.ForeignKey(
                "assignments.assignment_id",
                ondelete="CASCADE",
                name="fk_tool_grants_assignment_id_assignments",
            ),
            nullable=False,
        ),
        sa.Column("tool", sa.Text(), nullable=False),
        sa.Column("granted_at", _ts(), nullable=False),
        sa.Column("expires_at", _ts(), nullable=False),
        sa.Column("granted_by_kind", sa.Text(), nullable=False),
        sa.Column("granted_by_id", sa.Text(), nullable=False),
        sa.Column("revoked_at", _ts(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "reason IN ('assignment', 'answer_permission')", name=op.f("ck_tool_grants_reason")
        ),
        sa.CheckConstraint(
            "expires_at > granted_at", name=op.f("ck_tool_grants_expires_after_granted")
        ),
        _actor_check("tool_grants", "granted_by_kind"),
    )
    op.create_index(
        "ix_tool_grants_live",
        "tool_grants",
        ["assignment_id", "tool"],
        postgresql_where=sa.text("revoked_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_tool_grants_live", table_name="tool_grants")
    op.drop_table("tool_grants")
    op.drop_index("ix_directives_task_id", table_name="directives")
    op.drop_index("ix_directives_pending", table_name="directives")
    op.drop_table("directives")
    op.drop_index("uq_assignments_live_session", table_name="assignments")
    op.drop_index("uq_assignments_live_task", table_name="assignments")
    op.drop_index("ix_assignments_task_id", table_name="assignments")
    op.drop_table("assignments")
    op.drop_index("ix_tasks_board", table_name="tasks")
    op.drop_table("tasks")
