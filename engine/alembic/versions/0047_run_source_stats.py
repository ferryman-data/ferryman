"""Runs keep what the source said of the stream's size

A source can say how large the stream was as a run read it, from a request the read makes anyway
(a Cosmos DB container's document count, size and partition statistics). The run keeps it.

Revision ID: 0047
Revises: 0046
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipeline_runs", sa.Column("source_stats", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("pipeline_runs", "source_stats")
