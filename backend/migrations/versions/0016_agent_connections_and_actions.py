"""The machine agent: per-machine opt-in, connections, actions.

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-28

PLAN-009 called this migration 0009 (PLAN-004 §2.8); the Board, ledger, KB
link, AI chat and the ledger audience changes came first. ``action_id`` is
text holding a UUID, like the other text ids here.
``agent_connections.close_code`` is an addition to the plan's columns: it says
why the last connection ended (4401 revoked, ...). ``machines.agent_enabled``
is separate from ``machines.audience`` (0013): the audience decides what a
machine's sessions may read, this flag whether Beacon may act on the machine.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written.
KINDS = ("list_sessions", "start_session", "send_input", "stop_session")
STATES = ("queued", "sent", "accepted", "succeeded", "failed", "expired", "rejected")
PLATFORMS = ("darwin", "linux", "win32")
ACTOR_KINDS = ("human", "machine", "session", "orchestrator", "policy", "agent_conn", "system")


def _ts() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.add_column(
        "machines",
        sa.Column("agent_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )

    op.create_table(
        "agent_connections",
        sa.Column(
            "machine_id",
            sa.Text(),
            sa.ForeignKey(
                "machines.machine_id",
                ondelete="CASCADE",
                name="fk_agent_connections_machine_id_machines",
            ),
            primary_key=True,
        ),
        sa.Column("conn_id", sa.Text(), nullable=False),
        sa.Column("connected_at", _ts(), nullable=False),
        sa.Column("disconnected_at", _ts(), nullable=True),
        sa.Column("close_code", sa.Integer(), nullable=True),
        sa.Column("last_heartbeat_at", _ts(), nullable=False),
        sa.Column("agent_version", sa.Text(), nullable=False),
        sa.Column("protocol_version", sa.Integer(), nullable=False),
        sa.Column("platform", sa.Text(), nullable=False),
        sa.Column("capabilities", postgresql.JSONB(), nullable=False),
        sa.Column("managed_sessions", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.CheckConstraint(_in("platform", PLATFORMS), name=op.f("ck_agent_connections_platform")),
    )

    op.create_table(
        "agent_actions",
        sa.Column("action_id", sa.Text(), primary_key=True),
        sa.Column(
            "machine_id",
            sa.Text(),
            sa.ForeignKey(
                "machines.machine_id",
                ondelete="CASCADE",
                name="fk_agent_actions_machine_id_machines",
            ),
            nullable=False,
        ),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("params", postgresql.JSONB(), nullable=False),
        sa.Column("params_digest", sa.Text(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=True),
        sa.Column(
            "proposal_id",
            sa.Text(),
            sa.ForeignKey(
                "proposals.proposal_id",
                ondelete="SET NULL",
                name="fk_agent_actions_proposal_id_proposals",
            ),
            nullable=True,
        ),
        sa.Column("actor_kind", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("sent_at", _ts(), nullable=True),
        sa.Column("finished_at", _ts(), nullable=True),
        sa.Column("expires_at", _ts(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.CheckConstraint(_in("kind", KINDS), name=op.f("ck_agent_actions_kind")),
        sa.CheckConstraint(_in("state", STATES), name=op.f("ck_agent_actions_state")),
        sa.CheckConstraint(
            _in("actor_kind", ACTOR_KINDS), name=op.f("ck_agent_actions_actor_kind")
        ),
    )
    op.create_index("ix_agent_actions_machine_state", "agent_actions", ["machine_id", "state"])
    op.create_index(
        "ix_agent_actions_machine_created", "agent_actions", ["machine_id", "created_at"]
    )
    op.create_index("ix_agent_actions_session_id", "agent_actions", ["session_id"])


def downgrade() -> None:
    op.drop_index("ix_agent_actions_session_id", table_name="agent_actions")
    op.drop_index("ix_agent_actions_machine_created", table_name="agent_actions")
    op.drop_index("ix_agent_actions_machine_state", table_name="agent_actions")
    op.drop_table("agent_actions")
    op.drop_table("agent_connections")
    op.drop_column("machines", "agent_enabled")
