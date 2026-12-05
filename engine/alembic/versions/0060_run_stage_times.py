"""How long a run read and how long it staged

A run kept when it started and when staging ended, so the time between was one figure: reading the
source and writing to staging could not be told apart when a pipeline slowed. A run now keeps both.

Revision ID: 0060
Revises: 0059
Create Date: 2026-12-05
"""

import sqlalchemy as sa
from alembic import op

revision = "0060"
down_revision = "0059"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipeline_runs", sa.Column("read_seconds", sa.Float(), nullable=True))
    op.add_column("pipeline_runs", sa.Column("stage_seconds", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("pipeline_runs", "stage_seconds")
    op.drop_column("pipeline_runs", "read_seconds")
