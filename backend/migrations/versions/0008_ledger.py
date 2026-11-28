"""The agent ledger: partitioned append-only log, compacted view, cursors.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-28

PLAN-006 called this migration 0006; the Board's 0007 came first.

Only the *parent* tables are created here. Their children are data, not
schema: one ``ledger_p_<n>`` / ``ledger_current_p_<n>`` pair per project and
one ``ephemeral_d_<yyyymmdd>`` per day, created and dropped by
``beacon/ledger/partitions.py``. ``downgrade()`` drops the parents, which
takes every child with it.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written.
TYPES = (
    "finding",
    "decision",
    "convention",
    "question",
    "answer",
    "status",
    "handoff",
    "checkpoint",
    "retraction",
)
STATUSES = ("proposed", "accepted", "rejected", "superseded")
VISIBILITIES = ("shared", "lan-only", "private")
TRUSTS = ("human", "reviewed", "agent", "system")
CONFIDENCES = ("low", "medium", "high")
ACTOR_KINDS = ("human", "machine", "session", "orchestrator", "policy", "agent_conn", "system")

SEARCH_EXPR = (
    "to_tsvector('simple'::regconfig, summary || ' ' || "
    "coalesce(jsonb_path_query_array(body, '$[*].text')::text, ''))"
)


# Decisions and conventions carry a subject and an ADR-style status; every
# other type has no status.
STATUS_RULE = (
    "CASE WHEN type IN ('decision', 'convention') "
    "THEN status IS NOT NULL AND subject IS NOT NULL ELSE status IS NULL END"
)


def _ts() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


def _entry_columns() -> list[sa.Column[object]]:
    """The columns ``ledger`` and ``ephemeral`` share (a fresh copy each call:
    a Column object can belong to one table only)."""
    return [
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column(
            "body", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column(
            "refs",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "supersedes",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("answers", sa.Text(), nullable=True),
        sa.Column(
            "derived_from",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("covers_until_seq", sa.BigInteger(), nullable=True),
        sa.Column("confidence", sa.Text(), nullable=True),
        sa.Column("valid_from", _ts(), nullable=True),
        sa.Column("valid_until", _ts(), nullable=True),
        sa.Column("git_repo", sa.Text(), nullable=True),
        sa.Column("git_branch", sa.Text(), nullable=True),
        sa.Column("git_commit", sa.Text(), nullable=True),
        sa.Column("visibility", sa.Text(), nullable=False),
        sa.Column("trust", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("actor_kind", sa.Text(), nullable=False),
        sa.Column("machine_id", sa.Text(), nullable=True),
        sa.Column("machine", sa.Text(), nullable=True),
        sa.Column("session_id", sa.Text(), nullable=True),
        sa.Column("agent", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("recorded_at", _ts(), nullable=False),
    ]


def _entry_checks(table: str) -> list[sa.CheckConstraint]:
    # op.f(): the name is final (the naming convention must not prefix it again).
    def check(sql: str, name: str) -> sa.CheckConstraint:
        return sa.CheckConstraint(sql, name=op.f(f"ck_{table}_{name}"))

    return [
        check(_in("type", TYPES), "type"),
        check(f"status IS NULL OR {_in('status', STATUSES)}", "status"),
        check(
            STATUS_RULE,
            "status_for_decisions",
        ),
        check("char_length(summary) BETWEEN 1 AND 200 AND summary !~ '[\\r\\n]'", "summary"),
        check(_in("visibility", VISIBILITIES), "visibility"),
        check(_in("trust", TRUSTS), "trust"),
        check(f"confidence IS NULL OR {_in('confidence', CONFIDENCES)}", "confidence"),
        check(_in("actor_kind", ACTOR_KINDS), "actor_kind"),
    ]


def upgrade() -> None:
    op.create_table(
        "ledger_counters",
        sa.Column("project_id", sa.Text(), primary_key=True),
        sa.Column("next_seq", sa.BigInteger(), nullable=False, server_default=sa.text("1")),
        sa.Column("partition_no", sa.Integer(), sa.Identity(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.project_id"],
            name=op.f("fk_ledger_counters_project_id_projects"),
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("partition_no", name=op.f("uq_ledger_counters_partition_no")),
        sa.CheckConstraint("next_seq >= 1", name=op.f("ck_ledger_counters_next_seq_positive")),
    )

    op.create_table(
        "ledger",
        *_entry_columns(),
        sa.Column("search", postgresql.TSVECTOR(), sa.Computed(SEARCH_EXPR, persisted=True)),
        sa.PrimaryKeyConstraint("project_id", "seq", name=op.f("pk_ledger")),
        sa.UniqueConstraint("project_id", "id", name=op.f("uq_ledger_project_id")),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.project_id"],
            name=op.f("fk_ledger_project_id_projects"),
            ondelete="RESTRICT",
        ),
        *_entry_checks("ledger"),
        postgresql_partition_by="LIST (project_id)",
    )
    op.create_index(
        "ix_ledger_subject",
        "ledger",
        ["project_id", "subject", sa.text("seq DESC")],
        postgresql_where=sa.text("subject IS NOT NULL"),
    )
    op.create_index(
        "ix_ledger_questions",
        "ledger",
        ["project_id", "seq"],
        postgresql_where=sa.text("type = 'question'"),
    )
    op.create_index(
        "ix_ledger_answers",
        "ledger",
        ["project_id", "answers"],
        postgresql_where=sa.text("answers IS NOT NULL"),
    )
    op.create_index("ix_ledger_session", "ledger", ["project_id", "session_id", "seq"])
    op.create_index("ix_ledger_search", "ledger", ["search"], postgresql_using="gin")

    op.create_table(
        "ephemeral",
        *_entry_columns(),
        sa.Column("expires_at", _ts(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "seq", "recorded_at", name=op.f("pk_ephemeral")),
        *_entry_checks("ephemeral"),
        postgresql_partition_by="RANGE (recorded_at)",
    )
    op.create_index("ix_ephemeral_id", "ephemeral", ["project_id", "id"])
    op.create_index("ix_ephemeral_recent", "ephemeral", ["project_id", sa.text("recorded_at DESC")])
    op.create_index("ix_ephemeral_session", "ephemeral", ["project_id", "session_id", "seq"])
    # Catches rows for a day whose partition does not exist (the worker was
    # down). The ledger.partitions job moves them out and alerts.
    op.execute("CREATE TABLE ephemeral_default PARTITION OF ephemeral DEFAULT")

    op.create_table(
        "ledger_current",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("latest_seq", sa.BigInteger(), nullable=False),
        sa.Column("latest_type", sa.Text(), nullable=False),
        sa.Column("accepted_seq", sa.BigInteger(), nullable=True),
        sa.Column("accepted_entry_id", sa.Text(), nullable=True),
        sa.Column("pending_seq", sa.BigInteger(), nullable=True),
        sa.Column("kb_ref", sa.Text(), nullable=True),
        sa.Column("updated_at", _ts(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "subject", name=op.f("pk_ledger_current")),
        postgresql_partition_by="LIST (project_id)",
    )
    op.create_index(
        "ix_ledger_current_pending",
        "ledger_current",
        ["project_id"],
        postgresql_where=sa.text("pending_seq IS NOT NULL"),
    )

    op.create_table(
        "ledger_cursors",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("consumer_id", sa.Text(), nullable=False),
        sa.Column("last_seq", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("nudged_at", _ts(), nullable=True),
        sa.Column("updated_at", _ts(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "consumer_id", name=op.f("pk_ledger_cursors")),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.project_id"],
            name=op.f("fk_ledger_cursors_project_id_projects"),
            ondelete="CASCADE",
        ),
    )

    op.create_table(
        "ledger_retracted",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("entry_id", sa.Text(), nullable=False),
        sa.Column("retraction_seq", sa.BigInteger(), nullable=False),
        sa.Column("by_actor_kind", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "entry_id", name=op.f("pk_ledger_retracted")),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.project_id"],
            name=op.f("fk_ledger_retracted_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            _in("by_actor_kind", ACTOR_KINDS), name=op.f("ck_ledger_retracted_by_actor_kind")
        ),
    )

    op.create_table(
        "ledger_quarantine",
        sa.Column("quarantine_id", sa.Text(), primary_key=True),
        sa.Column("project_id", sa.Text(), nullable=True),
        sa.Column("source_kind", sa.Text(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("lifted_at", _ts(), nullable=True),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.project_id"],
            name=op.f("fk_ledger_quarantine_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "source_kind IN ('machine', 'session')", name=op.f("ck_ledger_quarantine_source_kind")
        ),
    )
    op.create_index(
        "uq_ledger_quarantine_live",
        "ledger_quarantine",
        ["project_id", "source_kind", "source_id"],
        unique=True,
        postgresql_where=sa.text("lifted_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )

    # Append-only, like the audit table: any UPDATE raises. A DELETE is
    # allowed only inside a transaction that set beacon.ledger_maintenance
    # (the partition job moving rows out of ephemeral_default, and deleting a
    # project). Expired data is removed by dropping whole partitions, which
    # fires no row trigger. A row trigger on a partitioned parent applies to
    # every partition, including ones created later.
    op.execute(
        """
        CREATE FUNCTION ledger_append_only() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE'
               AND current_setting('beacon.ledger_maintenance', true) = 'on' THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
        END;
        $$
        """
    )
    for table in ("ledger", "ephemeral"):
        op.execute(
            f"""
            CREATE TRIGGER {table}_append_only
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION ledger_append_only()
            """
        )


def downgrade() -> None:
    for table in ("ephemeral", "ledger"):
        op.execute(f"DROP TRIGGER {table}_append_only ON {table}")
    op.execute("DROP FUNCTION ledger_append_only()")
    op.drop_index("uq_ledger_quarantine_live", table_name="ledger_quarantine")
    op.drop_table("ledger_quarantine")
    op.drop_table("ledger_retracted")
    op.drop_table("ledger_cursors")
    # Dropping a partitioned parent drops all of its partitions too, so no
    # runtime partition survives a downgrade.
    op.drop_index("ix_ledger_current_pending", table_name="ledger_current")
    op.drop_table("ledger_current")
    op.drop_index("ix_ephemeral_session", table_name="ephemeral")
    op.drop_index("ix_ephemeral_recent", table_name="ephemeral")
    op.drop_index("ix_ephemeral_id", table_name="ephemeral")
    op.drop_table("ephemeral")
    for name in (
        "ix_ledger_search",
        "ix_ledger_session",
        "ix_ledger_answers",
        "ix_ledger_questions",
        "ix_ledger_subject",
    ):
        op.drop_index(name, table_name="ledger")
    op.drop_table("ledger")
    op.drop_table("ledger_counters")
