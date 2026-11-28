"""The AI chat: conversations, messages, proposals, action policies.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-28

PLAN-008 called this migration 0008; the Board, the ledger and the KB link
came first. Ids are text (16 hex characters), like every other table here,
not uuid as the plan sketched. ``proposals.policy`` (the policy in force
when the proposal was made) is an addition to the plan's columns.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Spelled out, not imported: a migration is a snapshot of the schema on the
# day it was written.
ACTIONS = (
    "create_task",
    "assign_task",
    "answer_permission",
    "send_to_session",
    "start_session",
    "stop_session",
    "ack_session",
)
HARD_FLOOR = ("answer_permission", "send_to_session", "start_session")
POLICIES = ("auto", "confirm", "deny")
STATUSES = ("pending", "approved", "rejected", "denied", "executed", "failed", "expired")
ROLES = ("user", "assistant", "tool", "action_result")
STATES = ("complete", "interrupted", "error")
ACTOR_KINDS = ("human", "machine", "session", "orchestrator", "policy", "agent_conn", "system")


def _ts() -> sa.DateTime:
    return sa.DateTime(timezone=True)


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.create_table(
        "conversations",
        sa.Column("conversation_id", sa.Text(), primary_key=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("summary_upto_seq", sa.Integer(), nullable=True),
        sa.Column("created_at", _ts(), nullable=False),
        sa.Column("updated_at", _ts(), nullable=False),
        sa.Column("archived_at", _ts(), nullable=True),
    )
    op.create_index("ix_conversations_updated_at", "conversations", ["updated_at"])

    op.create_table(
        "messages",
        sa.Column("message_id", sa.Text(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.Text(),
            sa.ForeignKey(
                "conversations.conversation_id",
                ondelete="CASCADE",
                name="fk_messages_conversation_id_conversations",
            ),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column("tool_calls", postgresql.JSONB(), nullable=True),
        sa.Column("tool_call_id", sa.Text(), nullable=True),
        sa.Column("tool_name", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("untrusted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("state", sa.Text(), nullable=False, server_default=sa.text("'complete'")),
        sa.Column("created_at", _ts(), nullable=False),
        sa.UniqueConstraint("conversation_id", "seq", name="uq_messages_conversation_id"),
        sa.CheckConstraint(_in("role", ROLES), name=op.f("ck_messages_role")),
        sa.CheckConstraint(_in("state", STATES), name=op.f("ck_messages_state")),
    )

    op.create_table(
        "proposals",
        sa.Column("proposal_id", sa.Text(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.Text(),
            sa.ForeignKey(
                "conversations.conversation_id",
                ondelete="CASCADE",
                name="fk_proposals_conversation_id_conversations",
            ),
            nullable=False,
        ),
        sa.Column(
            "message_id",
            sa.Text(),
            sa.ForeignKey(
                "messages.message_id",
                ondelete="CASCADE",
                name="fk_proposals_message_id_messages",
            ),
            nullable=True,
        ),
        sa.Column("tool_call_id", sa.Text(), nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("payload_digest", sa.Text(), nullable=False),
        sa.Column("policy", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("read_untrusted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("decided_by_kind", sa.Text(), nullable=True),
        sa.Column("decided_at", _ts(), nullable=True),
        sa.Column("executed_at", _ts(), nullable=True),
        sa.Column("expires_at", _ts(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", _ts(), nullable=False),
        sa.CheckConstraint(_in("action", ACTIONS), name=op.f("ck_proposals_action")),
        sa.CheckConstraint(_in("policy", POLICIES), name=op.f("ck_proposals_policy")),
        sa.CheckConstraint(_in("status", STATUSES), name=op.f("ck_proposals_status")),
        sa.CheckConstraint(
            _in("decided_by_kind", ACTOR_KINDS), name=op.f("ck_proposals_decided_by_kind")
        ),
    )
    # Partial: the expiry sweep and the pending list only ever look at these.
    op.create_index(
        "ix_proposals_pending",
        "proposals",
        ["status"],
        postgresql_where=sa.text("status = 'pending'"),
    )
    op.create_index("ix_proposals_conversation", "proposals", ["conversation_id", "created_at"])

    op.create_table(
        "action_policies",
        sa.Column("action", sa.Text(), primary_key=True),
        sa.Column("policy", sa.Text(), nullable=False),
        sa.Column("updated_at", _ts(), nullable=False),
        sa.Column("updated_by", sa.Text(), nullable=False),
        sa.CheckConstraint(_in("action", ACTIONS), name=op.f("ck_action_policies_action")),
        sa.CheckConstraint(_in("policy", POLICIES), name=op.f("ck_action_policies_policy")),
        sa.CheckConstraint(
            f"NOT ({_in('action', HARD_FLOOR)} AND policy = 'auto')",
            name=op.f("ck_action_policies_hard_floor"),
        ),
    )


def downgrade() -> None:
    op.drop_table("action_policies")
    op.drop_index("ix_proposals_conversation", table_name="proposals")
    op.drop_index("ix_proposals_pending", table_name="proposals")
    op.drop_table("proposals")
    op.drop_table("messages")
    op.drop_index("ix_conversations_updated_at", table_name="conversations")
    op.drop_table("conversations")
