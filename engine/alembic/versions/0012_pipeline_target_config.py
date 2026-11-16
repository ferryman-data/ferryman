"""Add pipelines.target_config

Where a pipeline writes, as read_config is where it reads: the destination's namespace
and table (and whatever else the destination connector declares). Null means the
connection's own namespace and the stream's name, which is what every earlier pipeline
did, so nothing is backfilled.

Revision ID: 0012
Revises: 0011
Create Date: 2026-10-17
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipelines", sa.Column("target_config", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("pipelines", "target_config")
