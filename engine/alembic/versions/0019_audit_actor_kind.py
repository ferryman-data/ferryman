"""Audit events name their actor's kind

An API key acts without being a user, so `actor_email` no longer describes every actor: it
becomes `actor_name` (a user's email, or a key's name) beside `actor_kind` (`user` or
`api_key`). Every existing event was a user's.

Revision ID: 0019
Revises: 0018
Create Date: 2026-10-24
"""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("audit_events", "actor_email", new_column_name="actor_name")
    op.add_column(
        "audit_events",
        sa.Column("actor_kind", sa.String(20), nullable=False, server_default="user"),
    )


def downgrade() -> None:
    op.drop_column("audit_events", "actor_kind")
    op.alter_column("audit_events", "actor_name", new_column_name="actor_email")
