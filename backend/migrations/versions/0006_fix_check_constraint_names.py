"""Rename the check constraints that 0004 created with a doubled prefix.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-27
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (table, name the database has now, name the models expect).
# Migration 0004 passed already-complete names without op.f(), so the naming
# convention "ck_%(table_name)s_%(constraint_name)s" was applied on top.
RENAMES = [
    ("projects", "ck_projects_ck_projects_slug_format", "ck_projects_slug_format"),
    ("audit", "ck_audit_ck_audit_actor_kind", "ck_audit_actor_kind"),
    ("audit", "ck_audit_ck_audit_outcome", "ck_audit_outcome"),
]


def upgrade() -> None:
    for table, old, new in RENAMES:
        op.execute(f"ALTER TABLE {table} RENAME CONSTRAINT {old} TO {new}")


def downgrade() -> None:
    for table, old, new in RENAMES:
        op.execute(f"ALTER TABLE {table} RENAME CONSTRAINT {new} TO {old}")
