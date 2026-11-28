"""The knowledge-base link: page index, Beacon-owned pages, ADR requests.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-28

PLAN-007 called this migration 0007; the Board (0007) and the ledger (0008)
came first. Also: a partial unique index on ``projects.kb_path`` (two
projects never share a KB space) and ``refused`` as an audit outcome (a KB
write the guard declined).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written.
PAGE_KINDS = ("adr", "canonical", "other")
WRITE_KINDS = ("digest", "daily_log")
WRITE_STATES = ("ok", "conflict", "detached", "frozen", "error")
ADR_STATES = ("pending", "created", "failed")


def _ts() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _project_fk(table: str, ondelete: str) -> sa.ForeignKey:
    return sa.ForeignKey(
        "projects.project_id", ondelete=ondelete, name=f"fk_{table}_project_id_projects"
    )


def upgrade() -> None:
    op.create_table(
        "kb_pages",
        sa.Column("path", sa.Text(), primary_key=True),
        sa.Column("project_id", sa.Text(), _project_fk("kb_pages", "SET NULL"), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("front_matter", postgresql.JSONB(), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False, server_default=sa.text("'other'")),
        sa.Column("adr_number", sa.Integer(), nullable=True),
        sa.Column("status", sa.Text(), nullable=True),
        sa.Column("last_modified", sa.BigInteger(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("content_sha256", sa.Text(), nullable=True),
        sa.Column("seen_at", _ts(), nullable=False),
        sa.Column("deleted_at", _ts(), nullable=True),
        sa.CheckConstraint(_in("kind", PAGE_KINDS), name=op.f("ck_kb_pages_kind")),
    )
    op.create_index("ix_kb_pages_project_kind", "kb_pages", ["project_id", "kind"])
    op.create_index("ix_kb_pages_project_adr", "kb_pages", ["project_id", "adr_number"])

    op.create_table(
        "kb_writes",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), _project_fk("kb_writes", "CASCADE"), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("day", sa.Date(), nullable=True),
        sa.Column("recorded_last_modified", sa.BigInteger(), nullable=True),
        sa.Column("content_sha256", sa.Text(), nullable=True),
        sa.Column("written_at", _ts(), nullable=True),
        sa.Column("state", sa.Text(), nullable=False, server_default=sa.text("'ok'")),
        sa.Column("conflict_at", _ts(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("withheld_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.UniqueConstraint("path", name="uq_kb_writes_path"),
        sa.CheckConstraint(_in("kind", WRITE_KINDS), name=op.f("ck_kb_writes_kind")),
        sa.CheckConstraint(_in("state", WRITE_STATES), name=op.f("ck_kb_writes_state")),
    )
    op.create_index("ix_kb_writes_project_id", "kb_writes", ["project_id"])

    op.create_table(
        "kb_adr_requests",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "project_id", sa.Text(), _project_fk("kb_adr_requests", "CASCADE"), nullable=False
        ),
        sa.Column("ledger_seq", sa.BigInteger(), nullable=False),
        sa.Column("entry_id", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("adr_number", sa.Integer(), nullable=True),
        sa.Column("kb_ref", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("done_at", _ts(), nullable=True),
        sa.UniqueConstraint("project_id", "ledger_seq", name="uq_kb_adr_requests_project_id"),
        sa.CheckConstraint(_in("state", ADR_STATES), name=op.f("ck_kb_adr_requests_state")),
    )

    op.create_table(
        "kb_sync_state",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("last_poll_at", _ts(), nullable=True),
        sa.Column("last_ok_at", _ts(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("pages_total", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("pages_indexed", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.CheckConstraint("id = 1", name=op.f("ck_kb_sync_state_single_row")),
    )

    # A partial index: the uniqueness applies only to rows with a path, and
    # Postgres can use it for "WHERE kb_path IS NOT NULL" lookups.
    op.create_index(
        "projects_kb_path_uq",
        "projects",
        ["kb_path"],
        unique=True,
        postgresql_where=sa.text("kb_path IS NOT NULL"),
    )

    op.drop_constraint(op.f("ck_audit_outcome"), "audit", type_="check")
    op.create_check_constraint(
        op.f("ck_audit_outcome"), "audit", "outcome IN ('ok', 'denied', 'error', 'refused')"
    )


def downgrade() -> None:
    # A refused row cannot satisfy the old rule. The audit log is
    # append-only (a trigger refuses UPDATE), so the old CHECK comes back
    # NOT VALID: it holds for new rows, the history stays as it was.
    op.drop_constraint(op.f("ck_audit_outcome"), "audit", type_="check")
    op.execute(
        "ALTER TABLE audit ADD CONSTRAINT ck_audit_outcome "
        "CHECK (outcome IN ('ok', 'denied', 'error')) NOT VALID"
    )
    op.drop_index("projects_kb_path_uq", table_name="projects")
    op.drop_table("kb_sync_state")
    op.drop_table("kb_adr_requests")
    op.drop_index("ix_kb_writes_project_id", table_name="kb_writes")
    op.drop_table("kb_writes")
    op.drop_index("ix_kb_pages_project_adr", table_name="kb_pages")
    op.drop_index("ix_kb_pages_project_kind", table_name="kb_pages")
    op.drop_table("kb_pages")
