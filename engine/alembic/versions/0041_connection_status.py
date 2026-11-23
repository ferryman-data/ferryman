"""Give a connection a state: active, paused or disabled

A connection existed or was deleted; stopping what ran through it meant pausing each of its
pipelines by hand, and one created meanwhile ran (#484). connections.status is the connection's own
state: ACTIVE, as every connection is until someone pauses or disables it, or PAUSED or DISABLED,
when no run is queued or started through it. A pipeline's own status is not touched by it.

Revision ID: 0041
Revises: 0040
Create Date: 2026-11-22
"""

import sqlalchemy as sa
from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "connections",
        sa.Column("status", sa.String(length=50), nullable=False, server_default="ACTIVE"),
    )


def downgrade() -> None:
    op.drop_column("connections", "status")
