"""Foundations for v2.0: projects, hook outputs, the audit log and background jobs.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-25

Everything package 1 needs ships in this one migration, so no later change
has to edit a migration that is already merged.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written (see 0002).
ACTOR_KINDS = ("human", "machine", "session", "orchestrator", "policy", "agent_conn", "system")
OUTCOMES = ("ok", "denied", "error")


def _ts() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def _in(column: str, values: tuple[str, ...]) -> sa.TextClause:
    quoted = ", ".join(f"'{v}'" for v in values)
    return sa.text(f"{column} IN ({quoted})")


def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column("project_id", sa.Text(), primary_key=True),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kb_path", sa.Text(), nullable=True),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("archived_at", _ts(), nullable=True),
        sa.UniqueConstraint("slug", name="uq_projects_slug"),
        sa.CheckConstraint("slug ~ '^[a-z0-9][a-z0-9-]{0,62}$'", name="ck_projects_slug_format"),
    )

    # One row per repository. The normalised remote is the primary key, so a
    # repository can belong to at most one project.
    op.create_table(
        "project_repos",
        sa.Column("remote_url_normalized", sa.Text(), primary_key=True),
        sa.Column(
            "project_id",
            sa.Text(),
            sa.ForeignKey("projects.project_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("added_at", _ts(), nullable=False),
    )
    op.create_index("ix_project_repos_project_id", "project_repos", ["project_id"])

    op.add_column(
        "sessions",
        sa.Column(
            "project_id",
            sa.Text(),
            sa.ForeignKey(
                "projects.project_id",
                ondelete="SET NULL",
                name="fk_sessions_project_id_projects",
            ),
            nullable=True,
        ),
    )
    op.add_column("sessions", sa.Column("git_remote", sa.Text(), nullable=True))
    op.add_column("sessions", sa.Column("git_branch", sa.Text(), nullable=True))
    op.add_column("sessions", sa.Column("git_head", sa.Text(), nullable=True))
    op.create_index("ix_sessions_project_id", "sessions", ["project_id"])
    # Serves the "unassigned repos" list: only sessions without a project.
    op.create_index(
        "ix_sessions_unassigned_remote",
        "sessions",
        ["git_remote"],
        postgresql_where=sa.text("project_id IS NULL"),
    )

    op.create_table(
        "hook_outputs",
        sa.Column(
            "event_id",
            sa.Text(),
            sa.ForeignKey("events.event_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        # The exact response bytes; NULL means "answered 204".
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("created_at", _ts(), nullable=False),
    )
    op.create_index("ix_hook_outputs_created_at", "hook_outputs", ["created_at"])

    op.create_table(
        "audit",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("at", _ts(), nullable=False),
        sa.Column("actor_kind", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("target", sa.Text(), nullable=True),
        sa.Column("payload_digest", sa.Text(), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.CheckConstraint(_in("actor_kind", ACTOR_KINDS), name="ck_audit_actor_kind"),
        sa.CheckConstraint(_in("outcome", OUTCOMES), name="ck_audit_outcome"),
    )
    op.create_index("ix_audit_at", "audit", ["at"])
    op.create_index("ix_audit_target", "audit", ["target"])
    # Append-only, enforced by the database rather than by convention: any
    # UPDATE or DELETE raises. Triggers are not part of SQLAlchemy's
    # metadata, so they are raw SQL here and invisible to the drift test.
    op.execute(
        """
        CREATE FUNCTION audit_append_only() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit is append-only';
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_append_only
        BEFORE UPDATE OR DELETE ON audit
        FOR EACH ROW EXECUTE FUNCTION audit_append_only()
        """
    )

    op.create_table(
        "jobs",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("dedupe_key", sa.Text(), nullable=True),
        sa.Column("run_after", _ts(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("5")),
        sa.Column("locked_until", _ts(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("finished_at", _ts(), nullable=True),
        sa.Column("failed_at", _ts(), nullable=True),
        sa.UniqueConstraint("dedupe_key", name="uq_jobs_dedupe_key"),
    )
    # Only open jobs are ever looked up by due time.
    op.create_index(
        "ix_jobs_due",
        "jobs",
        ["run_after"],
        postgresql_where=sa.text("finished_at IS NULL AND failed_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_due", table_name="jobs")
    op.drop_table("jobs")

    op.execute("DROP TRIGGER audit_append_only ON audit")
    op.execute("DROP FUNCTION audit_append_only()")
    op.drop_index("ix_audit_target", table_name="audit")
    op.drop_index("ix_audit_at", table_name="audit")
    op.drop_table("audit")

    op.drop_index("ix_hook_outputs_created_at", table_name="hook_outputs")
    op.drop_table("hook_outputs")

    op.drop_index("ix_sessions_unassigned_remote", table_name="sessions")
    op.drop_index("ix_sessions_project_id", table_name="sessions")
    op.drop_constraint("fk_sessions_project_id_projects", "sessions", type_="foreignkey")
    op.drop_column("sessions", "git_head")
    op.drop_column("sessions", "git_branch")
    op.drop_column("sessions", "git_remote")
    op.drop_column("sessions", "project_id")

    op.drop_index("ix_project_repos_project_id", table_name="project_repos")
    op.drop_table("project_repos")
    op.drop_table("projects")
