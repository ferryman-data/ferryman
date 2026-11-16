"""Record when a connection edit last moved a pipeline

A connection edit that moves where a pipeline reads or writes restarts it from the beginning, but
nothing recorded the move, so a checkpoint from before it could still be read: by a pipeline
switched from FULL_LOAD back to INCREMENTAL after the move, or by "Restart from…", which offered
runs from the old place. pipelines.moved_at is set for every pipeline a move touches, and a run's
checkpoint counts only when the run was queued since. Moves before this upgrade aren't recorded.

Revision ID: 0034
Revises: 0033
Create Date: 2026-11-01
"""

import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipelines", sa.Column("moved_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("pipelines", "moved_at")
