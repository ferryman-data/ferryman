"""Processes

The Processes page (#583) shows each scheduler and worker that is running. processes holds one row
a process: written by the process itself on a heartbeat, deleted by it on a clean stop, and by the
scheduler a day after one went silent. It belongs to the deployment, not a tenant.

Revision ID: 0057
Revises: 0056
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "0057"
down_revision = "0056"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "processes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=50), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("version", sa.String(length=50), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_processes_last_seen_at", "processes", ["last_seen_at"])


def downgrade() -> None:
    op.drop_index("ix_processes_last_seen_at", table_name="processes")
    op.drop_table("processes")
