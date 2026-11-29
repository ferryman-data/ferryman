"""Job steps can run side by side

A step marked with_previous starts together with the step before it, not after it. Steps joined
that way are a group: the job goes on when every one of them has succeeded.

Revision ID: 0048
Revises: 0047
Create Date: 2026-11-29
"""

import sqlalchemy as sa
from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("job_steps", sa.Column("with_previous", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("job_steps", "with_previous")
